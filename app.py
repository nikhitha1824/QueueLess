"""
QueueLess - Advanced Digital Token & Queue Management System
Flask Backend with SQLite Database + AI-powered Analytics
"""

from functools import wraps
from hmac import compare_digest
from datetime import datetime, timedelta
import os
import sqlite3
import json
from collections import defaultdict

from flask import Flask, jsonify, render_template, request, session
from werkzeug.middleware.proxy_fix import ProxyFix

app = Flask(__name__, template_folder=".", static_folder=".", static_url_path="/static")
app.secret_key = os.getenv("QUEUELESS_SECRET_KEY", "dev-queueless-secret-change-me")
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("QUEUELESS_COOKIE_SECURE", "0") == "1",
)

# ─── Database Configuration ────────────────────────────────────────────────────
DB_PATH = os.path.join(os.path.dirname(__file__), "queueless.db")
MINUTES_PER_TOKEN = 5
ADMIN_USERNAME = os.getenv("QUEUELESS_ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("QUEUELESS_ADMIN_PASSWORD", "admin123")

# Configuration
QUEUE_SIZE_ALERT_THRESHOLD = 10
PEAK_HOUR_THRESHOLD = 5  # tokens/hour


def get_db():
    """Create and return a database connection."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Initialize the database and create tables if they don't exist."""
    conn = get_db()
    cursor = conn.cursor()
    
    # Tokens table with priority, category, location, and status enhancements
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_number INTEGER NOT NULL UNIQUE,
            token_label TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting',  -- waiting | serving | completed | paused | cancelled | rescheduled
            service_category TEXT NOT NULL DEFAULT 'standard',  -- fast | standard | express
            priority_level INTEGER NOT NULL DEFAULT 0,  -- 0=normal, 1=vip
            location TEXT NOT NULL DEFAULT 'main',
            created_at TEXT NOT NULL,
            served_at TEXT,
            completed_at TEXT,
            paused_at TEXT,
            resume_at TEXT
        )
    """)
    
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS counter (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            last_number INTEGER NOT NULL DEFAULT 0
        )
    """)
    cursor.execute("INSERT OR IGNORE INTO counter (id, last_number) VALUES (1, 0)")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS admin_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_username TEXT NOT NULL,
            action TEXT NOT NULL,
            detail TEXT,
            created_at TEXT NOT NULL
        )
    """)

    # Performance metrics for analytics
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS performance_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            metric_type TEXT NOT NULL,  -- throughput | avg_wait | peak_hour | alert
            metric_value REAL,
            metadata TEXT,
            recorded_at TEXT NOT NULL
        )
    """)

    # Alerts and threshold configuration
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type TEXT NOT NULL,  -- queue_size | peak_hour | sla_breach
            severity TEXT NOT NULL DEFAULT 'warning',  -- info | warning | critical
            message TEXT,
            metadata TEXT,
            status TEXT NOT NULL DEFAULT 'active',  -- active | acknowledged | resolved
            triggered_at TEXT NOT NULL,
            acknowledged_at TEXT
        )
    """)

    # Location/branch configuration
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT,
            is_active INTEGER NOT NULL DEFAULT 1
        )
    """)
    cursor.execute("INSERT OR IGNORE INTO locations (name, description) VALUES ('main', 'Main Service Point')")

    # Lightweight migration for existing SQLite files created by older versions.
    def ensure_column(table_name, column_name, ddl):
        cursor.execute(f"PRAGMA table_info({table_name})")
        existing = {row["name"] for row in cursor.fetchall()}
        if column_name not in existing:
            cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {ddl}")

    ensure_column("tokens", "service_category", "service_category TEXT NOT NULL DEFAULT 'standard'")
    ensure_column("tokens", "priority_level", "priority_level INTEGER NOT NULL DEFAULT 0")
    ensure_column("tokens", "location", "location TEXT NOT NULL DEFAULT 'main'")
    ensure_column("tokens", "paused_at", "paused_at TEXT")
    ensure_column("tokens", "resume_at", "resume_at TEXT")
    ensure_column("alerts", "metadata", "metadata TEXT")

    conn.commit()
    conn.close()


