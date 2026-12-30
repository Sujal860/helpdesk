from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import wraps
from datetime import datetime, timedelta, time
from pathlib import Path
from typing import Any

from flask import Flask, flash, redirect, render_template, request, url_for, session
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash, check_password_hash

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from database import (
    DB_MODE, close_db, fetch_all, fetch_one, get_db, init_db,
    insert_demo_data, reset_demo_data
)

PRODUCTION = os.environ.get("APP_ENV") == "production"
if PRODUCTION and not (os.environ.get("SECRET_KEY") and os.environ.get("ADMIN_PASSWORD")):
    raise RuntimeError("Set SECRET_KEY and ADMIN_PASSWORD")
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-this-key")
app.config["MAX_CONTENT_LENGTH"] = 1 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("COOKIE_SECURE", "0") == "1"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin_authenticated"):
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapped


def technician_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("technician_id"):
            return redirect(url_for("technician_login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def timestamp() -> str:
    return datetime.now().isoformat(timespec="seconds")


@app.before_request
def csrf_guard():
    if "_csrf_token" not in session:
        import secrets
        session["_csrf_token"] = secrets.token_urlsafe(32)
    if request.method == "POST":
        import hmac
        submitted = request.form.get("_csrf_token", "")
        expected = session.get("_csrf_token", "")
        if not submitted or not expected or not hmac.compare_digest(submitted, expected):
            return render_template("error.html", code=400, message="The form session expired or could not be verified. Reload the page and try again."), 400


@app.teardown_appcontext
def teardown_db(_exception: BaseException | None = None) -> None:
    close_db()


def ticket_code(ticket_id: int | str) -> str:
    return f"HD-{int(ticket_id):04d}"


def parse_ticket_code(value: str) -> int | None:
    cleaned = (value or "").strip().upper()
    if cleaned.startswith("HD-"):
        cleaned = cleaned[3:]
    try:
        parsed = int(cleaned)
        return parsed if parsed > 0 else None
    except (ValueError, TypeError):
        return None


def format_dt(value: Any) -> str:
    if not value:
        return "Not estimated yet"
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value))
        except ValueError:
            return str(value)
    return dt.strftime("%d %b %Y, %H:%M")


def format_duration(value: Any) -> str:
    try:
        minutes = max(0, int(round(float(value or 0))))
    except (TypeError, ValueError):
        minutes = 0
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


app.jinja_env.filters["duration"] = format_duration


def parse_duration_input(value: Any, default: int = 0) -> int:
    """Parse a duration entered as HH:MM; accept legacy integer minutes as fallback."""
    raw = str(value or "").strip()
    if not raw:
        return default
    if ":" in raw:
        parts = raw.split(":")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            raise ValueError("Enter time in HH:MM format, for example 00:04.")
        hours, minutes = map(int, parts)
        if minutes > 59:
            raise ValueError("The minutes portion must be between 00 and 59.")
        return hours * 60 + minutes
    if raw.isdigit():
        return int(raw)
    raise ValueError("Enter time in HH:MM format, for example 00:04.")

def as_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def fetch_categories() -> list[dict[str, Any]]:
    return fetch_all("SELECT category_id, category_name, description, default_priority, default_service_minutes FROM categories ORDER BY category_name")


def fetch_ticket(ticket_id: int) -> dict[str, Any] | None:
    return fetch_one(
        """SELECT t.*, u.name AS requester_name, u.email AS requester_email,
                  c.category_name, o.organization_name
           FROM tickets t
           JOIN users u ON u.user_id = t.user_id
           JOIN categories c ON c.category_id = t.category_id
           LEFT JOIN organizations o ON o.organization_id=t.organization_id
           WHERE t.ticket_id = ?""", (ticket_id,)
    )


@app.route("/")
def index():
    categories = fetch_categories()
    # The public landing page does not expose ticket totals or cross-organization records.
    organizations = fetch_all("SELECT organization_id, organization_name FROM organizations WHERE is_active=1 ORDER BY organization_name")
    return render_template("index.html", categories=categories, organizations=organizations, db_mode=DB_MODE)


