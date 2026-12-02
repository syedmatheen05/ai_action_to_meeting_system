import os
import secrets

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for)
from flask_login import current_user, login_required, login_user, logout_user

from app.extensions import db
from app.models import User, UserPreference
from app.utils.security import is_safe_redirect, rate_limit
from app.utils.timeutil import utcnow
from app.utils.uploads import UploadError, remove_file, resolve_upload_path, save_avatar_upload, subfolder
from app.utils.validators import (validate_email_address, validate_name, validate_password, validate_text)
from services import auth_service
from services.activity_service import log_activity
from services.notification_service import get_preferences

bp = Blueprint("auth", __name__, url_prefix="/auth")


def _avatar_dir():
    return subfolder(current_app.config["UPLOAD_FOLDER"], "avatars")


def _after_login_redirect():
    target = request.args.get("next") or request.form.get("next")
    return redirect(target if is_safe_redirect(target) else url_for("dashboard.index"))


@bp.route("/login", methods=["GET", "POST"])
@rate_limit(10, 60, scope="login")
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    email = ""
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        user = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()
        if user is None or not user.check_password(password):
            log_activity("auth.login_failed", "user", user.id if user else None, "bad credentials",
                         user_id=user.id if user else None, commit=True)
            flash("Invalid email or password.", "error")
        elif not user.is_active:
            flash("This account has been deactivated. Contact an administrator.", "error")
        elif current_app.config["REQUIRE_EMAIL_VERIFICATION"] and not user.email_verified:
            flash("Please verify your email address first. Check your inbox for the verification link.", "error")
        else:
            login_user(user, remember=request.form.get("remember") == "on")
            user.last_login_at = utcnow()
            log_activity("auth.login", "user", user.id, commit=False, user_id=user.id)
            db.session.commit()
            return _after_login_redirect()
    return render_template("auth/login.html", email=email)


@bp.route("/register", methods=["GET", "POST"])
@bp.route("/signup", methods=["GET", "POST"])
@rate_limit(10, 3600, scope="register")
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    form = {"name": "", "email": ""}
    if request.method == "POST":
        form = {"name": request.form.get("name", ""), "email": request.form.get("email", "")}
        name, e1 = validate_name(form["name"])
        email, e2 = validate_email_address(form["email"])
        password, e3 = validate_password(request.form.get("password"))
        error = e1 or e2 or e3
        if not error and password != request.form.get("confirm_password"):
            error = "Passwords do not match."
        if not error and db.session.execute(db.select(User.id).where(User.email == email)).first():
            error = "An account with this email already exists."
        if error:
            flash(error, "error")
        else:
            user = User(name=name, email=email, role="user", is_active_account=True, email_verified=False,
                        session_nonce="")
            user.set_password(password)
            user.preferences = UserPreference()
            db.session.add(user)
            db.session.flush()
            log_activity("auth.register", "user", user.id, email, user_id=user.id)
            db.session.commit()
            status = auth_service.send_verification_email(user)
            if current_app.config["REQUIRE_EMAIL_VERIFICATION"]:
                if status == "sent":
                    flash("Account created. Check your email and click the verification link to sign in.", "success")
                else:
                    flash("Account created, but the verification email could not be sent. Ask an administrator "
                          "to activate it.", "error")
                return redirect(url_for("auth.login"))
            login_user(user)
            flash("Welcome to NEXUS AI! Your account is ready.", "success")
            return redirect(url_for("dashboard.index"))
    return render_template("auth/register.html", form=form)


@bp.post("/logout")
@login_required
def logout():
    log_activity("auth.logout", "user", current_user.id)
    db.session.commit()
    logout_user()
    flash("You have been signed out.", "success")
    return redirect(url_for("auth.login"))


@bp.route("/forgot", methods=["GET", "POST"])
@rate_limit(5, 600, scope="forgot")
def forgot_password():
    if request.method == "POST":
        email, error = validate_email_address(request.form.get("email"))
        if error:
            flash(error, "error")
        else:
            from services.email_service import mail_is_configured
            if not mail_is_configured():
                flash("Email is not configured on this server, so a reset link cannot be sent. "
                      "Please ask an administrator to reset your password.", "error")
            else:
                user = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()
                if user is not None and user.is_active:
                    auth_service.send_reset_email(user)
                    log_activity("auth.reset_requested", "user", user.id, user_id=user.id, commit=True)
                flash("If an account exists for that email, a reset link has been sent.", "success")
                return redirect(url_for("auth.login"))
    return render_template("auth/forgot.html")


