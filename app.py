"""Flask application for the Digital Public Library and Book Exchange System."""

import os
from datetime import datetime, timezone
from flask import (
    Flask,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from dotenv import load_dotenv

load_dotenv()

from database import CANONICAL_AVAILABILITIES, DB_PATH, init_db
from librarian_routes import librarian_bp
from search.search_service import search_books
from services.borrowing_service import (
    BorrowingError,
    cancel_reservation,
    expire_stale_reservations,
    renew_borrowing,
    reserve_book_copy,
)
from services.inventory_service import (
    add_book_copies,
    get_all_libraries,
    get_book_branch_availability,
    get_book_copies_map,
    get_library_by_id,
)
from utils import (
    COVER_THEMES,
    EMAIL_REGEX,
    create_notification,
    get_active_categories,
    get_csrf_token,
    get_current_user,
    get_db,
    get_library_policies,
    log_activity,
    login_required,
    parse_iso_date,
    rate_limiter,
    save_uploaded_cover,
    utc_now_iso,
    validate_indian_phone,
    verify_csrf_request,
)


def create_app(test_config=None):
    """Application factory for creating and configuring the Flask app."""
    app = Flask(__name__)

    app.config["APP_ENV"] = os.environ.get("APP_ENV", "development").strip().lower()
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")
    app.config["DATABASE"] = os.environ.get("DATABASE_PATH") or DB_PATH
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = (
        os.environ.get("SESSION_COOKIE_SECURE", "false").strip().lower() in ("1", "true", "yes")
    )

    if test_config:
        app.config.update(test_config)

    secret_key = app.config.get("SECRET_KEY")
    if app.config["APP_ENV"] == "production" and (
        not isinstance(secret_key, str) or not secret_key.strip()
    ):
        raise RuntimeError(
            "SECRET_KEY must be configured before starting the application in production."
        )

    init_db(app.config["DATABASE"])
    app.register_blueprint(librarian_bp)

    def _check_rate_limit(bucket, limit=15, window=60):
        if app.config.get("TESTING") and not app.config.get("RATE_LIMIT_IN_TESTS"):
            return True
        if app.config.get("RATE_LIMIT_DISABLED"):
            return True
        ip = request.remote_addr or "local"
        return rate_limiter.is_allowed(f"{bucket}:{ip}", limit=limit, window_seconds=window)

    def get_visitor_token():
        """Ensure every browser session has a stable token for guest reservations."""
        if "visitor_token" not in session:
            import uuid

            session["visitor_token"] = f"guest-{uuid.uuid4().hex[:12]}"
        return session["visitor_token"]

    def get_actor_identifier():
        """Return the reservation owner key and display name for current user or guest."""
        user = get_current_user()
        if user:
            return f"user:{user['id']}", user["full_name"]
        return get_visitor_token(), "Community Reader"

    def serialize_book(row, actor_id, branch_list=None, metadata=None):
        """Convert a database book row into a JSON-safe dictionary with branch & metadata fields."""
        book = dict(row)
        if metadata:
            for k in ("genres", "subgenres", "themes", "tropes", "settings", "character_traits"):
                book[k] = metadata.get(k, book.get(k, ""))
        branches = branch_list if branch_list is not None else []
        total_copies = sum(b.get("total_copies") or 0 for b in branches)
        available_copies = sum(b.get("available_copies") or 0 for b in branches)

        book["branch_availability"] = branches
        book["total_copies"] = total_copies
        book["available_copies"] = available_copies
        book["is_reserved_by_me"] = (
            book["availability"] == "Reserved" and book.get("reserved_by") == actor_id
        )
        book["can_reserve"] = (available_copies > 0) or (book["availability"] == "Available")
        book["tags_list"] = [t.strip() for t in (book.get("tags") or "").split(",") if t.strip()]
        return book

    def serialize_public_exchange(row, current_uid=None, req_by_me=None):
        """Serialize an exchange offer WITHOUT exposing private phone/contact details."""
        item = dict(row)
        item.pop("contact_phone", None)
        item.pop("contact_info", None)
        item["is_owner"] = bool(current_uid and item.get("owner_user_id") == current_uid)
        item["my_request"] = req_by_me
        item["can_request"] = (
            item["status"] in ("Open", "Requested")
            and not item["is_owner"]
            and (req_by_me is None or req_by_me["status"] in ("Declined", "Cancelled"))
        )
        return item

    @app.before_request
    def enforce_csrf():
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not verify_csrf_request():
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Invalid or missing CSRF security token. Please refresh the page."}), 403
                abort(403)

    @app.context_processor
    def inject_globals():
        """Make current user, CSRF token, categories, libraries, and notifications available to templates."""
        user = get_current_user()
        conn = get_db()
        cats = [c["name"] for c in get_active_categories(conn)]
        libs = get_all_libraries(conn, active_only=True)
        unread_count = 0
        if user:
            unread_count = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
                (user["id"],),
            ).fetchone()[0]
        conn.close()
        return {
            "current_user": user,
            "csrf_token": get_csrf_token(),
            "active_categories": cats,
            "active_libraries": libs,
            "canonical_availabilities": CANONICAL_AVAILABILITIES,
            "unread_notifications_count": unread_count,
            "current_year": datetime.now().year,
        }

    # ------------------------------------------------------------------
    # Error Handlers
    # ------------------------------------------------------------------

    def _error_response(code, title, message):
        if request.path.startswith("/api/"):
            return jsonify({"error": message, "status": code}), code
        return render_template("error.html", code=code, title=title, message=message), code

    @app.errorhandler(400)
    def handle_400(err):
        return _error_response(400, "Bad Request", "The submitted request could not be processed.")

    @app.errorhandler(403)
    def handle_403(err):
        return _error_response(403, "Access Denied", "You do not have permission to view or perform this action.")

    @app.errorhandler(404)
    def handle_404(err):
        return _error_response(404, "Page Not Found", "The requested catalog record or page could not be found.")

    @app.errorhandler(413)
    def handle_413(err):
        return _error_response(413, "File Too Large", "Uploaded file exceeds the maximum allowed size limit (4 MB).")

    @app.errorhandler(429)
    def handle_429(err):
        return _error_response(429, "Too Many Requests", "Too many attempts. Please wait a moment before trying again.")

    @app.errorhandler(500)
    def handle_500(err):
        return _error_response(500, "Server Error", "An unexpected internal error occurred. Please try again.")

    # ------------------------------------------------------------------
    # Public & Reader Page Routes
    # ------------------------------------------------------------------

    @app.route("/")
    def index():
        actor_id, _ = get_actor_identifier()
        conn = get_db()
        expire_stale_reservations(conn)
        conn.commit()
        rows = conn.execute(
            """
            SELECT b.*, bm.genres, bm.subgenres, bm.themes, bm.tropes, bm.settings, bm.character_traits
            FROM books b
            LEFT JOIN book_metadata bm ON bm.book_id = b.id
            WHERE b.is_archived = 0
            ORDER BY b.id ASC
            """
        ).fetchall()
        copies_map = get_book_copies_map(conn, [r["id"] for r in rows])
        conn.close()
        books = [serialize_book(r, actor_id, copies_map.get(r["id"], [])) for r in rows]
        browse_books = [b for b in books if b["shelf_section"] == "browse"]
        reserve_books = [b for b in books if b["shelf_section"] == "reserve_exchange"]
        categories = sorted({b["category"] for b in books})
        return render_template(
            "index.html",
            books=books,
            browse_books=browse_books,
            reserve_books=reserve_books,
            categories=categories,
        )

    @app.route("/books")
    def books_page():
        actor_id, _ = get_actor_identifier()
        query = request.args.get("q", "").strip()
        category = request.args.get("category", "").strip()
        availability = request.args.get("availability", "").strip()
        library_id = request.args.get("library_id", "").strip()
        language = request.args.get("language", "").strip()

        conn = get_db()
        expire_stale_reservations(conn)
        conn.commit()
        rows = conn.execute(
            """
            SELECT b.*, bm.genres, bm.subgenres, bm.themes, bm.tropes, bm.settings, bm.character_traits
            FROM books b
            LEFT JOIN book_metadata bm ON bm.book_id = b.id
            WHERE b.is_archived = 0
            ORDER BY b.id ASC
            """
        ).fetchall()
        copies_map = get_book_copies_map(conn, [r["id"] for r in rows])
        active_cats = [c["name"] for c in get_active_categories(conn)]
        libraries = get_all_libraries(conn, active_only=True)
        conn.close()

        all_books = [serialize_book(r, actor_id, copies_map.get(r["id"], [])) for r in rows]
        all_categories = sorted(set(active_cats) | {b["category"] for b in all_books})
        languages = sorted({b.get("language") or "English" for b in all_books})

        return render_template(
            "books.html",
            books=all_books,
            categories=all_categories,
            libraries=libraries,
            languages=languages,
            initial_query=query,
            initial_category=category,
            initial_availability=availability,
            initial_library_id=library_id,
            initial_language=language,
        )

    @app.route("/books/<int:book_id>")
    def book_detail_page(book_id):
        actor_id, _ = get_actor_identifier()
        user = get_current_user()
        conn = get_db()
        expire_stale_reservations(conn)
        conn.commit()
        row = conn.execute(
            """
            SELECT b.*, bm.genres, bm.subgenres, bm.themes, bm.tropes, bm.settings, bm.character_traits
            FROM books b
            LEFT JOIN book_metadata bm ON bm.book_id = b.id
            WHERE b.id = ? AND b.is_archived = 0
            """,
            (book_id,),
        ).fetchone()
        if not row:
            conn.close()
            abort(404)

        branch_availability = get_book_branch_availability(conn, book_id)
        copies = [
            dict(c)
            for c in conn.execute(
                """
                SELECT bc.*, l.name AS library_name
                FROM book_copies bc
                JOIN libraries l ON l.id = bc.library_id
                WHERE bc.book_id = ? AND l.is_active = 1
                ORDER BY l.id ASC, bc.id ASC
                """,
                (book_id,),
            ).fetchall()
        ]

        my_reservation = None
        if user:
            my_res = conn.execute(
                """
                SELECT r.*, l.name AS library_name, bc.accession_number
                FROM reservations r
                JOIN libraries l ON l.id = r.library_id
                JOIN book_copies bc ON bc.id = r.book_copy_id
                WHERE r.book_id = ? AND r.user_id = ? AND r.reservation_status = 'Active'
                ORDER BY r.id DESC LIMIT 1
                """,
                (book_id, user["id"]),
            ).fetchone()
            my_reservation = dict(my_res) if my_res else None
        else:
            my_res = conn.execute(
                """
                SELECT r.*, l.name AS library_name, bc.accession_number
                FROM reservations r
                JOIN libraries l ON l.id = r.library_id
                JOIN book_copies bc ON bc.id = r.book_copy_id
                WHERE r.book_id = ? AND r.borrower_key = ? AND r.reservation_status = 'Active'
                ORDER BY r.id DESC LIMIT 1
                """,
                (book_id, actor_id),
            ).fetchone()
            my_reservation = dict(my_res) if my_res else None

        conn.close()
        book = serialize_book(row, actor_id, branch_availability)
        return render_template(
            "book_detail.html",
            book=book,
            branch_availability=branch_availability,
            copies=copies,
            my_reservation=my_reservation,
        )

    @app.route("/libraries")
    def libraries_page():
        conn = get_db()
        libraries = get_all_libraries(conn, active_only=True)
        conn.close()
        return render_template("libraries.html", libraries=libraries)

    @app.route("/libraries/<int:library_id>")
    def library_detail_page(library_id):
        actor_id, _ = get_actor_identifier()
        conn = get_db()
        library = get_library_by_id(conn, library_id)
        if not library or not library["is_active"]:
            conn.close()
            abort(404)

        rows = conn.execute(
            """
            SELECT b.*,
                   COUNT(bc.id) AS branch_total_copies,
                   SUM(CASE WHEN bc.copy_status = 'Available' THEN 1 ELSE 0 END) AS branch_available_copies,
                   SUM(CASE WHEN bc.copy_status = 'Reserved' THEN 1 ELSE 0 END) AS branch_reserved_copies,
                   SUM(CASE WHEN bc.copy_status = 'Borrowed / Checked Out' THEN 1 ELSE 0 END) AS branch_borrowed_copies
            FROM books b
            JOIN book_copies bc ON bc.book_id = b.id
            WHERE bc.library_id = ? AND b.is_archived = 0
            GROUP BY b.id
            ORDER BY b.title ASC
            """,
            (library_id,),
        ).fetchall()
        conn.close()
        branch_books = [dict(r) for r in rows]
        return render_template(
            "library_detail.html",
            library=library,
            branch_books=branch_books,
            actor_id=actor_id,
        )

    @app.route("/donate")
    def donate_page():
        conn = get_db()
        donations = conn.execute(
            """
            SELECT d.*, l.name AS library_name
            FROM donations d
            LEFT JOIN libraries l ON l.id = d.library_id
            ORDER BY d.id DESC LIMIT 25
            """
        ).fetchall()
        conn.close()
        return render_template(
            "donate.html",
            donations=[dict(d) for d in donations],
        )

    @app.route("/exchange")
    def exchange_page():
        user = get_current_user()
        uid = user["id"] if user else None
        conn = get_db()
        rows = conn.execute(
            """
            SELECT e.*,
                   (SELECT COUNT(*) FROM exchange_requests er WHERE er.exchange_id = e.id AND er.status = 'Pending') AS pending_requests_count
            FROM exchanges e
            ORDER BY e.id DESC
            """
        ).fetchall()

        my_requests_map = {}
        if uid:
            my_reqs = conn.execute(
                """
                SELECT * FROM exchange_requests
                WHERE requester_user_id = ?
                ORDER BY id DESC
                """,
                (uid,),
            ).fetchall()
            for mr in my_reqs:
                if mr["exchange_id"] not in my_requests_map:
                    my_requests_map[mr["exchange_id"]] = {
                        "id": mr["id"],
                        "status": mr["status"],
                        "offered_return_title": mr["offered_return_title"],
                    }
        conn.close()

        active_exchanges = []
        completed_exchanges = []
        for r in rows:
            ex = serialize_public_exchange(r, uid, my_requests_map.get(r["id"]))
            if ex["status"] in ("Open", "Requested", "Accepted"):
                active_exchanges.append(ex)
            elif ex["status"] == "Completed":
                completed_exchanges.append(ex)

        return render_template(
            "exchange.html",
            active_exchanges=active_exchanges,
            completed_exchanges=completed_exchanges,
        )

    @app.route("/exchange/request/<int:req_id>")
    @login_required
    def exchange_thread_page(req_id):
        """Private exchange request management & conversation thread."""
        user = get_current_user()
        conn = get_db()
        req_row = conn.execute(
            "SELECT * FROM exchange_requests WHERE id = ?", (req_id,)
        ).fetchone()
        if not req_row:
            conn.close()
            abort(404)

        offer_row = conn.execute(
            "SELECT * FROM exchanges WHERE id = ?", (req_row["exchange_id"],)
        ).fetchone()
        if not offer_row:
            conn.close()
            abort(404)

        is_owner = offer_row["owner_user_id"] == user["id"]
        is_requester = req_row["requester_user_id"] == user["id"]
        if not (is_owner or is_requester):
            conn.close()
            abort(403)

        messages = [
            dict(m)
            for m in conn.execute(
                "SELECT * FROM exchange_messages WHERE exchange_request_id = ? ORDER BY id ASC",
                (req_id,),
            ).fetchall()
        ]
        conn.close()

        req_dict = dict(req_row)
        offer_dict = dict(offer_row)
        contacts_unlocked = req_dict["status"] in ("Accepted", "Completed")
        if not contacts_unlocked:
            if not is_owner:
                offer_dict["contact_phone"] = None
            if not is_requester:
                req_dict["requester_phone"] = None

        return render_template(
            "exchange_thread.html",
            exchange_request=req_dict,
            offer=offer_dict,
            messages=messages,
            is_owner=is_owner,
            is_requester=is_requester,
            contacts_unlocked=contacts_unlocked,
        )

    @app.route("/about")
    def about_page():
        conn = get_db()
        stats = {
            "total_books": conn.execute("SELECT COUNT(*) FROM books WHERE is_archived = 0").fetchone()[0],
            "total_copies": conn.execute("SELECT COUNT(*) FROM book_copies").fetchone()[0],
            "available_books": conn.execute(
                "SELECT COUNT(*) FROM book_copies WHERE copy_status = 'Available'"
            ).fetchone()[0],
            "total_libraries": conn.execute("SELECT COUNT(*) FROM libraries WHERE is_active = 1").fetchone()[0],
            "total_donations": conn.execute("SELECT COUNT(*) FROM donations").fetchone()[0],
            "total_exchanges": conn.execute("SELECT COUNT(*) FROM exchanges WHERE status = 'Completed'").fetchone()[0],
        }
        conn.close()
        return render_template("about.html", stats=stats)

    @app.route("/contact")
    def contact_page():
        conn = get_db()
        libraries = get_all_libraries(conn, active_only=True)
        conn.close()
        return render_template("contact.html", libraries=libraries)

    @app.route("/login")
    def login_page():
        user = get_current_user()
        if user:
            if user.get("role") == "librarian":
                return redirect(url_for("librarian.dashboard"))
            return redirect(url_for("account_page"))
        return render_template("login.html")

    @app.route("/signup")
    def signup_page():
        if get_current_user():
            return redirect(url_for("account_page"))
        return render_template("signup.html")

    @app.route("/account")
    def account_page():
        user = get_current_user()
        actor_id, _ = get_actor_identifier()
        conn = get_db()
        expire_stale_reservations(conn)
        conn.commit()
        policies = get_library_policies(conn)
        now_dt = datetime.now(timezone.utc)

        if user:
            active_res_rows = conn.execute(
                """
                SELECT r.*, b.title, b.author, b.category, b.cover_theme, b.cover_image,
                       l.name AS library_name, bc.accession_number
                FROM reservations r
                JOIN books b ON b.id = r.book_id
                JOIN libraries l ON l.id = r.library_id
                JOIN book_copies bc ON bc.id = r.book_copy_id
                WHERE (r.user_id = ? OR r.borrower_key = ?) AND r.reservation_status = 'Active'
                ORDER BY r.reserved_at DESC
                """,
                (user["id"], actor_id),
            ).fetchall()
        else:
            active_res_rows = conn.execute(
                """
                SELECT r.*, b.title, b.author, b.category, b.cover_theme, b.cover_image,
                       l.name AS library_name, bc.accession_number
                FROM reservations r
                JOIN books b ON b.id = r.book_id
                JOIN libraries l ON l.id = r.library_id
                JOIN book_copies bc ON bc.id = r.book_copy_id
                WHERE r.borrower_key = ? AND r.reservation_status = 'Active'
                ORDER BY r.reserved_at DESC
                """,
                (actor_id,),
            ).fetchall()

        active_reservations = [dict(r) for r in active_res_rows]
        reserved_book_ids = {r["book_id"] for r in active_reservations}
        if reserved_book_ids:
            placeholders = ",".join("?" for _ in reserved_book_ids)
            reserved_rows = conn.execute(
                f"SELECT * FROM books WHERE is_archived = 0 AND id IN ({placeholders}) ORDER BY id DESC",
                tuple(reserved_book_ids),
            ).fetchall()
        else:
            reserved_rows = conn.execute(
                "SELECT * FROM books WHERE is_archived = 0 AND availability = 'Reserved' AND reserved_by = ? ORDER BY reserved_at DESC",
                (actor_id,),
            ).fetchall()

        currently_borrowed = []
        borrowing_history = []
        my_offers = []
        requests_received = []
        requests_sent = []
        conversations = []
        completed_exchanges = []
        my_donations = []
        notifications = []

        if user:
            uid = user["id"]
            borrowed_rows = conn.execute(
                """
                SELECT br.*, b.title AS book_title, b.author AS book_author,
                       l.name AS library_name, bc.accession_number
                FROM borrowings br
                JOIN books b ON b.id = br.book_id
                LEFT JOIN libraries l ON l.id = br.library_id
                LEFT JOIN book_copies bc ON bc.id = br.book_copy_id
                WHERE br.user_id = ? AND br.status = 'Checked Out'
                ORDER BY br.due_date ASC
                """,
                (uid,),
            ).fetchall()
            for r in borrowed_rows:
                item = dict(r)
                due_dt = parse_iso_date(item["due_date"])
                item["is_overdue"] = bool(due_dt and due_dt < now_dt)
                item["can_renew"] = (
                    not item["is_overdue"] and (item.get("renewal_count") or 0) < policies["max_renewals"]
                )
                currently_borrowed.append(item)

            borrowing_history = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT br.*, b.title AS book_title, b.author AS book_author,
                           l.name AS library_name, bc.accession_number
                    FROM borrowings br
                    JOIN books b ON b.id = br.book_id
                    LEFT JOIN libraries l ON l.id = br.library_id
                    LEFT JOIN book_copies bc ON bc.id = br.book_copy_id
                    WHERE br.user_id = ? AND br.status != 'Reserved'
                    ORDER BY br.id DESC LIMIT 30
                    """,
                    (uid,),
                ).fetchall()
            ]

            my_offers = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT e.*,
                           (SELECT COUNT(*) FROM exchange_requests er WHERE er.exchange_id = e.id AND er.status = 'Pending') AS pending_count
                    FROM exchanges e
                    WHERE e.owner_user_id = ? AND e.status != 'Completed'
                    ORDER BY e.id DESC
                    """,
                    (uid,),
                ).fetchall()
            ]

            requests_received = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT er.*, e.offered_title, e.desired_book, e.status AS offer_status
                    FROM exchange_requests er
                    JOIN exchanges e ON e.id = er.exchange_id
                    WHERE e.owner_user_id = ?
                    ORDER BY er.id DESC
                    """,
                    (uid,),
                ).fetchall()
            ]
            for rr in requests_received:
                if rr["status"] not in ("Accepted", "Completed"):
                    rr["requester_phone"] = None

            requests_sent = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT er.*, e.offered_title, e.author AS offered_author, e.owner_name, e.status AS offer_status, e.preferred_location
                    FROM exchange_requests er
                    JOIN exchanges e ON e.id = er.exchange_id
                    WHERE er.requester_user_id = ?
                    ORDER BY er.id DESC
                    """,
                    (uid,),
                ).fetchall()
            ]

            conversations = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT er.id AS request_id, er.status AS request_status, er.offered_return_title,
                           er.requester_name, e.offered_title, e.owner_name, e.owner_user_id,
                           (SELECT m.message_text FROM exchange_messages m WHERE m.exchange_request_id = er.id ORDER BY m.id DESC LIMIT 1) AS last_message,
                           (SELECT m.created_at FROM exchange_messages m WHERE m.exchange_request_id = er.id ORDER BY m.id DESC LIMIT 1) AS last_message_at
                    FROM exchange_requests er
                    JOIN exchanges e ON e.id = er.exchange_id
                    WHERE e.owner_user_id = ? OR er.requester_user_id = ?
                    ORDER BY er.updated_at DESC
                    """,
                    (uid, uid),
                ).fetchall()
            ]

            completed_exchanges = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT DISTINCT e.*, er.id AS request_id, er.offered_return_title, er.requester_name
                    FROM exchanges e
                    LEFT JOIN exchange_requests er ON er.exchange_id = e.id AND er.status = 'Completed'
                    WHERE e.status = 'Completed' AND (e.owner_user_id = ? OR er.requester_user_id = ?)
                    ORDER BY e.updated_at DESC
                    """,
                    (uid, uid),
                ).fetchall()
            ]

            my_donations = [
                dict(d)
                for d in conn.execute(
                    """
                    SELECT * FROM donations
                    WHERE user_id = ? OR LOWER(donor_name) = LOWER(?)
                    ORDER BY id DESC LIMIT 15
                    """,
                    (uid, user["full_name"]),
                ).fetchall()
            ]

            notifications = [
                dict(n)
                for n in conn.execute(
                    "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 20",
                    (uid,),
                ).fetchall()
            ]
        else:
            my_donations = [
                dict(d)
                for d in conn.execute("SELECT * FROM donations ORDER BY id DESC LIMIT 5").fetchall()
            ]

        libraries = get_all_libraries(conn, active_only=True)
        conn.close()
        return render_template(
            "account.html",
            user=user,
            libraries=libraries,
            policies=policies,
            active_reservations=active_reservations,
            reserved_books=[serialize_book(r, actor_id) for r in reserved_rows],
            currently_borrowed=currently_borrowed,
            borrowing_history=borrowing_history,
            my_offers=my_offers,
            requests_received=requests_received,
            requests_sent=requests_sent,
            conversations=conversations,
            completed_exchanges=completed_exchanges,
            my_donations=my_donations,
            notifications=notifications,
        )

    # ------------------------------------------------------------------
    # Search, Multi-Library, Book & Reservation APIs
    # ------------------------------------------------------------------

    @app.route("/api/search", methods=["GET"])
    def api_search():
        actor_id, _ = get_actor_identifier()
        q = request.args.get("q", "").strip()
        filters = {
            "category": request.args.get("category", "").strip(),
            "genre": request.args.get("genre", "").strip(),
            "author": request.args.get("author", "").strip(),
            "language": request.args.get("language", "").strip(),
            "availability": request.args.get("availability", "").strip(),
            "library_id": request.args.get("library_id", "").strip(),
            "themes": request.args.get("themes", "").strip(),
            "tags": request.args.get("tags", "").strip(),
        }
        semantic_mode = request.args.get("semantic", "auto").strip().lower()
        page = request.args.get("page", 1, type=int) or 1
        per_page = request.args.get("per_page", 50, type=int) or 50

        conn = get_db()
        expire_stale_reservations(conn)
        conn.commit()
        result = search_books(
            conn,
            query=q,
            filters=filters,
            actor_id=actor_id,
            semantic_mode=semantic_mode,
            page=page,
            per_page=per_page,
        )
        conn.close()
        return jsonify(result)

    @app.route("/api/libraries", methods=["GET"])
    def api_list_libraries():
        conn = get_db()
        libs = get_all_libraries(conn, active_only=True)
        conn.close()
        return jsonify({"libraries": libs, "count": len(libs)})

    @app.route("/api/libraries/<int:library_id>", methods=["GET"])
    def api_get_library(library_id):
        conn = get_db()
        lib = get_library_by_id(conn, library_id)
        if not lib or not lib["is_active"]:
            conn.close()
            return jsonify({"error": "Library branch not found."}), 404
        copies = conn.execute(
            """
            SELECT b.id AS book_id, b.title, b.author, b.category, b.isbn,
                   COUNT(bc.id) AS total_copies,
                   SUM(CASE WHEN bc.copy_status = 'Available' THEN 1 ELSE 0 END) AS available_copies
            FROM books b
            JOIN book_copies bc ON bc.book_id = b.id
            WHERE bc.library_id = ? AND b.is_archived = 0
            GROUP BY b.id
            ORDER BY b.title ASC
            """,
            (library_id,),
        ).fetchall()
        conn.close()
        return jsonify({"library": lib, "inventory": [dict(c) for c in copies]})

    @app.route("/api/books", methods=["GET"])
    def api_list_books():
        actor_id, _ = get_actor_identifier()
        q = request.args.get("q", "").strip()
        filters = {
            "category": request.args.get("category", "").strip(),
            "genre": request.args.get("genre", "").strip(),
            "author": request.args.get("author", "").strip(),
            "language": request.args.get("language", "").strip(),
            "availability": request.args.get("availability", "").strip(),
            "library_id": request.args.get("library_id", "").strip(),
            "shelf": request.args.get("shelf", "").strip(),
            "themes": request.args.get("themes", "").strip(),
            "tags": request.args.get("tags", "").strip(),
        }
        page = request.args.get("page", 1, type=int) or 1
        per_page = request.args.get("per_page", 100, type=int) or 100

        conn = get_db()
        expire_stale_reservations(conn)
        conn.commit()
        res = search_books(
            conn,
            query=q,
            filters=filters,
            actor_id=actor_id,
            semantic_mode="false",
            page=page,
            per_page=per_page,
        )
        conn.close()
        return jsonify({"books": res["books"], "count": res["count"], "page": res["page"], "total_pages": res["total_pages"]})

    @app.route("/api/books/<int:book_id>", methods=["GET"])
    def api_get_book(book_id):
        actor_id, _ = get_actor_identifier()
        conn = get_db()
        expire_stale_reservations(conn)
        conn.commit()
        row = conn.execute(
            """
            SELECT b.*, bm.genres, bm.subgenres, bm.themes, bm.tropes, bm.settings, bm.character_traits
            FROM books b
            LEFT JOIN book_metadata bm ON bm.book_id = b.id
            WHERE b.id = ? AND b.is_archived = 0
            """,
            (book_id,),
        ).fetchone()
        if not row:
            conn.close()
            return jsonify({"error": "Book not found."}), 404
        branches = get_book_branch_availability(conn, book_id)
        conn.close()
        return jsonify({"book": serialize_book(row, actor_id, branches)})

    @app.route("/api/books/<int:book_id>/reserve", methods=["POST"])
    def api_reserve_book(book_id):
        user = get_current_user()
        actor_id, default_name = get_actor_identifier()
        data = request.get_json(silent=True) or {}
        reader_name = (data.get("reader_name") or default_name).strip()
        library_id = data.get("library_id")
        book_copy_id = data.get("book_copy_id")

        if library_id is not None and library_id != "":
            try:
                library_id = int(library_id)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid library branch identifier."}), 400
        else:
            library_id = None

        if book_copy_id is not None and book_copy_id != "":
            try:
                book_copy_id = int(book_copy_id)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid book copy identifier."}), 400
        else:
            book_copy_id = None

        if len(reader_name) < 2:
            return jsonify({"error": "Please enter your name (at least 2 characters) to confirm the reservation."}), 400

        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            info = reserve_book_copy(
                conn,
                book_id=book_id,
                user=user,
                actor_id=actor_id,
                reader_name=reader_name,
                library_id=library_id,
                book_copy_id=book_copy_id,
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            branches = get_book_branch_availability(conn, book_id)
        except BorrowingError as err:
            conn.rollback()
            conn.close()
            return jsonify({"error": err.message}), err.status_code
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not complete reservation due to a conflict. Please try again."}), 409
        conn.close()

        return jsonify(
            {
                "message": f'"{updated["title"]}" ({info["accession_number"]}) has been reserved at {info["library_name"]} for {reader_name}.',
                "reservation": info,
                "book": serialize_book(updated, actor_id, branches),
            }
        )

    @app.route("/api/books/<int:book_id>/cancel", methods=["POST"])
    def api_cancel_reservation(book_id):
        user = get_current_user()
        actor_id, _ = get_actor_identifier()
        data = request.get_json(silent=True) or {}
        reservation_id = data.get("reservation_id")
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cancel_reservation(
                conn,
                book_id=book_id,
                reservation_id=reservation_id,
                user=user,
                actor_id=actor_id,
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            branches = get_book_branch_availability(conn, book_id)
        except BorrowingError as err:
            conn.rollback()
            conn.close()
            return jsonify({"error": err.message}), err.status_code
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not cancel reservation."}), 500
        conn.close()

        return jsonify(
            {
                "message": f'Reservation for "{updated["title"]}" has been cancelled.',
                "book": serialize_book(updated, actor_id, branches),
            }
        )

    @app.route("/api/reservations/<int:reservation_id>/cancel", methods=["POST"])
    def api_cancel_specific_reservation(reservation_id):
        user = get_current_user()
        actor_id, _ = get_actor_identifier()
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            res_info = cancel_reservation(
                conn, reservation_id=reservation_id, user=user, actor_id=actor_id
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM books WHERE id = ?", (res_info["book_id"],)).fetchone()
            branches = get_book_branch_availability(conn, res_info["book_id"])
        except BorrowingError as err:
            conn.rollback()
            conn.close()
            return jsonify({"error": err.message}), err.status_code
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not cancel reservation."}), 500
        conn.close()
        return jsonify(
            {
                "message": f'Reservation for "{res_info["title"]}" has been cancelled.',
                "book": serialize_book(updated, actor_id, branches) if updated else None,
            }
        )

    @app.route("/api/borrowings/<int:borrowing_id>/renew", methods=["POST"])
    @login_required
    def api_renew_borrowing(borrowing_id):
        user = get_current_user()
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            res = renew_borrowing(conn, borrowing_id, user, is_librarian=(user.get("role") == "librarian"))
            conn.commit()
        except BorrowingError as err:
            conn.rollback()
            conn.close()
            return jsonify({"error": err.message}), err.status_code
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not renew loan."}), 500
        conn.close()
        return jsonify(
            {
                "message": f'Loan renewed! New due date: {res["new_due_date"][:10]}.',
                "due_date": res["new_due_date"],
                "renewal_count": res["renewal_count"],
            }
        )

    # ------------------------------------------------------------------
    # Donate & Exchange APIs
    # ------------------------------------------------------------------

    @app.route("/api/donations", methods=["GET", "POST"])
    def api_donations():
        conn = get_db()
        if request.method == "GET":
            rows = conn.execute("SELECT * FROM donations ORDER BY id DESC LIMIT 30").fetchall()
            conn.close()
            return jsonify({"donations": [dict(r) for r in rows]})

        user = get_current_user()
        data = request.get_json(silent=True) or {}
        book_title = (data.get("book_title") or "").strip()
        author = (data.get("author") or "").strip()
        category = (data.get("category") or "").strip()
        book_condition = (data.get("book_condition") or "").strip()
        donor_name = (data.get("donor_name") or "").strip()
        contact_info = (data.get("contact_info") or "").strip()
        additional_description = (data.get("additional_description") or "").strip()
        library_id = data.get("library_id")

        errors = {}
        if len(book_title) < 2:
            errors["book_title"] = "Please enter the book title."
        if len(author) < 2:
            errors["author"] = "Please enter the author name."
        if not category:
            errors["category"] = "Please select or enter a category."
        if not book_condition:
            errors["book_condition"] = "Please select the book condition."
        if len(donor_name) < 2:
            errors["donor_name"] = "Please enter the donor's name."
        if len(contact_info) < 4:
            errors["contact_info"] = "Please provide an email or phone number."

        if errors:
            conn.close()
            return jsonify({"error": "Please fix the highlighted fields.", "fields": errors}), 400

        if library_id:
            try:
                library_id = int(library_id)
            except (TypeError, ValueError):
                library_id = None
        if not library_id:
            default_lib = conn.execute("SELECT id FROM libraries WHERE is_active = 1 ORDER BY id ASC LIMIT 1").fetchone()
            library_id = default_lib["id"] if default_lib else None

        now = utc_now_iso()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO donations (
                book_title, author, category, book_condition,
                donor_name, contact_info, additional_description, user_id, library_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                book_title,
                author,
                category,
                book_condition,
                donor_name,
                contact_info,
                additional_description,
                user["id"] if user else None,
                library_id,
                now,
            ),
        )
        donation_id = cur.lastrowid

        theme = COVER_THEMES[donation_id % len(COVER_THEMES)]
        desc_text = (
            additional_description
            if additional_description
            else f"Generously donated to the community shelf by {donor_name} in {book_condition.lower()} condition."
        )
        cat_row = conn.execute("SELECT id FROM categories WHERE LOWER(name) = LOWER(?)", (category,)).fetchone()
        cur.execute(
            """
            INSERT INTO books (
                title, author, category, category_id, description, shelf_section,
                availability, cover_theme, edition_year, publication_year, language,
                is_archived, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'browse', 'Available', ?, 'Community Donation', 'Community Donation', 'English', 0, ?, ?)
            """,
            (book_title, author, category, cat_row["id"] if cat_row else None, desc_text, theme, now, now),
        )
        new_book_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO book_metadata (book_id, genres, themes, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (new_book_id, category, "community donation", now),
        )
        if library_id:
            add_book_copies(
                conn,
                user,
                new_book_id,
                library_id,
                quantity=1,
                condition=book_condition if book_condition in ("Like New", "Good", "Fair", "Vintage / Worn") else "Good",
                copy_status="Available",
                notes=f"Donated by {donor_name}",
            )
        log_activity(conn, user, "donate_book", "donation", donation_id, f'Donated "{book_title}" by {author}')
        conn.commit()

        actor_id, _ = get_actor_identifier()
        new_book = conn.execute("SELECT * FROM books WHERE id = ?", (new_book_id,)).fetchone()
        branches = get_book_branch_availability(conn, new_book_id)
        new_donation = conn.execute("SELECT * FROM donations WHERE id = ?", (donation_id,)).fetchone()
        conn.close()

        return (
            jsonify(
                {
                    "message": f'Thank you, {donor_name}! "{book_title}" has been recorded and added to the community shelf.',
                    "donation": dict(new_donation),
                    "book": serialize_book(new_book, actor_id, branches),
                }
            ),
            201,
        )

    @app.route("/api/exchanges", methods=["GET", "POST"])
    def api_exchanges():
        user = get_current_user()
        conn = get_db()
        if request.method == "GET":
            rows = conn.execute("SELECT * FROM exchanges ORDER BY id DESC LIMIT 40").fetchall()
            uid = user["id"] if user else None
            exchanges_list = [serialize_public_exchange(r, uid) for r in rows]
            conn.close()
            return jsonify({"exchanges": exchanges_list})

        if not user:
            conn.close()
            return jsonify({"error": "Please log in to post a book exchange offer."}), 401

        if request.content_type and "multipart/form-data" in request.content_type:
            form = request.form
            cover_file = request.files.get("cover_image")
        else:
            form = request.get_json(silent=True) or {}
            cover_file = None

        offered_title = (form.get("offered_title") or "").strip()
        author = (form.get("author") or "").strip()
        category = (form.get("category") or "").strip()
        book_condition = (form.get("book_condition") or "").strip()
        description = (form.get("description") or "").strip()
        desired_book = (form.get("desired_book") or "").strip()
        preferred_location = (form.get("preferred_location") or "").strip()
        raw_phone = (form.get("contact_phone") or form.get("contact_info") or "").strip()
        additional_info = (form.get("additional_info") or "").strip()

        errors = {}
        if len(offered_title) < 2:
            errors["offered_title"] = "Please enter the book title you want to exchange."
        if len(author) < 2:
            errors["author"] = "Please enter the author name."
        if not category:
            errors["category"] = "Please choose a category."
        if not book_condition:
            errors["book_condition"] = "Please select the book condition."
        if len(description) < 8:
            errors["description"] = "Please provide a short book description (at least 8 characters)."
        if len(desired_book) < 2:
            errors["desired_book"] = "Please enter what you would like in exchange."
        if len(preferred_location) < 3:
            errors["preferred_location"] = "Please specify a preferred exchange location."

        phone_ok, phone_msg = validate_indian_phone(raw_phone)
        if not phone_ok:
            errors["contact_phone"] = phone_msg

        cover_path, upload_err = save_uploaded_cover(cover_file)
        if upload_err:
            errors["cover_image"] = upload_err

        if errors:
            conn.close()
            return jsonify({"error": "Please fix the highlighted fields.", "fields": errors}), 400

        now = utc_now_iso()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.cursor()
            theme = COVER_THEMES[(cur.execute("SELECT COUNT(*) FROM exchanges").fetchone()[0] + 3) % len(COVER_THEMES)]

            cur.execute(
                """
                INSERT INTO books (
                    title, author, category, description, shelf_section,
                    availability, cover_theme, cover_image, edition_year,
                    publication_year, language, is_archived, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'reserve_exchange', 'Exchange Pending', ?, ?, 'Community Exchange', 'Community Exchange', 'English', 0, ?, ?)
                """,
                (
                    offered_title,
                    author,
                    category,
                    f"{description} Seeking in exchange: {desired_book}.",
                    theme,
                    cover_path or "",
                    now,
                    now,
                ),
            )
            new_book_id = cur.lastrowid

            cur.execute(
                """
                INSERT INTO exchanges (
                    offered_title, author, category, book_condition, desired_book,
                    contact_info, owner_user_id, owner_name, description, cover_image,
                    preferred_location, contact_phone, additional_info, book_id,
                    status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'Private upon acceptance', ?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?, ?)
                """,
                (
                    offered_title,
                    author,
                    category,
                    book_condition,
                    desired_book,
                    user["id"],
                    user["full_name"],
                    description,
                    cover_path or "",
                    preferred_location,
                    phone_msg,
                    additional_info,
                    new_book_id,
                    now,
                    now,
                ),
            )
            exchange_id = cur.lastrowid
            log_activity(conn, user, "post_exchange", "exchange", exchange_id, f'Posted exchange offer "{offered_title}"')
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not save exchange offer."}), 500

        actor_id, _ = get_actor_identifier()
        new_exchange = conn.execute("SELECT * FROM exchanges WHERE id = ?", (exchange_id,)).fetchone()
        new_book = conn.execute("SELECT * FROM books WHERE id = ?", (new_book_id,)).fetchone()
        conn.close()

        return (
            jsonify(
                {
                    "message": f'Your exchange offer for "{offered_title}" is now Open on the exchange board.',
                    "exchange": serialize_public_exchange(new_exchange, user["id"]),
                    "book": serialize_book(new_book, actor_id),
                }
            ),
            201,
        )

    @app.route("/api/exchanges/<int:exchange_id>/request", methods=["POST"])
    @login_required
    def api_request_exchange(exchange_id):
        user = get_current_user()
        data = request.get_json(silent=True) or {}

        return_title = (data.get("offered_return_title") or "").strip()
        return_author = (data.get("offered_return_author") or "").strip()
        return_condition = (data.get("offered_return_condition") or "").strip()
        return_desc = (data.get("offered_return_description") or "").strip()
        raw_phone = (data.get("requester_phone") or "").strip()
        message_text = (data.get("message") or "").strip()

        errors = {}
        if len(return_title) < 2:
            errors["offered_return_title"] = "Please enter the title of the book you are offering."
        if len(return_author) < 2:
            errors["offered_return_author"] = "Please enter the author of your book."
        if not return_condition:
            errors["offered_return_condition"] = "Please select your book's condition."
        phone_ok, phone_msg = validate_indian_phone(raw_phone)
        if not phone_ok:
            errors["requester_phone"] = phone_msg
        if len(message_text) < 5:
            errors["message"] = "Please write a short message to the book owner."

        if errors:
            return jsonify({"error": "Please fix the highlighted fields.", "fields": errors}), 400

        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            offer = conn.execute("SELECT * FROM exchanges WHERE id = ?", (exchange_id,)).fetchone()
            if not offer:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Exchange offer not found."}), 404

            if offer["status"] not in ("Open", "Requested"):
                conn.rollback()
                conn.close()
                return jsonify({"error": f'This offer is currently {offer["status"]} and cannot accept new requests.'}), 409

            if offer["owner_user_id"] == user["id"]:
                conn.rollback()
                conn.close()
                return jsonify({"error": "You cannot request your own exchange offer."}), 400

            duplicate = conn.execute(
                """
                SELECT id, status FROM exchange_requests
                WHERE exchange_id = ? AND requester_user_id = ? AND status IN ('Pending', 'Accepted', 'Completed')
                """,
                (exchange_id, user["id"]),
            ).fetchone()
            if duplicate:
                conn.rollback()
                conn.close()
                return jsonify({"error": "You have already submitted an active request for this exchange offer."}), 409

            now = utc_now_iso()
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO exchange_requests (
                    exchange_id, requester_user_id, requester_name,
                    offered_return_title, offered_return_author, offered_return_condition,
                    offered_return_description, requester_phone, message,
                    status, owner_confirmed, requester_confirmed, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', 0, 0, ?, ?)
                """,
                (
                    exchange_id,
                    user["id"],
                    user["full_name"],
                    return_title,
                    return_author,
                    return_condition,
                    return_desc,
                    phone_msg,
                    message_text,
                    now,
                    now,
                ),
            )
            req_id = cur.lastrowid

            cur.execute(
                """
                INSERT INTO exchange_messages (exchange_request_id, sender_user_id, sender_name, message_text, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (req_id, user["id"], user["full_name"], message_text, now),
            )

            if offer["status"] == "Open":
                cur.execute(
                    "UPDATE exchanges SET status = 'Requested', updated_at = ? WHERE id = ?",
                    (now, exchange_id),
                )

            create_notification(
                conn,
                offer["owner_user_id"],
                "New Exchange Request",
                f'{user["full_name"]} offered "{return_title}" for your "{offer["offered_title"]}".',
                f"/exchange/request/{req_id}",
            )
            log_activity(conn, user, "request_exchange", "exchange_request", req_id, f'Requested exchange #{exchange_id}')
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not submit exchange request."}), 500
        conn.close()

        return (
            jsonify(
                {
                    "message": f'Exchange request sent to {offer["owner_name"]}! You can message them while they review your offer.',
                    "request_id": req_id,
                    "thread_url": url_for("exchange_thread_page", req_id=req_id),
                }
            ),
            201,
        )

    @app.route("/api/exchanges/<int:exchange_id>/cancel", methods=["POST"])
    @login_required
    def api_cancel_exchange_offer(exchange_id):
        user = get_current_user()
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            offer = conn.execute("SELECT * FROM exchanges WHERE id = ?", (exchange_id,)).fetchone()
            if not offer:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Exchange offer not found."}), 404
            if offer["owner_user_id"] != user["id"]:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Only the offer owner can withdraw this listing."}), 403
            if offer["status"] in ("Completed", "Cancelled"):
                conn.rollback()
                conn.close()
                return jsonify({"error": f'This offer is already {offer["status"]}.'}), 400

            now = utc_now_iso()
            conn.execute(
                "UPDATE exchanges SET status = 'Cancelled', updated_at = ? WHERE id = ?",
                (now, exchange_id),
            )
            pending_reqs = conn.execute(
                "SELECT id, requester_user_id FROM exchange_requests WHERE exchange_id = ? AND status IN ('Pending', 'Accepted')",
                (exchange_id,),
            ).fetchall()
            conn.execute(
                "UPDATE exchange_requests SET status = 'Declined', updated_at = ? WHERE exchange_id = ? AND status IN ('Pending', 'Accepted')",
                (now, exchange_id),
            )
            if offer["book_id"]:
                conn.execute(
                    "UPDATE books SET is_archived = 1, updated_at = ? WHERE id = ?",
                    (now, offer["book_id"]),
                )
            for pr in pending_reqs:
                create_notification(
                    conn,
                    pr["requester_user_id"],
                    "Exchange Offer Withdrawn",
                    f'The owner withdrew the exchange offer for "{offer["offered_title"]}".',
                    "/exchange",
                )
            log_activity(conn, user, "cancel_exchange_offer", "exchange", exchange_id, f'Cancelled offer "{offer["offered_title"]}"')
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not cancel exchange offer."}), 500
        conn.close()
        return jsonify({"message": f'Exchange offer "{offer["offered_title"]}" has been cancelled.'})

    @app.route("/api/exchanges/<int:exchange_id>/report", methods=["POST"])
    @login_required
    def api_report_exchange(exchange_id):
        user = get_current_user()
        data = request.get_json(silent=True) or {}
        reason = (data.get("reason") or "Reported by community reader for librarian review").strip()
        conn = get_db()
        offer = conn.execute("SELECT id, offered_title FROM exchanges WHERE id = ?", (exchange_id,)).fetchone()
        if not offer:
            conn.close()
            return jsonify({"error": "Exchange listing not found."}), 404
        conn.execute(
            "UPDATE exchanges SET is_reported = 1, report_reason = ?, updated_at = ? WHERE id = ?",
            (reason, utc_now_iso(), exchange_id),
        )
        log_activity(conn, user, "report_exchange", "exchange", exchange_id, reason)
        conn.commit()
        conn.close()
        return jsonify({"message": "Listing flagged for librarian review. Thank you for keeping the community safe."})

    # ------------------------------------------------------------------
    # Exchange Request Actions & Private Messaging
    # ------------------------------------------------------------------

    @app.route("/api/exchange-requests/<int:req_id>/accept", methods=["POST"])
    @login_required
    def api_accept_exchange_request(req_id):
        user = get_current_user()
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            req_row = conn.execute("SELECT * FROM exchange_requests WHERE id = ?", (req_id,)).fetchone()
            if not req_row:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Exchange request not found."}), 404
            offer = conn.execute("SELECT * FROM exchanges WHERE id = ?", (req_row["exchange_id"],)).fetchone()
            if not offer or offer["owner_user_id"] != user["id"]:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Only the offer owner can accept requests."}), 403
            if req_row["status"] != "Pending" or offer["status"] not in ("Open", "Requested"):
                conn.rollback()
                conn.close()
                return jsonify({"error": "This request can no longer be accepted."}), 409

            now = utc_now_iso()
            conn.execute(
                "UPDATE exchange_requests SET status = 'Accepted', updated_at = ? WHERE id = ?",
                (now, req_id),
            )
            others = conn.execute(
                "SELECT id, requester_user_id FROM exchange_requests WHERE exchange_id = ? AND id != ? AND status = 'Pending'",
                (offer["id"], req_id),
            ).fetchall()
            conn.execute(
                "UPDATE exchange_requests SET status = 'Declined', updated_at = ? WHERE exchange_id = ? AND id != ? AND status = 'Pending'",
                (now, offer["id"], req_id),
            )
            conn.execute(
                "UPDATE exchanges SET status = 'Accepted', updated_at = ? WHERE id = ?",
                (now, offer["id"]),
            )

            create_notification(
                conn,
                req_row["requester_user_id"],
                "Exchange Request Accepted",
                f'{user["full_name"]} accepted your exchange request for "{offer["offered_title"]}". Contact details are now unlocked in your conversation.',
                f"/exchange/request/{req_id}",
            )
            for other in others:
                create_notification(
                    conn,
                    other["requester_user_id"],
                    "Exchange Offer Filled",
                    f'Another request was accepted for "{offer["offered_title"]}".',
                    "/exchange",
                )
            log_activity(conn, user, "accept_exchange_request", "exchange_request", req_id, f'Accepted request #{req_id} on "{offer["offered_title"]}"')
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not accept request."}), 500
        conn.close()
        return jsonify({"message": "Exchange request accepted! Private phone contact details are now shared between both of you."})

    @app.route("/api/exchange-requests/<int:req_id>/decline", methods=["POST"])
    @login_required
    def api_decline_exchange_request(req_id):
        user = get_current_user()
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            req_row = conn.execute("SELECT * FROM exchange_requests WHERE id = ?", (req_id,)).fetchone()
            if not req_row:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Exchange request not found."}), 404
            offer = conn.execute("SELECT * FROM exchanges WHERE id = ?", (req_row["exchange_id"],)).fetchone()
            if not offer or offer["owner_user_id"] != user["id"]:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Only the offer owner can decline requests."}), 403
            if req_row["status"] != "Pending":
                conn.rollback()
                conn.close()
                return jsonify({"error": "Only pending requests can be declined."}), 400

            now = utc_now_iso()
            conn.execute(
                "UPDATE exchange_requests SET status = 'Declined', updated_at = ? WHERE id = ?",
                (now, req_id),
            )
            remaining = conn.execute(
                "SELECT COUNT(*) FROM exchange_requests WHERE exchange_id = ? AND status = 'Pending'",
                (offer["id"],),
            ).fetchone()[0]
            if remaining == 0 and offer["status"] == "Requested":
                conn.execute(
                    "UPDATE exchanges SET status = 'Open', updated_at = ? WHERE id = ?",
                    (now, offer["id"]),
                )
            create_notification(
                conn,
                req_row["requester_user_id"],
                "Exchange Request Declined",
                f'Your exchange request for "{offer["offered_title"]}" was declined.',
                "/exchange",
            )
            log_activity(conn, user, "decline_exchange_request", "exchange_request", req_id, f'Declined request #{req_id}')
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not decline request."}), 500
        conn.close()
        return jsonify({"message": "Request declined."})

    @app.route("/api/exchange-requests/<int:req_id>/cancel", methods=["POST"])
    @login_required
    def api_cancel_own_exchange_request(req_id):
        user = get_current_user()
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            req_row = conn.execute("SELECT * FROM exchange_requests WHERE id = ?", (req_id,)).fetchone()
            if not req_row:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Request not found."}), 404
            if req_row["requester_user_id"] != user["id"]:
                conn.rollback()
                conn.close()
                return jsonify({"error": "You can only cancel your own requests."}), 403
            if req_row["status"] != "Pending":
                conn.rollback()
                conn.close()
                return jsonify({"error": "Only pending requests can be cancelled."}), 400

            now = utc_now_iso()
            conn.execute(
                "UPDATE exchange_requests SET status = 'Cancelled', updated_at = ? WHERE id = ?",
                (now, req_id),
            )
            remaining = conn.execute(
                "SELECT COUNT(*) FROM exchange_requests WHERE exchange_id = ? AND status = 'Pending'",
                (req_row["exchange_id"],),
            ).fetchone()[0]
            if remaining == 0:
                conn.execute(
                    "UPDATE exchanges SET status = 'Open', updated_at = ? WHERE id = ? AND status = 'Requested'",
                    (now, req_row["exchange_id"]),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not cancel request."}), 500
        conn.close()
        return jsonify({"message": "Your exchange request has been cancelled."})

    @app.route("/api/exchange-requests/<int:req_id>/complete", methods=["POST"])
    @login_required
    def api_complete_exchange(req_id):
        user = get_current_user()
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            req_row = conn.execute("SELECT * FROM exchange_requests WHERE id = ?", (req_id,)).fetchone()
            if not req_row:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Exchange request not found."}), 404
            offer = conn.execute("SELECT * FROM exchanges WHERE id = ?", (req_row["exchange_id"],)).fetchone()
            if not offer:
                conn.rollback()
                conn.close()
                return jsonify({"error": "Offer not found."}), 404

            is_owner = offer["owner_user_id"] == user["id"]
            is_requester = req_row["requester_user_id"] == user["id"]
            if not (is_owner or is_requester):
                conn.rollback()
                conn.close()
                return jsonify({"error": "Not authorized for this exchange."}), 403
            if req_row["status"] != "Accepted":
                conn.rollback()
                conn.close()
                return jsonify({"error": "Only accepted exchanges can be confirmed as completed."}), 409

            now = utc_now_iso()
            owner_conf = 1 if is_owner else req_row["owner_confirmed"]
            req_conf = 1 if is_requester else req_row["requester_confirmed"]

            if owner_conf and req_conf:
                conn.execute(
                    """
                    UPDATE exchange_requests
                    SET owner_confirmed = 1, requester_confirmed = 1, status = 'Completed', updated_at = ?
                    WHERE id = ?
                    """,
                    (now, req_id),
                )
                conn.execute(
                    "UPDATE exchanges SET status = 'Completed', updated_at = ? WHERE id = ?",
                    (now, offer["id"]),
                )
                if offer["book_id"]:
                    conn.execute(
                        "UPDATE books SET availability = 'Exchanged', updated_at = ? WHERE id = ?",
                        (now, offer["book_id"]),
                    )
                other_uid = req_row["requester_user_id"] if is_owner else offer["owner_user_id"]
                create_notification(
                    conn,
                    other_uid,
                    "Exchange Completed",
                    f'Both parties confirmed! Your exchange for "{offer["offered_title"]}" is now marked Completed.',
                    f"/exchange/request/{req_id}",
                )
                log_activity(conn, user, "complete_exchange", "exchange", offer["id"], f'Completed exchange "{offer["offered_title"]}"')
                msg = f'Both parties have confirmed! "{offer["offered_title"]}" is now marked Completed and moved to exchange history.'
            else:
                conn.execute(
                    """
                    UPDATE exchange_requests
                    SET owner_confirmed = ?, requester_confirmed = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (owner_conf, req_conf, now, req_id),
                )
                other_uid = req_row["requester_user_id"] if is_owner else offer["owner_user_id"]
                create_notification(
                    conn,
                    other_uid,
                    "Exchange Completion Confirmation Needed",
                    f'{user["full_name"]} confirmed the exchange for "{offer["offered_title"]}". Please confirm on the exchange thread to finish.',
                    f"/exchange/request/{req_id}",
                )
                msg = "Your completion confirmation has been recorded. Waiting for the other reader to confirm as well."

            conn.commit()
            updated_req = dict(conn.execute("SELECT * FROM exchange_requests WHERE id = ?", (req_id,)).fetchone())
        except Exception:
            conn.rollback()
            conn.close()
            return jsonify({"error": "Could not update completion status."}), 500
        conn.close()

        return jsonify({"message": msg, "request": updated_req})

    @app.route("/api/exchange-requests/<int:req_id>/messages", methods=["GET", "POST"])
    @login_required
    def api_exchange_messages(req_id):
        user = get_current_user()
        conn = get_db()
        req_row = conn.execute("SELECT * FROM exchange_requests WHERE id = ?", (req_id,)).fetchone()
        if not req_row:
            conn.close()
            return jsonify({"error": "Exchange request not found."}), 404
        offer = conn.execute("SELECT * FROM exchanges WHERE id = ?", (req_row["exchange_id"],)).fetchone()
        if not offer or (offer["owner_user_id"] != user["id"] and req_row["requester_user_id"] != user["id"]):
            conn.close()
            return jsonify({"error": "Access denied to this conversation."}), 403

        if request.method == "GET":
            msgs = [
                dict(m)
                for m in conn.execute(
                    "SELECT * FROM exchange_messages WHERE exchange_request_id = ? ORDER BY id ASC",
                    (req_id,),
                ).fetchall()
            ]
            conn.close()
            return jsonify({"messages": msgs})

        if req_row["status"] in ("Declined", "Cancelled"):
            conn.close()
            return jsonify({"error": "Cannot send messages to a declined or cancelled request."}), 409

        data = request.get_json(silent=True) or {}
        message_text = (data.get("message_text") or "").strip()
        if len(message_text) < 1 or len(message_text) > 1000:
            conn.close()
            return jsonify({"error": "Please enter a message between 1 and 1000 characters."}), 400

        now = utc_now_iso()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO exchange_messages (exchange_request_id, sender_user_id, sender_name, message_text, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (req_id, user["id"], user["full_name"], message_text, now),
        )
        msg_id = cur.lastrowid
        conn.execute("UPDATE exchange_requests SET updated_at = ? WHERE id = ?", (now, req_id))

        other_uid = req_row["requester_user_id"] if offer["owner_user_id"] == user["id"] else offer["owner_user_id"]
        create_notification(
            conn,
            other_uid,
            "New Exchange Message",
            f'{user["full_name"]} sent a message about "{offer["offered_title"]}".',
            f"/exchange/request/{req_id}",
        )
        conn.commit()
        new_msg = dict(conn.execute("SELECT * FROM exchange_messages WHERE id = ?", (msg_id,)).fetchone())
        conn.close()
        return jsonify({"message": new_msg}), 201

    # ------------------------------------------------------------------
    # Contact & Account Profile APIs
    # ------------------------------------------------------------------

    @app.route("/api/contact", methods=["POST"])
    def api_contact():
        data = request.get_json(silent=True) or {}
        sender_name = (data.get("sender_name") or "").strip()
        sender_email = (data.get("sender_email") or "").strip()
        subject = (data.get("subject") or "").strip()
        message = (data.get("message") or "").strip()

        errors = {}
        if len(sender_name) < 2:
            errors["sender_name"] = "Please enter your full name."
        if not EMAIL_REGEX.match(sender_email):
            errors["sender_email"] = "Please enter a valid email address."
        if len(subject) < 3:
            errors["subject"] = "Please enter a subject."
        if len(message) < 10:
            errors["message"] = "Please write a message of at least 10 characters."

        if errors:
            return jsonify({"error": "Please check your inquiry details.", "fields": errors}), 400

        conn = get_db()
        conn.execute(
            """
            INSERT INTO contact_messages (sender_name, sender_email, subject, message, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (sender_name, sender_email, subject, message, utc_now_iso()),
        )
        conn.commit()
        conn.close()

        return (
            jsonify(
                {
                    "message": f"Thank you, {sender_name}. Your note has been recorded in the librarian's ledger."
                }
            ),
            201,
        )

    @app.route("/api/account/profile", methods=["POST"])
    @login_required
    def api_update_profile():
        user = get_current_user()
        data = request.get_json(silent=True) or {}
        full_name = (data.get("full_name") or "").strip()
        neighborhood = (data.get("neighborhood") or "").strip()
        raw_phone = (data.get("phone") or "").strip()
        preferred_library_id = data.get("preferred_library_id")

        if len(full_name) < 2:
            return jsonify({"error": "Full name must be at least 2 characters."}), 400

        phone_val = ""
        if raw_phone:
            ok, msg = validate_indian_phone(raw_phone)
            if not ok:
                return jsonify({"error": msg}), 400
            phone_val = msg

        pref_lib = None
        if preferred_library_id is not None and preferred_library_id != "":
            try:
                pref_lib = int(preferred_library_id)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid preferred library branch."}), 400

        conn = get_db()
        if pref_lib is not None:
            lib_row = conn.execute("SELECT id FROM libraries WHERE id = ? AND is_active = 1", (pref_lib,)).fetchone()
            if not lib_row:
                conn.close()
                return jsonify({"error": "Selected preferred branch is not active."}), 400

        conn.execute(
            """
            UPDATE users
            SET full_name = ?, neighborhood = ?, phone = ?, preferred_library_id = ?, updated_at = ?
            WHERE id = ?
            """,
            (full_name, neighborhood, phone_val, pref_lib, utc_now_iso(), user["id"]),
        )
        conn.commit()
        conn.close()
        return jsonify({"message": "Reader profile updated successfully."})

    @app.route("/api/notifications/read", methods=["POST"])
    @login_required
    def api_mark_notifications_read():
        user = get_current_user()
        data = request.get_json(silent=True) or {}
        notif_id = data.get("notification_id")
        conn = get_db()
        if notif_id:
            conn.execute("UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?", (notif_id, user["id"]))
        else:
            conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
        conn.commit()
        conn.close()
        return jsonify({"message": "Notifications marked as read."})

    # ------------------------------------------------------------------
    # Authentication APIs (User Interface)
    # ------------------------------------------------------------------

    @app.route("/api/auth/me", methods=["GET"])
    def api_auth_me():
        return jsonify({"user": get_current_user()})

    @app.route("/api/auth/signup", methods=["POST"])
    def api_signup():
        if not _check_rate_limit("auth_signup", limit=15, window=60):
            return jsonify({"error": "Too many signup attempts. Please wait a minute and try again."}), 429

        data = request.get_json(silent=True) or {}
        full_name = (data.get("full_name") or "").strip()
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""
        neighborhood = (data.get("neighborhood") or "").strip()
        raw_phone = (data.get("phone") or "").strip()
        pref_lib = data.get("preferred_library_id")

        errors = {}
        if len(full_name) < 2:
            errors["full_name"] = "Please enter your full name."
        if not EMAIL_REGEX.match(email):
            errors["email"] = "Please enter a valid email address."
        if len(password) < 6:
            errors["password"] = "Password must be at least 6 characters long."
        phone_val = ""
        if raw_phone:
            ok, phone_msg = validate_indian_phone(raw_phone)
            if not ok:
                errors["phone"] = phone_msg
            else:
                phone_val = phone_msg

        if errors:
            return jsonify({"error": "Please review your registration details.", "fields": errors}), 400

        conn = get_db()
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            conn.close()
            return jsonify({"error": "An account with this email already exists."}), 409

        pref_lib_id = None
        if pref_lib:
            try:
                pref_lib_id = int(pref_lib)
            except (TypeError, ValueError):
                pref_lib_id = None
        if not pref_lib_id:
            row_l = conn.execute("SELECT id FROM libraries WHERE is_active = 1 ORDER BY id ASC LIMIT 1").fetchone()
            pref_lib_id = row_l["id"] if row_l else None

        now = utc_now_iso()
        cur = conn.cursor()
        # Role is ALWAYS forced to 'user' — users can never self-register as librarians
        cur.execute(
            """
            INSERT INTO users (
                full_name, email, password_hash, neighborhood, phone, role, is_active,
                preferred_library_id, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'user', 1, ?, ?, ?)
            """,
            (full_name, email, generate_password_hash(password), neighborhood, phone_val, pref_lib_id, now, now),
        )
        user_id = cur.lastrowid
        create_notification(
            conn,
            user_id,
            "Welcome to the Library",
            f"Welcome, {full_name}! Your reader card is active and ready for reservations and exchanges.",
            "/books",
        )
        conn.commit()
        user_row = conn.execute(
            """
            SELECT id, full_name, email, neighborhood, phone, role, is_active, preferred_library_id, created_at
            FROM users WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
        conn.close()

        session["user_id"] = user_id
        return (
            jsonify(
                {
                    "message": f"Welcome to the library, {full_name}! Your reader card is active.",
                    "user": dict(user_row),
                }
            ),
            201,
        )

    @app.route("/api/auth/login", methods=["POST"])
    def api_login():
        if not _check_rate_limit("auth_login", limit=20, window=60):
            return jsonify({"error": "Too many login attempts. Please wait a minute and try again."}), 429

        data = request.get_json(silent=True) or {}
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""

        if not EMAIL_REGEX.match(email) or not password:
            return jsonify({"error": "Please enter both a valid email and password."}), 400

        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        conn.close()

        if not user or not check_password_hash(user["password_hash"], password):
            return jsonify({"error": "Invalid email or password."}), 401

        if not user["is_active"]:
            return jsonify({"error": "Your account has been suspended. Please contact a librarian."}), 403

        if user["role"] == "librarian":
            return jsonify({"error": "Librarians must sign in through the Librarian Portal (/librarian/login)."}), 403

        session["user_id"] = user["id"]
        user_dict = {
            "id": user["id"],
            "full_name": user["full_name"],
            "email": user["email"],
            "neighborhood": user["neighborhood"],
            "phone": user["phone"],
            "role": user["role"],
            "preferred_library_id": user["preferred_library_id"],
            "created_at": user["created_at"],
        }
        return jsonify({"message": f"Welcome back, {user['full_name']}.", "user": user_dict})

    @app.route("/api/auth/logout", methods=["POST"])
    def api_logout():
        session.pop("user_id", None)
        return jsonify({"message": "You have signed out of your library account."})

    @app.route("/logout")
    def logout_redirect():
        session.pop("user_id", None)
        return redirect(url_for("index"))

    return app


app = create_app()

if __name__ == "__main__":
    debug_mode = os.environ.get("FLASK_DEBUG", "false").strip().lower() in ("1", "true", "yes")
    host = os.environ.get("FLASK_HOST", "127.0.0.1")
    port = int(os.environ.get("FLASK_PORT", "5000"))
    app.run(debug=debug_mode, host=host, port=port)