def compute_avg_service_minutes(conn, service_category=None, location=None):
    """Estimate average service time from recently completed tokens."""
    cursor = conn.cursor()
    where_clause = "WHERE status = 'completed' AND served_at IS NOT NULL AND completed_at IS NOT NULL"
    params = []
    
    if service_category:
        where_clause += " AND service_category = ?"
        params.append(service_category)
    if location:
        where_clause += " AND location = ?"
        params.append(location)
    
    cursor.execute(f"""
        SELECT AVG((julianday(completed_at) - julianday(served_at)) * 24 * 60) AS avg_minutes
        FROM (
            SELECT served_at, completed_at
            FROM tokens
            {where_clause}
            ORDER BY token_number DESC
            LIMIT 100
        )
    """, params)
    
    row = cursor.fetchone()
    raw_avg = row["avg_minutes"] if row else None
    if raw_avg is None:
        # Adjust base time by category
        if service_category == "fast":
            return 2
        elif service_category == "express":
            return 1
        return MINUTES_PER_TOKEN

    bounded = max(1, min(30, int(round(raw_avg))))
    return bounded


def compute_predicted_wait(conn, position, service_category="standard", location="main"):
    """
    Compute predicted wait time based on:
    - Current position
    - Service category baseline
    - Time of day (peak hour adjustment)
    - Historical patterns
    """
    cursor = conn.cursor()
    avg_service = compute_avg_service_minutes(conn, service_category, location)
    
    # Check if it's peak hour (more than 5 tokens served in last hour)
    one_hour_ago = (datetime.now() - timedelta(hours=1)).isoformat()
    cursor.execute("""
        SELECT COUNT(*) as cnt FROM tokens
        WHERE status = 'completed' AND served_at > ?
    """, (one_hour_ago,))
    
    recent_completed = cursor.fetchone()["cnt"]
    is_peak = recent_completed > PEAK_HOUR_THRESHOLD
    
    # Peak hour adds 50% to wait estimate
    peak_multiplier = 1.5 if is_peak else 1.0
    
    base_wait = (position - 1) * avg_service
    predicted = int(base_wait * peak_multiplier)
    
    return max(1, predicted)


def check_service_level_agreement(conn, service_category):
    """
    Check if average service time exceeds SLA thresholds.
    Returns (is_breached, current_avg, threshold)
    """
    sla_thresholds = {
        "express": 5,    # Max 5 min
        "standard": 10,  # Max 10 min
        "fast": 3        # Max 3 min
    }
    
    avg = compute_avg_service_minutes(conn, service_category)
    threshold = sla_thresholds.get(service_category, 10)
    
    return avg > threshold, avg, threshold


