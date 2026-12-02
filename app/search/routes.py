from datetime import datetime, time

from flask import Blueprint, render_template, request
from flask_login import current_user, login_required

from app.constants import TASK_PRIORITIES
from app.extensions import db
from app.models import MeetingCategory, Participant
from app.utils.validators import parse_datetime
from services.search_service import SCOPES, search_all

bp = Blueprint("search", __name__, url_prefix="/search")


@bp.get("/")
@login_required
def index():
    a = request.args
    q = (a.get("q") or "").strip()
    start, _ = parse_datetime(a.get("date_from"))
    end, _ = parse_datetime(a.get("date_to"))
    filters = {"date_from": start, "date_to": datetime.combine(end.date(), time.max) if end else None,
               "status": a.get("status") or None,
               "priority": a.get("priority") if a.get("priority") in TASK_PRIORITIES else None,
               "category_id": a.get("category_id", type=int), "meeting_type": a.get("meeting_type") or None,
               "participant_id": a.get("participant_id", type=int)}
    if filters["participant_id"]:  # a participant filter may only refer to the user's own participants
        owned = db.session.execute(db.select(Participant.id).where(
            Participant.id == filters["participant_id"], Participant.user_id == current_user.id)).first()
        filters["participant_id"] = filters["participant_id"] if owned else -1
    scope = a.get("scope") if a.get("scope") in SCOPES else "all"
    active = q or any(v for v in filters.values())
    results = search_all(current_user.id, q, filters, scope) if active else None
    total = sum(len(v) for v in results.values()) if results else 0
    people = db.session.execute(db.select(Participant).where(Participant.user_id == current_user.id)
                                .order_by(Participant.name)).scalars().all()
    return render_template("search/index.html", q=q, args=a, results=results, total=total, scopes=SCOPES, people=people)
