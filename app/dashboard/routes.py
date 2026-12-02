from flask import Blueprint, render_template
from flask_login import current_user, login_required

from services.analytics_service import dashboard_data

bp = Blueprint("dashboard", __name__, url_prefix="/dashboard")


@bp.get("/")
@login_required
def index():
    return render_template("dashboard/index.html", data=dashboard_data(current_user.id))
