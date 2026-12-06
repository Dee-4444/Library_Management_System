"""Librarian Portal Blueprint for the Digital Public Library and Book Exchange System."""

import csv
import io
from datetime import datetime, timezone
from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from database import CANONICAL_AVAILABILITIES, COPY_CONDITIONS, COPY_STATUSES, recompute_book_availability
from services.borrowing_service import (
    BorrowingError,
    approve_and_checkout,
    direct_checkout,
    expire_stale_reservations,
    process_return,
    reject_reservation,
    renew_borrowing,
)
from services.import_service import fetch_external_metadata_by_isbn, import_catalogue_records
from services.inventory_service import (
    add_book_copies,
    get_all_libraries,
    get_authorized_branches_for_librarian,
    update_book_copy,
)
from utils import (
    COVER_THEMES,
    EMAIL_REGEX,
    create_notification,
    get_active_categories,
    get_current_user,
    get_db,
    get_librarian_branch_ids,
    get_library_policies,
    librarian_can_access_branch,
    librarian_required,
    log_activity,
    parse_iso_date,
    rate_limiter,
    save_uploaded_cover,
    utc_now_iso,
    validate_isbn,
)

librarian_bp = Blueprint("librarian", __name__, url_prefix="/librarian")


def _librarian_count(conn):
    return conn.execute("SELECT COUNT(*) FROM users WHERE role = 'librarian'").fetchone()[0]


@librarian_bp.route("/setup", methods=["GET", "POST"])
def setup():
    """One-time safe creation of the first librarian account.
    Automatically locks down once at least one librarian exists.
    """
    conn = get_db()
    if _librarian_count(conn) > 0:
        conn.close()
        return (
            render_template(
                "librarian/setup.html",
                setup_locked=True,
                error=None,
            ),
            403,
        )

    error = None
    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or ""

        if len(full_name) < 2:
            error = "Please enter the librarian's full name."
        elif not EMAIL_REGEX.match(email):
            error = "Please enter a valid email address."
        elif len(password) < 8:
            error = "Librarian password must be at least 8 characters long."
        elif password != confirm_password:
            error = "Passwords do not match."
        else:
            existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if existing:
                error = "This email is already registered as a reader account. Choose a distinct librarian email."
            else:
                now = utc_now_iso()
                cur = conn.cursor()
                cur.execute(
                    """
                    INSERT INTO users (
                        full_name, email, password_hash, neighborhood, role, is_active,
                        is_super_admin, created_at, updated_at
                    )
                    VALUES (?, ?, ?, 'Main Reading Room', 'librarian', 1, 1, ?, ?)
                    """,
                    (full_name, email, generate_password_hash(password), now, now),
                )
                lib_id = cur.lastrowid
                conn.commit()
                session["user_id"] = lib_id
                conn.close()
                flash("First librarian account created. Welcome to the Librarian Portal.", "success")
                return redirect(url_for("librarian.dashboard"))

    conn.close()
    return render_template("librarian/setup.html", setup_locked=False, error=error)


@librarian_bp.route("/login", methods=["GET", "POST"])
def login():
    """Separate Librarian authentication portal."""
    user = get_current_user()
    if user and user.get("role") == "librarian":
        return redirect(url_for("librarian.dashboard"))

    conn = get_db()
    needs_setup = _librarian_count(conn) == 0
    error = None

    if request.method == "POST":
        if not (current_app.config.get("TESTING") and not current_app.config.get("RATE_LIMIT_IN_TESTS")):
            ip = request.remote_addr or "local"
            if not rate_limiter.is_allowed(f"lib_login:{ip}", limit=15, window_seconds=60):
                conn.close()
                return render_template("librarian/login.html", error="Too many login attempts. Please wait a minute.", needs_setup=needs_setup), 429

        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        if not EMAIL_REGEX.match(email) or not password:
            error = "Please enter both a valid librarian email and password."
        else:
            account = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if not account or not check_password_hash(account["password_hash"], password):
                error = "Invalid librarian credentials."
            elif account["role"] != "librarian":
                error = "Access denied. Ordinary reader accounts cannot sign in to the Librarian Portal."
            elif not account["is_active"]:
                error = "This librarian account has been deactivated."
            else:
                session["user_id"] = account["id"]
                log_activity(conn, dict(account), "librarian_login", "user", account["id"], "Signed in to Librarian Portal")
                conn.commit()
                conn.close()
                return redirect(url_for("librarian.dashboard"))

    conn.close()
    return render_template("librarian/login.html", error=error, needs_setup=needs_setup)


@librarian_bp.route("/logout")
def logout():
    session.pop("user_id", None)
    return redirect(url_for("librarian.login"))


@librarian_bp.route("/")
@librarian_bp.route("/dashboard")
@librarian_required
def dashboard():
    conn = get_db()
    librarian = get_current_user()
    expire_stale_reservations(conn)
    conn.commit()
    now_dt = datetime.now(timezone.utc)
    auth_branches = get_authorized_branches_for_librarian(conn, librarian)
    branch_ids = get_librarian_branch_ids(conn, librarian)

    borrowed_rows = conn.execute(
        "SELECT id, due_date, library_id FROM borrowings WHERE status = 'Checked Out'"
    ).fetchall()
    overdue_count = sum(
        1 for r in borrowed_rows if (parse_iso_date(r["due_date"]) or now_dt) < now_dt
    )

    stats = {
        "total_books": conn.execute("SELECT COUNT(*) FROM books WHERE is_archived = 0").fetchone()[0],
        "total_copies": conn.execute("SELECT COUNT(*) FROM book_copies").fetchone()[0],
        "available_copies": conn.execute("SELECT COUNT(*) FROM book_copies WHERE copy_status = 'Available'").fetchone()[0],
        "reserved_copies": conn.execute("SELECT COUNT(*) FROM book_copies WHERE copy_status = 'Reserved'").fetchone()[0],
        "borrowed_copies": conn.execute("SELECT COUNT(*) FROM book_copies WHERE copy_status = 'Borrowed / Checked Out'").fetchone()[0],
        "available_books": conn.execute(
            "SELECT COUNT(*) FROM books WHERE is_archived = 0 AND availability = 'Available'"
        ).fetchone()[0],
        "reserved_books": conn.execute(
            "SELECT COUNT(*) FROM books WHERE is_archived = 0 AND availability = 'Reserved'"
        ).fetchone()[0],
        "borrowed_books": conn.execute(
            "SELECT COUNT(*) FROM books WHERE is_archived = 0 AND availability = 'Borrowed / Checked Out'"
        ).fetchone()[0],
        "active_reservations": conn.execute(
            "SELECT COUNT(*) FROM reservations WHERE reservation_status = 'Active'"
        ).fetchone()[0],
        "active_exchanges": conn.execute(
            "SELECT COUNT(*) FROM exchanges WHERE status IN ('Open', 'Requested', 'Accepted')"
        ).fetchone()[0],
        "completed_exchanges": conn.execute(
            "SELECT COUNT(*) FROM exchanges WHERE status = 'Completed'"
        ).fetchone()[0],
        "pending_exchange_requests": conn.execute(
            "SELECT COUNT(*) FROM exchange_requests WHERE status = 'Pending'"
        ).fetchone()[0],
        "total_donations": conn.execute("SELECT COUNT(*) FROM donations").fetchone()[0],
        "total_users": conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'user'"
        ).fetchone()[0],
        "overdue_books": overdue_count,
    }

    recent_logs = conn.execute(
        "SELECT * FROM activity_logs ORDER BY id DESC LIMIT 12"
    ).fetchall()

    if branch_ids is None:
        pending_reservations = conn.execute(
            """
            SELECT r.id AS reservation_id, b.id, b.title, b.author, r.borrower_name AS reserved_by_name,
                   r.reserved_at, r.expiry_date, l.name AS library_name, bc.accession_number
            FROM reservations r
            JOIN books b ON b.id = r.book_id
            JOIN libraries l ON l.id = r.library_id
            JOIN book_copies bc ON bc.id = r.book_copy_id
            WHERE r.reservation_status = 'Active'
            ORDER BY r.reserved_at DESC LIMIT 8
            """
        ).fetchall()
    elif branch_ids:
        ph = ",".join("?" for _ in branch_ids)
        pending_reservations = conn.execute(
            f"""
            SELECT r.id AS reservation_id, b.id, b.title, b.author, r.borrower_name AS reserved_by_name,
                   r.reserved_at, r.expiry_date, l.name AS library_name, bc.accession_number
            FROM reservations r
            JOIN books b ON b.id = r.book_id
            JOIN libraries l ON l.id = r.library_id
            JOIN book_copies bc ON bc.id = r.book_copy_id
            WHERE r.reservation_status = 'Active' AND r.library_id IN ({ph})
            ORDER BY r.reserved_at DESC LIMIT 8
            """,
            tuple(branch_ids),
        ).fetchall()
    else:
        pending_reservations = []

    branch_summary = get_all_libraries(conn, active_only=False)
    conn.close()

    return render_template(
        "librarian/dashboard.html",
        stats=stats,
        recent_logs=[dict(r) for r in recent_logs],
        pending_reservations=[dict(r) for r in pending_reservations],
        auth_branches=auth_branches,
        branch_summary=branch_summary,
    )