@app.post("/submit")
def submit_ticket():
    if not session.get("user_id"):
        flash("Sign in to create a ticket.", "error")
        return redirect(url_for("user_login"))
    name = session["user_name"]
    email = session["user_email"]
    title = (request.form.get("title") or "").strip()
    description = (request.form.get("description") or "").strip()
    location = (request.form.get("location_or_asset") or "").strip()
    raw_category = request.form.get("category_id", "")
    raw_org = request.form.get("organization_id", "")

    if not name or not email or not title or not description or not raw_category:
        flash("Please fill in all required fields.", "error")
        return redirect(url_for("index") + "#submit-ticket")
    if len(name) > 100 or len(email) > 190 or len(title) > 160 or len(description) > 3000 or len(location) > 180:
        flash("One or more fields exceed the allowed length. Please shorten your entry.", "error")
        return redirect(url_for("index") + "#submit-ticket")
    if "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        flash("Please enter a valid email address.", "error")
        return redirect(url_for("index") + "#submit-ticket")
    try:
        category_id = int(raw_category)
    except ValueError:
        flash("Please choose a valid ticket category.", "error")
        return redirect(url_for("index") + "#submit-ticket")

    try:
        organization_id = int(raw_org) if raw_org else 0
    except ValueError:
        organization_id = 0
    organization = fetch_one("SELECT organization_id FROM organizations WHERE organization_id=? AND is_active=1", (organization_id,)) if organization_id else fetch_one("SELECT organization_id FROM organizations WHERE is_active=1 ORDER BY organization_id LIMIT 1")
    category = fetch_one("SELECT * FROM categories WHERE category_id = ?", (category_id,))
    if not category or not organization:
        flash("That category is unavailable. Please select another category.", "error")
        return redirect(url_for("index") + "#submit-ticket")

    conn = get_db()
    try:
        now = datetime.now().isoformat(timespec="seconds")
        user = fetch_one("SELECT user_id FROM users WHERE email = ?", (email,))
        if user:
            user_id = user["user_id"]
            conn.execute("UPDATE users SET name = ? WHERE user_id = ?", (name, user_id))
        else:
            cursor = conn.execute(
                "INSERT INTO users (name, email, role, created_at) VALUES (?, ?, 'USER', ?)",
                (name, email, datetime.now().isoformat(timespec="seconds"))
            )
            user_id = cursor.lastrowid

        if DB_MODE == "mysql":
            conn.execute("INSERT IGNORE INTO organization_users (organization_id,user_id,joined_at) VALUES (?,?,?)", (organization["organization_id"],user_id,now))
        else:
            conn.execute("INSERT OR IGNORE INTO organization_users (organization_id,user_id,joined_at) VALUES (?,?,?)", (organization["organization_id"],user_id,now))
        conn.execute("UPDATE users SET organization_id=? WHERE user_id=? AND organization_id IS NULL", (organization["organization_id"],user_id))

        # Arrival offsets are relative simulation minutes. New tickets are appended
        # after the existing demo queue, so they do not jump ahead of older work.
        latest = fetch_one("SELECT MAX(arrival_offset) AS max_arrival FROM tickets WHERE status='READY'")
        arrival_offset = int(latest["max_arrival"] or 0) + (1 if latest and latest["max_arrival"] is not None else 0)
        now = datetime.now().isoformat(timespec="seconds")
        cursor = conn.execute(
            """INSERT INTO tickets
               (user_id, category_id, organization_id, title, description, location_or_asset, priority, status,
                estimated_service_minutes, arrival_offset, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'READY', ?, ?, ?, ?)""",
            (user_id, category_id, organization["organization_id"], title, description, location, category["default_priority"],
             int(category["default_service_minutes"]), arrival_offset, now, now)
        )
        ticket_id = cursor.lastrowid
        conn.execute(
            """INSERT INTO ticket_history (ticket_id, old_status, new_status, changed_by, changed_at, note)
               VALUES (?, NULL, 'READY', 'SYSTEM', ?, 'Ticket submitted through the web form.')""",
            (ticket_id, now)
        )
        conn.commit()
    except Exception:
        conn.rollback()
        app.logger.exception("Ticket creation failed")
        flash("The ticket could not be saved. Check the database connection and try again.", "error")
        return redirect(url_for("index") + "#submit-ticket")

    tech_name = assign_round_robin(ticket_id)
    flash(f"Ticket {ticket_code(ticket_id)} created. " + (f"Assigned to {tech_name}." if tech_name else "Waiting for an available technician."), "success")
    session["ticket_lookup"] = {"ticket_id": ticket_code(ticket_id), "email": email}
    return redirect(url_for("track_lookup"))


@app.route("/track", methods=["GET", "POST"])
def track_lookup():
    code = request.args.get("ticket_id", "")
    email = (request.args.get("email", "") or request.form.get("email", "")).strip().lower()
    if request.method == "GET" and not code and session.get("ticket_lookup"):
        saved_lookup = session.pop("ticket_lookup")
        code = saved_lookup.get("ticket_id", "")
        email = (saved_lookup.get("email", "") or "").strip().lower()
    if request.method == "POST":
        code = request.form.get("ticket_id", "")
    email = email or session.get("user_email", "")
    if code:
        parsed = parse_ticket_code(code)
        if parsed:
            ticket = fetch_ticket(parsed)
            if ticket and (session.get("admin_authenticated") or (email and email == str(ticket.get("requester_email", "")).lower())):
                ticket["ticket_code"] = ticket_code(ticket["ticket_id"])
                ticket["created_label"] = format_dt(ticket.get("created_at"))
                ticket["eta_label"] = format_dt(ticket.get("estimated_completion_at"))
                ticket["confirmed_label"] = format_dt(ticket.get("confirmed_target_at")) if ticket.get("confirmed_target_at") else "Not confirmed"
                ticket["service_rating_exists"] = bool(fetch_one("SELECT rating_id FROM service_ratings WHERE ticket_id=?", (parsed,)))
                assignment = fetch_one("SELECT ta.technician_id, te.name AS technician_name FROM ticket_assignments ta JOIN technicians te ON te.technician_id=ta.technician_id WHERE ta.ticket_id=? ORDER BY ta.assignment_id DESC LIMIT 1", (parsed,))
                ticket["assigned_technician"] = assignment
                ticket["technician_rating_exists"] = bool(fetch_one("SELECT rating_id FROM technician_ratings WHERE ticket_id=?", (parsed,)))
                ticket["confirmed_label"] = format_dt(ticket.get("confirmed_target_at")) if ticket.get("confirmed_target_at") else "Not confirmed"
                history = fetch_all(
                    "SELECT old_status, new_status, changed_by, changed_at, note FROM ticket_history WHERE ticket_id=? ORDER BY history_id DESC LIMIT 20",
                    (parsed,)
                )
                for entry in history:
                    entry["changed_label"] = format_dt(entry.get("changed_at"))
                return render_template("track.html", ticket=ticket, history=history, result=None, query=code, email=email, db_mode=DB_MODE)
        flash("No ticket was found. Check the ID, for example HD-0001.", "error")
    return render_template("track.html", ticket=None, history=[], result=None, query=code, email=email, db_mode=DB_MODE)


