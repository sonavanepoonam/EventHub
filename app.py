from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import quote

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import mysql.connector
    from mysql.connector import Error as MySQLError
    from mysql.connector import IntegrityError
except ImportError:  # pragma: no cover - handled at runtime
    mysql = None
    MySQLError = Exception
    IntegrityError = Exception


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_BANNER = (
    "https://images.unsplash.com/photo-1511578314322-379afb476865"
    "?auto=format&fit=crop&w=1200&q=80"
)

DB_CONFIG = {
    "host": os.getenv("DB_HOST", "127.0.0.1"),
    "port": int(os.getenv("DB_PORT", "3306")),
    "user": os.getenv("DB_USER", "root"),
    "password": os.getenv("DB_PASSWORD", ""),
    "database": os.getenv("DB_NAME", "eventhub"),
}

ROLE_HOME = {
    "user": "/UserDashboard/userdashboard.html",
    "organizer": "/Oragnizer/Organizerdashboard.html",
    "admin": "/Admindashboard/admindashboard.html",
}

ROLE_PREFIX = {
    "user": "UserDashboard/",
    "organizer": "Oragnizer/",
    "admin": "Admindashboard/",
}


app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", "eventhub-dev-secret")


def get_db_connection(include_database: bool = True):
    if mysql is None:
        raise RuntimeError(
            "mysql-connector-python is not installed. Run 'pip install -r requirements.txt'."
        )

    config = {
        "host": DB_CONFIG["host"],
        "port": DB_CONFIG["port"],
        "user": DB_CONFIG["user"],
        "password": DB_CONFIG["password"],
    }
    if include_database:
        config["database"] = DB_CONFIG["database"]

    return mysql.connector.connect(**config)


def fetch_all(query: str, params: tuple = (), dictionary: bool = True) -> list[dict]:
    connection = get_db_connection()
    try:
        with connection.cursor(dictionary=dictionary) as cursor:
            cursor.execute(query, params)
            rows = cursor.fetchall()
            return rows or []
    finally:
        connection.close()


def fetch_one(query: str, params: tuple = (), dictionary: bool = True):
    connection = get_db_connection()
    try:
        with connection.cursor(dictionary=dictionary) as cursor:
            cursor.execute(query, params)
            row = cursor.fetchone()
            cursor.fetchall()
            return row
    finally:
        connection.close()


def execute_query(query: str, params: tuple = ()) -> int:
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            lastrowid = cursor.lastrowid
        connection.commit()
        return lastrowid
    finally:
        connection.close()


def execute_many(statements: list[str]) -> None:
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
        connection.commit()
    finally:
        connection.close()


def ensure_column(table_name: str, column_name: str, definition: str) -> None:
    connection = get_db_connection()
    try:
        with connection.cursor(dictionary=True) as cursor:
            cursor.execute(f"SHOW COLUMNS FROM {table_name} LIKE %s", (column_name,))
            exists = cursor.fetchone()
            if exists is None:
                cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {definition}")
        connection.commit()
    finally:
        connection.close()


