import logging
import os

logger = logging.getLogger(__name__)


def start_scheduler(app):
    """One background job that creates reminders and sends queued email digests. No-op in tests / when disabled."""
    cfg = app.config
    if cfg.get("TESTING") or not cfg.get("SCHEDULER_ENABLED"):
        return None
    debug = os.environ.get("FLASK_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}
    if debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":  # the reloader's parent process must not start it
        return None
    if app.extensions.get("scheduler") is not None:
        return app.extensions["scheduler"]
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        logger.warning("APScheduler is not installed; reminders will not run automatically.")
        return None

    def job():
        from app.extensions import db
        from services.notification_service import run_reminders
        with app.app_context():
            try:
                run_reminders()
            except Exception:  # noqa: BLE001
                db.session.rollback()
                logger.exception("Reminder job failed")
            finally:
                db.session.remove()

    scheduler = BackgroundScheduler(daemon=True)
    scheduler.add_job(job, "interval", minutes=cfg["REMINDER_INTERVAL_MINUTES"], id="nexus-reminders",
                      replace_existing=True, max_instances=1, coalesce=True)
    scheduler.start()
    app.extensions["scheduler"] = scheduler
    logger.info("Reminder scheduler started (every %s min)", cfg["REMINDER_INTERVAL_MINUTES"])
    return scheduler