@app.route("/admin")
@admin_required
def admin_dashboard():
    tickets = fetch_all(
        """SELECT t.ticket_id, t.title, t.priority, t.status, t.estimated_service_minutes,
                  t.arrival_offset, t.estimated_wait_minutes, t.estimated_completion_at,
                  t.created_at, u.name AS requester_name, c.category_name, o.organization_name,
                  ta.technician_id AS assigned_technician_id, te.name AS assigned_technician_name
           FROM tickets t JOIN users u ON u.user_id=t.user_id
           JOIN categories c ON c.category_id=t.category_id
           LEFT JOIN organizations o ON o.organization_id=t.organization_id
           LEFT JOIN ticket_assignments ta ON ta.ticket_id=t.ticket_id AND ta.is_active=1
           LEFT JOIN technicians te ON te.technician_id=ta.technician_id
           ORDER BY CASE t.status WHEN 'READY' THEN 0 WHEN 'IN_PROGRESS' THEN 1 WHEN 'ASSIGNED' THEN 2 WHEN 'WAITING' THEN 3 ELSE 4 END,
                    t.priority ASC, t.created_at ASC LIMIT 100"""
    )
    for ticket in tickets:
        ticket["ticket_code"] = ticket_code(ticket["ticket_id"])
        ticket["eta_label"] = format_dt(ticket.get("estimated_completion_at"))
        ticket["created_label"] = format_dt(ticket.get("created_at"))

    ready_count = fetch_one("SELECT COUNT(*) AS n FROM tickets WHERE status='READY'")["n"]
    total_count = fetch_one("SELECT COUNT(*) AS n FROM tickets")["n"]
    open_count = fetch_one("SELECT COUNT(*) AS n FROM tickets WHERE status IN ('NEW','READY','ASSIGNED','IN_PROGRESS','WAITING')")["n"]
    resolved_count = fetch_one("SELECT COUNT(*) AS n FROM tickets WHERE status IN ('RESOLVED','CLOSED')")["n"]
    technicians = fetch_all("SELECT * FROM v_technician_performance ORDER BY is_active DESC,name")
    technician_rating_details = fetch_all("""SELECT tr.rating_id,tr.rating,tr.feedback,tr.created_at,
        te.name AS technician_name,t.ticket_id,t.title,o.organization_name
        FROM technician_ratings tr JOIN technicians te ON te.technician_id=tr.technician_id
        JOIN tickets t ON t.ticket_id=tr.ticket_id LEFT JOIN organizations o ON o.organization_id=t.organization_id
        ORDER BY tr.created_at DESC,tr.rating_id DESC LIMIT 50""")
    for rating in technician_rating_details:
        rating["created_label"] = format_dt(rating.get("created_at"))
    organizations = fetch_all("""SELECT o.organization_id,o.organization_name,o.contact_email,o.is_active,
        COUNT(t.ticket_id) AS ticket_count,
        SUM(CASE WHEN t.status IN ('NEW','READY','ASSIGNED','IN_PROGRESS','WAITING') THEN 1 ELSE 0 END) AS open_count,
        SUM(CASE WHEN t.status IN ('RESOLVED','CLOSED') THEN 1 ELSE 0 END) AS resolved_count
        FROM organizations o LEFT JOIN tickets t ON t.organization_id=o.organization_id
        GROUP BY o.organization_id,o.organization_name,o.contact_email,o.is_active ORDER BY o.organization_name""")
    service_ratings = fetch_all("SELECT category_id,category_name,ROUND(avg_rating,2) AS avg_rating,rating_count FROM v_service_category_performance ORDER BY category_name")
    resources = fetch_all("""SELECT r.resource_id,r.resource_name,r.total_quantity,r.description,o.organization_name,
        r.total_quantity-COALESCE(SUM(CASE WHEN ra.status='ALLOCATED' THEN ra.quantity ELSE 0 END),0) AS available_quantity
        FROM resources r LEFT JOIN resource_allocations ra ON ra.resource_id=r.resource_id
        LEFT JOIN organizations o ON o.organization_id=r.organization_id
        GROUP BY r.resource_id,r.resource_name,r.total_quantity,r.description,o.organization_name ORDER BY r.resource_name""")
    allocations = fetch_all("""SELECT ra.allocation_id,ra.quantity,ra.status,ra.allocated_at,ra.released_at,
        te.name AS technician_name,r.resource_name,t.ticket_id
        FROM resource_allocations ra JOIN technicians te ON te.technician_id=ra.technician_id
        JOIN resources r ON r.resource_id=ra.resource_id LEFT JOIN tickets t ON t.ticket_id=ra.ticket_id
        ORDER BY ra.allocated_at DESC LIMIT 100""")
    for allocation in allocations:
        allocation["allocated_label"] = format_dt(allocation.get("allocated_at"))
        allocation["released_label"] = format_dt(allocation.get("released_at")) if allocation.get("released_at") else None
    return render_template(
        "admin.html", tickets=tickets, 
        counts={"total": total_count, "ready": ready_count, "open": open_count, "resolved": resolved_count},
        technicians=technicians, technician_rating_details=technician_rating_details,
        organizations=organizations, service_ratings=service_ratings,
        resources=resources, allocations=allocations, db_mode=DB_MODE
    )


