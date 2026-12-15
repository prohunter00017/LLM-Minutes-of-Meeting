import json
import secrets
from datetime import datetime

from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Brief, Meeting
from app.providers.research.aisa_provider import parse_attendees
from app.utils.brief_limits import check_brief_quota

briefs_bp = Blueprint("briefs", __name__, url_prefix="/briefs")


def create_brief_for_user(user, company_input: str, attendees_raw: str = "",
                          mode: str = "standard", meeting_at=None,
                          meeting_id: int | None = None):
    """Create + enqueue a brief. Returns (brief, error_message)."""
    company_input = (company_input or "").strip()
    if not company_input:
        return None, "Tell us which company you are meeting (name or website)."
    if mode not in ("standard", "deep"):
        mode = "standard"

    allowed, msg, _used, _limit = check_brief_quota(user, mode)
    if not allowed:
        return None, msg

    brief = Brief(
        user_id=user.id,
        meeting_id=meeting_id,
        company_input=company_input,
        attendees_json=json.dumps(parse_attendees(attendees_raw or "")),
        meeting_at=meeting_at,
        mode=mode,
        status="pending",
        share_token=secrets.token_urlsafe(24),
    )
    db.session.add(brief)
    db.session.commit()

    from app.tasks.brief import generate_brief

    task = generate_brief.delay(brief.id)
    brief.task_id = task.id
    brief.status = "researching"
    db.session.commit()
    return brief, ""


@briefs_bp.route("/")
@login_required
def list_briefs():
    page = request.args.get("page", 1, type=int)
    briefs = (
        Brief.query.filter_by(user_id=current_user.id)
        .order_by(Brief.created_at.desc())
        .paginate(page=page, per_page=15, error_out=False)
    )
    _allowed, _msg, used, limit = check_brief_quota(current_user, "standard")
    return render_template("briefs/list.html", briefs=briefs, briefs_used=used, briefs_limit=limit)


@briefs_bp.route("/new")
@login_required
def new():
    meeting_id = request.args.get("meeting_id", type=int)
    meeting = None
    if meeting_id:
        meeting = Meeting.query.filter_by(id=meeting_id, user_id=current_user.id).first()
    return render_template("briefs/new.html", meeting=meeting)


@briefs_bp.route("/create", methods=["POST"])
@login_required
def create():
    meeting_at = None
    raw_when = (request.form.get("meeting_at") or "").strip()
    if raw_when:
        try:
            meeting_at = datetime.fromisoformat(raw_when)
        except ValueError:
            meeting_at = None

    meeting_id = request.form.get("meeting_id", type=int)
    if meeting_id:
        owned = Meeting.query.filter_by(id=meeting_id, user_id=current_user.id).first()
        if not owned:
            meeting_id = None

    brief, err = create_brief_for_user(
        current_user,
        request.form.get("company", ""),
        attendees_raw=request.form.get("attendees", ""),
        mode=request.form.get("mode", "standard"),
        meeting_at=meeting_at,
        meeting_id=meeting_id,
    )
    if err:
        flash(err, "error")
        return redirect(url_for("briefs.new"))
    flash(f'Brief for "{brief.company_input}" is being researched.', "success")
    return redirect(url_for("briefs.detail", brief_id=brief.id))


@briefs_bp.route("/<int:brief_id>")
@login_required
def detail(brief_id: int):
    brief = Brief.query.filter_by(id=brief_id, user_id=current_user.id).first_or_404()
    data = json.loads(brief.data_json or "{}")
    share_url = url_for("briefs.share", token=brief.share_token, _external=True)
    return render_template("briefs/detail.html", brief=brief, data=data, share_url=share_url)


@briefs_bp.route("/<int:brief_id>/status")
@login_required
def status(brief_id: int):
    brief = Brief.query.filter_by(id=brief_id, user_id=current_user.id).first_or_404()
    return jsonify({
        "status": brief.status,
        "progress": brief.progress or 0,
        "error": brief.error_message or "",
    })


@briefs_bp.route("/<int:brief_id>/attach", methods=["POST"])
@login_required
def attach(brief_id: int):
    brief = Brief.query.filter_by(id=brief_id, user_id=current_user.id).first_or_404()
    meeting_id = request.form.get("meeting_id", type=int)
    meeting = Meeting.query.filter_by(id=meeting_id, user_id=current_user.id).first()
    if not meeting:
        flash("Meeting not found.", "error")
        return redirect(url_for("briefs.detail", brief_id=brief.id))
    brief.meeting_id = meeting.id
    db.session.commit()
    flash("Brief attached to the meeting.", "success")
    return redirect(url_for("meetings.detail", meeting_id=meeting.id))


@briefs_bp.route("/<int:brief_id>/delete", methods=["POST"])
@login_required
def delete(brief_id: int):
    brief = Brief.query.filter_by(id=brief_id, user_id=current_user.id).first_or_404()
    db.session.delete(brief)
    db.session.commit()
    flash("Brief deleted.", "success")
    return redirect(url_for("briefs.list_briefs"))


@briefs_bp.route("/share/<token>")
def share(token: str):
    """Public read-only brief for attendees. Token is the only credential."""
    brief = Brief.query.filter_by(share_token=token).first()
    if not brief or brief.status != "completed":
        abort(404)
    data = json.loads(brief.data_json or "{}")
    return render_template("briefs/share.html", brief=brief, data=data)
