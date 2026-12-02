from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import ChatMessage, WorkspaceMessage
from app.utils.security import owned_meeting_or_404, rate_limit
from app.utils.validators import validate_chat_message
from services import chat_service, pipeline_service
from services.gemini_service import AIServiceError

bp = Blueprint("chatbot", __name__, url_prefix="/chat")


def _question():
    payload = request.get_json(silent=True) or {}
    return validate_chat_message(payload.get("message"), current_app.config["MAX_CHAT_MESSAGE_CHARS"])


@bp.get("/")
@login_required
def workspace():
    history = db.session.execute(db.select(WorkspaceMessage).where(WorkspaceMessage.user_id == current_user.id)
                                 .order_by(WorkspaceMessage.id)).scalars().all()
    return render_template("chatbot/workspace.html", history=history)


@bp.post("/workspace")
@login_required
@rate_limit(30, 60, scope="chat", per_user=True)
def workspace_ask():
    question, error = _question()
    if error:
        return jsonify(error=error), 400
    try:
        answer = chat_service.answer_workspace_question(current_user, question)
        pipeline_service.record_operation(current_user.id, None, "chat", True)
    except AIServiceError as exc:
        pipeline_service.record_operation(current_user.id, None, "chat", False, exc.user_message)
        return jsonify(error=exc.user_message), exc.status_code
    return jsonify(answer=answer)


@bp.post("/workspace/clear")
@login_required
def workspace_clear():
    db.session.execute(db.delete(WorkspaceMessage).where(WorkspaceMessage.user_id == current_user.id))
    db.session.commit()
    flash("Conversation cleared.", "success")
    return redirect(url_for("chatbot.workspace"))


@bp.post("/<int:meeting_id>")
@login_required
@rate_limit(30, 60, scope="chat", per_user=True)
def ask(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    if not meeting.has_transcript and not meeting.summary:
        return jsonify(error="This meeting has no transcript or summary yet."), 400
    question, error = _question()
    if error:
        return jsonify(error=error), 400
    try:
        answer = chat_service.answer_meeting_question(meeting, current_user, question)
        pipeline_service.record_operation(current_user.id, meeting.id, "chat", True)
    except AIServiceError as exc:
        pipeline_service.record_operation(current_user.id, meeting.id, "chat", False, exc.user_message)
        return jsonify(error=exc.user_message), exc.status_code
    return jsonify(answer=answer)


@bp.post("/<int:meeting_id>/clear")
@login_required
def clear(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    db.session.execute(db.delete(ChatMessage).where(ChatMessage.meeting_id == meeting.id,
                                                    ChatMessage.user_id == current_user.id))
    db.session.commit()
    flash("Conversation cleared.", "success")
    return redirect(url_for("meetings.detail", meeting_id=meeting.id) + "#assistant")