def assign_round_robin(ticket_id):
    """Give the ticket to the next available technician after the last auto pick."""
    techs = fetch_all("SELECT technician_id,name FROM technicians WHERE is_active=1 AND availability='AVAILABLE' ORDER BY technician_id")
    if not techs:
        return None
    last = fetch_one("SELECT technician_id FROM ticket_assignments WHERE assigned_by='AUTO' ORDER BY assignment_id DESC LIMIT 1")
    last_id = last["technician_id"] if last else 0
    tech = next((t for t in techs if t["technician_id"] > last_id), techs[0])
    conn, now = get_db(), timestamp()
    changed = conn.execute("UPDATE tickets SET status='ASSIGNED',assignment_version=assignment_version+1,updated_at=? WHERE ticket_id=? AND status='READY'", (now, ticket_id))
    if changed.rowcount != 1:
        conn.rollback()
        return None
    conn.execute("INSERT INTO ticket_assignments (ticket_id,technician_id,assigned_by,assigned_at,is_active) VALUES (?,?,'AUTO',?,1)", (ticket_id, tech["technician_id"], now))
    conn.execute("INSERT INTO ticket_history (ticket_id,old_status,new_status,changed_by,changed_at,note) VALUES (?,'READY','ASSIGNED','SYSTEM',?,?)", (ticket_id, now, f"Auto-assigned to {tech['name']} (round robin)"))
    conn.commit()
    return tech["name"]


def assign_pending():
    for row in fetch_all("SELECT ticket_id FROM tickets WHERE status='READY' ORDER BY priority,created_at"):
        assign_round_robin(row["ticket_id"])


def user_password_ok(user, password):
    return bool(user and user.get("password_hash") and check_password_hash(user["password_hash"], password))


@app.route("/register", methods=["GET", "POST"])
def user_register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:100]
        email = request.form.get("email", "").strip().lower()[:190]
        password = request.form.get("password", "")
        if not name or "@" not in email or len(password) < 8:
            flash("Enter a name, a valid email and a password of at least 8 characters.", "error")
        elif fetch_one("SELECT user_id FROM users WHERE email=?", (email,)):
            flash("That email is already registered.", "error")
        else:
            get_db().execute("INSERT INTO users (name,email,role,created_at,password_hash) VALUES (?,?,'USER',?,?)", (name, email, timestamp(), generate_password_hash(password)))
            get_db().commit()
            flash("Account created. Sign in to continue.", "success")
            return redirect(url_for("user_login"))
    return render_template("user_auth.html", register=True)


@app.route("/login", methods=["GET", "POST"])
def user_login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = fetch_one("SELECT * FROM users WHERE email=?", (email,))
        if user_password_ok(user, request.form.get("password", "")):
            session.clear()
            session.update(user_id=user["user_id"], user_name=user["name"], user_email=user["email"])
            session.permanent = True
            return redirect(url_for("my_tickets"))
        flash("Invalid email or password.", "error")
    return render_template("user_auth.html", register=False)


@app.post("/logout")
def user_logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/my-tickets")
def my_tickets():
    if not session.get("user_id"):
        return redirect(url_for("user_login"))
    rows = fetch_all("SELECT ticket_id,title,status FROM tickets WHERE user_id=? ORDER BY ticket_id DESC", (session["user_id"],))
    return render_template("my_tickets.html", tickets=rows)


@app.post("/admin/reset-demo")
@admin_required
def admin_reset_demo():
    if PRODUCTION:
        return redirect(url_for("admin_dashboard"))
    try:
        reset_demo_data()
        insert_demo_data(force=True)
        flash("Demo data reset to the sample scenario. This reset is for a local demo database; it removes tickets created in this database.", "success")
    except Exception:
        app.logger.exception("Demo reset failed")
        flash("Could not reset the demo data. Check the database connection and logs.", "error")
    return redirect(url_for("admin_dashboard"))


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="The page you requested was not found."), 404


