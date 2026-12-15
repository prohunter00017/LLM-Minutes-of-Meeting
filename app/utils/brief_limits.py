"""Pre-meeting brief quotas by plan.

Briefs are counted per calendar month from the briefs table itself, so no
extra counter column is needed. Admins are unlimited (same rule as uploads).
"""
from datetime import datetime, timezone

# monthly briefs allowed; deep_allowed gates the all-tools Deep mode
BRIEF_PLANS = {
    "free": {"monthly_briefs": 2, "deep_allowed": False},
    "starter": {"monthly_briefs": 15, "deep_allowed": True},
    "pro": {"monthly_briefs": 60, "deep_allowed": True},
}

# Hard cost ceilings per brief (USD). Quotes are ceilings, so actual spend
# lands at or below these numbers.
BRIEF_COST_CAPS = {"standard": 0.25, "deep": 0.60}


def briefs_used_this_month(user) -> int:
    from app.models import Brief

    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (
        Brief.query.filter(Brief.user_id == user.id, Brief.created_at >= month_start)
        .count()
    )


def check_brief_quota(user, mode: str = "standard") -> tuple:
    """Return (allowed, message, used, limit)."""
    if getattr(user, "role", None) == "admin":
        return True, "", 0, -1

    plan = BRIEF_PLANS.get(getattr(user, "plan", "free"), BRIEF_PLANS["free"])
    if mode == "deep" and not plan["deep_allowed"]:
        return (
            False,
            "Deep briefs (all research tools) are available on Starter and Pro. "
            "Your plan includes Standard briefs.",
            briefs_used_this_month(user),
            plan["monthly_briefs"],
        )

    used = briefs_used_this_month(user)
    limit = plan["monthly_briefs"]
    if used < limit:
        return True, "", used, limit

    next_label = "Starter" if user.plan == "free" else "Pro"
    return (
        False,
        f"You've used all {limit} pre-meeting briefs on your {user.plan.capitalize()} "
        f"plan this month. Upgrade to {next_label} for more.",
        used,
        limit,
    )