def initialize_database() -> None:
    connection = get_db_connection(include_database=False)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{DB_CONFIG['database']}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        connection.commit()
    finally:
        connection.close()

    execute_many(
        [
            """
            CREATE TABLE IF NOT EXISTS users (
                id INT AUTO_INCREMENT PRIMARY KEY,
                full_name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL UNIQUE,
                password_hash VARCHAR(255) NOT NULL,
                role ENUM('user', 'organizer', 'admin') NOT NULL,
                phone VARCHAR(30) NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS events (
                id INT AUTO_INCREMENT PRIMARY KEY,
                organizer_id INT NOT NULL,
                title VARCHAR(255) NOT NULL,
                category VARCHAR(100) NOT NULL,
                description TEXT NOT NULL,
                location VARCHAR(255) NOT NULL,
                event_date DATE NOT NULL,
                event_time TIME NOT NULL,
                ticket_price DECIMAL(10,2) NOT NULL DEFAULT 0,
                banner_url TEXT NULL,
                status ENUM('pending', 'approved', 'rejected') NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                CONSTRAINT fk_events_organizer FOREIGN KEY (organizer_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS bookings (
                id INT AUTO_INCREMENT PRIMARY KEY,
                user_id INT NOT NULL,
                event_id INT NOT NULL,
                attendee_name VARCHAR(255) NOT NULL,
                attendee_email VARCHAR(255) NOT NULL,
                phone VARCHAR(30) NOT NULL,
                status ENUM('confirmed', 'cancelled') NOT NULL DEFAULT 'confirmed',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY unique_booking (user_id, event_id),
                CONSTRAINT fk_bookings_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                CONSTRAINT fk_bookings_event FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
            )
            """,
        ]
    )

    ensure_column("users", "phone", "phone VARCHAR(30) NULL")

    admin = fetch_one("SELECT id FROM users WHERE email = %s", ("admin@eventhub.com",))
    if admin is None:
        execute_query(
            """
            INSERT INTO users (full_name, email, password_hash, role, phone)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                "EventHub Admin",
                "admin@eventhub.com",
                generate_password_hash("Admin@123"),
                "admin",
                "",
            ),
        )


def login_user(user: dict) -> None:
    session["user_id"] = user["id"]
    session["full_name"] = user["full_name"]
    session["email"] = user["email"]
    session["role"] = user["role"]


def refresh_session_user() -> None:
    if "user_id" not in session:
        return
    user = get_current_user()
    if user is None:
        session.clear()
        return
    login_user(user)


def get_current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    return fetch_one("SELECT * FROM users WHERE id = %s", (user_id,))


def role_can_access(filename: str) -> bool:
    role = session.get("role")

    for expected_role, prefix in ROLE_PREFIX.items():
        if filename.startswith(prefix):
            return role == expected_role

    return True


def file_exists(filename: str) -> bool:
    path = (BASE_DIR / filename).resolve()
    try:
        path.relative_to(BASE_DIR)
    except ValueError:
        return False

    return path.is_file()


def login_required(role: str | None = None):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if "user_id" not in session:
                flash("Please log in to continue.", "danger")
                return redirect(url_for("login"))
            if role is not None and session.get("role") != role:
                flash("You do not have permission to access that page.", "danger")
                return redirect(url_for("dashboard"))
            return view_func(*args, **kwargs)

        return wrapped

    return decorator


def get_user_stats(user_id: int) -> dict:
    stats = fetch_one(
        """
        SELECT
            COUNT(*) AS total_bookings,
            SUM(CASE WHEN e.event_date >= CURDATE() THEN 1 ELSE 0 END) AS upcoming_events,
            SUM(CASE WHEN e.event_date < CURDATE() THEN 1 ELSE 0 END) AS past_events
        FROM bookings b
        JOIN events e ON e.id = b.event_id
        WHERE b.user_id = %s AND b.status = 'confirmed'
        """,
        (user_id,),
    ) or {}
    return {
        "total_bookings": int(stats.get("total_bookings") or 0),
        "upcoming_events": int(stats.get("upcoming_events") or 0),
        "past_events": int(stats.get("past_events") or 0),
    }


def get_organizer_stats(organizer_id: int) -> dict:
    stats = fetch_one(
        """
        SELECT
            COUNT(DISTINCT e.id) AS total_events,
            SUM(CASE WHEN e.status = 'approved' AND e.event_date >= CURDATE() THEN 1 ELSE 0 END) AS active_events,
            COALESCE(SUM(CASE WHEN b.status = 'confirmed' THEN e.ticket_price ELSE 0 END), 0) AS revenue,
            COUNT(CASE WHEN b.status = 'confirmed' THEN 1 END) AS attendees
        FROM events e
        LEFT JOIN bookings b ON b.event_id = e.id
        WHERE e.organizer_id = %s
        """,
        (organizer_id,),
    ) or {}
    return {
        "total_events": int(stats.get("total_events") or 0),
        "active_events": int(stats.get("active_events") or 0),
        "revenue": float(stats.get("revenue") or 0),
        "attendees": int(stats.get("attendees") or 0),
    }


def get_admin_stats() -> dict:
    stats = fetch_one(
        """
        SELECT
            (SELECT COUNT(*) FROM users) AS total_users,
            (SELECT COUNT(*) FROM events WHERE status = 'approved' AND event_date >= CURDATE()) AS active_events,
            (SELECT COUNT(*) FROM bookings WHERE status = 'confirmed') AS total_bookings,
            (SELECT COUNT(*) FROM events WHERE status = 'pending') AS pending_events
        """
    ) or {}
    total_events = fetch_one("SELECT COUNT(*) AS count FROM events") or {"count": 0}
    total_events_count = int(total_events.get("count") or 0)
    approved = total_events_count - int(stats.get("pending_events") or 0)
    activity = round((approved / total_events_count) * 100, 1) if total_events_count else 0
    return {
        "total_users": int(stats.get("total_users") or 0),
        "active_events": int(stats.get("active_events") or 0),
        "total_bookings": int(stats.get("total_bookings") or 0),
        "pending_events": int(stats.get("pending_events") or 0),
        "system_activity": activity,
    }


@app.context_processor
def inject_session_data():
    return {
        "session_role": session.get("role"),
        "session_name": session.get("full_name"),
    }


def format_date_value(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y")
    if isinstance(value, date):
        return value.strftime("%d %b %Y")
    return str(value)


def format_time_value(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%I:%M %p")
    if isinstance(value, time):
        return value.strftime("%I:%M %p")
    if isinstance(value, timedelta):
        total_seconds = int(value.total_seconds())
        hours = (total_seconds // 3600) % 24
        minutes = (total_seconds % 3600) // 60
        suffix = "AM" if hours < 12 else "PM"
        display_hour = hours % 12 or 12
        return f"{display_hour:02d}:{minutes:02d} {suffix}"
    return str(value)


def format_datetime_value(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y %I:%M %p")
    return str(value)


def input_date_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return str(value)


def input_time_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%H:%M")
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, timedelta):
        total_seconds = int(value.total_seconds())
        hours = (total_seconds // 3600) % 24
        minutes = (total_seconds % 3600) // 60
        return f"{hours:02d}:{minutes:02d}"
    return str(value)[:5]


app.jinja_env.filters["format_date"] = format_date_value
app.jinja_env.filters["format_time"] = format_time_value
app.jinja_env.filters["format_datetime"] = format_datetime_value
app.jinja_env.filters["input_date"] = input_date_value
app.jinja_env.filters["input_time"] = input_time_value


@app.route("/")
def home():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        role = request.form.get("role", "").strip().lower()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if role not in {"user", "organizer", "admin"}:
            flash("Please select a valid role.", "danger")
            return render_template("login.html")
        if not email or not password:
            flash("Email and password are required.", "danger")
            return render_template("login.html")

        try:
            user = fetch_one(
                "SELECT * FROM users WHERE email = %s AND role = %s",
                (email, role),
            )
        except MySQLError:
            flash("Database connection failed. Check your XAMPP MySQL settings.", "danger")
            return render_template("login.html")

        if user is None or not check_password_hash(user["password_hash"], password):
            flash("Invalid email, password, or role.", "danger")
            return render_template("login.html")

        login_user(user)
        return redirect(request.args.get("next") or url_for("dashboard"))

    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        role = request.form.get("role", "").strip().lower()
        phone = request.form.get("phone", "").strip()

        if role not in {"user", "organizer"}:
            flash("Please select either User or Organizer.", "danger")
            return render_template("register.html")
        if not full_name or not email or not password or not confirm_password:
            flash("All fields are required.", "danger")
            return render_template("register.html")
        if password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template("register.html")

        try:
            execute_query(
                """
                INSERT INTO users (full_name, email, password_hash, role, phone)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (full_name, email, generate_password_hash(password), role, phone),
            )
        except IntegrityError:
            flash("An account with that email already exists.", "danger")
            return render_template("register.html")
        except MySQLError:
            flash("Database connection failed. Check your XAMPP MySQL settings.", "danger")
            return render_template("register.html")

        flash("Registration successful. Please log in.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


@app.route("/dashboard")
@login_required()
def dashboard():
    return redirect(ROLE_HOME[session["role"]])


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


@app.route("/UserDashboard/userdashboard.html")
@login_required("user")
def user_dashboard():
    user = get_current_user()
    stats = get_user_stats(user["id"])
    featured_events = fetch_all(
        """
        SELECT e.*, u.full_name AS organizer_name
        FROM events e
        JOIN users u ON u.id = e.organizer_id
        WHERE e.status = 'approved'
        ORDER BY e.event_date ASC, e.event_time ASC
        LIMIT 6
        """
    )
    return render_template(
        "user/dashboard.html",
        user=user,
        stats=stats,
        featured_events=featured_events,
    )


@app.route("/UserDashboard/browse_event.html")
@login_required("user")
def user_browse_events():
    search = request.args.get("q", "").strip()
    query = """
        SELECT e.*, u.full_name AS organizer_name
        FROM events e
        JOIN users u ON u.id = e.organizer_id
        WHERE e.status = 'approved'
    """
    params: list = []
    if search:
        like = f"%{search}%"
        query += """
            AND (
                e.title LIKE %s OR
                e.location LIKE %s OR
                e.category LIKE %s
            )
        """
        params.extend([like, like, like])
    query += " ORDER BY e.event_date ASC, e.event_time ASC"
    events = fetch_all(query, tuple(params))
    return render_template("user/browse_events.html", events=events, search=search)


@app.route("/UserDashboard/event_register.html", methods=["GET", "POST"])
@login_required("user")
def user_event_register():
    user = get_current_user()
    selected_event_id = request.args.get("event", type=int)
    available_events = fetch_all(
        """
        SELECT id, title, event_date, location
        FROM events
        WHERE status = 'approved'
        ORDER BY event_date ASC, event_time ASC
        """
    )

    if request.method == "POST":
        event_id = request.form.get("event_id", type=int)
        attendee_name = request.form.get("attendee_name", "").strip()
        attendee_email = request.form.get("attendee_email", "").strip().lower()
        phone = request.form.get("phone", "").strip()

        if not event_id or not attendee_name or not attendee_email or not phone:
            flash("Please fill in every field.", "danger")
        else:
            event = fetch_one(
                "SELECT * FROM events WHERE id = %s AND status = 'approved'",
                (event_id,),
            )
            if event is None:
                flash("That event is not available for booking.", "danger")
            else:
                try:
                    execute_query(
                        """
                        INSERT INTO bookings (user_id, event_id, attendee_name, attendee_email, phone)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (user["id"], event_id, attendee_name, attendee_email, phone),
                    )
                    execute_query(
                        "UPDATE users SET phone = %s WHERE id = %s",
                        (phone, user["id"]),
                    )
                    refresh_session_user()
                    flash("Event booked successfully.", "success")
                    return redirect(url_for("user_bookings"))
                except IntegrityError:
                    flash("You have already booked this event.", "danger")

    return render_template(
        "user/register_event.html",
        user=user,
        events=available_events,
        selected_event_id=selected_event_id,
    )


@app.route("/UserDashboard/mybooking.html")
@app.route("/UserDashboard/Regiesterevent.html")
@login_required("user")
def user_bookings():
    bookings = fetch_all(
        """
        SELECT
            b.*,
            e.title,
            e.category,
            e.location,
            e.event_date,
            e.event_time,
            e.ticket_price,
            e.banner_url,
            u.full_name AS organizer_name
        FROM bookings b
        JOIN events e ON e.id = b.event_id
        JOIN users u ON u.id = e.organizer_id
        WHERE b.user_id = %s
        ORDER BY e.event_date ASC, e.event_time ASC
        """,
        (session["user_id"],),
    )
    return render_template("user/bookings.html", bookings=bookings)


@app.route("/UserDashboard/viewprofile.html")
@login_required("user")
def user_profile():
    user = get_current_user()
    stats = get_user_stats(user["id"])
    return render_template("user/profile.html", user=user, stats=stats)


@app.route("/UserDashboard/EditProfile.html", methods=["GET", "POST"])
@login_required("user")
def user_edit_profile():
    return handle_profile_update("user", "user/edit_profile.html")


@app.route("/UserDashboard/logout.html")
def user_logout_redirect():
    return redirect(url_for("logout"))


@app.route("/UserDashboard/event_detail1.html")
@app.route("/UserDashboard/event_detail2.html")
@app.route("/UserDashboard/event_detail3.html")
def user_detail_redirect():
    return redirect(url_for("user_browse_events"))


@app.route("/Oragnizer/Organizerdashboard.html")
@login_required("organizer")
def organizer_dashboard():
    user = get_current_user()
    stats = get_organizer_stats(user["id"])
    active_events = fetch_all(
        """
        SELECT
            e.*,
            COUNT(b.id) AS attendee_count
        FROM events e
        LEFT JOIN bookings b ON b.event_id = e.id AND b.status = 'confirmed'
        WHERE e.organizer_id = %s
        GROUP BY e.id
        ORDER BY e.event_date ASC, e.event_time ASC
        LIMIT 6
        """,
        (user["id"],),
    )
    return render_template(
        "organizer/dashboard.html",
        user=user,
        stats=stats,
        active_events=active_events,
    )


@app.route("/Oragnizer/Create_event.html", methods=["GET", "POST"])
@login_required("organizer")
def organizer_create_event():
    user = get_current_user()
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        category = request.form.get("category", "").strip()
        event_date = request.form.get("event_date", "").strip()
        event_time = request.form.get("event_time", "").strip()
        location = request.form.get("location", "").strip()
        ticket_price = request.form.get("ticket_price", "").strip() or "0"
        banner_url = request.form.get("banner_url", "").strip() or DEFAULT_BANNER
        description = request.form.get("description", "").strip()

        if not all([title, category, event_date, event_time, location, description]):
            flash("Please complete every required event field.", "danger")
        else:
            execute_query(
                """
                INSERT INTO events (
                    organizer_id, title, category, description, location,
                    event_date, event_time, ticket_price, banner_url, status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')
                """,
                (
                    user["id"],
                    title,
                    category,
                    description,
                    location,
                    event_date,
                    event_time,
                    ticket_price,
                    banner_url,
                ),
            )
            flash("Event created and sent for admin approval.", "success")
            return redirect(url_for("organizer_my_events"))

    return render_template("organizer/event_form.html", mode="create", event=None)


@app.route("/Oragnizer/myevent.html")
@login_required("organizer")
def organizer_my_events():
    events = fetch_all(
        """
        SELECT
            e.*,
            COUNT(b.id) AS attendee_count
        FROM events e
        LEFT JOIN bookings b ON b.event_id = e.id AND b.status = 'confirmed'
        WHERE e.organizer_id = %s
        GROUP BY e.id
        ORDER BY e.created_at DESC
        """,
        (session["user_id"],),
    )
    return render_template("organizer/my_events.html", events=events)


@app.route("/Oragnizer/edit_event.html", methods=["GET", "POST"])
@login_required("organizer")
def organizer_edit_event():
    event_id = request.args.get("event", type=int)
    if not event_id:
        flash("Select an event to edit.", "danger")
        return redirect(url_for("organizer_my_events"))

    event = fetch_one(
        "SELECT * FROM events WHERE id = %s AND organizer_id = %s",
        (event_id, session["user_id"]),
    )
    if event is None:
        flash("Event not found.", "danger")
        return redirect(url_for("organizer_my_events"))

    if request.method == "POST":
        title = request.form.get("title", "").strip()
        category = request.form.get("category", "").strip()
        event_date = request.form.get("event_date", "").strip()
        event_time = request.form.get("event_time", "").strip()
        location = request.form.get("location", "").strip()
        ticket_price = request.form.get("ticket_price", "").strip() or "0"
        banner_url = request.form.get("banner_url", "").strip() or DEFAULT_BANNER
        description = request.form.get("description", "").strip()

        if not all([title, category, event_date, event_time, location, description]):
            flash("Please complete every required event field.", "danger")
        else:
            execute_query(
                """
                UPDATE events
                SET title = %s,
                    category = %s,
                    description = %s,
                    location = %s,
                    event_date = %s,
                    event_time = %s,
                    ticket_price = %s,
                    banner_url = %s,
                    status = 'pending'
                WHERE id = %s AND organizer_id = %s
                """,
                (
                    title,
                    category,
                    description,
                    location,
                    event_date,
                    event_time,
                    ticket_price,
                    banner_url,
                    event_id,
                    session["user_id"],
                ),
            )
            flash("Event updated and sent back for approval.", "success")
            return redirect(url_for("organizer_my_events"))

    return render_template("organizer/event_form.html", mode="edit", event=event)


@app.route("/Oragnizer/delete_event/<int:event_id>", methods=["POST"])
@login_required("organizer")
def organizer_delete_event(event_id: int):
    execute_query(
        "DELETE FROM events WHERE id = %s AND organizer_id = %s",
        (event_id, session["user_id"]),
    )
    flash("Event deleted.", "success")
    return redirect(url_for("organizer_my_events"))


@app.route("/Oragnizer/ViewAnalytic.html")
@login_required("organizer")
def organizer_analytics():
    stats = get_organizer_stats(session["user_id"])
    performance = fetch_all(
        """
        SELECT
            e.title,
            e.status,
            e.ticket_price,
            COUNT(b.id) AS attendees,
            COALESCE(COUNT(b.id) * e.ticket_price, 0) AS revenue
        FROM events e
        LEFT JOIN bookings b ON b.event_id = e.id AND b.status = 'confirmed'
        WHERE e.organizer_id = %s
        GROUP BY e.id
        ORDER BY attendees DESC, e.event_date ASC
        LIMIT 10
        """,
        (session["user_id"],),
    )
    return render_template("organizer/analytics.html", stats=stats, performance=performance)


@app.route("/Oragnizer/EditProfile.html", methods=["GET", "POST"])
@login_required("organizer")
def organizer_edit_profile():
    return handle_profile_update("organizer", "organizer/edit_profile.html")


@app.route("/Admindashboard/admindashboard.html")
@login_required("admin")
def admin_dashboard():
    stats = get_admin_stats()
    pending_events = fetch_all(
        """
        SELECT e.*, u.full_name AS organizer_name
        FROM events e
        JOIN users u ON u.id = e.organizer_id
        WHERE e.status = 'pending'
        ORDER BY e.created_at DESC
        LIMIT 5
        """
    )
    recent_users = fetch_all(
        """
        SELECT id, full_name, email, role, created_at
        FROM users
        ORDER BY created_at DESC
        LIMIT 5
        """
    )
    return render_template(
        "admin/dashboard.html",
        stats=stats,
        pending_events=pending_events,
        recent_users=recent_users,
    )


@app.route("/Admindashboard/users.html")
@login_required("admin")
def admin_users():
    users = fetch_all(
        """
        SELECT
            u.id,
            u.full_name,
            u.email,
            u.role,
            u.phone,
            u.created_at,
            COUNT(b.id) AS booking_count
        FROM users u
        LEFT JOIN bookings b ON b.user_id = u.id AND b.status = 'confirmed'
        GROUP BY u.id
        ORDER BY u.created_at DESC
        """
    )
    return render_template("admin/users.html", users=users)


@app.route("/Admindashboard/events.html")
@login_required("admin")
def admin_events():
    events = fetch_all(
        """
        SELECT
            e.*,
            u.full_name AS organizer_name,
            COUNT(b.id) AS attendee_count
        FROM events e
        JOIN users u ON u.id = e.organizer_id
        LEFT JOIN bookings b ON b.event_id = e.id AND b.status = 'confirmed'
        GROUP BY e.id
        ORDER BY e.created_at DESC
        """
    )
    return render_template("admin/events.html", events=events)


@app.route("/Admindashboard/approve_events.html")
@login_required("admin")
def admin_approve_events():
    pending_events = fetch_all(
        """
        SELECT e.*, u.full_name AS organizer_name
        FROM events e
        JOIN users u ON u.id = e.organizer_id
        WHERE e.status = 'pending'
        ORDER BY e.created_at DESC
        """
    )
    return render_template("admin/approve_events.html", pending_events=pending_events)


@app.route("/Admindashboard/manage_account.html", methods=["GET", "POST"])
@login_required("admin")
def admin_manage_account():
    return handle_profile_update("admin", "admin/manage_account.html")


@app.route("/Admindashboard/logout.html")
def admin_logout_redirect():
    return redirect(url_for("logout"))


@app.route("/admin/events/<int:event_id>/<action>", methods=["POST"])
@login_required("admin")
def admin_event_action(event_id: int, action: str):
    if action not in {"approve", "reject"}:
        abort(404)
    status = "approved" if action == "approve" else "rejected"
    execute_query("UPDATE events SET status = %s WHERE id = %s", (status, event_id))
    flash(f"Event {status}.", "success")
    return redirect(url_for("admin_approve_events"))


def handle_profile_update(role: str, template_name: str):
    user = get_current_user()
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")

        if not full_name or not email:
            flash("Name and email are required.", "danger")
            return render_template(template_name, user=user)

        try:
            existing = fetch_one(
                "SELECT id FROM users WHERE email = %s AND id <> %s",
                (email, user["id"]),
            )
            if existing:
                flash("That email address is already in use.", "danger")
                return render_template(template_name, user=user)

            if password:
                execute_query(
                    """
                    UPDATE users
                    SET full_name = %s, email = %s, phone = %s, password_hash = %s
                    WHERE id = %s
                    """,
                    (full_name, email, phone, generate_password_hash(password), user["id"]),
                )
            else:
                execute_query(
                    """
                    UPDATE users
                    SET full_name = %s, email = %s, phone = %s
                    WHERE id = %s
                    """,
                    (full_name, email, phone, user["id"]),
                )
        except MySQLError:
            flash("Could not update the profile right now.", "danger")
            return render_template(template_name, user=user)

        refresh_session_user()
        flash("Profile updated successfully.", "success")
        return redirect(ROLE_HOME[role])

    return render_template(template_name, user=user)


@app.route("/<path:filename>")
def serve_project_file(filename: str):
    if filename in {"Login.html", "login.html"}:
        return redirect(url_for("login"))
    if filename in {"Register.html", "register.html"}:
        return redirect(url_for("register"))
    if filename in {"Oragnizer/create_event.html", "Oragnizer/create_event.HTML"}:
        return redirect(url_for("organizer_create_event"))

    if not file_exists(filename):
        abort(404)

    if not role_can_access(filename):
        flash("Please log in with the correct role to access that page.", "danger")
        next_url = quote("/" + filename, safe="/")
        return redirect(f"{url_for('login')}?next={next_url}")

    return send_from_directory(BASE_DIR, filename)


try:
    initialize_database()
except Exception as exc:  # pragma: no cover - startup safeguard
    print(f"Database initialization warning: {exc}")


if __name__ == "__main__":
    app.run(debug=True)