@app.errorhandler(500)
def server_error(_error):
    return render_template("error.html", code=500, message="Something went wrong. Check the terminal for the server error."), 500


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if session.get("admin_authenticated"):
        return redirect(url_for("admin_dashboard"))
    if request.method == "POST":
        supplied = request.form.get("password", "")
        expected = os.environ.get("ADMIN_PASSWORD", "admin123")
        if supplied and supplied == expected:
            session.clear()
            session["admin_authenticated"] = True
            session.permanent = True
            flash("Signed in to the administrator workspace.", "success")
            return redirect(url_for("admin_dashboard"))
        flash("The administrator password was not accepted.", "error")
    return render_template("login.html", login_type="Administrator", action=url_for("admin_login"))


@app.post("/admin/logout")
@admin_required
def admin_logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("index"))


@app.post("/admin/organizations")
@admin_required
def admin_create_organization():
    name = (request.form.get("organization_name") or "").strip()
    email = (request.form.get("contact_email") or "").strip().lower()
    if not name or len(name) > 140 or len(email) > 190 or (email and ("@" not in email or "." not in email.rsplit("@", 1)[-1])):
        flash("Enter a valid organization name and optional contact email.", "error")
        return redirect(url_for("admin_dashboard") + "#organizations")
    try:
        get_db().execute("INSERT INTO organizations (organization_name,contact_email,created_at) VALUES (?,?,?)", (name,email or None,timestamp()))
        get_db().commit()
        flash(f"Organization '{name}' was added.", "success")
    except Exception:
        get_db().rollback()
        flash("That organization could not be created. The name may already exist.", "error")
    return redirect(url_for("admin_dashboard") + "#organizations")


@app.post("/admin/organizations/<int:organization_id>/toggle")
@admin_required
def admin_toggle_organization(organization_id: int):
    row = fetch_one("SELECT is_active FROM organizations WHERE organization_id=?", (organization_id,))
    if not row:
        flash("Organization not found.", "error")
    else:
        get_db().execute("UPDATE organizations SET is_active=? WHERE organization_id=?", (0 if row["is_active"] else 1, organization_id))
        get_db().commit()
        flash("Organization access was updated.", "success")
    return redirect(url_for("admin_dashboard") + "#organizations")


