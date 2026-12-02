from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Notification
from app.utils.security import is_safe_redirect

bp = Blueprint("notifications", __name__, url_prefix="/notifications")


@bp.get("/")
@login_required
def index():
    stmt = db.select(Notification).where(Notification.user_id == current_user.id)
    if request.args.get("filter") == "unread":
        stmt = stmt.where(Notification.is_read.is_(False))
    page = db.paginate(stmt.order_by(Notification.id.desc()), per_page=20, error_out=False)
    return render_template("notifications/index.html", page=page, filter=request.args.get("filter", ""))


def _mine(notification_id):
    return db.first_or_404(db.select(Notification).where(Notification.id == notification_id,
                                                         Notification.user_id == current_user.id))


@bp.post("/<int:notification_id>/read")
@login_required
def mark_read(notification_id):
    note = _mine(notification_id)
    note.is_read = True
    db.session.commit()
    if request.form.get("open") and note.link and is_safe_redirect(note.link):
        return redirect(note.link)
    return redirect(url_for("notifications.index"))


@bp.post("/read-all")
@login_required
def mark_all_read():
    db.session.execute(db.update(Notification).where(Notification.user_id == current_user.id,
                                                      Notification.is_read.is_(False)).values(is_read=True))
    db.session.commit()
    flash("All notifications marked as read.", "success")
    return redirect(url_for("notifications.index"))
