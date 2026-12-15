import json
import logging

from app.extensions import celery, db
from app.models import Brief
from app.utils.brief_limits import BRIEF_COST_CAPS

logger = logging.getLogger(__name__)


def _talking_points_prompt(data: dict) -> str:
    company = data.get("company") or {}
    lines = [
        f"Company: {company.get('name') or data.get('company_input')}",
        f"Domain: {data.get('domain') or 'unknown'}",
    ]
    if company:
        lines.append(
            "Record: HQ {city}, {country}; founded {founded}; employees {emp}; "
            "industry {ind}; funding {fund}; revenue {rev}".format(
                city=company.get("hq_city", ""), country=company.get("hq_country", ""),
                founded=company.get("founded_year", ""), emp=company.get("employees", ""),
                ind=company.get("industry", ""), fund=company.get("funding_total", ""),
                rev=company.get("revenue", ""),
            )
        )
        if company.get("description"):
            lines.append(f"Description: {company['description']}")
    for a in data.get("attendees", []):
        lines.append(f"Attendee: {a.get('name') or a.get('email')} — {a.get('title', 'role unknown')}")
    for n in data.get("news", [])[:5]:
        lines.append(f"News: {n.get('title')} ({n.get('date', '')}) {n.get('snippet', '')[:200]}")
    for r in data.get("research", [])[:6]:
        lines.append(f"Source: {r.get('title')} — {r.get('snippet', '')[:200]}")
    for o in data.get("own_words", [])[:2]:
        lines.append(f"Their website says: {o.get('text', '')[:800]}")
    for c in data.get("customers_say", [])[:3]:
        lines.append(f"Customer voice: {c.get('title')} — {c.get('snippet', '')[:200]}")
    for comp in data.get("competitors", [])[:3]:
        lines.append(f"Competitor: {comp.get('name')} ({comp.get('domain')}) — {comp.get('description', '')[:150]}")
    return "\n".join(lines)


@celery.task(bind=True, name="app.tasks.brief.generate_brief", max_retries=1)
def generate_brief(self, brief_id: int) -> dict:
    """Research pipeline: AIsa tools -> structured data -> LLM talking points."""
    brief = db.session.get(Brief, brief_id)
    if not brief:
        raise ValueError(f"Brief {brief_id} not found")

    def _update(status: str, progress: int, **kwargs):
        brief.status = status
        brief.progress = progress
        for k, v in kwargs.items():
            setattr(brief, k, v)
        db.session.commit()

    try:
        from app.providers.research import get_research_provider

        _update("researching", 5)
        provider = get_research_provider()
        cap = BRIEF_COST_CAPS.get(brief.mode, 0.25)

        def progress(pct, label):
            _update("researching", pct)

        attendees = json.loads(brief.attendees_json or "[]")
        data = provider.build_brief_data(
            brief.company_input, attendees, mode=brief.mode, cap=cap, progress=progress
        )

        _update("writing", 94,
                data_json=json.dumps(data),
                cost_usd=data.get("estimated_cost_usd", 0.0),
                company_name=(data.get("company") or {}).get("name") or brief.company_input,
                company_domain=data.get("domain") or "")

        # Talking points via the configured LLM (same client as minutes).
        talking_html = ""
        try:
            from app.providers.llm import get_llm_client
            import markdown as md_lib

            llm = get_llm_client()
            md = llm.complete(
                [
                    {
                        "role": "system",
                        "content": (
                            "You prepare people for a business meeting. From the research "
                            "below, write in Markdown:\n"
                            "## One-line summary\nOne sentence: who this company is and why it matters.\n"
                            "## Smart questions to ask\nExactly 3 numbered questions that show preparation.\n"
                            "## Worth mentioning\nExactly 2 bullets: recent facts worth referencing.\n"
                            "## Watch out\n1 bullet: a risk, gap, or sensitive point.\n"
                            "Use only facts from the research. If a fact is missing, do not invent it."
                        ),
                    },
                    {"role": "user", "content": _talking_points_prompt(data)},
                ],
                temperature=0.4,
                max_tokens=1200,
            )
            talking_html = md_lib.markdown(md, extensions=["tables", "nl2br"])
        except Exception:
            logger.exception("Talking points generation failed for brief %d", brief_id)

        _update("completed", 100, talking_points_html=talking_html)
        return {"brief_id": brief_id, "status": "completed",
                "estimated_cost_usd": data.get("estimated_cost_usd", 0.0)}

    except Exception as exc:
        logger.exception("generate_brief failed for brief %d", brief_id)
        _update("failed", 0, error_message=str(exc)[:500])
        raise