@app.post("/admin/technicians")
@admin_required
def admin_create_technician():
    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    phone = (request.form.get("phone") or "").strip()
    password = request.form.get("password") or ""
    if not name or not email or "@" not in email or len(name) > 100 or len(email) > 190 or len(phone) > 30 or len(password) < 8:
        flash("Provide a valid name/email and a password of at least 8 characters.", "error")
        return redirect(url_for("admin_dashboard") + "#technicians")
    try:
        now = timestamp()
        get_db().execute("INSERT INTO technicians (name,email,phone,password_hash,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                         (name,email,phone or None,generate_password_hash(password),now,now))
        get_db().commit()
        assign_pending()
        flash(f"Technician account created for {name}.", "success")
    except Exception:
        get_db().rollback()
        flash("Technician could not be created. Check whether the email is already registered.", "error")
    return redirect(url_for("admin_dashboard") + "#technicians")


@app.post("/admin/technicians/<int:technician_id>/availability")
@admin_required
def admin_update_technician_availability(technician_id: int):
    availability = request.form.get("availability", "AVAILABLE")
    if availability not in {"AVAILABLE", "BUSY", "UNAVAILABLE"}:
        flash("Choose a valid availability status.", "error")
    else:
        get_db().execute("UPDATE technicians SET availability=?,updated_at=? WHERE technician_id=?", (availability,timestamp(),technician_id))
        get_db().commit()
        assign_pending()
        flash("Technician availability updated.", "success")
    return redirect(url_for("admin_dashboard") + "#technicians")


@app.post("/admin/technicians/<int:technician_id>/toggle")
@admin_required
def admin_toggle_technician(technician_id: int):
    row = fetch_one("SELECT is_active FROM technicians WHERE technician_id=?", (technician_id,))
    if row:
        get_db().execute("UPDATE technicians SET is_active=?,updated_at=? WHERE technician_id=?", (0 if row["is_active"] else 1,timestamp(),technician_id))
        get_db().commit()
        flash("Technician account status updated.", "success")
    else:
        flash("Technician not found.", "error")
    return redirect(url_for("admin_dashboard") + "#technicians")


@app.post("/admin/tickets/<int:ticket_id>/assign")
@admin_required
def admin_assign_ticket(ticket_id: int):
    try:
        technician_id = int(request.form.get("technician_id", "0"))
        ticket = fetch_one("SELECT status,assignment_version FROM tickets WHERE ticket_id=?", (ticket_id,))
        technician = fetch_one("SELECT technician_id,name FROM technicians WHERE technician_id=? AND is_active=1 AND availability!='UNAVAILABLE'", (technician_id,))
        if not ticket or ticket["status"] in {"RESOLVED", "CLOSED"} or not technician:
            raise ValueError("Choose an active technician and a ticket that is not closed.")
        conn = get_db()
        # Optimistic version check makes competing claims mutually exclusive.
        changed = conn.execute("UPDATE tickets SET status='ASSIGNED',assignment_version=assignment_version+1,updated_at=? WHERE ticket_id=? AND assignment_version=? AND status NOT IN ('RESOLVED','CLOSED')",
                               (timestamp(),ticket_id,ticket["assignment_version"]))
        if changed.rowcount != 1:
            conn.rollback()
            raise ValueError("Another administrator updated this ticket. Refresh and try again.")
        conn.execute("UPDATE ticket_assignments SET is_active=0,released_at=? WHERE ticket_id=? AND is_active=1", (timestamp(),ticket_id))
        conn.execute("INSERT INTO ticket_assignments (ticket_id,technician_id,assigned_by,assigned_at,is_active) VALUES (?,?,?,?,1)",
                     (ticket_id,technician_id,"ADMIN",timestamp()))
        conn.execute("INSERT INTO ticket_history (ticket_id,old_status,new_status,changed_by,changed_at,note) VALUES (?,?,?,?,?,?)",
                     (ticket_id,ticket["status"],"ASSIGNED","ADMIN",timestamp(),f"Assigned to {technician['name']}"))
        conn.commit()
        flash(f"{ticket_code(ticket_id)} assigned to {technician['name']}.", "success")
    except (ValueError, TypeError) as exc:
        flash(str(exc), "error")
    except Exception:
        get_db().rollback()
        app.logger.exception("Ticket assignment failed")
        flash("Assignment failed. No partial assignment was saved.", "error")
    return redirect(url_for("admin_dashboard") + "#ticket-queue")


def stock_check(resource_id, quantity):
    row = fetch_one("SELECT total_quantity - COALESCE((SELECT SUM(quantity) FROM resource_allocations WHERE resource_id=? AND status='ALLOCATED'),0) AS free FROM resources WHERE resource_id=?", (resource_id, resource_id))
    if not row or quantity > row["free"]:
        return False, "Not enough units are available."
    return True, ""


@app.post("/admin/resources")
@admin_required
def admin_create_resource():
    name = (request.form.get("resource_name") or "").strip()
    description = (request.form.get("description") or "").strip()
    try:
        quantity = int(request.form.get("total_quantity", "0"))
        org_raw = request.form.get("organization_id", "")
        org_id = int(org_raw) if org_raw else None
        if not name or len(name) > 140 or len(description) > 500 or quantity < 0:
            raise ValueError("Enter a resource name and a non-negative quantity.")
        get_db().execute("INSERT INTO resources (organization_id,resource_name,description,total_quantity,created_at) VALUES (?,?,?,?,?)",
                         (org_id,name,description or None,quantity,timestamp()))
        get_db().commit()
        flash("Resource added to the inventory.", "success")
    except (ValueError, TypeError) as exc:
        flash(str(exc), "error")
    except Exception:
        get_db().rollback()
        flash("Resource could not be added.", "error")
    return redirect(url_for("admin_dashboard") + "#resources")


@app.post("/admin/resources/allocate")
@admin_required
def admin_allocate_resource():
    try:
        tid = int(request.form.get("technician_id", "0"))
        rid = int(request.form.get("resource_id", "0"))
        qty = int(request.form.get("quantity", "0"))
        max_claim = qty
        ticket_raw = request.form.get("ticket_id", "")
        ticket_id = int(ticket_raw) if ticket_raw else None
        if qty <= 0 or max_claim < qty:
            raise ValueError("Quantity must be positive and maximum claim must be at least the requested quantity.")
        conn = get_db()
        if DB_MODE == "sqlite":
            # Serialize the read-check-write sequence so concurrent requests cannot
            # both pass Banker's safety checks against the same available units.
            conn.execute("BEGIN IMMEDIATE")
            resource = fetch_one("SELECT organization_id FROM resources WHERE resource_id=? AND is_active=1", (rid,))
        else:
            # Banker evaluates the full resource vector, so lock all active resource
            # rows in a stable order until the proposed allocation is committed.
            conn.execute("SELECT resource_id FROM resources WHERE is_active=1 ORDER BY resource_id FOR UPDATE").fetchall()
            resource = fetch_one("SELECT organization_id FROM resources WHERE resource_id=? AND is_active=1", (rid,))
        if not resource: raise ValueError("Select an active resource.")
        if ticket_id is not None:
            ticket_org = fetch_one("SELECT organization_id FROM tickets WHERE ticket_id=?", (ticket_id,))
            if not ticket_org: raise ValueError("Linked ticket does not exist.")
            if resource["organization_id"] is not None and int(resource["organization_id"]) != int(ticket_org["organization_id"]):
                raise ValueError("This resource belongs to a different organization.")
        safe, detail = stock_check(rid, qty)
        if not safe: raise ValueError(detail)
        # Update/insert the declared maximum claim in a DB-mode-neutral way.
        claim = fetch_one("SELECT claim_id FROM resource_claims WHERE technician_id=? AND resource_id=?", (tid,rid))
        if claim:
            conn.execute("UPDATE resource_claims SET max_quantity=? WHERE claim_id=?", (max_claim,claim["claim_id"]))
        else:
            conn.execute("INSERT INTO resource_claims (technician_id,resource_id,max_quantity) VALUES (?,?,?)", (tid,rid,max_claim))
        conn.execute("INSERT INTO resource_allocations (ticket_id,technician_id,resource_id,quantity,status,allocated_at) VALUES (?,?,?,?,'ALLOCATED',?)",
                     (ticket_id,tid,rid,qty,timestamp()))
        conn.commit()
        flash("Resource allocated. " + detail, "success")
    except (ValueError, TypeError) as exc:
        get_db().rollback()
        flash(str(exc), "error")
    except Exception:
        get_db().rollback()
        app.logger.exception("Resource allocation failed")
        flash("Resource allocation failed; no partial changes were saved.", "error")
    return redirect(url_for("admin_dashboard") + "#resources")


@app.post("/admin/resources/<int:allocation_id>/release")
@admin_required
def admin_release_resource(allocation_id: int):
    conn = get_db()
    try:
        if DB_MODE == "sqlite":
            conn.execute("BEGIN IMMEDIATE")
        else:
            conn.execute("SELECT resource_id FROM resources WHERE is_active=1 ORDER BY resource_id FOR UPDATE").fetchall()
        row = fetch_one("SELECT allocation_id FROM resource_allocations WHERE allocation_id=? AND status='ALLOCATED'", (allocation_id,))
        if row:
            changed = conn.execute("UPDATE resource_allocations SET status='RELEASED',released_at=? WHERE allocation_id=? AND status='ALLOCATED'", (timestamp(),allocation_id))
            if changed.rowcount != 1:
                conn.rollback()
                flash("This allocation was already released. Refresh the resource history.", "error")
            else:
                conn.commit()
                flash("Resource released and made available again.", "success")
        else:
            conn.rollback()
            flash("Active allocation not found.", "error")
    except Exception:
        conn.rollback()
        app.logger.exception("Resource release failed")
        flash("The resource allocation could not be released.", "error")
    return redirect(url_for("admin_dashboard") + "#resources")


@app.route("/admin/login-technician", methods=["GET", "POST"])
def technician_login():
    if session.get("technician_id"):
        return redirect(url_for("technician_dashboard"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        tech = fetch_one("SELECT technician_id,name,password_hash FROM technicians WHERE email=? AND is_active=1", (email,))
        if tech and tech.get("password_hash") and check_password_hash(tech["password_hash"], password):
            session.clear()
            session["technician_id"] = int(tech["technician_id"])
            session["technician_name"] = tech["name"]
            session.permanent = True
            return redirect(url_for("technician_dashboard"))
        flash("Invalid technician credentials or inactive account.", "error")
    return render_template("login.html", login_type="Technician", action=url_for("technician_login"))


@app.post("/technician/logout")
@technician_required
def technician_logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/technician")
@technician_required
def technician_dashboard():
    tid = int(session["technician_id"])
    active_tech = fetch_one("SELECT technician_id FROM technicians WHERE technician_id=? AND is_active=1", (tid,))
    if not active_tech:
        session.clear()
        flash("This technician account is inactive.", "error")
        return redirect(url_for("technician_login"))
    tickets = fetch_all("""SELECT t.ticket_id,t.title,t.description,t.status,t.priority,t.created_at,o.organization_name,c.category_name,
        u.name AS requester_name FROM ticket_assignments a JOIN tickets t ON t.ticket_id=a.ticket_id
        JOIN users u ON u.user_id=t.user_id JOIN categories c ON c.category_id=t.category_id
        LEFT JOIN organizations o ON o.organization_id=t.organization_id
        WHERE a.technician_id=? AND a.is_active=1 AND t.status NOT IN ('RESOLVED','CLOSED') ORDER BY t.priority,t.created_at""", (tid,))
    tech = fetch_one("SELECT name,email,availability FROM technicians WHERE technician_id=?", (tid,))
    return render_template("technician.html", tickets=tickets, technician=tech)


@app.post("/technician/tickets/<int:ticket_id>/status")
@technician_required
def technician_update_ticket(ticket_id: int):
    tid = int(session["technician_id"])
    if not fetch_one("SELECT technician_id FROM technicians WHERE technician_id=? AND is_active=1", (tid,)):
        session.clear()
        flash("This technician account is inactive.", "error")
        return redirect(url_for("technician_login"))
    new_status = request.form.get("status", "")
    note = (request.form.get("note") or "").strip()[:1000]
    if new_status not in {"IN_PROGRESS", "WAITING", "RESOLVED"}:
        flash("Choose a valid ticket status.", "error")
        return redirect(url_for("technician_dashboard"))
    conn = get_db()
    assignment = fetch_one("SELECT assignment_id FROM ticket_assignments WHERE ticket_id=? AND technician_id=? AND is_active=1", (ticket_id,tid))
    current = fetch_one("SELECT status FROM tickets WHERE ticket_id=?", (ticket_id,))
    allowed = {"ASSIGNED": {"IN_PROGRESS", "WAITING"}, "IN_PROGRESS": {"WAITING", "RESOLVED"}, "WAITING": {"IN_PROGRESS", "RESOLVED"}}
    if not assignment or not current or new_status not in allowed.get(current["status"], set()):
        flash("This ticket is not assigned to you or the requested status transition is not allowed.", "error")
        return redirect(url_for("technician_dashboard"))
    now = timestamp()
    changed = conn.execute("UPDATE tickets SET status=?,resolved_at=?,resolution_notes=?,updated_at=? WHERE ticket_id=? AND status=?",
                           (new_status,now if new_status=="RESOLVED" else None,note or None,now,ticket_id,current["status"]))
    if changed.rowcount != 1:
        conn.rollback()
        flash("Another update changed this ticket. Refresh and try again.", "error")
        return redirect(url_for("technician_dashboard"))
    conn.execute("INSERT INTO ticket_history (ticket_id,old_status,new_status,changed_by,changed_at,note) VALUES (?,?,?,?,?,?)",
                 (ticket_id,current["status"],new_status,session.get("technician_name","TECHNICIAN"),now,note or "Status updated by assigned technician."))
    conn.commit()
    flash(f"{ticket_code(ticket_id)} updated to {new_status.replace('_',' ')}.", "success")
    return redirect(url_for("technician_dashboard"))


@app.post("/rate-ticket")
def rate_ticket():
    raw_id = request.form.get("ticket_id", "")
    email = (request.form.get("email") or "").strip().lower()
    ticket_id = parse_ticket_code(raw_id)
    try:
        service_rating = int(request.form.get("service_rating", "0"))
        technician_rating_raw = request.form.get("technician_rating", "")
        technician_rating = int(technician_rating_raw) if technician_rating_raw else None
    except ValueError:
        flash("Choose a rating between 1 and 5.", "error")
        return redirect(url_for("track_lookup"))
    feedback = (request.form.get("feedback") or "").strip()[:1000]
    ticket = fetch_ticket(ticket_id) if ticket_id else None
    if not ticket or ticket["status"] not in {"RESOLVED", "CLOSED"} or email != str(ticket["requester_email"]).lower():
        flash("The rating could not be matched to a resolved ticket and its requester email.", "error")
        return redirect(url_for("track_lookup"))
    if service_rating not in range(1,6) or (technician_rating is not None and technician_rating not in range(1,6)):
        flash("Service rating is required and must be between 1 and 5.", "error")
        session["ticket_lookup"] = {"ticket_id": ticket_code(ticket_id), "email": email}
        return redirect(url_for("track_lookup"))
    existing = fetch_one("SELECT rating_id FROM service_ratings WHERE ticket_id=?", (ticket_id,))
    if existing:
        flash("A service rating has already been submitted for this ticket.", "error")
        session["ticket_lookup"] = {"ticket_id": ticket_code(ticket_id), "email": email}
        return redirect(url_for("track_lookup"))
    assignment = fetch_one("SELECT technician_id FROM ticket_assignments WHERE ticket_id=? ORDER BY assignment_id DESC LIMIT 1", (ticket_id,))
    if technician_rating is not None and not assignment:
        flash("This ticket has no assigned technician to rate. Submit the service rating only.", "error")
        session["ticket_lookup"] = {"ticket_id": ticket_code(ticket_id), "email": email}
        return redirect(url_for("track_lookup"))
    conn = get_db()
    try:
        now = timestamp()
        conn.execute("INSERT INTO service_ratings (ticket_id,category_id,requester_email,rating,feedback,created_at) VALUES (?,?,?,?,?,?)",
                     (ticket_id,ticket["category_id"],email,service_rating,feedback or None,now))
        if technician_rating is not None and assignment:
            conn.execute("INSERT INTO technician_ratings (ticket_id,technician_id,requester_email,rating,feedback,created_at) VALUES (?,?,?,?,?,?)",
                         (ticket_id,assignment["technician_id"],email,technician_rating,feedback or None,now))
        conn.commit()
        flash("Thank you. Your service feedback has been recorded.", "success")
    except Exception:
        conn.rollback()
        flash("A rating could not be saved. It may already have been submitted.", "error")
    session["ticket_lookup"] = {"ticket_id": ticket_code(ticket_id), "email": email}
    return redirect(url_for("track_lookup"))


@app.route("/services")
def service_performance():
    ratings = fetch_all("SELECT category_name,ROUND(avg_rating,2) AS average_rating,rating_count AS review_count FROM v_service_category_performance ORDER BY category_name")
    overall = fetch_one("SELECT ROUND(AVG(rating),2) AS average_rating,COUNT(*) AS review_count FROM service_ratings") or {"average_rating": None,"review_count":0}
    return render_template("services.html", ratings=ratings, overall=overall)


with app.app_context():
    init_db()
    try:
        get_db().execute("ALTER TABLE users ADD COLUMN password_hash VARCHAR(255)")
        get_db().commit()
    except Exception:
        get_db().rollback()  # column already exists
    if not PRODUCTION:
        insert_demo_data(force=False)


from features import register
register(globals())

if __name__ == "__main__":
    print(f"Help Desk running with {DB_MODE} database mode.")
    print("Open http://127.0.0.1:5000")
    app.run(debug=os.environ.get("FLASK_DEBUG", "0") == "1", host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))