# ----------------------------------------------------------------------
# Book Catalogue Management & Bulk Imports
# ----------------------------------------------------------------------

@librarian_bp.route("/books", methods=["GET", "POST"])
@librarian_required
def books():
    conn = get_db()
    librarian = get_current_user()
    auth_branches = get_authorized_branches_for_librarian(conn, librarian)

    if request.method == "POST":
        action = request.form.get("action", "add")

        if action in ("add", "edit"):
            book_id = request.form.get("book_id", type=int)
            title = (request.form.get("title") or "").strip()
            author = (request.form.get("author") or "").strip()
            category = (request.form.get("category") or "").strip()
            isbn_raw = (request.form.get("isbn") or "").strip()
            publisher = (request.form.get("publisher") or "").strip()
            pub_year = (request.form.get("publication_year") or request.form.get("edition_year") or "").strip()
            language = (request.form.get("language") or "English").strip() or "English"
            tags = (request.form.get("tags") or "").strip()
            genres = (request.form.get("genres") or category).strip()
            subgenres = (request.form.get("subgenres") or "").strip()
            themes = (request.form.get("themes") or "").strip()
            tropes = (request.form.get("tropes") or "").strip()
            settings = (request.form.get("settings") or "").strip()
            character_traits = (request.form.get("character_traits") or "").strip()
            description = (request.form.get("description") or "").strip()
            shelf_section = request.form.get("shelf_section", "browse")
            availability = request.form.get("availability", "Available")
            cover_theme = request.form.get("cover_theme", "burgundy")
            edition_year = (request.form.get("edition_year") or pub_year).strip()

            if len(title) < 2 or len(author) < 2 or not category or len(description) < 5:
                flash("Please fill in title, author, category, and a short description.", "error")
                conn.close()
                return redirect(url_for("librarian.books", edit=book_id) if action == "edit" else url_for("librarian.books"))

            isbn_ok, clean_isbn, isbn_err = validate_isbn(isbn_raw)
            if not isbn_ok:
                flash(isbn_err, "error")
                conn.close()
                return redirect(url_for("librarian.books", edit=book_id) if action == "edit" else url_for("librarian.books"))

            if availability not in CANONICAL_AVAILABILITIES:
                availability = "Available"
            if shelf_section not in ("browse", "reserve_exchange"):
                shelf_section = "browse"
            if cover_theme not in COVER_THEMES:
                cover_theme = "burgundy"

            cover_path, upload_err = save_uploaded_cover(request.files.get("cover_image"))
            if upload_err:
                flash(upload_err, "error")
                conn.close()
                return redirect(url_for("librarian.books", edit=book_id) if action == "edit" else url_for("librarian.books"))

            cat_row = conn.execute("SELECT id FROM categories WHERE LOWER(name) = LOWER(?)", (category,)).fetchone()
            cat_id = cat_row["id"] if cat_row else None
            now = utc_now_iso()

            if action == "add":
                initial_branch_id = request.form.get("initial_library_id", type=int)
                initial_copies = request.form.get("initial_copies", type=int) or 1
                if not initial_branch_id and auth_branches:
                    initial_branch_id = auth_branches[0]["id"]
                if initial_branch_id and not librarian_can_access_branch(conn, librarian, initial_branch_id):
                    flash("You are not authorized to add copies to the selected branch.", "error")
                    conn.close()
                    return redirect(url_for("librarian.books"))

                cur = conn.cursor()
                cur.execute(
                    """
                    INSERT INTO books (
                        isbn, title, author, category, category_id, tags, description,
                        publisher, publication_year, language, shelf_section,
                        availability, cover_theme, cover_image, edition_year, is_archived,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        clean_isbn,
                        title,
                        author,
                        category,
                        cat_id,
                        tags,
                        description,
                        publisher,
                        pub_year,
                        language,
                        shelf_section,
                        availability,
                        cover_theme,
                        cover_path or "",
                        edition_year,
                        now,
                        now,
                    ),
                )
                new_book_id = cur.lastrowid
                cur.execute(
                    """
                    INSERT INTO book_metadata (
                        book_id, genres, subgenres, themes, tropes, settings, character_traits, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (new_book_id, genres, subgenres, themes, tropes, settings, character_traits, now),
                )
                if initial_branch_id and initial_copies > 0:
                    add_book_copies(
                        conn,
                        librarian,
                        new_book_id,
                        initial_branch_id,
                        quantity=initial_copies,
                        condition="Good",
                        copy_status=availability if availability in COPY_STATUSES else "Available",
                    )
                log_activity(conn, librarian, "add_book", "book", new_book_id, f"Added '{title}' by {author}")
                conn.commit()
                conn.close()
                flash(f'Book "{title}" added to the library catalog.', "success")
                return redirect(url_for("librarian.books"))

            # edit existing book
            existing = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not existing:
                flash("Book not found.", "error")
                conn.close()
                return redirect(url_for("librarian.books"))

            final_cover = cover_path if cover_path else existing["cover_image"]
            clear_res = availability in ("Available", "Exchanged")

            conn.execute(
                """
                UPDATE books
                SET isbn = ?, title = ?, author = ?, category = ?, category_id = ?, tags = ?, description = ?,
                    publisher = ?, publication_year = ?, language = ?,
                    shelf_section = ?, availability = ?, cover_theme = ?, cover_image = ?,
                    edition_year = ?, updated_at = ?,
                    reserved_by = CASE WHEN ? THEN NULL ELSE reserved_by END,
                    reserved_by_name = CASE WHEN ? THEN NULL ELSE reserved_by_name END,
                    reserved_at = CASE WHEN ? THEN NULL ELSE reserved_at END
                WHERE id = ?
                """,
                (
                    clean_isbn,
                    title,
                    author,
                    category,
                    cat_id,
                    tags,
                    description,
                    publisher,
                    pub_year,
                    language,
                    shelf_section,
                    availability,
                    cover_theme,
                    final_cover,
                    edition_year,
                    now,
                    1 if clear_res else 0,
                    1 if clear_res else 0,
                    1 if clear_res else 0,
                    book_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO book_metadata (
                    book_id, genres, subgenres, themes, tropes, settings, character_traits, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(book_id) DO UPDATE SET
                    genres = excluded.genres,
                    subgenres = excluded.subgenres,
                    themes = excluded.themes,
                    tropes = excluded.tropes,
                    settings = excluded.settings,
                    character_traits = excluded.character_traits,
                    updated_at = excluded.updated_at
                """,
                (book_id, genres, subgenres, themes, tropes, settings, character_traits, now),
            )
            log_activity(conn, librarian, "edit_book", "book", book_id, f"Updated '{title}' ({availability})")
            conn.commit()
            conn.close()
            flash(f'Updated "{title}" successfully.', "success")
            return redirect(url_for("librarian.books"))

        if action == "archive":
            book_id = request.form.get("book_id", type=int)
            book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if book:
                new_arch = 0 if book["is_archived"] else 1
                conn.execute(
                    "UPDATE books SET is_archived = ?, updated_at = ? WHERE id = ?",
                    (new_arch, utc_now_iso(), book_id),
                )
                log_activity(
                    conn,
                    librarian,
                    "archive_book" if new_arch else "restore_book",
                    "book",
                    book_id,
                    f"{'Archived' if new_arch else 'Restored'} '{book['title']}'",
                )
                conn.commit()
                flash(
                    f'"{book["title"]}" has been {"archived" if new_arch else "restored to catalog"}.',
                    "success",
                )
            conn.close()
            return redirect(url_for("librarian.books"))

        if action == "delete":
            book_id = request.form.get("book_id", type=int)
            book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not book:
                flash("Book not found.", "error")
                conn.close()
                return redirect(url_for("librarian.books"))

            has_borrowings = conn.execute(
                "SELECT COUNT(*) FROM borrowings WHERE book_id = ?", (book_id,)
            ).fetchone()[0]
            has_reservations = conn.execute(
                "SELECT COUNT(*) FROM reservations WHERE book_id = ?", (book_id,)
            ).fetchone()[0]
            has_exchanges = conn.execute(
                "SELECT COUNT(*) FROM exchanges WHERE book_id = ?", (book_id,)
            ).fetchone()[0]
            is_active_hold = book["availability"] in ("Reserved", "Borrowed / Checked Out", "Exchange Pending")

            if has_borrowings > 0 or has_reservations > 0 or has_exchanges > 0 or is_active_hold:
                flash(
                    f'Cannot permanently delete "{book["title"]}" because it has active reservations, borrowing history, or exchange records. Use Archive instead.',
                    "error",
                )
                conn.close()
                return redirect(url_for("librarian.books"))

            conn.execute("DELETE FROM books WHERE id = ?", (book_id,))
            log_activity(conn, librarian, "delete_book", "book", book_id, f"Deleted '{book['title']}'")
            conn.commit()
            conn.close()
            flash(f'Deleted "{book["title"]}" from catalog.', "success")
            return redirect(url_for("librarian.books"))

    # GET: list & filter books
    q = request.args.get("q", "").strip().lower()
    cat_filter = request.args.get("category", "all").strip()
    avail_filter = request.args.get("availability", "all").strip()
    show_archived = request.args.get("archived", "0") == "1"
    edit_id = request.args.get("edit", type=int)

    rows = conn.execute(
        """
        SELECT b.*,
               COUNT(bc.id) AS total_copies,
               SUM(CASE WHEN bc.copy_status = 'Available' THEN 1 ELSE 0 END) AS available_copies
        FROM books b
        LEFT JOIN book_copies bc ON bc.book_id = b.id
        GROUP BY b.id
        ORDER BY b.id DESC
        """
    ).fetchall()
    filtered = []
    for r in rows:
        b = dict(r)
        if not show_archived and b["is_archived"]:
            continue
        if q:
            hay = f"{b['title']} {b['author']} {b['category']} {b.get('tags', '')} {b.get('isbn', '')}".lower()
            if q not in hay:
                continue
        if cat_filter != "all" and b["category"] != cat_filter:
            continue
        if avail_filter != "all" and b["availability"] != avail_filter:
            continue
        filtered.append(b)

    edit_book = None
    if edit_id:
        erow = conn.execute(
            """
            SELECT b.*, bm.genres, bm.subgenres, bm.themes, bm.tropes, bm.settings, bm.character_traits
            FROM books b
            LEFT JOIN book_metadata bm ON bm.book_id = b.id
            WHERE b.id = ?
            """,
            (edit_id,),
        ).fetchone()
        if erow:
            edit_book = dict(erow)

    categories = get_active_categories(conn)
    conn.close()
    return render_template(
        "librarian/books.html",
        books=filtered,
        categories=categories,
        availabilities=CANONICAL_AVAILABILITIES,
        cover_themes=COVER_THEMES,
        auth_branches=auth_branches,
        edit_book=edit_book,
        q=request.args.get("q", ""),
        cat_filter=cat_filter,
        avail_filter=avail_filter,
        show_archived=show_archived,
    )


@librarian_bp.route("/books/import", methods=["GET", "POST"])
@librarian_required
def import_books():
    conn = get_db()
    librarian = get_current_user()
    auth_branches = get_authorized_branches_for_librarian(conn, librarian)
    summary = None

    if request.method == "POST":
        fmt = (request.form.get("format") or "csv").strip().lower()
        library_id = request.form.get("library_id", type=int)
        copies_per_title = request.form.get("copies_per_title", type=int) or 1

        if library_id and not librarian_can_access_branch(conn, librarian, library_id):
            flash("Access denied: you are not authorized to import copies into that branch.", "error")
            conn.close()
            return redirect(url_for("librarian.import_books"))

        raw_text = ""
        upload_file = request.files.get("import_file")
        if upload_file and upload_file.filename:
            raw_text = upload_file.read().decode("utf-8", errors="replace")
            if upload_file.filename.lower().endswith(".json"):
                fmt = "json"
            elif upload_file.filename.lower().endswith(".csv"):
                fmt = "csv"
        else:
            raw_text = (request.form.get("raw_payload") or "").strip()

        if not raw_text:
            flash("Please upload a CSV/JSON file or paste catalogue records.", "error")
        else:
            try:
                conn.execute("BEGIN IMMEDIATE;")
                summary = import_catalogue_records(
                    conn,
                    librarian,
                    raw_text,
                    fmt=fmt,
                    default_library_id=library_id or (auth_branches[0]["id"] if auth_branches else None),
                    copies_per_title=copies_per_title,
                )
                conn.commit()
                flash(
                    f"Import finished: {summary['created_count']} added, {summary['skipped_count']} duplicates skipped, {summary['error_count']} errors.",
                    "success" if summary["error_count"] == 0 else "error",
                )
            except Exception as exc:
                conn.rollback()
                flash(f"Import failed: {exc}", "error")

    conn.close()
    return render_template("librarian/import_books.html", auth_branches=auth_branches, summary=summary)


@librarian_bp.route("/books/lookup-isbn", methods=["GET"])
@librarian_required
def lookup_isbn():
    isbn = request.args.get("isbn", "").strip()
    meta = fetch_external_metadata_by_isbn(isbn)
    if not meta:
        return jsonify({"found": False, "message": "External metadata lookup unavailable or ISBN not found."})
    return jsonify({"found": True, "metadata": meta})


# ----------------------------------------------------------------------
# Multi-Library Branch & Physical Copy Inventory Management
# ----------------------------------------------------------------------

@librarian_bp.route("/libraries", methods=["GET", "POST"])
@librarian_required
def libraries():
    conn = get_db()
    librarian = get_current_user()
    if not librarian.get("is_super_admin"):
        conn.close()
        abort(403)

    if request.method == "POST":
        action = request.form.get("action")
        now = utc_now_iso()

        if action == "add_library":
            name = (request.form.get("name") or "").strip()
            description = (request.form.get("description") or "").strip()
            address = (request.form.get("address") or "").strip()
            city = (request.form.get("city") or "").strip()
            state = (request.form.get("state") or "").strip()
            postal_code = (request.form.get("postal_code") or "").strip()
            contact_phone = (request.form.get("contact_phone") or "").strip()
            email = (request.form.get("email") or "").strip()
            opening_hours = (request.form.get("opening_hours") or "").strip()
            is_sample = 1 if request.form.get("is_sample") == "1" else 0

            if len(name) < 3 or len(address) < 4:
                flash("Library name and street address are required.", "error")
            else:
                try:
                    cur = conn.cursor()
                    cur.execute(
                        """
                        INSERT INTO libraries (
                            name, description, address, city, state, postal_code,
                            contact_phone, email, opening_hours, is_active, is_sample, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (name, description, address, city, state, postal_code, contact_phone, email, opening_hours, is_sample, now, now),
                    )
                    lib_id = cur.lastrowid
                    log_activity(conn, librarian, "add_library", "library", lib_id, f"Created branch '{name}'")
                    conn.commit()
                    flash(f'Library branch "{name}" created.', "success")
                except Exception as exc:
                    conn.rollback()
                    flash(f"Could not create library branch: {exc}", "error")

        elif action == "toggle_library":
            lib_id = request.form.get("library_id", type=int)
            row = conn.execute("SELECT id, name, is_active FROM libraries WHERE id = ?", (lib_id,)).fetchone()
            if row:
                new_state = 0 if row["is_active"] else 1
                conn.execute("UPDATE libraries SET is_active = ?, updated_at = ? WHERE id = ?", (new_state, now, lib_id))
                log_activity(conn, librarian, "toggle_library", "library", lib_id, f"{'Activated' if new_state else 'Deactivated'} '{row['name']}'")
                conn.commit()
                flash(f'Branch "{row["name"]}" {"activated" if new_state else "deactivated"}.', "success")

        elif action == "create_branch_librarian":
            full_name = (request.form.get("full_name") or "").strip()
            email = (request.form.get("email") or "").strip().lower()
            password = request.form.get("password") or ""
            branch_id = request.form.get("library_id", type=int)

            if len(full_name) < 2 or not EMAIL_REGEX.match(email) or len(password) < 8 or not branch_id:
                flash("Full name, valid email, 8+ char password, and target branch are required.", "error")
            elif conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
                flash("An account with this email already exists.", "error")
            else:
                cur = conn.cursor()
                cur.execute(
                    """
                    INSERT INTO users (
                        full_name, email, password_hash, neighborhood, role, is_active,
                        is_super_admin, created_at, updated_at
                    )
                    VALUES (?, ?, ?, 'Branch Staff', 'librarian', 1, 0, ?, ?)
                    """,
                    (full_name, email, generate_password_hash(password), now, now),
                )
                new_lib_uid = cur.lastrowid
                cur.execute(
                    "INSERT INTO librarian_branches (user_id, library_id, is_primary, assigned_at) VALUES (?, ?, 1, ?)",
                    (new_lib_uid, branch_id, now),
                )
                log_activity(conn, librarian, "create_branch_librarian", "user", new_lib_uid, f"Created branch librarian {email} for branch #{branch_id}")
                conn.commit()
                flash(f"Branch librarian '{full_name}' created and assigned.", "success")

        elif action == "assign_branch":
            target_uid = request.form.get("user_id", type=int)
            branch_id = request.form.get("library_id", type=int)
            if target_uid and branch_id:
                conn.execute(
                    "INSERT OR IGNORE INTO librarian_branches (user_id, library_id, is_primary, assigned_at) VALUES (?, ?, 0, ?)",
                    (target_uid, branch_id, now),
                )
                log_activity(conn, librarian, "assign_branch", "user", target_uid, f"Assigned librarian #{target_uid} to branch #{branch_id}")
                conn.commit()
                flash("Branch assignment added.", "success")

        elif action == "remove_branch_assignment":
            assign_id = request.form.get("assignment_id", type=int)
            conn.execute("DELETE FROM librarian_branches WHERE id = ?", (assign_id,))
            conn.commit()
            flash("Branch assignment removed.", "success")

        conn.close()
        return redirect(url_for("librarian.libraries"))

    all_libs = get_all_libraries(conn, active_only=False)
    librarians = [
        dict(r)
        for r in conn.execute(
            "SELECT id, full_name, email, is_active, is_super_admin, created_at FROM users WHERE role = 'librarian' ORDER BY id ASC"
        ).fetchall()
    ]
    assignments = [
        dict(r)
        for r in conn.execute(
            """
            SELECT lb.id, lb.user_id, lb.library_id, l.name AS library_name, u.full_name AS librarian_name
            FROM librarian_branches lb
            JOIN libraries l ON l.id = lb.library_id
            JOIN users u ON u.id = lb.user_id
            ORDER BY u.full_name ASC, l.name ASC
            """
        ).fetchall()
    ]
    conn.close()
    return render_template(
        "librarian/libraries.html",
        libraries=all_libs,
        librarians=librarians,
        assignments=assignments,
    )


@librarian_bp.route("/inventory", methods=["GET", "POST"])
@librarian_required
def inventory():
    conn = get_db()
    librarian = get_current_user()
    auth_branches = get_authorized_branches_for_librarian(conn, librarian)
    auth_branch_ids = [b["id"] for b in auth_branches]

    if request.method == "POST":
        action = request.form.get("action")

        if action == "add_copies":
            book_id = request.form.get("book_id", type=int)
            library_id = request.form.get("library_id", type=int)
            quantity = request.form.get("quantity", type=int) or 1
            condition = request.form.get("condition", "Good")
            notes = (request.form.get("notes") or "").strip()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                add_book_copies(
                    conn,
                    librarian,
                    book_id,
                    library_id,
                    quantity=quantity,
                    condition=condition,
                    copy_status="Available",
                    notes=notes,
                )
                conn.commit()
                flash(f"Added {quantity} physical copy/copies to branch inventory.", "success")
            except PermissionError as err:
                conn.rollback()
                conn.close()
                abort(403)
            except Exception as exc:
                conn.rollback()
                flash(f"Could not add copies: {exc}", "error")
            conn.close()
            return redirect(url_for("librarian.inventory"))

        if action == "update_copy":
            copy_id = request.form.get("copy_id", type=int)
            condition = request.form.get("condition")
            copy_status = request.form.get("copy_status")
            notes = request.form.get("notes")
            try:
                conn.execute("BEGIN IMMEDIATE;")
                update_book_copy(
                    conn,
                    librarian,
                    copy_id,
                    condition=condition,
                    copy_status=copy_status,
                    notes=notes,
                )
                conn.commit()
                flash("Physical copy updated.", "success")
            except PermissionError:
                conn.rollback()
                conn.close()
                abort(403)
            except Exception as exc:
                conn.rollback()
                flash(f"Update blocked: {exc}", "error")
            conn.close()
            return redirect(url_for("librarian.inventory"))

    branch_filter = request.args.get("library_id", "all").strip()
    status_filter = request.args.get("status", "all").strip()
    q = request.args.get("q", "").strip().lower()

    if not auth_branch_ids:
        copies = []
    else:
        ph = ",".join("?" for _ in auth_branch_ids)
        rows = conn.execute(
            f"""
            SELECT bc.*, b.title AS book_title, b.author AS book_author, l.name AS library_name
            FROM book_copies bc
            JOIN books b ON b.id = bc.book_id
            JOIN libraries l ON l.id = bc.library_id
            WHERE bc.library_id IN ({ph})
            ORDER BY bc.id DESC
            """,
            tuple(auth_branch_ids),
        ).fetchall()
        copies = []
        for r in rows:
            item = dict(r)
            if branch_filter != "all" and str(item["library_id"]) != branch_filter:
                continue
            if status_filter != "all" and item["copy_status"] != status_filter:
                continue
            if q and q not in f"{item['book_title']} {item['book_author']} {item['accession_number']}".lower():
                continue
            copies.append(item)

    all_books = [
        dict(r) for r in conn.execute("SELECT id, title, author FROM books WHERE is_archived = 0 ORDER BY title ASC").fetchall()
    ]
    conn.close()
    return render_template(
        "librarian/inventory.html",
        copies=copies,
        all_books=all_books,
        auth_branches=auth_branches,
        conditions=COPY_CONDITIONS,
        copy_statuses=COPY_STATUSES,
        branch_filter=branch_filter,
        status_filter=status_filter,
        q=request.args.get("q", ""),
    )


# ----------------------------------------------------------------------
# Reservations, Checkouts, Renewals & Returns Management
# ----------------------------------------------------------------------

@librarian_bp.route("/reservations", methods=["GET", "POST"])
@librarian_required
def reservations():
    conn = get_db()
    librarian = get_current_user()
    expire_stale_reservations(conn)
    conn.commit()
    now_dt = datetime.now(timezone.utc)

    policies = get_library_policies(conn)
    default_loan_days = policies["loan_period_days"]
    auth_branches = get_authorized_branches_for_librarian(conn, librarian)
    auth_branch_ids = [b["id"] for b in auth_branches]

    if request.method == "POST":
        action = request.form.get("action")
        book_id = request.form.get("book_id", type=int)
        reservation_id = request.form.get("reservation_id", type=int)
        borrowing_id = request.form.get("borrowing_id", type=int)

        if action == "approve_checkout":
            due_days = request.form.get("loan_days", type=int) or default_loan_days
            try:
                conn.execute("BEGIN IMMEDIATE;")
                res = approve_and_checkout(
                    conn,
                    librarian,
                    reservation_id=reservation_id,
                    book_id=book_id,
                    loan_days=due_days,
                )
                conn.commit()
                flash(f'Approved and checked out "{res["title"]}". Due on {res["due_date"][:10]}.', "success")
            except BorrowingError as err:
                conn.rollback()
                if err.status_code == 403:
                    conn.close()
                    abort(403)
                flash(err.message, "error")
            except Exception:
                conn.rollback()
                flash("Could not complete checkout due to a database conflict.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

        if action == "reject_reservation":
            reason = (request.form.get("reason") or "Rejected by librarian").strip()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                res = reject_reservation(
                    conn,
                    librarian,
                    reservation_id=reservation_id,
                    book_id=book_id,
                    reason=reason,
                )
                conn.commit()
                flash(f'Reservation for "{res["title"]}" rejected; copy is Available again.', "success")
            except BorrowingError as err:
                conn.rollback()
                if err.status_code == 403:
                    conn.close()
                    abort(403)
                flash(err.message, "error")
            except Exception:
                conn.rollback()
                flash("Error rejecting reservation.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

        if action == "direct_checkout":
            user_id = request.form.get("user_id", type=int)
            library_id = request.form.get("library_id", type=int)
            due_days = request.form.get("loan_days", type=int) or default_loan_days
            try:
                conn.execute("BEGIN IMMEDIATE;")
                res = direct_checkout(
                    conn,
                    librarian,
                    book_id=book_id,
                    borrower_user_id=user_id,
                    library_id=library_id,
                    loan_days=due_days,
                )
                conn.commit()
                flash(f'Checked out book to {res["borrower_name"]} (due {res["due_date"][:10]}).', "success")
            except BorrowingError as err:
                conn.rollback()
                if err.status_code == 403:
                    conn.close()
                    abort(403)
                flash(err.message, "error")
            except Exception:
                conn.rollback()
                flash("Could not check out book.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

        if action == "mark_returned":
            try:
                conn.execute("BEGIN IMMEDIATE;")
                process_return(conn, librarian, borrowing_id)
                conn.commit()
                flash("Book marked as returned and is now Available.", "success")
            except BorrowingError as err:
                conn.rollback()
                if err.status_code == 403:
                    conn.close()
                    abort(403)
                flash(err.message, "error")
            except Exception:
                conn.rollback()
                flash("Error marking book as returned.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

        if action == "renew_loan":
            try:
                conn.execute("BEGIN IMMEDIATE;")
                res = renew_borrowing(conn, borrowing_id, librarian, is_librarian=True)
                conn.commit()
                flash(f'Loan renewed until {res["new_due_date"][:10]}.', "success")
            except BorrowingError as err:
                conn.rollback()
                if err.status_code == 403:
                    conn.close()
                    abort(403)
                flash(err.message, "error")
            except Exception:
                conn.rollback()
                flash("Could not renew loan.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

        if action == "send_overdue_reminders":
            active_loans = conn.execute(
                """
                SELECT br.*, b.title AS book_title
                FROM borrowings br
                JOIN books b ON b.id = br.book_id
                WHERE br.status = 'Checked Out' AND br.user_id IS NOT NULL
                """
            ).fetchall()
            sent = 0
            for loan in active_loans:
                if loan["library_id"] and loan["library_id"] not in auth_branch_ids:
                    continue
                due_dt = parse_iso_date(loan["due_date"])
                if not due_dt:
                    continue
                if due_dt < now_dt:
                    create_notification(
                        conn,
                        loan["user_id"],
                        "Overdue Book Reminder",
                        f'"{loan["book_title"]}" was due on {loan["due_date"][:10]}. Please return it to your library branch as soon as possible.',
                        "/account#borrowed",
                    )
                    sent += 1
                elif (due_dt - now_dt).days <= 2:
                    create_notification(
                        conn,
                        loan["user_id"],
                        "Upcoming Due Date",
                        f'Reminder: "{loan["book_title"]}" is due on {loan["due_date"][:10]}.',
                        "/account#borrowed",
                    )
                    sent += 1
            conn.commit()
            flash(f"Sent {sent} due-date / overdue reminder notification(s).", "success")
            conn.close()
            return redirect(url_for("librarian.reservations"))

    # Query branch-scoped active reservations & loans
    if auth_branch_ids:
        ph = ",".join("?" for _ in auth_branch_ids)
        active_reservations = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT r.*, b.title, b.author, l.name AS library_name, bc.accession_number
                FROM reservations r
                JOIN books b ON b.id = r.book_id
                JOIN libraries l ON l.id = r.library_id
                JOIN book_copies bc ON bc.id = r.book_copy_id
                WHERE r.reservation_status = 'Active' AND r.library_id IN ({ph})
                ORDER BY r.reserved_at DESC
                """,
                tuple(auth_branch_ids),
            ).fetchall()
        ]
        borrowed_rows = conn.execute(
            f"""
            SELECT br.*, b.title AS book_title, b.author AS book_author,
                   l.name AS library_name, bc.accession_number
            FROM borrowings br
            JOIN books b ON b.id = br.book_id
            LEFT JOIN libraries l ON l.id = br.library_id
            LEFT JOIN book_copies bc ON bc.id = br.book_copy_id
            WHERE br.status = 'Checked Out' AND (br.library_id IN ({ph}) OR br.library_id IS NULL)
            ORDER BY br.due_date ASC
            """,
            tuple(auth_branch_ids),
        ).fetchall()
        history_rows = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT br.*, b.title AS book_title, l.name AS library_name
                FROM borrowings br
                JOIN books b ON b.id = br.book_id
                LEFT JOIN libraries l ON l.id = br.library_id
                WHERE br.library_id IN ({ph}) OR br.library_id IS NULL
                ORDER BY br.id DESC LIMIT 25
                """,
                tuple(auth_branch_ids),
            ).fetchall()
        ]
        available_books = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT DISTINCT b.id, b.title, b.author
                FROM books b
                JOIN book_copies bc ON bc.book_id = b.id
                WHERE b.is_archived = 0 AND bc.copy_status = 'Available' AND bc.library_id IN ({ph})
                ORDER BY b.title ASC
                """,
                tuple(auth_branch_ids),
            ).fetchall()
        ]
    else:
        active_reservations = []
        borrowed_rows = []
        history_rows = []
        available_books = []

    currently_borrowed = []
    for r in borrowed_rows:
        item = dict(r)
        due_dt = parse_iso_date(item["due_date"])
        item["is_overdue"] = bool(due_dt and due_dt < now_dt)
        currently_borrowed.append(item)

    active_users = [
        dict(r)
        for r in conn.execute(
            "SELECT id, full_name, email FROM users WHERE role = 'user' AND is_active = 1 ORDER BY full_name ASC"
        ).fetchall()
    ]
    conn.close()

    return render_template(
        "librarian/reservations.html",
        reserved_books=active_reservations,
        currently_borrowed=currently_borrowed,
        history_rows=history_rows,
        available_books=available_books,
        active_users=active_users,
        auth_branches=auth_branches,
        default_loan_days=default_loan_days,
    )


# ----------------------------------------------------------------------
# Exchange Management & Moderation
# ----------------------------------------------------------------------

@librarian_bp.route("/exchanges", methods=["GET", "POST"])
@librarian_required
def exchanges():
    conn = get_db()
    librarian = get_current_user()

    if request.method == "POST":
        action = request.form.get("action")
        exchange_id = request.form.get("exchange_id", type=int)
        offer = conn.execute("SELECT * FROM exchanges WHERE id = ?", (exchange_id,)).fetchone()
        if not offer:
            flash("Exchange offer not found.", "error")
            conn.close()
            return redirect(url_for("librarian.exchanges"))

        now = utc_now_iso()
        if action == "remove_listing":
            reason = (request.form.get("reason") or "Removed by librarian moderation").strip()
            conn.execute(
                "UPDATE exchanges SET status = 'Cancelled', is_reported = 1, report_reason = ?, updated_at = ? WHERE id = ?",
                (reason, now, exchange_id),
            )
            conn.execute(
                "UPDATE exchange_requests SET status = 'Declined', updated_at = ? WHERE exchange_id = ? AND status = 'Pending'",
                (now, exchange_id),
            )
            if offer["book_id"]:
                conn.execute(
                    "UPDATE books SET is_archived = 1, updated_at = ? WHERE id = ?",
                    (now, offer["book_id"]),
                )
            create_notification(
                conn,
                offer["owner_user_id"],
                "Exchange Listing Removed",
                f'Your exchange listing "{offer["offered_title"]}" was cancelled by a librarian: {reason}',
                "/exchange",
            )
            log_activity(conn, librarian, "moderate_exchange", "exchange", exchange_id, f'Removed "{offer["offered_title"]}": {reason}')
            conn.commit()
            flash(f'Exchange listing "{offer["offered_title"]}" removed/cancelled.', "success")
        elif action == "clear_report":
            conn.execute(
                "UPDATE exchanges SET is_reported = 0, report_reason = '', updated_at = ? WHERE id = ?",
                (now, exchange_id),
            )
            log_activity(conn, librarian, "clear_exchange_report", "exchange", exchange_id, f'Cleared report on "{offer["offered_title"]}"')
            conn.commit()
            flash("Report flag cleared.", "success")

        conn.close()
        return redirect(url_for("librarian.exchanges"))

    status_filter = request.args.get("status", "all").strip()
    q = request.args.get("q", "").strip().lower()

    rows = conn.execute(
        """
        SELECT e.*,
               (SELECT COUNT(*) FROM exchange_requests er WHERE er.exchange_id = e.id AND er.status = 'Pending') AS pending_count,
               (SELECT COUNT(*) FROM exchange_requests er WHERE er.exchange_id = e.id) AS total_requests
        FROM exchanges e
        ORDER BY e.id DESC
        """
    ).fetchall()

    listings = []
    for r in rows:
        item = dict(r)
        if status_filter == "Reported":
            if not item["is_reported"]:
                continue
        elif status_filter != "all" and item["status"] != status_filter:
            continue
        if q:
            hay = f"{item['offered_title']} {item['author']} {item['owner_name']} {item['desired_book']}".lower()
            if q not in hay:
                continue
        listings.append(item)

    conn.close()
    return render_template(
        "librarian/exchanges.html",
        listings=listings,
        status_filter=status_filter,
        q=request.args.get("q", ""),
    )


# ----------------------------------------------------------------------
# User Management
# ----------------------------------------------------------------------

@librarian_bp.route("/users", methods=["GET", "POST"])
@librarian_required
def users():
    conn = get_db()
    librarian = get_current_user()

    if request.method == "POST":
        user_id = request.form.get("user_id", type=int)
        action = request.form.get("action")
        target = conn.execute("SELECT id, full_name, email, role, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
        if not target or target["role"] == "librarian":
            flash("Cannot modify this account.", "error")
            conn.close()
            return redirect(url_for("librarian.users"))

        new_state = 0 if action == "suspend" else 1
        conn.execute("UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?", (new_state, utc_now_iso(), user_id))
        log_activity(
            conn,
            librarian,
            "suspend_user" if new_state == 0 else "activate_user",
            "user",
            user_id,
            f"{'Suspended' if new_state == 0 else 'Reactivated'} {target['full_name']} ({target['email']})",
        )
        conn.commit()
        flash(f'Account for {target["full_name"]} has been {"suspended" if new_state == 0 else "reactivated"}.', "success")
        conn.close()
        return redirect(url_for("librarian.users"))

    q = request.args.get("q", "").strip().lower()
    inspect_id = request.args.get("inspect", type=int)

    rows = conn.execute(
        """
        SELECT id, full_name, email, neighborhood, role, is_active, created_at
        FROM users
        WHERE role = 'user'
        ORDER BY id DESC
        """
    ).fetchall()

    users_list = []
    for r in rows:
        u = dict(r)
        if q and q not in f"{u['full_name']} {u['email']} {u['neighborhood']}".lower():
            continue
        u["reservations_count"] = conn.execute(
            "SELECT COUNT(*) FROM borrowings WHERE user_id = ? OR borrower_key = ?",
            (u["id"], f"user:{u['id']}"),
        ).fetchone()[0]
        u["exchanges_count"] = conn.execute(
            "SELECT COUNT(*) FROM exchanges WHERE owner_user_id = ?", (u["id"],)
        ).fetchone()[0]
        users_list.append(u)

    inspected_user = None
    inspected_borrowings = []
    inspected_exchanges = []
    if inspect_id:
        u_row = conn.execute(
            "SELECT id, full_name, email, neighborhood, role, is_active, created_at FROM users WHERE id = ?",
            (inspect_id,),
        ).fetchone()
        if u_row:
            inspected_user = dict(u_row)
            inspected_borrowings = [
                dict(b)
                for b in conn.execute(
                    """
                    SELECT br.*, bk.title AS book_title, l.name AS library_name
                    FROM borrowings br
                    JOIN books bk ON bk.id = br.book_id
                    LEFT JOIN libraries l ON l.id = br.library_id
                    WHERE br.user_id = ? OR br.borrower_key = ?
                    ORDER BY br.id DESC
                    """,
                    (inspect_id, f"user:{inspect_id}"),
                ).fetchall()
            ]
            inspected_exchanges = [
                dict(e)
                for e in conn.execute(
                    "SELECT id, offered_title, desired_book, status, created_at FROM exchanges WHERE owner_user_id = ? ORDER BY id DESC",
                    (inspect_id,),
                ).fetchall()
            ]

    conn.close()
    return render_template(
        "librarian/users.html",
        users=users_list,
        q=request.args.get("q", ""),
        inspected_user=inspected_user,
        inspected_borrowings=inspected_borrowings,
        inspected_exchanges=inspected_exchanges,
    )


# ----------------------------------------------------------------------
# Messages / Contact Inquiries
# ----------------------------------------------------------------------

@librarian_bp.route("/messages", methods=["GET", "POST"])
@librarian_required
def messages():
    conn = get_db()
    librarian = get_current_user()

    if request.method == "POST":
        msg_id = request.form.get("message_id", type=int)
        row = conn.execute("SELECT * FROM contact_messages WHERE id = ?", (msg_id,)).fetchone()
        if row:
            new_val = 0 if row["is_resolved"] else 1
            conn.execute("UPDATE contact_messages SET is_resolved = ? WHERE id = ?", (new_val, msg_id))
            log_activity(conn, librarian, "toggle_contact_message", "contact_message", msg_id, f"Marked message #{msg_id} {'resolved' if new_val else 'open'}")
            conn.commit()
            flash("Contact inquiry status updated.", "success")
        conn.close()
        return redirect(url_for("librarian.messages"))

    inquiries = [
        dict(r) for r in conn.execute("SELECT * FROM contact_messages ORDER BY id DESC").fetchall()
    ]
    conn.close()
    return render_template("librarian/messages.html", inquiries=inquiries)


# ----------------------------------------------------------------------
# Comprehensive Reports & CSV Exports
# ----------------------------------------------------------------------

def _build_reports_data(conn, start_date="", end_date="", library_id=None):
    """Run real SQLite report queries with optional date-range and branch filtering."""
    now_dt = datetime.now(timezone.utc)
    br_conds = ["1=1"]
    br_params = []
    if start_date:
        br_conds.append("substr(COALESCE(br.checkout_date, br.reserved_at), 1, 10) >= ?")
        br_params.append(start_date)
    if end_date:
        br_conds.append("substr(COALESCE(br.checkout_date, br.reserved_at), 1, 10) <= ?")
        br_params.append(end_date)
    if library_id:
        br_conds.append("br.library_id = ?")
        br_params.append(library_id)
    br_where = " AND ".join(br_conds)

    daily_borrowing = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT substr(COALESCE(br.checkout_date, br.reserved_at), 1, 10) AS day, COUNT(*) AS count
            FROM borrowings br
            WHERE {br_where}
            GROUP BY day
            ORDER BY day DESC
            LIMIT 14
            """,
            tuple(br_params),
        ).fetchall()
    ]

    monthly_borrowing = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT substr(COALESCE(br.checkout_date, br.reserved_at), 1, 7) AS month, COUNT(*) AS count
            FROM borrowings br
            WHERE {br_where}
            GROUP BY month
            ORDER BY month DESC
            LIMIT 12
            """,
            tuple(br_params),
        ).fetchall()
    ]

    most_borrowed = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT b.title, b.author, b.category, COUNT(br.id) AS borrow_count
            FROM books b
            LEFT JOIN borrowings br ON br.book_id = b.id AND ({br_where})
            WHERE b.is_archived = 0
            GROUP BY b.id
            ORDER BY borrow_count DESC, b.id ASC
            LIMIT 10
            """,
            tuple(br_params),
        ).fetchall()
    ]

    popular_categories = [
        dict(r)
        for r in conn.execute(
            """
            SELECT category, COUNT(*) AS book_count
            FROM books
            WHERE is_archived = 0
            GROUP BY category
            ORDER BY book_count DESC, category ASC
            LIMIT 12
            """
        ).fetchall()
    ]

    active_readers = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT u.id, u.full_name, u.email, COUNT(br.id) AS loan_count
            FROM users u
            JOIN borrowings br ON br.user_id = u.id
            WHERE {br_where}
            GROUP BY u.id
            ORDER BY loan_count DESC
            LIMIT 10
            """,
            tuple(br_params),
        ).fetchall()
    ]

    borrowed_rows = conn.execute(
        f"""
        SELECT br.*, b.title AS book_title, l.name AS library_name
        FROM borrowings br
        JOIN books b ON b.id = br.book_id
        LEFT JOIN libraries l ON l.id = br.library_id
        WHERE br.status = 'Checked Out' AND ({br_where})
        ORDER BY br.due_date ASC
        """,
        tuple(br_params),
    ).fetchall()
    currently_borrowed = []
    overdue_books = []
    for r in borrowed_rows:
        item = dict(r)
        due_dt = parse_iso_date(item["due_date"])
        if due_dt and due_dt < now_dt:
            overdue_books.append(item)
        currently_borrowed.append(item)

    branch_utilization = get_all_libraries(conn, active_only=False)

    inventory_distribution = [
        dict(r)
        for r in conn.execute(
            """
            SELECT copy_status, COUNT(*) AS count
            FROM book_copies
            GROUP BY copy_status
            ORDER BY count DESC
            """
        ).fetchall()
    ]

    reservation_activity = [
        dict(r)
        for r in conn.execute(
            """
            SELECT reservation_status, COUNT(*) AS count
            FROM reservations
            GROUP BY reservation_status
            ORDER BY count DESC
            """
        ).fetchall()
    ]

    completed_exchanges = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM exchanges WHERE status = 'Completed' ORDER BY updated_at DESC LIMIT 20"
        ).fetchall()
    ]
    recent_donations = [
        dict(r)
        for r in conn.execute("SELECT * FROM donations ORDER BY id DESC LIMIT 20").fetchall()
    ]

    return {
        "total_books": conn.execute("SELECT COUNT(*) FROM books WHERE is_archived = 0").fetchone()[0],
        "daily_borrowing": daily_borrowing,
        "monthly_borrowing": monthly_borrowing,
        "most_borrowed": most_borrowed,
        "popular_categories": popular_categories,
        "active_readers": active_readers,
        "currently_borrowed": currently_borrowed,
        "overdue_books": overdue_books,
        "branch_utilization": branch_utilization,
        "inventory_distribution": inventory_distribution,
        "reservation_activity": reservation_activity,
        "completed_exchanges": completed_exchanges,
        "recent_donations": recent_donations,
    }


@librarian_bp.route("/reports")
@librarian_required
def reports():
    conn = get_db()
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    library_id = request.args.get("library_id", type=int)

    data = _build_reports_data(conn, start_date=start_date, end_date=end_date, library_id=library_id)
    libraries = get_all_libraries(conn, active_only=False)
    conn.close()

    return render_template(
        "librarian/reports.html",
        libraries=libraries,
        start_date=start_date,
        end_date=end_date,
        selected_library_id=library_id,
        **data,
    )


@librarian_bp.route("/reports/export")
@librarian_required
def export_reports_csv():
    conn = get_db()
    report_type = request.args.get("report", "most_borrowed").strip()
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    library_id = request.args.get("library_id", type=int)

    data = _build_reports_data(conn, start_date=start_date, end_date=end_date, library_id=library_id)
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)

    if report_type == "overdue":
        writer.writerow(["Borrowing ID", "Book Title", "Borrower", "Email", "Branch", "Checkout Date", "Due Date"])
        for row in data["overdue_books"]:
            writer.writerow([
                row["id"],
                row["book_title"],
                row["borrower_name"],
                row.get("borrower_email", ""),
                row.get("library_name", ""),
                (row.get("checkout_date") or "")[:10],
                (row.get("due_date") or "")[:10],
            ])
    elif report_type == "daily_borrowing":
        writer.writerow(["Date", "Borrowing Events"])
        for row in data["daily_borrowing"]:
            writer.writerow([row["day"], row["count"]])
    elif report_type == "monthly_borrowing":
        writer.writerow(["Month", "Borrowing Events"])
        for row in data["monthly_borrowing"]:
            writer.writerow([row["month"], row["count"]])
    elif report_type == "branch_utilization":
        writer.writerow(["Branch ID", "Branch Name", "Distinct Titles", "Total Copies", "Available", "Reserved", "Borrowed"])
        for row in data["branch_utilization"]:
            writer.writerow([
                row["id"],
                row["name"],
                row["distinct_titles"],
                row["total_copies"],
                row["available_copies"] or 0,
                row["reserved_copies"] or 0,
                row["borrowed_copies"] or 0,
            ])
    elif report_type == "active_readers":
        writer.writerow(["User ID", "Reader Name", "Email", "Borrowing Count"])
        for row in data["active_readers"]:
            writer.writerow([row["id"], row["full_name"], row["email"], row["loan_count"]])
    else:
        report_type = "most_borrowed"
        writer.writerow(["Title", "Author", "Category", "Borrow Count"])
        for row in data["most_borrowed"]:
            writer.writerow([row["title"], row["author"], row["category"], row["borrow_count"]])

    csv_bytes = output.getvalue()
    return Response(
        csv_bytes,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=library_{report_type}_report.csv"},
    )


# ----------------------------------------------------------------------
# Settings & Category Management
# ----------------------------------------------------------------------

@librarian_bp.route("/settings", methods=["GET", "POST"])
@librarian_required
def settings():
    conn = get_db()
    librarian = get_current_user()

    if request.method == "POST":
        action = request.form.get("action")
        now = utc_now_iso()

        if action == "save_settings":
            for key in (
                "library_name",
                "loan_period_days",
                "max_reservations_per_user",
                "max_active_loans_per_user",
                "reservation_expiry_days",
                "max_renewals",
                "exchange_meeting_note",
            ):
                val = (request.form.get(key) or "").strip()
                if val:
                    conn.execute(
                        """
                        INSERT INTO library_settings (key, value, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                        """,
                        (key, val, now),
                    )
            log_activity(conn, librarian, "update_settings", "settings", None, "Updated library policy settings")
            conn.commit()
            flash("Library settings saved.", "success")

        elif action == "add_category":
            name = (request.form.get("category_name") or "").strip()
            description = (request.form.get("category_description") or "").strip()
            if len(name) < 2:
                flash("Category name must be at least 2 characters.", "error")
            else:
                exists = conn.execute("SELECT id FROM categories WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
                if exists:
                    conn.execute("UPDATE categories SET is_active = 1, description = ? WHERE id = ?", (description, exists["id"]))
                    flash(f'Category "{name}" reactivated.', "success")
                else:
                    conn.execute(
                        "INSERT INTO categories (name, description, is_active, created_at) VALUES (?, ?, 1, ?)",
                        (name, description, now),
                    )
                    log_activity(conn, librarian, "add_category", "category", None, f'Added category "{name}"')
                    flash(f'Category "{name}" added.', "success")
                conn.commit()

        elif action == "edit_category":
            cat_id = request.form.get("category_id", type=int)
            new_name = (request.form.get("category_name") or "").strip()
            new_desc = (request.form.get("category_description") or "").strip()
            old_row = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
            if old_row and len(new_name) >= 2:
                conn.execute("UPDATE categories SET name = ?, description = ? WHERE id = ?", (new_name, new_desc, cat_id))
                conn.execute("UPDATE books SET category = ? WHERE category = ?", (new_name, old_row["name"]))
                log_activity(conn, librarian, "edit_category", "category", cat_id, f'Renamed "{old_row["name"]}" to "{new_name}"')
                conn.commit()
                flash(f'Category updated to "{new_name}".', "success")
            else:
                flash("Please provide a valid category name.", "error")

        elif action == "toggle_category":
            cat_id = request.form.get("category_id", type=int)
            row = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
            if row:
                new_active = 0 if row["is_active"] else 1
                conn.execute("UPDATE categories SET is_active = ? WHERE id = ?", (new_active, cat_id))
                conn.commit()
                flash(f'Category "{row["name"]}" {"activated" if new_active else "deactivated"}.', "success")

        conn.close()
        return redirect(url_for("librarian.settings"))

    settings_rows = conn.execute("SELECT key, value FROM library_settings").fetchall()
    settings_map = {r["key"]: r["value"] for r in settings_rows}
    categories = [dict(r) for r in conn.execute("SELECT * FROM categories ORDER BY name ASC").fetchall()]
    conn.close()
    return render_template("librarian/settings.html", settings=settings_map, categories=categories)
