from app.models import SystemConfig
from app.providers.research.aisa_provider import AIsaProvider, AIsaError


def get_research_provider() -> AIsaProvider:
    """Return a configured AIsa research client using DB config (env-seeded)."""
    api_key = SystemConfig.get("aisa_api_key", "") or ""
    return AIsaProvider(api_key=api_key)


__all__ = ["get_research_provider", "AIsaProvider", "AIsaError"]
