"""Shared validation, security, CSRF, and image upload utilities."""

import os
import re
import secrets
import uuid
from datetime import datetime, timezone
from functools import wraps

from flask import abort, current_app, jsonify, redirect, request, session, url_for
from PIL import Image

from database import get_db_connection

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
INDIAN_PHONE_REGEX = re.compile(r"^\+91\d{10}$")
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MB

COVER_THEMES = [
    "burgundy",
    "forest",
    "navy",
    "ochre",
    "walnut",
    "slate",
    "plum",
    "sage",
    "sienna",
    "teal",
    "charcoal",
]


def utc_now_iso():
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def validate_indian_phone(raw_phone):
    """Validate Indian phone format +91XXXXXXXXXX strictly.
    Returns (is_valid: bool, normalized_or_error: str).
    """
    phone = (raw_phone or "").strip()
    if not phone:
        return False, "Phone number is required in +91XXXXXXXXXX format."
    if not INDIAN_PHONE_REGEX.match(phone):
        return (
            False,
            "Enter a valid Indian phone number in +91XXXXXXXXXX format (country code +91 followed by exactly 10 digits).",
        )
    digits = phone[3:]
    if digits == "0000000000":
        return False, "Please enter a valid 10-digit Indian mobile number after +91."
    return True, phone


def get_csrf_token():
    """Return or create the per-session CSRF token."""
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)
    return session["_csrf_token"]


def verify_csrf_request():
    """Validate CSRF token on state-changing requests."""
    if current_app.config.get("WTF_CSRF_DISABLED"):
        return True
    expected = session.get("_csrf_token")
    if not expected:
        return False
    provided = (
        request.headers.get("X-CSRFToken")
        or request.form.get("csrf_token")
        or (request.get_json(silent=True) or {}).get("csrf_token")
    )
    return bool(provided) and secrets.compare_digest(str(expected), str(provided))


def save_uploaded_cover(file_storage):
    """Validate and save an uploaded book/exchange cover image locally.
    Returns (relative_static_path_or_none, error_message_or_none).
    """
    if not file_storage or not file_storage.filename:
        return None, None

    filename = file_storage.filename.strip()
    _, ext = os.path.splitext(filename.lower())
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return None, "Cover image must be a JPG, JPEG, PNG, or WEBP file."

    # Check size safely
    stream = file_storage.stream
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    if size > MAX_UPLOAD_BYTES:
        return None, "Cover image must be 2 MB or smaller."
    if size == 0:
        return None, "Uploaded image file is empty."

    # Verify actual image bytes with Pillow
    try:
        img = Image.open(stream)
        img.verify()
        stream.seek(0)
    except Exception:
        return None, "Uploaded file is not a valid image."

    upload_dir = os.path.join(current_app.root_path, "static", "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    safe_name = f"cover_{uuid.uuid4().hex[:12]}{ext}"
    dest_path = os.path.join(upload_dir, safe_name)
    file_storage.save(dest_path)
    return f"uploads/{safe_name}", None


def get_db():
    """Open a connection to the configured SQLite database."""
    return get_db_connection(current_app.config["DATABASE"])


def get_current_user():
    """Return currently authenticated active user dictionary or None."""
    user_id = session.get("user_id")
    if not user_id:
        return None
    conn = get_db()
    row = conn.execute(
        """
        SELECT id, full_name, email, neighborhood, phone, role, is_active, created_at
        FROM users WHERE id = ?
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    if not row or not row["is_active"]:
        session.pop("user_id", None)
        return None
    return dict(row)


def login_required(fn):
    """Require an active authenticated user (user or librarian)."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Please log in to perform this action."}), 401
            return redirect(url_for("login_page", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


def librarian_required(fn):
    """Require an active authenticated librarian account."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Librarian authentication required."}), 401
            return redirect(url_for("librarian.login"))
        if user.get("role") != "librarian":
            if request.path.startswith("/api/"):
                return jsonify({"error": "Access denied. Librarian role required."}), 403
            abort(403)
        return fn(*args, **kwargs)

    return wrapper


def log_activity(conn, actor_user, action, target_type="", target_id=None, details=""):
    """Insert an audit entry into activity_logs using an existing connection."""
    conn.execute(
        """
        INSERT INTO activity_logs (actor_user_id, actor_name, action, target_type, target_id, details, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            actor_user["id"] if actor_user else None,
            actor_user["full_name"] if actor_user else "System",
            action,
            target_type,
            target_id,
            details,
            utc_now_iso(),
        ),
    )


def create_notification(conn, user_id, title, body, link=""):
    """Create a user notification inside an existing transaction."""
    if not user_id:
        return
    conn.execute(
        """
        INSERT INTO notifications (user_id, title, body, link, is_read, created_at)
        VALUES (?, ?, ?, ?, 0, ?)
        """,
        (user_id, title, body, link, utc_now_iso()),
    )


def get_active_categories(conn):
    """Return active category names ordered alphabetically (core & custom)."""
    rows = conn.execute(
        "SELECT id, name, is_active FROM categories WHERE is_active = 1 ORDER BY name ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def parse_iso_date(value):
    """Parse an ISO timestamp safely for overdue comparisons."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None
