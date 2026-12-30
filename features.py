"""Board, comments, due times and reopening."""
from datetime import datetime, timedelta
from flask import abort, flash, redirect, render_template, request, session, url_for

SLA_HOURS = {1: 4, 2: 8, 3: 24, 4: 72}
NEXT = {"ASSIGNED": ["IN_PROGRESS", "WAITING"], "IN_PROGRESS": ["WAITING", "RESOLVED"], "WAITING": ["IN_PROGRESS", "RESOLVED"]}


def register(g):
    app, fetch_all, fetch_one, get_db, now = (g[k] for k in ("app", "fetch_all", "fetch_one", "get_db", "timestamp"))
    with app.app_context():
        key = "BIGINT AUTO_INCREMENT PRIMARY KEY" if g["DB_MODE"] == "mysql" else "INTEGER PRIMARY KEY AUTOINCREMENT"
        get_db().execute(f"CREATE TABLE IF NOT EXISTS ticket_comments (comment_id {key}, ticket_id BIGINT NOT NULL, author VARCHAR(100), body VARCHAR(1000), created_at VARCHAR(32))")
        get_db().commit()

    def assigned(tid):
        return fetch_one("SELECT technician_id FROM ticket_assignments WHERE ticket_id=? AND is_active=1", (tid,))

    def author(tid):
        """Name to post as, or None if this person has no access to the ticket."""
        if session.get("admin_authenticated"):
            return "Admin"
        a = assigned(tid)
        if a and a["technician_id"] == session.get("technician_id"):
            return session.get("technician_name", "Technician")
        if session.get("user_id") and fetch_one("SELECT ticket_id FROM tickets WHERE ticket_id=? AND user_id=?", (tid, session["user_id"])):
            return session["user_name"]

    def due(t):
        if t["status"] in ("RESOLVED", "CLOSED"):
            return "Completed", False
        today = datetime.now()
        end = datetime.fromisoformat(str(t["created_at"])) + timedelta(hours=SLA_HOURS.get(t["priority"], 24))
        if end < today:
            days = (today - end).days
            return (f"Late by {days} day{'s' if days > 1 else ''}" if days else "Late since today"), True
        gap = (end.date() - today.date()).days
        day = "today" if gap == 0 else "tomorrow" if gap == 1 else end.strftime("%a %d %b")
        return f"Due {day}, {end.strftime('%I:%M %p').lstrip('0')}", False

    def used(t):
        spent = (datetime.now() - datetime.fromisoformat(str(t["created_at"]))).total_seconds()
        return min(100, int(spent / 36 / SLA_HOURS.get(t["priority"], 24)))

    attempts = {}

    @app.before_request
    def limit_logins():
        if request.method == "POST" and request.path.endswith("/login"):
            key, t = request.remote_addr, datetime.now()
            attempts[key] = [a for a in attempts.get(key, []) if t - a < timedelta(minutes=10)] + [t]
            if len(attempts[key]) > 10:
                return render_template("error.html", code=429, message="Too many sign-in attempts. Wait 10 minutes and try again."), 429

    if g["PRODUCTION"]:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)

    def extras(tid):
        t = fetch_one("SELECT status,priority,created_at,user_id FROM tickets WHERE ticket_id=?", (tid,))
        who = author(tid)
        rows = fetch_all("SELECT author,body,created_at FROM ticket_comments WHERE ticket_id=? ORDER BY comment_id", (tid,)) if who else []
        label, late = due(t)
        return {"id": tid, "who": who, "comments": rows, "due": label, "late": late,
                "reopen": t["status"] == "RESOLVED" and t["user_id"] == session.get("user_id")}
    app.jinja_env.globals["ticket_extras"] = extras

    def back(tid):
        return redirect(url_for("track_lookup", ticket_id=f"HD-{tid:04d}", email=session.get("user_email", "")))

    def change(tid, old, new, who, note):
        db = get_db()
        done = db.execute("UPDATE tickets SET status=?,resolved_at=?,updated_at=? WHERE ticket_id=? AND status=?", (new, now() if new == "RESOLVED" else None, now(), tid, old))
        if done.rowcount == 1:
            db.execute("INSERT INTO ticket_history (ticket_id,old_status,new_status,changed_by,changed_at,note) VALUES (?,?,?,?,?,?)", (tid, old, new, who, now(), note))
        db.commit()

    @app.route("/board")
    def board():
        admin, tech = session.get("admin_authenticated"), session.get("technician_id")
        if not (admin or tech):
            return redirect(url_for("technician_login"))
        sql = "SELECT t.ticket_id,t.title,t.status,t.priority,t.created_at,c.category_name AS category,te.name AS tech FROM tickets t JOIN categories c ON c.category_id=t.category_id LEFT JOIN ticket_assignments a ON a.ticket_id=t.ticket_id AND a.is_active=1 LEFT JOIN technicians te ON te.technician_id=a.technician_id"
        rows = fetch_all(sql + ("" if admin else " WHERE a.technician_id=?") + " ORDER BY t.priority,t.created_at", () if admin else (tech,))
        cats, load, late = {}, {}, 0
        for r in rows:
            r["due"], r["late"] = due(r)
            r["used"] = used(r)
            r["next"] = NEXT.get(r["status"], [])
            late += r["late"]
            cats[r["category"]] = cats.get(r["category"], 0) + 1
            if r["tech"] and r["status"] not in ("RESOLVED", "CLOSED"):
                load[r["tech"]] = load.get(r["tech"], 0) + 1
        return render_template("board.html", rows=rows, late=late, charts={"Tickets by category": cats, "Open work by technician": load})

    @app.post("/board/<int:tid>/move")
    def board_move(tid):
        t = fetch_one("SELECT status FROM tickets WHERE ticket_id=?", (tid,))
        new, who = request.form.get("status"), author(tid)
        staff = session.get("admin_authenticated") or session.get("technician_id")
        if not (staff and who and t):
            abort(403)
        if new in NEXT.get(t["status"], []):
            change(tid, t["status"], new, who, "Moved on the board.")
        else:
            flash("That ticket can't move to that column.", "error")
        return redirect(url_for("board"))

    @app.post("/ticket/<int:tid>/comment")
    def comment(tid):
        who, body = author(tid), request.form.get("body", "").strip()[:1000]
        if not who:
            abort(403)
        if body:
            get_db().execute("INSERT INTO ticket_comments (ticket_id,author,body,created_at) VALUES (?,?,?,?)", (tid, who, body, now()))
            get_db().commit()
        return back(tid)

    @app.post("/ticket/<int:tid>/reopen")
    def reopen(tid):
        if not (session.get("user_id") and fetch_one("SELECT ticket_id FROM tickets WHERE ticket_id=? AND user_id=? AND status='RESOLVED'", (tid, session["user_id"]))):
            abort(403)
        change(tid, "RESOLVED", "ASSIGNED" if assigned(tid) else "READY", session["user_name"], "Reopened by requester.")
        return back(tid)
