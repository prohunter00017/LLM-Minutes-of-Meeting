"""AIsa research provider — pre-meeting brief data.

One API key, many data tools behind it (api.aisa.one). Every call is quoted
first with the free `X-AISA-Cost-Mode: quote` header, then executed only if
the running estimate stays under the per-brief cap. Quotes are ceilings:
measured charges in production tests (2026-11-26) came in at or below the
quote in 19/19 calls, so the estimate we store is a safe upper bound.

Tools used (each does the job it measured best at):
  - Tavily Search        latest signals, results arrive with page text
  - Tavily Search (news) launches, pricing changes, funding news
  - Tavily Extract       the company's own words from its live pages
  - Tavily Crawl         about / pricing / product pages, depth 1
  - Exa Search           analyst-grade sources for cross-checking
  - Brave Search         fast, broad web sweep
  - Firecrawl Search     reviews / complaints angle ("what customers say")
  - Apollo Org Enrich    company record: HQ, founded, size, funding
  - Apollo People Match  verify a named attendee: role, LinkedIn
  - Apollo People Search other key people at the company
  - Apollo Bulk Enrich   competitor snapshot, several companies at once
"""
import logging
import re
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://api.aisa.one/apis/v1"

# Measured 2026-11-26 (actual charges). Used only as a fallback estimate
# when a quote response carries no usable number.
FALLBACK_COSTS = {
    "tavily_search": 0.008,
    "tavily_news": 0.008,
    "tavily_extract": 0.0,
    "tavily_crawl": 0.016,
    "exa_search": 0.007,
    "brave_search": 0.005,
    "firecrawl_search": 0.0021,
    "apollo_enrich": 0.0198,
    "apollo_match": 0.0198,
    "apollo_people_search": 0.012,
    "apollo_bulk_enrich": 0.0198,  # per company
}


class AIsaError(Exception):
    pass


def normalize_domain(value: str) -> str | None:
    """Return a bare domain from user input, or None if it is not one."""
    if not value:
        return None
    v = value.strip().lower()
    if " " in v:
        return None
    if "://" in v:
        v = urlparse(v).netloc or v
    v = v.split("/")[0].split("?")[0]
    if v.startswith("www."):
        v = v[4:]
    if "." not in v or v.endswith("."):
        return None
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", v):
        return None
    return v


def domain_from_url(url: str) -> str | None:
    if not url:
        return None
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host or None


def parse_attendees(raw: str) -> list[dict]:
    """Parse 'Name <email>, name2@x.com, Plain Name' into attendee dicts."""
    attendees = []
    if not raw:
        return attendees
    for part in re.split(r"[;\n]", raw.replace(",", "\n")):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(.*?)\s*<\s*([^>]+)\s*>$", part)
        if m:
            name, email = m.group(1).strip(), m.group(2).strip()
        elif "@" in part:
            name, email = "", part
        else:
            name, email = part, ""
        attendees.append({"name": name, "email": email})
    return attendees