def record_metric(conn, metric_type, metric_value, metadata=None):
    """Record a performance metric."""
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO performance_metrics (metric_type, metric_value, metadata, recorded_at)
        VALUES (?, ?, ?, ?)
    """, (metric_type, metric_value, json.dumps(metadata) if metadata else None, datetime.now().isoformat()))


def check_and_trigger_alerts(conn):
    """Check if any alerts should be triggered."""
    cursor = conn.cursor()
    
    # Check queue size
    cursor.execute("SELECT COUNT(*) as cnt FROM tokens WHERE status='waiting'")
    queue_size = cursor.fetchone()["cnt"]
    
    if queue_size > QUEUE_SIZE_ALERT_THRESHOLD:
        cursor.execute("""
            SELECT COUNT(*) as cnt FROM alerts
            WHERE alert_type='queue_size' AND status='active'
        """)
        if cursor.fetchone()["cnt"] == 0:
            cursor.execute("""
                INSERT INTO alerts (alert_type, severity, message, triggered_at)
                VALUES (?, ?, ?, ?)
            """, ("queue_size", "critical", f"Queue size exceeds threshold: {queue_size} > {QUEUE_SIZE_ALERT_THRESHOLD}", 
                  datetime.now().isoformat()))
    
    # Check SLA breaches
    cursor.execute("SELECT DISTINCT service_category FROM tokens WHERE status='completed'")
    categories = cursor.fetchall()
    
    for cat_row in categories:
        category = cat_row["service_category"]
        is_breached, avg, threshold = check_service_level_agreement(conn, category)
        
        if is_breached:
            cursor.execute("""
                SELECT COUNT(*) as cnt FROM alerts
                WHERE alert_type='sla_breach' AND metadata LIKE ? AND status='active'
            """, (f'%"{category}"%',))
            
            if cursor.fetchone()["cnt"] == 0:
                cursor.execute("""
                    INSERT INTO alerts (alert_type, severity, message, metadata, triggered_at)
                    VALUES (?, ?, ?, ?, ?)
                """, ("sla_breach", "warning", f"SLA breach for {category}: {avg}m > {threshold}m",
                      json.dumps({"category": category}), datetime.now().isoformat()))


def log_admin_event(conn, admin_username, action, detail=""):
    """Persist an admin action for audit trail."""
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO admin_events (admin_username, action, detail, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (admin_username or "admin", action, detail, datetime.now().isoformat(timespec="seconds")),
    )



def is_admin_authenticated():
    """Return whether the current session is authenticated as admin."""
    return bool(session.get("admin_authenticated"))


def admin_required(view_func):
    """Protect admin-only routes with a session check."""

    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not is_admin_authenticated():
            return jsonify({"error": "Admin login required."}), 401
        return view_func(*args, **kwargs)

    return wrapped


# ─── Template Routes ────────────────────────────────────────────────────────────

@app.route("/")
def index():
    """User-facing queue page."""
    return render_template("index.html")


@app.route("/admin")
def admin():
    """Admin panel page."""
    return render_template("admin.html", admin_logged_in=is_admin_authenticated())


@app.route("/api/admin/session", methods=["GET"])
def admin_session():
    """Return the current admin authentication state."""
    return jsonify({
        "authenticated": is_admin_authenticated(),
        "username": session.get("admin_username") if is_admin_authenticated() else None,
    })


@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    """Authenticate an admin session."""
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    if not username or not password:
        return jsonify({"error": "Username and password are required."}), 400

    if not compare_digest(username, ADMIN_USERNAME) or not compare_digest(password, ADMIN_PASSWORD):
        return jsonify({"error": "Invalid admin credentials."}), 401

    session["admin_authenticated"] = True
    session["admin_username"] = username

    conn = get_db()
    try:
        log_admin_event(conn, username, "login", "Admin signed in")
        conn.commit()
    finally:
        conn.close()

    return jsonify({"success": True, "message": "Signed in successfully."})


@app.route("/api/admin/logout", methods=["POST"])
def admin_logout():
    """Clear the admin session."""
    username = session.get("admin_username") or "admin"

    conn = get_db()
    try:
        log_admin_event(conn, username, "logout", "Admin signed out")
        conn.commit()
    finally:
        conn.close()

    session.pop("admin_authenticated", None)
    session.pop("admin_username", None)
    return jsonify({"success": True, "message": "Signed out successfully."})


# ─── API: Token Generation ──────────────────────────────────────────────────────

@app.route("/api/token", methods=["POST"])
def generate_token():
    """
    Generate a new token for a customer.
    Expects JSON: { "name": "Customer Name", "service_category": "standard|fast|express", "is_vip": bool }
    Returns: token details + queue position + predicted wait time
    """
    data = request.get_json()

    if not data or not data.get("name", "").strip():
        return jsonify({"error": "Customer name is required."}), 400

    name = data["name"].strip()
    if len(name) > 50:
        return jsonify({"error": "Name must be 50 characters or less."}), 400

    service_category = data.get("service_category", "standard").lower()
    if service_category not in ["fast", "standard", "express"]:
        service_category = "standard"
    
    is_vip = bool(data.get("is_vip", False))
    priority_level = 1 if is_vip else 0
    location = data.get("location", "main")

    conn = get_db()
    try:
        cursor = conn.cursor()

        # Atomically increment counter
        cursor.execute("UPDATE counter SET last_number = last_number + 1 WHERE id = 1")
        cursor.execute("SELECT last_number FROM counter WHERE id = 1")
        token_number = cursor.fetchone()["last_number"]

        token_label = f"T{token_number}"
        now = datetime.now().isoformat(timespec="seconds")

        cursor.execute("""
            INSERT INTO tokens (token_number, token_label, customer_name, status, service_category, priority_level, location, created_at)
            VALUES (?, ?, ?, 'waiting', ?, ?, ?, ?)
        """, (token_number, token_label, name, service_category, priority_level, location, now))
        conn.commit()

        # Calculate position (considering priority)
        cursor.execute("""
            SELECT COUNT(*) as pos FROM tokens
            WHERE status = 'waiting' AND (
                (priority_level < ? AND token_number < ?) OR
                (priority_level = ? AND token_number < ?)
            )
        """, (priority_level, token_number, priority_level, token_number))
        position = cursor.fetchone()["pos"] + 1

        avg_service = compute_avg_service_minutes(conn, service_category, location)
        predicted_wait = compute_predicted_wait(conn, position, service_category, location)

        record_metric(conn, "token_created", 1, {"category": service_category, "is_vip": is_vip})
        check_and_trigger_alerts(conn)
        conn.commit()

        return jsonify({
            "success": True,
            "token": {
                "id": cursor.lastrowid,
                "token_number": token_number,
                "token_label": token_label,
                "customer_name": name,
                "status": "waiting",
                "service_category": service_category,
                "is_vip": is_vip,
                "position": position,
                "estimated_wait_minutes": predicted_wait,
                "avg_service_minutes": avg_service,
                "created_at": now
            }
        }), 201

    finally:
        conn.close()


# ─── API: Queue Status ──────────────────────────────────────────────────────────

@app.route("/api/queue", methods=["GET"])
def get_queue():
    """
    Returns full queue state with analytics:
    - Currently serving token
    - Waiting tokens (priority-sorted)
    - Completed count + throughput metrics
    - Performance alerts
    """
    conn = get_db()
    try:
        cursor = conn.cursor()

        # Currently serving
        cursor.execute("""
            SELECT * FROM tokens WHERE status = 'serving'
            ORDER BY token_number LIMIT 1
        """)
        serving_row = cursor.fetchone()
        serving = dict(serving_row) if serving_row else None

        # Waiting tokens (sort by priority DESC, then token_number ASC)
        cursor.execute("""
            SELECT * FROM tokens WHERE status = 'waiting'
            ORDER BY priority_level DESC, token_number ASC
        """)
        waiting_rows = cursor.fetchall()
        waiting = []
        for i, row in enumerate(waiting_rows):
            token = dict(row)
            token["position"] = i + 1
            avg_service = compute_avg_service_minutes(conn, token["service_category"], token["location"])
            token["estimated_wait_minutes"] = compute_predicted_wait(conn, i + 1, token["service_category"], token["location"])
            token["avg_service_minutes"] = avg_service
            waiting.append(token)

        # Metrics
        cursor.execute("SELECT COUNT(*) as cnt FROM tokens WHERE status = 'completed'")
        completed_count = cursor.fetchone()["cnt"]

        cursor.execute("SELECT last_number FROM counter WHERE id = 1")
        row = cursor.fetchone()
        total_issued = row["last_number"] if row else 0

        # Throughput (completed tokens in last hour)
        one_hour_ago = (datetime.now() - timedelta(hours=1)).isoformat()
        cursor.execute("""
            SELECT COUNT(*) as cnt FROM tokens
            WHERE status = 'completed' AND served_at > ?
        """, (one_hour_ago,))
        throughput_last_hour = cursor.fetchone()["cnt"]

        # Average wait across all tokens
        cursor.execute("""
            SELECT AVG((julianday(served_at) - julianday(created_at)) * 24 * 60) as avg_wait
            FROM tokens
            WHERE status = 'completed' AND served_at IS NOT NULL
            LIMIT 100
        """)
        avg_wait_minutes = cursor.fetchone()["avg_wait"]
        if avg_wait_minutes is None:
            avg_wait_minutes = 0

        # Overall service metrics by category
        cursor.execute("""
            SELECT service_category, COUNT(*) as count, 
                   AVG((julianday(completed_at) - julianday(served_at)) * 24 * 60) as avg_service
            FROM tokens
            WHERE status = 'completed'
            GROUP BY service_category
        """)
        service_metrics = {}
        for row in cursor.fetchall():
            service_metrics[row["service_category"]] = {
                "count": row["count"],
                "avg_service_minutes": round(row["avg_service"] or 0, 1)
            }

        # Get active alerts
        cursor.execute("""
            SELECT id, alert_type, severity, message FROM alerts
            WHERE status = 'active'
            ORDER BY triggered_at DESC
            LIMIT 5
        """)
        alerts = [dict(row) for row in cursor.fetchall()]

        return jsonify({
            "serving": serving,
            "waiting": waiting,
            "completed_count": completed_count,
            "total_issued": total_issued,
            "waiting_count": len(waiting),
            "throughput_last_hour": throughput_last_hour,
            "throughput_per_hour": throughput_last_hour,
            "avg_wait_minutes": round(avg_wait_minutes, 1),
            "service_metrics": service_metrics,
            "alerts": alerts,
            "avg_service_minutes": compute_avg_service_minutes(conn)
        })

    finally:
        conn.close()


# ─── API: Token Position Lookup ─────────────────────────────────────────────────

@app.route("/api/token/<token_label>", methods=["GET"])
def get_token_status(token_label):
    """
    Look up a specific token's current status and queue position.
    """
    conn = get_db()
    try:
        cursor = conn.cursor()
        avg_service_minutes = compute_avg_service_minutes(conn)
        cursor.execute("SELECT * FROM tokens WHERE token_label = ?", (token_label.upper(),))
        row = cursor.fetchone()

        if not row:
            return jsonify({"error": "Token not found."}), 404

        token = dict(row)

        if token["status"] == "waiting":
            # Calculate current position
            cursor.execute("""
                SELECT COUNT(*) as pos FROM tokens
                WHERE status = 'waiting' AND token_number < ?
            """, (token["token_number"],))
            position = cursor.fetchone()["pos"] + 1
            token["position"] = position
            token["estimated_wait_minutes"] = (position - 1) * avg_service_minutes
        else:
            token["position"] = 0
            token["estimated_wait_minutes"] = 0

        token["avg_service_minutes"] = avg_service_minutes

        return jsonify({"token": token})

    finally:
        conn.close()


# ─── API: Admin – Call Next Token ──────────────────────────────────────────────

@app.route("/api/admin/next", methods=["POST"])
@admin_required
def call_next():
    """
    Admin action: Move to next token (respects priority).
    - Completes currently serving token
    - Moves highest-priority waiting token to serving
    """
    conn = get_db()
    try:
        cursor = conn.cursor()
        now = datetime.now().isoformat(timespec="seconds")
        admin_username = session.get("admin_username") or "admin"

        # Complete currently serving token
        cursor.execute("""
            UPDATE tokens SET status = 'completed', completed_at = ?
            WHERE status = 'serving'
        """, (now,))

        # Get next highest-priority waiting token
        cursor.execute("""
            SELECT * FROM tokens WHERE status = 'waiting'
            ORDER BY priority_level DESC, token_number ASC
            LIMIT 1
        """)
        next_token = cursor.fetchone()

        if not next_token:
            log_admin_event(conn, admin_username, "call_next", "Queue empty")
            conn.commit()
            return jsonify({"success": True, "message": "Queue is empty.", "token": None})

        # Set to serving
        cursor.execute("""
            UPDATE tokens SET status = 'serving', served_at = ?
            WHERE id = ?
        """, (now, next_token["id"]))

        detail = f"Now serving {next_token['token_label']} ({next_token['customer_name']}) - {next_token['service_category'].upper()}"
        if next_token["priority_level"] == 1:
            detail += " [VIP]"
        
        log_admin_event(conn, admin_username, "call_next", detail)
        record_metric(conn, "token_served", 1, {"category": next_token["service_category"]})
        conn.commit()

        return jsonify({
            "success": True,
            "message": f"Now serving {next_token['token_label']}",
            "token": dict(next_token)
        })

    finally:
        conn.close()


# ─── API: Admin – Complete Current Token ───────────────────────────────────────

@app.route("/api/admin/complete", methods=["POST"])
@admin_required
def complete_current():
    """
    Admin action: Mark the currently serving token as completed
    without advancing to the next one.
    """
    conn = get_db()
    try:
        cursor = conn.cursor()
        now = datetime.now().isoformat(timespec="seconds")
        admin_username = session.get("admin_username") or "admin"

        cursor.execute("""
            SELECT token_label, customer_name FROM tokens
            WHERE status = 'serving'
            ORDER BY token_number LIMIT 1
        """)
        serving_token = cursor.fetchone()

        cursor.execute("""
            UPDATE tokens SET status = 'completed', completed_at = ?
            WHERE status = 'serving'
        """, (now,))

        if cursor.rowcount == 0:
            return jsonify({"success": False, "message": "No token is currently being served."})

        if serving_token:
            log_admin_event(
                conn,
                admin_username,
                "mark_completed",
                f"Completed {serving_token['token_label']} ({serving_token['customer_name']})",
            )

        conn.commit()
        return jsonify({"success": True, "message": "Token marked as completed."})

    finally:
        conn.close()


# ─── API: Completed Tokens ─────────────────────────────────────────────────────

@app.route("/api/completed", methods=["GET"])
@admin_required
def get_completed():
    """
    Returns all completed tokens (most recent first).
    Used by admin panel to show history chips.
    """
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM tokens WHERE status = 'completed'
            ORDER BY token_number DESC
        """)
        rows = cursor.fetchall()
        return jsonify({"tokens": [dict(r) for r in rows]})
    finally:
        conn.close()


