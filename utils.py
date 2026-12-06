"""Shared validation, security, CSRF, rate limiting, branch authorization, and image upload utilities."""

import os
import re
import secrets
import threading
import time
import uuid
from collections import defaultdict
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


def validate_isbn(raw_isbn):
    """Validate ISBN-10 or ISBN-13 with checksum verification.
    Empty ISBN is permitted when optional; non-empty must be valid ISBN-10 or ISBN-13.
    Returns (is_valid: bool, normalized_isbn: str, error_message: str).
    """
    raw = (raw_isbn or "").strip()
    if not raw:
        return True, "", ""
    cleaned = re.sub(r"[\s\-]", "", raw).upper()
    if len(cleaned) == 10:
        if not re.match(r"^\d{9}[\dX]$", cleaned):
            return False, cleaned, "ISBN-10 must contain 9 digits followed by a digit or X."
        total = 0
        for idx, ch in enumerate(cleaned):
            val = 10 if ch == "X" else int(ch)
            total += (10 - idx) * val
        if total % 11 != 0:
            return False, cleaned, "Invalid ISBN-10 checksum."
        return True, cleaned, ""
    if len(cleaned) == 13:
        if not re.match(r"^\d{13}$", cleaned):
            return False, cleaned, "ISBN-13 must contain exactly 13 digits."
        total = 0
        for idx, ch in enumerate(cleaned[:12]):
            weight = 1 if idx % 2 == 0 else 3
            total += int(ch) * weight
        check_digit = (10 - (total % 10)) % 10
        if check_digit != int(cleaned[12]):
            return False, cleaned, "Invalid ISBN-13 checksum."
        return True, cleaned, ""
    return False, cleaned, "ISBN must be 10 or 13 characters (excluding hyphens)."


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding window rate limiter for sensitive endpoints."""

    def __init__(self):
        self._hits = defaultdict(list)
        self._lock = threading.Lock()

    def is_allowed(self, key, limit=15, window_seconds=60):
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            entries = [ts for ts in self._hits[key] if ts > cutoff]
            if len(entries) >= limit:
                self._hits[key] = entries
                return False
            entries.append(now)
            self._hits[key] = entries
            return True

    def reset(self):
        with self._lock:
            self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()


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

    stream = file_storage.stream
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    if size > MAX_UPLOAD_BYTES:
        return None, "Cover image must be 2 MB or smaller."
    if size == 0:
        return None, "Uploaded image file is empty."

    try:
        img = Image.open(stream)
        img.verify()
        stream.seek(0)
        # Re-verify dimensions to reject decompression bombs
        img2 = Image.open(stream)
        img2.load()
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
        SELECT id, full_name, email, neighborhood, phone, role, is_active,
               preferred_library_id, is_super_admin, created_at, updated_at
        FROM users WHERE id = ?
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    if not row or not row["is_active"]:
        session.pop("user_id", None)
        return None
    return dict(row)


def get_librarian_branch_ids(conn, user):
    """Return None if librarian is head/super-admin (all branches), else list of assigned library IDs."""
    if not user or user.get("role") != "librarian":
        return []
    if user.get("is_super_admin"):
        return None
    rows = conn.execute(
        "SELECT library_id FROM librarian_branches WHERE user_id = ? ORDER BY is_primary DESC, library_id ASC",
        (user["id"],),
    ).fetchall()
    return [r["library_id"] for r in rows]


def librarian_can_access_branch(conn, user, library_id):
    """Return True if librarian is authorized for the given library branch."""
    if not user or user.get("role") != "librarian":
        return False
    if user.get("is_super_admin"):
        return True
    if not library_id:
        return False
    branch_ids = get_librarian_branch_ids(conn, user)
    return int(library_id) in (branch_ids or [])


def get_library_policies(conn):
    """Fetch typed borrowing and reservation policy values from library_settings."""
    rows = conn.execute("SELECT key, value FROM library_settings").fetchall()
    raw = {r["key"]: r["value"] for r in rows}

    def _int_val(key, default, minimum=1, maximum=365):
        try:
            val = int(raw.get(key, default))
            return max(minimum, min(val, maximum))
        except (TypeError, ValueError):
            return default

    return {
        "library_name": raw.get("library_name", "Digital Public Library and Book Exchange System"),
        "loan_period_days": _int_val("loan_period_days", 14, 1, 90),
        "max_reservations_per_user": _int_val("max_reservations_per_user", 5, 1, 50),
        "max_active_loans_per_user": _int_val("max_active_loans_per_user", 5, 1, 50),
        "reservation_expiry_days": _int_val("reservation_expiry_days", 3, 1, 30),
        "max_renewals": _int_val("max_renewals", 2, 0, 10),
        "exchange_meeting_note": raw.get("exchange_meeting_note", "Neighborhood Commons"),
    }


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
    """Create a persistent user notification inside an existing transaction."""
    if not user_id:
        return
    conn.execute(
        """
        INSERT INTO notifications (user_id, title, body, message, link, is_read, created_at)
        VALUES (?, ?, ?, ?, ?, 0, ?)
        """,
        (user_id, title, body, body, link, utc_now_iso()),
    )


def get_active_categories(conn):
    """Return active category dictionaries ordered alphabetically."""
    rows = conn.execute(
        "SELECT id, name, description, is_active FROM categories WHERE is_active = 1 ORDER BY name ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def parse_iso_date(value):
    """Parse an ISO timestamp safely as timezone-aware UTC datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def format_readable_date(value):
    """Format an ISO timestamp into a clean readable local/UTC display string."""
    dt = parse_iso_date(value)
    if not dt:
        return value or "N/A"
    return dt.astimezone().strftime("%b %d, %Y")