class AIsaProvider:
    def __init__(self, api_key: str, base_url: str = BASE_URL, timeout: float = 30.0):
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.estimated_cost = 0.0
        self.calls: list[dict] = []

    # ── low level ────────────────────────────────────────────────────────
    def _headers(self, quote: bool = False) -> dict:
        h = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if quote:
            h["X-AISA-Cost-Mode"] = "quote"
        return h

    def _quote(self, method: str, path: str, payload: dict | None = None) -> float | None:
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=False) as c:
                if method == "GET":
                    r = c.get(self.base_url + path, headers=self._headers(quote=True), params=payload or {})
                else:
                    r = c.post(self.base_url + path, headers=self._headers(quote=True), json=payload or {})
            if r.status_code >= 400:
                return None
            data = r.json()
            for key in ("estimated_cost_usd", "cost_usd", "quote_usd", "estimated_cost", "cost"):
                v = data.get(key) if isinstance(data, dict) else None
                if isinstance(v, (int, float)):
                    return float(v)
            return None
        except Exception:
            return None

    def _call(self, name: str, method: str, path: str, payload: dict | None = None,
              cap: float | None = None, fallback_units: int = 1) -> dict:
        """Quote, check cap, execute. Returns parsed JSON ({} on soft failure)."""
        if not self.api_key:
            raise AIsaError("AIsa API key is not configured (AISA_API_KEY).")
        quoted = self._quote(method, path, payload)
        estimate = quoted if quoted is not None else FALLBACK_COSTS.get(name, 0.01) * fallback_units
        if cap is not None and self.estimated_cost + estimate > cap:
            logger.info("AIsa %s skipped: estimate $%.4f would exceed cap $%.2f", name, estimate, cap)
            self.calls.append({"tool": name, "skipped": True, "estimate": round(estimate, 4)})
            return {}
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=False) as c:
                if method == "GET":
                    r = c.get(self.base_url + path, headers=self._headers(), params=payload or {})
                else:
                    r = c.post(self.base_url + path, headers=self._headers(), json=payload or {})
        except Exception as exc:
            logger.warning("AIsa %s request failed: %s", name, exc)
            self.calls.append({"tool": name, "error": str(exc)[:200]})
            return {}
        self.estimated_cost += estimate
        self.calls.append({"tool": name, "estimate": round(estimate, 4), "status": r.status_code})
        if r.status_code >= 400:
            logger.warning("AIsa %s HTTP %s: %s", name, r.status_code, r.text[:300])
            return {}
        try:
            return r.json()
        except Exception:
            return {}

    # ── search tools ─────────────────────────────────────────────────────
    @staticmethod
    def _tavily_results(data: dict) -> list[dict]:
        out = []
        for r in (data or {}).get("results", []) or []:
            out.append({
                "title": (r.get("title") or "")[:200],
                "url": r.get("url") or "",
                "snippet": (r.get("content") or "")[:600],
                "date": r.get("published_date") or "",
            })
        return out

    def tavily_search(self, query: str, cap=None, news: bool = False, max_results: int = 5) -> list[dict]:
        payload = {"query": query, "max_results": max_results}
        if news:
            payload["topic"] = "news"
            payload["time_range"] = "month"
        data = self._call("tavily_news" if news else "tavily_search", "POST", "/tavily/search", payload, cap=cap)
        return self._tavily_results(data)

    def exa_search(self, query: str, cap=None, max_results: int = 5) -> list[dict]:
        data = self._call("exa_search", "POST", "/exa/search",
                          {"query": query, "numResults": max_results}, cap=cap)
        out = []
        for r in (data or {}).get("results", []) or []:
            out.append({
                "title": (r.get("title") or "")[:200],
                "url": r.get("url") or "",
                "snippet": (r.get("text") or r.get("snippet") or "")[:600],
                "date": r.get("publishedDate") or "",
            })
        return out

    def brave_search(self, query: str, cap=None, max_results: int = 5) -> list[dict]:
        data = self._call("brave_search", "GET", "/brave/web/search",
                          {"q": query, "count": max_results}, cap=cap)
        web = ((data or {}).get("web") or {}).get("results") or (data or {}).get("results") or []
        out = []
        for r in web:
            out.append({
                "title": (r.get("title") or "")[:200],
                "url": r.get("url") or "",
                "snippet": (r.get("description") or "")[:600],
                "date": r.get("age") or "",
            })
        return out

    def firecrawl_search(self, query: str, cap=None, max_results: int = 5) -> list[dict]:
        data = self._call("firecrawl_search", "POST", "/firecrawl/search",
                          {"query": query, "limit": max_results}, cap=cap)
        raw = (data or {}).get("data") or {}
        items = raw.get("web") if isinstance(raw, dict) else raw
        out = []
        for r in items or []:
            out.append({
                "title": (r.get("title") or "")[:200],
                "url": r.get("url") or "",
                "snippet": (r.get("description") or r.get("markdown") or "")[:600],
                "date": "",
            })
        return out

    # ── extract / crawl ──────────────────────────────────────────────────
    def tavily_extract(self, urls: list[str], cap=None, query: str | None = None) -> list[dict]:
        payload = {"urls": urls}
        if query:
            payload["query"] = query
            payload["extract_depth"] = "advanced"
        data = self._call("tavily_extract", "POST", "/tavily/extract", payload, cap=cap)
        out = []
        for r in (data or {}).get("results", []) or []:
            out.append({"url": r.get("url") or "", "text": (r.get("raw_content") or "")[:6000]})
        return out

    def tavily_crawl(self, url: str, cap=None, max_depth: int = 1) -> list[dict]:
        data = self._call("tavily_crawl", "POST", "/tavily/crawl",
                          {"url": url, "max_depth": max_depth}, cap=cap)
        out = []
        for r in (data or {}).get("results", []) or []:
            out.append({"url": r.get("url") or "", "text": (r.get("raw_content") or "")[:3000]})
        return out

    # ── Apollo company / people ──────────────────────────────────────────
    @staticmethod
    def _org_record(org: dict) -> dict:
        if not org:
            return {}
        return {
            "name": org.get("name") or "",
            "domain": org.get("primary_domain") or org.get("domain") or "",
            "website": org.get("website_url") or "",
            "hq_city": org.get("city") or "",
            "hq_state": org.get("state") or "",
            "hq_country": org.get("country") or "",
            "founded_year": org.get("founded_year") or "",
            "employees": org.get("estimated_num_employees") or "",
            "industry": org.get("industry") or "",
            "revenue": org.get("annual_revenue_printed") or org.get("annual_revenue") or "",
            "funding_total": org.get("total_funding_printed") or org.get("total_funding") or "",
            "funding_stage": org.get("latest_funding_stage") or "",
            "description": (org.get("short_description") or "")[:500],
            "linkedin": org.get("linkedin_url") or "",
            "technologies": (org.get("technology_names") or [])[:12],
        }

    def apollo_org_enrich(self, domain: str, cap=None) -> dict:
        data = self._call("apollo_enrich", "GET", "/apollo/organizations/enrich",
                          {"domain": domain}, cap=cap)
        org = (data or {}).get("organization") or data or {}
        return self._org_record(org if isinstance(org, dict) else {})

    def apollo_bulk_enrich(self, domains: list[str], cap=None) -> list[dict]:
        if not domains:
            return []
        data = self._call("apollo_bulk_enrich", "POST", "/apollo/organizations/bulk_enrich",
                          {"domains": domains[:5]}, cap=cap, fallback_units=len(domains[:5]))
        orgs = (data or {}).get("organizations") or []
        return [self._org_record(o) for o in orgs if isinstance(o, dict)]

    @staticmethod
    def _person_record(p: dict) -> dict:
        if not p:
            return {}
        return {
            "name": p.get("name") or " ".join(
                x for x in [p.get("first_name"), p.get("last_name")] if x),
            "title": p.get("title") or "",
            "city": p.get("city") or "",
            "country": p.get("country") or "",
            "linkedin": p.get("linkedin_url") or "",
            "headline": (p.get("headline") or "")[:200],
        }

    def apollo_people_match(self, name: str = "", email: str = "", domain: str = "", cap=None) -> dict:
        payload = {}
        if name:
            parts = name.split()
            payload["first_name"] = parts[0]
            if len(parts) > 1:
                payload["last_name"] = " ".join(parts[1:])
        if email:
            payload["email"] = email
        if domain:
            payload["domain"] = domain
        if not payload:
            return {}
        data = self._call("apollo_match", "POST", "/apollo/people/match", payload, cap=cap)
        person = (data or {}).get("person") or {}
        return self._person_record(person if isinstance(person, dict) else {})

    def apollo_people_search(self, domain: str, cap=None, per_page: int = 8) -> list[dict]:
        data = self._call("apollo_people_search", "POST", "/apollo/mixed_people/api_search",
                          {"q_organization_domains_list": [domain], "per_page": per_page}, cap=cap)
        people = (data or {}).get("people") or []
        return [self._person_record(p) for p in people if isinstance(p, dict)]

    # ── orchestration ────────────────────────────────────────────────────
    def resolve_domain(self, company_input: str, cap=None) -> str | None:
        domain = normalize_domain(company_input)
        if domain:
            return domain
        results = self.tavily_search(f"{company_input} official website", cap=cap, max_results=3)
        for r in results:
            d = domain_from_url(r.get("url", ""))
            if d and d not in ("google.com", "linkedin.com", "wikipedia.org"):
                return d
        return None

    def build_brief_data(self, company_input: str, attendees: list[dict],
                         mode: str = "standard", cap: float = 0.25,
                         progress=None) -> dict:
        """Run the pipeline. Returns structured brief data (JSON-safe)."""
        deep = mode == "deep"

        def step(pct, label):
            if progress:
                progress(pct, label)

        step(10, "Finding the company")
        domain = self.resolve_domain(company_input, cap=cap)
        company_name = company_input if not normalize_domain(company_input) else ""

        step(25, "Company record")
        company = self.apollo_org_enrich(domain, cap=cap) if domain else {}
        if company.get("name"):
            company_name = company["name"]
        search_name = company_name or company_input

        step(40, "People attending")
        people = []
        for a in attendees[:6]:
            rec = self.apollo_people_match(a.get("name", ""), a.get("email", ""), domain or "", cap=cap)
            people.append({**a, **{k: v for k, v in rec.items() if v}})
        key_people = []
        if deep and domain:
            key_people = self.apollo_people_search(domain, cap=cap)

        step(55, "Latest news")
        news = self.tavily_search(f"{search_name} news launches pricing funding", cap=cap, news=True)

        step(65, "Cross-checking sources")
        research = self.tavily_search(f"{search_name} company overview customers pricing", cap=cap)
        if deep:
            research += self.exa_search(f"{search_name} market position competitors", cap=cap)
            research += self.brave_search(f"{search_name} reviews customers", cap=cap)

        step(75, "Reading their website")
        own_words = []
        if domain:
            own_words = self.tavily_extract([f"https://{domain}"], cap=cap,
                                            query="positioning products pricing")
            if deep:
                own_words += self.tavily_crawl(f"https://{domain}", cap=cap)

        customers_say = []
        competitors = []
        if deep:
            step(85, "Customers and competitors")
            customers_say = self.firecrawl_search(f"{search_name} reviews complaints", cap=cap)
            comp_domains = []
            for r in research:
                d = domain_from_url(r.get("url", ""))
                if d and d != domain and d not in comp_domains:
                    comp_domains.append(d)
            competitors = self.apollo_bulk_enrich(comp_domains[:3], cap=cap) if comp_domains else []

        step(92, "Writing talking points")
        return {
            "company_input": company_input,
            "domain": domain or "",
            "company": company,
            "attendees": people,
            "key_people": key_people,
            "news": news[:5],
            "research": research[:10],
            "own_words": own_words[:6],
            "customers_say": customers_say[:5],
            "competitors": competitors,
            "mode": mode,
            "calls": self.calls,
            "estimated_cost_usd": round(self.estimated_cost, 4),
        }