@app.route("/api/admin/events", methods=["GET"])
@admin_required
def get_admin_events():
    """Return latest admin actions for operational observability."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, admin_username, action, detail, created_at
            FROM admin_events
            ORDER BY id DESC
            LIMIT 30
        """)
        rows = cursor.fetchall()
        return jsonify({"events": [dict(r) for r in rows]})
    finally:
        conn.close()


# ─── API: Admin – Reset Queue ──────────────────────────────────────────────────

@app.route("/api/admin/reset", methods=["POST"])
@admin_required
def reset_queue():
    """
    Admin action: Clear all tokens and reset the counter.
    WARNING: This deletes all queue data.
    """
    conn = get_db()
    try:
        cursor = conn.cursor()
        admin_username = session.get("admin_username") or "admin"
        cursor.execute("DELETE FROM tokens")
        cursor.execute("UPDATE counter SET last_number = 0 WHERE id = 1")
        log_admin_event(conn, admin_username, "reset_queue", "Queue reset by admin")
        conn.commit()
        return jsonify({"success": True, "message": "Queue has been reset."})
    finally:
        conn.close()


# ─── API: Token Management (Advanced) ──────────────────────────────────────────

@app.route("/api/admin/token/<token_label>/pause", methods=["POST"])
@admin_required
def pause_token(token_label):
    """Pause a token (hold in place, don't serve next)."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        admin_username = session.get("admin_username") or "admin"
        now = datetime.now().isoformat(timespec="seconds")
        
        cursor.execute("""
            UPDATE tokens SET status = 'paused', paused_at = ?
            WHERE token_label = ? AND status = 'waiting'
        """, (now, token_label.upper()))
        
        if cursor.rowcount == 0:
            return jsonify({"error": "Token not found or not in waiting status."}), 404
        
        log_admin_event(conn, admin_username, "pause_token", f"Paused {token_label}")
        conn.commit()
        return jsonify({"success": True, "message": f"Token {token_label} paused."})
    finally:
        conn.close()


@app.route("/api/admin/token/<token_label>/resume", methods=["POST"])
@admin_required
def resume_token(token_label):
    """Resume a paused token."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        admin_username = session.get("admin_username") or "admin"
        
        cursor.execute("""
            UPDATE tokens SET status = 'waiting', paused_at = NULL
            WHERE token_label = ? AND status = 'paused'
        """, (token_label.upper(),))
        
        if cursor.rowcount == 0:
            return jsonify({"error": "Token not found or not in paused status."}), 404
        
        log_admin_event(conn, admin_username, "resume_token", f"Resumed {token_label}")
        conn.commit()
        return jsonify({"success": True, "message": f"Token {token_label} resumed."})
    finally:
        conn.close()


