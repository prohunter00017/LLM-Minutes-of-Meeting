"""Unit tests for pre-meeting brief helpers (no network, no DB)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.providers.research.aisa_provider import (
    AIsaProvider,
    domain_from_url,
    normalize_domain,
    parse_attendees,
)


def test_normalize_domain():
    assert normalize_domain("fireflies.ai") == "fireflies.ai"
    assert normalize_domain("https://www.Fireflies.ai/pricing") == "fireflies.ai"
    assert normalize_domain("Fireflies") is None
    assert normalize_domain("two words.com") is None
    assert normalize_domain("") is None


def test_domain_from_url():
    assert domain_from_url("https://www.otter.ai/pricing") == "otter.ai"
    assert domain_from_url("") is None


def test_parse_attendees():
    out = parse_attendees("Krish Ramineni <krish@fireflies.ai>, sam@otter.ai; Plain Name")
    assert out[0] == {"name": "Krish Ramineni", "email": "krish@fireflies.ai"}
    assert out[1] == {"name": "", "email": "sam@otter.ai"}
    assert out[2] == {"name": "Plain Name", "email": ""}
    assert parse_attendees("") == []


def test_cost_cap_skips_calls():
    provider = AIsaProvider(api_key="test")
    provider.estimated_cost = 0.24
    # Next call estimate (fallback 0.008) fits under 0.25; a bigger one must skip.
    provider._quote = lambda *a, **k: 0.50  # force a large quote
    result = provider._call("tavily_search", "POST", "/tavily/search", {}, cap=0.25)
    assert result == {}
    assert provider.calls[-1]["skipped"] is True
    assert provider.estimated_cost == 0.24


def test_org_record_mapping():
    rec = AIsaProvider._org_record({
        "name": "Fireflies.ai", "primary_domain": "fireflies.ai",
        "city": "San Francisco", "country": "United States",
        "founded_year": 2016, "estimated_num_employees": 150,
        "total_funding_printed": "$19.1M", "technology_names": ["React"] * 20,
    })
    assert rec["name"] == "Fireflies.ai"
    assert rec["hq_city"] == "San Francisco"
    assert len(rec["technologies"]) == 12


def test_person_record_mapping():
    rec = AIsaProvider._person_record({
        "first_name": "Sam", "last_name": "Liang", "title": "CEO & Founder",
        "linkedin_url": "https://linkedin.com/in/sam",
    })
    assert rec["name"] == "Sam Liang"
    assert rec["title"] == "CEO & Founder"