@bp.route("/reset/<token>", methods=["GET", "POST"])
@rate_limit(20, 600, scope="reset")
def reset_password(token):
    record = auth_service.find_valid_token(token, "reset")
    if record is None:
        flash("This reset link is invalid or has expired. Request a new one.", "error")
        return redirect(url_for("auth.forgot_password"))
    if request.method == "POST":
        password, error = validate_password(request.form.get("password"))
        if not error and password != request.form.get("confirm_password"):
            error = "Passwords do not match."
        if error:
            flash(error, "error")
        else:
            user = db.session.get(User, record.user_id)
            user.set_password(password)
            user.session_nonce = secrets.token_hex(8)  # signs out every existing session
            record.used_at = utcnow()
            log_activity("auth.password_reset", "user", user.id, user_id=user.id)
            db.session.commit()
            flash("Password updated. You can sign in now.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/reset.html", token=token)


@bp.get("/verify/<token>")
def verify_email(token):
    record = auth_service.find_valid_token(token, "verify")
    if record is None:
        flash("This verification link is invalid or has expired.", "error")
        return redirect(url_for("auth.login"))
    user = db.session.get(User, record.user_id)
    user.email_verified = True
    record.used_at = utcnow()
    log_activity("auth.verified", "user", user.id, user_id=user.id)
    db.session.commit()
    flash("Email verified. Thank you!", "success")
    return redirect(url_for("dashboard.index") if current_user.is_authenticated else url_for("auth.login"))


@bp.post("/resend-verification")
@login_required
@rate_limit(3, 600, scope="resend", per_user=True)
def resend_verification():
    status = auth_service.send_verification_email(current_user)
    flash({"sent": "Verification email sent.", "failed": "The verification email could not be sent.",
           "unconfigured": "Email is not configured on this server, so no verification email can be sent."}[status],
          "success" if status == "sent" else "error")
    return redirect(url_for("auth.profile"))


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        name, e1 = validate_name(request.form.get("name"))
        job, e2 = validate_text(request.form.get("job_title"), 120, "Job title")
        error = e1 or e2
        new_avatar = None
        upload = request.files.get("avatar")
        if not error and upload and upload.filename:
            try:
                new_avatar = save_avatar_upload(upload, _avatar_dir(), current_app.config["MAX_AVATAR_MB"] * 1024 * 1024)
            except UploadError as exc:
                error = str(exc)
        if error:
            flash(error, "error")
        else:
            current_user.name, current_user.job_title = name, job or None
            if new_avatar:
                if current_user.avatar_filename:
                    remove_file(os.path.join(_avatar_dir(), current_user.avatar_filename))
                current_user.avatar_filename = new_avatar.stored_name
            log_activity("account.profile_update", "user", current_user.id)
            db.session.commit()
            flash("Profile updated.", "success")
            return redirect(url_for("auth.profile"))
    return render_template("auth/profile.html")


@bp.get("/avatar")
@login_required
def avatar():
    path = resolve_upload_path(_avatar_dir(), current_user.avatar_filename)
    if not path:
        abort(404)
    return send_file(path, max_age=300)


@bp.route("/change-password", methods=["GET", "POST"])
@login_required
@rate_limit(10, 600, scope="change_password", per_user=True)
def change_password():
    if request.method == "POST":
        password, error = validate_password(request.form.get("new_password"))
        if not current_user.check_password(request.form.get("current_password") or ""):
            error = "Your current password is incorrect."
        elif not error and password != request.form.get("confirm_password"):
            error = "New passwords do not match."
        if error:
            flash(error, "error")
        else:
            current_user.set_password(password)
            current_user.session_nonce = secrets.token_hex(8)
            log_activity("account.password_change", "user", current_user.id)
            db.session.commit()
            login_user(current_user)  # keep this browser signed in; every other session is invalidated
            flash("Password changed. Other devices were signed out.", "success")
            return redirect(url_for("auth.profile"))
    return render_template("auth/change_password.html")


@bp.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    prefs = get_preferences(current_user)
    if request.method == "POST":
        if request.form.get("action") == "logout_others":
            current_user.session_nonce = secrets.token_hex(8)
            db.session.commit()
            login_user(current_user)
            flash("Signed out of all other devices.", "success")
            return redirect(url_for("auth.settings"))
        for flag in ("email_notifications", "notify_meeting_reminders", "notify_task_deadlines",
                     "notify_task_assignments", "notify_meeting_completed"):
            setattr(prefs, flag, request.form.get(flag) == "on")
        for field, low, high in (("reminder_minutes", 5, 2880), ("deadline_reminder_hours", 1, 168)):
            try:
                value = int(request.form.get(field, ""))
            except ValueError:
                flash("Reminder times must be whole numbers.", "error")
                return redirect(url_for("auth.settings"))
            setattr(prefs, field, min(max(value, low), high))
        log_activity("account.settings_update", "user", current_user.id)
        db.session.commit()
        flash("Settings saved.", "success")
        return redirect(url_for("auth.settings"))
    return render_template("auth/settings.html", prefs=prefs)