@app.route("/api/admin/token/<token_label>/cancel", methods=["POST"])
@admin_required
def cancel_token(token_label):
    """Cancel a token completely."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        admin_username = session.get("admin_username") or "admin"
        
        cursor.execute("""
            UPDATE tokens SET status = 'cancelled'
            WHERE token_label = ? AND status IN ('waiting', 'paused')
        """, (token_label.upper(),))
        
        if cursor.rowcount == 0:
            return jsonify({"error": "Token not found or cannot be cancelled."}), 404
        
        log_admin_event(conn, admin_username, "cancel_token", f"Cancelled {token_label}")
        conn.commit()
        return jsonify({"success": True, "message": f"Token {token_label} cancelled."})
    finally:
        conn.close()


@app.route("/api/admin/token/<token_label>/reschedule", methods=["POST"])
@admin_required
def reschedule_token(token_label):
    """Reschedule a token to be served at a later time."""
    data = request.get_json() or {}
    minutes = data.get("minutes_delay", 15)
    
    conn = get_db()
    try:
        cursor = conn.cursor()
        admin_username = session.get("admin_username") or "admin"
        resume_at = (datetime.now() + timedelta(minutes=minutes)).isoformat()
        
        cursor.execute("""
            UPDATE tokens SET status = 'paused', resume_at = ?
            WHERE token_label = ? AND status IN ('waiting', 'paused')
        """, (resume_at, token_label.upper()))
        
        if cursor.rowcount == 0:
            return jsonify({"error": "Token not found."}), 404
        
        log_admin_event(conn, admin_username, "reschedule_token", f"Rescheduled {token_label} for +{minutes}m")
        conn.commit()
        return jsonify({"success": True, "message": f"Token {token_label} rescheduled for {minutes} minutes."})
    finally:
        conn.close()


@app.route("/api/admin/token/<token_label>/make-vip", methods=["POST"])
@admin_required
def make_vip(token_label):
    """Promote a token to VIP priority."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        admin_username = session.get("admin_username") or "admin"
        
        cursor.execute("""
            UPDATE tokens SET priority_level = 1
            WHERE token_label = ? AND priority_level = 0
        """, (token_label.upper(),))
        
        if cursor.rowcount == 0:
            return jsonify({"error": "Token not found or already VIP."}), 404
        
        log_admin_event(conn, admin_username, "promote_to_vip", f"Promoted {token_label} to VIP")
        conn.commit()
        return jsonify({"success": True, "message": f"Token {token_label} promoted to VIP."})
    finally:
        conn.close()


# ─── API: Analytics & Reporting ────────────────────────────────────────────────

@app.route("/api/admin/analytics/dashboard", methods=["GET"])
@admin_required
def get_analytics_dashboard():
    """Get comprehensive analytics for admin dashboard."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        now = datetime.now()
        
        # Current queue state
        cursor.execute("SELECT COUNT(*) as cnt FROM tokens WHERE status = 'waiting'")
        queue_size = cursor.fetchone()["cnt"]
        
        cursor.execute("SELECT COUNT(*) as cnt FROM tokens WHERE status = 'paused'")
        paused_count = cursor.fetchone()["cnt"]
        
        cursor.execute("SELECT COUNT(*) as cnt FROM tokens WHERE status = 'completed'")
        total_completed = cursor.fetchone()["cnt"]
        
        # Throughput metrics
        one_hour_ago = (now - timedelta(hours=1)).isoformat()
        cursor.execute("SELECT COUNT(*) as cnt FROM tokens WHERE status = 'completed' AND served_at > ?", (one_hour_ago,))
        last_hour_completed = cursor.fetchone()["cnt"]
        
        # Service category breakdown
        cursor.execute("""
            SELECT service_category, COUNT(*) as count,
                   AVG((julianday(completed_at) - julianday(served_at)) * 24 * 60) as avg_time
            FROM tokens
            WHERE status = 'completed'
            GROUP BY service_category
        """)
        category_stats = {}
        for row in cursor.fetchall():
            category_stats[row["service_category"]] = {
                "completed": row["count"],
                "avg_service_minutes": round(row["avg_time"] or 0, 1)
            }
        
        # Peak hours analysis (tokens served by hour of day)
        cursor.execute("""
            SELECT strftime('%H', served_at) as hour, COUNT(*) as count
            FROM tokens
            WHERE status = 'completed' AND served_at IS NOT NULL
            GROUP BY hour
            ORDER BY count DESC
        """)
        peak_hours_map = {row["hour"]: row["count"] for row in cursor.fetchall()}
        peak_hours = [
            {"hour": hour, "tokens_served": count}
            for hour, count in sorted(peak_hours_map.items(), key=lambda item: item[1], reverse=True)
        ]
        
        # SLA health
        sla_status = {}
        for category in ["express", "fast", "standard"]:
            is_breached, avg, threshold = check_service_level_agreement(conn, category)
            sla_status[category] = {
                "breached": is_breached,
                "current_avg": avg,
                "threshold": threshold
            }
        
        return jsonify({
            "queue_size": queue_size,
            "paused_count": paused_count,
            "total_completed": total_completed,
            "last_hour_completed": last_hour_completed,
            "category_stats": category_stats,
            "peak_hours": peak_hours,
            "peak_hours_map": peak_hours_map,
            "sla_status": sla_status
        })
    finally:
        conn.close()


@app.route("/api/admin/analytics/hourly-report", methods=["GET"])
@admin_required
def get_hourly_report():
    """Generate hourly service report for today."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        today = datetime.now().strftime("%Y-%m-%d")
        
        cursor.execute("""
            SELECT 
                strftime('%H', served_at) as hour,
                COUNT(*) as tokens_served,
                AVG((julianday(completed_at) - julianday(served_at)) * 24 * 60) as avg_service_minutes
            FROM tokens
            WHERE status = 'completed' AND served_at LIKE ?
            GROUP BY hour
            ORDER BY hour
        """, (f"{today}%",))
        
        hourly_data = []
        for row in cursor.fetchall():
            hourly_data.append({
                "hour": row["hour"] or "00",
                "tokens_served": row["tokens_served"],
                "avg_service_minutes": round(row["avg_service_minutes"] or 0, 1)
            })
        
        return jsonify({
            "date": today,
            "hourly_data": hourly_data
        })
    finally:
        conn.close()


@app.route("/api/admin/analytics/export-today", methods=["GET"])
@admin_required
def export_today_data():
    """Export today's queue data as JSON."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        today = datetime.now().strftime("%Y-%m-%d")
        
        cursor.execute("""
            SELECT * FROM tokens
            WHERE created_at LIKE ?
            ORDER BY token_number
        """, (f"{today}%",))
        
        rows = cursor.fetchall()
        tokens = [dict(row) for row in rows]
        
        # Summary stats
        cursor.execute("""
            SELECT 
                COUNT(*) as total,
                SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) as completed,
                SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) as cancelled,
                AVG((julianday(completed_at) - julianday(served_at)) * 24 * 60) as avg_service_minutes
            FROM tokens
            WHERE created_at LIKE ?
        """, (f"{today}%",))
        
        summary = dict(cursor.fetchone())
        
        return jsonify({
            "export_date": today,
            "summary": summary,
            "tokens": tokens
        })
    finally:
        conn.close()


@app.route("/api/admin/locations", methods=["GET"])
@admin_required
def get_locations():
    """Get all service locations/branches."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM locations WHERE is_active = 1")
        locations = [dict(row) for row in cursor.fetchall()]
        return jsonify({"locations": locations})
    finally:
        conn.close()


@app.route("/api/admin/locations", methods=["POST"])
@admin_required
def add_location():
    """Add a new service location."""
    data = request.get_json() or {}
    name = data.get("name", "").strip()
    description = data.get("description", "")
    
    if not name:
        return jsonify({"error": "Location name is required."}), 400
    
    conn = get_db()
    try:
        cursor = conn.cursor()
        admin_username = session.get("admin_username") or "admin"
        
        cursor.execute("""
            INSERT INTO locations (name, description, is_active)
            VALUES (?, ?, 1)
        """, (name, description))
        
        log_admin_event(conn, admin_username, "add_location", f"Added location: {name}")
        conn.commit()
        
        return jsonify({"success": True, "message": f"Location {name} added."})
    finally:
        conn.close()


@app.route("/api/admin/alerts", methods=["GET"])
@admin_required
def get_alerts():
    """Get current alerts and past alert history."""
    limit = request.args.get("limit", 20, type=int)
    
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM alerts
            ORDER BY triggered_at DESC
            LIMIT ?
        """, (limit,))
        
        alerts = [dict(row) for row in cursor.fetchall()]
        return jsonify({"alerts": alerts})
    finally:
        conn.close()


@app.route("/api/admin/alerts/<int:alert_id>/acknowledge", methods=["POST"])
@admin_required
def acknowledge_alert(alert_id):
    """Acknowledge/dismiss an alert."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        admin_username = session.get("admin_username") or "admin"
        now = datetime.now().isoformat()
        
        cursor.execute("""
            UPDATE alerts SET status = 'acknowledged', acknowledged_at = ?
            WHERE id = ?
        """, (now, alert_id))
        
        if cursor.rowcount == 0:
            return jsonify({"error": "Alert not found."}), 404
        
        log_admin_event(conn, admin_username, "acknowledge_alert", f"Acknowledged alert #{alert_id}")
        conn.commit()
        
        return jsonify({"success": True, "message": "Alert acknowledged."})
    finally:
        conn.close()


@app.route("/api/admin/staffing-recommendation", methods=["GET"])
@admin_required
def get_staffing_recommendation():
    """Get AI recommendation for staffing based on queue and throughput."""
    conn = get_db()
    try:
        cursor = conn.cursor()
        
        # Current queue size
        cursor.execute("SELECT COUNT(*) as cnt FROM tokens WHERE status = 'waiting'")
        queue_size = cursor.fetchone()["cnt"]
        
        # Average service time
        avg_service = compute_avg_service_minutes(conn)
        
        # Current throughput
        one_hour_ago = (datetime.now() - timedelta(hours=1)).isoformat()
        cursor.execute("SELECT COUNT(*) as cnt FROM tokens WHERE status = 'completed' AND served_at > ?", (one_hour_ago,))
        throughput = cursor.fetchone()["cnt"]
        
        # Recommendation logic
        recommended_staff = 1
        priority_level = "normal"
        message = "Current staffing sufficient."
        
        if queue_size > 15 and throughput < 2:
            recommended_staff = 3
            priority_level = "critical"
            message = "HIGH URGENCY: Add 2-3 staff members immediately. Queue growth exceeds service capacity."
        elif queue_size > 10:
            recommended_staff = 2
            priority_level = "high"
            message = "Add 1 staff member. Queue is building up faster than service rate."
        elif queue_size > 5 and throughput < 3:
            recommended_staff = 2
            priority_level = "medium"
            message = "Consider adding 1 staff member to improve throughput."
        
        return jsonify({
            "current_queue": queue_size,
            "throughput_per_hour": throughput,
            "avg_service_minutes": avg_service,
            "recommended_staff_count": recommended_staff,
            "priority": priority_level,
            "message": message
        })
    finally:
        conn.close()


@app.route("/api/health", methods=["GET"])
def health():
    """Health endpoint for deployment health checks."""
    return jsonify({"status": "ok", "service": "QueueLess"})


# Initialize schema on startup for both local runs and WSGI servers.
init_db()


# ─── Entry Point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("✅ QueueLess is running → http://localhost:5000")
    print("🔧 Admin panel       → http://localhost:5000/admin")
    debug_mode = os.getenv("QUEUELESS_DEBUG", "1") == "1"
    host = os.getenv("QUEUELESS_HOST", "0.0.0.0")
    port = int(os.getenv("PORT", os.getenv("QUEUELESS_PORT", "5000")))
    app.run(debug=debug_mode, host=host, port=port)
