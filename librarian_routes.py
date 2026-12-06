"""Librarian Portal Blueprint for the Digital Public Library and Book Exchange System."""

from datetime import datetime, timedelta, timezone
from flask import (
    Blueprint,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from database import CANONICAL_AVAILABILITIES
from utils import (
    COVER_THEMES,
    EMAIL_REGEX,
    create_notification,
    get_active_categories,
    get_current_user,
    get_db,
    librarian_required,
    log_activity,
    parse_iso_date,
    save_uploaded_cover,
    utc_now_iso,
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
        return render_template(
            "librarian/setup.html",
            setup_locked=True,
            error=None,
        ), 403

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
                    INSERT INTO users (full_name, email, password_hash, neighborhood, role, is_active, created_at)
                    VALUES (?, ?, ?, 'Main Reading Room', 'librarian', 1, ?)
                    """,
                    (full_name, email, generate_password_hash(password), now),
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
    now_dt = datetime.now(timezone.utc)

    borrowed_rows = conn.execute(
        "SELECT id, due_date FROM borrowings WHERE status = 'Checked Out'"
    ).fetchall()
    overdue_count = sum(
        1 for r in borrowed_rows if (parse_iso_date(r["due_date"]) or now_dt) < now_dt
    )

    stats = {
        "total_books": conn.execute("SELECT COUNT(*) FROM books WHERE is_archived = 0").fetchone()[0],
        "available_books": conn.execute(
            "SELECT COUNT(*) FROM books WHERE is_archived = 0 AND availability = 'Available'"
        ).fetchone()[0],
        "reserved_books": conn.execute(
            "SELECT COUNT(*) FROM books WHERE is_archived = 0 AND availability = 'Reserved'"
        ).fetchone()[0],
        "borrowed_books": conn.execute(
            "SELECT COUNT(*) FROM books WHERE is_archived = 0 AND availability = 'Borrowed / Checked Out'"
        ).fetchone()[0],
        "active_exchanges": conn.execute(
            "SELECT COUNT(*) FROM exchanges WHERE status IN ('Open', 'Requested', 'Accepted')"
        ).fetchone()[0],
        "pending_exchange_requests": conn.execute(
            "SELECT COUNT(*) FROM exchange_requests WHERE status = 'Pending'"
        ).fetchone()[0],
        "total_users": conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'user'"
        ).fetchone()[0],
        "overdue_books": overdue_count,
    }

    recent_logs = conn.execute(
        "SELECT * FROM activity_logs ORDER BY id DESC LIMIT 12"
    ).fetchall()
    pending_reservations = conn.execute(
        """
        SELECT b.id, b.title, b.author, b.reserved_by_name, b.reserved_at
        FROM books b
        WHERE b.is_archived = 0 AND b.availability = 'Reserved'
        ORDER BY b.reserved_at DESC LIMIT 6
        """
    ).fetchall()
    conn.close()

    return render_template(
        "librarian/dashboard.html",
        stats=stats,
        recent_logs=[dict(r) for r in recent_logs],
        pending_reservations=[dict(r) for r in pending_reservations],
    )


# ----------------------------------------------------------------------
# Book Management
# ----------------------------------------------------------------------

@librarian_bp.route("/books", methods=["GET", "POST"])
@librarian_required
def books():
    conn = get_db()
    librarian = get_current_user()

    if request.method == "POST":
        action = request.form.get("action", "add")

        if action == "add":
            title = (request.form.get("title") or "").strip()
            author = (request.form.get("author") or "").strip()
            category = (request.form.get("category") or "").strip()
            tags = (request.form.get("tags") or "").strip()
            description = (request.form.get("description") or "").strip()
            shelf_section = request.form.get("shelf_section", "browse")
            availability = request.form.get("availability", "Available")
            cover_theme = request.form.get("cover_theme", "burgundy")
            edition_year = (request.form.get("edition_year") or "").strip()

            if len(title) < 2 or len(author) < 2 or not category or len(description) < 5:
                flash("Please fill in title, author, category, and a short description.", "error")
                conn.close()
                return redirect(url_for("librarian.books"))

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
                return redirect(url_for("librarian.books"))

            now = utc_now_iso()
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO books (
                    title, author, category, tags, description, shelf_section,
                    availability, cover_theme, cover_image, edition_year, is_archived, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    title,
                    author,
                    category,
                    tags,
                    description,
                    shelf_section,
                    availability,
                    cover_theme,
                    cover_path or "",
                    edition_year,
                    now,
                ),
            )
            book_id = cur.lastrowid
            log_activity(conn, librarian, "add_book", "book", book_id, f"Added '{title}' by {author}")
            conn.commit()
            conn.close()
            flash(f'Book "{title}" added to the library catalog.', "success")
            return redirect(url_for("librarian.books"))

        if action == "edit":
            book_id = request.form.get("book_id", type=int)
            title = (request.form.get("title") or "").strip()
            author = (request.form.get("author") or "").strip()
            category = (request.form.get("category") or "").strip()
            tags = (request.form.get("tags") or "").strip()
            description = (request.form.get("description") or "").strip()
            shelf_section = request.form.get("shelf_section", "browse")
            availability = request.form.get("availability", "Available")
            cover_theme = request.form.get("cover_theme", "burgundy")
            edition_year = (request.form.get("edition_year") or "").strip()

            existing = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not existing:
                flash("Book not found.", "error")
                conn.close()
                return redirect(url_for("librarian.books"))

            if len(title) < 2 or len(author) < 2 or not category or len(description) < 5:
                flash("Title, author, category, and description are required.", "error")
                conn.close()
                return redirect(url_for("librarian.books", edit=book_id))

            if availability not in CANONICAL_AVAILABILITIES:
                availability = existing["availability"]
            if shelf_section not in ("browse", "reserve_exchange"):
                shelf_section = existing["shelf_section"]
            if cover_theme not in COVER_THEMES:
                cover_theme = existing["cover_theme"]

            cover_path, upload_err = save_uploaded_cover(request.files.get("cover_image"))
            if upload_err:
                flash(upload_err, "error")
                conn.close()
                return redirect(url_for("librarian.books", edit=book_id))

            final_cover = cover_path if cover_path else existing["cover_image"]
            clear_res = availability in ("Available", "Exchanged")

            conn.execute(
                """
                UPDATE books
                SET title = ?, author = ?, category = ?, tags = ?, description = ?,
                    shelf_section = ?, availability = ?, cover_theme = ?, cover_image = ?,
                    edition_year = ?, updated_at = ?,
                    reserved_by = CASE WHEN ? THEN NULL ELSE reserved_by END,
                    reserved_by_name = CASE WHEN ? THEN NULL ELSE reserved_by_name END,
                    reserved_at = CASE WHEN ? THEN NULL ELSE reserved_at END
                WHERE id = ?
                """,
                (
                    title,
                    author,
                    category,
                    tags,
                    description,
                    shelf_section,
                    availability,
                    cover_theme,
                    final_cover,
                    edition_year,
                    utc_now_iso(),
                    1 if clear_res else 0,
                    1 if clear_res else 0,
                    1 if clear_res else 0,
                    book_id,
                ),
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
            has_exchanges = conn.execute(
                "SELECT COUNT(*) FROM exchanges WHERE book_id = ?", (book_id,)
            ).fetchone()[0]
            is_active_hold = book["availability"] in ("Reserved", "Borrowed / Checked Out", "Exchange Pending")

            if has_borrowings > 0 or has_exchanges > 0 or is_active_hold:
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

    rows = conn.execute("SELECT * FROM books ORDER BY id DESC").fetchall()
    filtered = []
    for r in rows:
        b = dict(r)
        if not show_archived and b["is_archived"]:
            continue
        if q:
            hay = f"{b['title']} {b['author']} {b['category']} {b.get('tags', '')}".lower()
            if q not in hay:
                continue
        if cat_filter != "all" and b["category"] != cat_filter:
            continue
        if avail_filter != "all" and b["availability"] != avail_filter:
            continue
        filtered.append(b)

    edit_book = None
    if edit_id:
        erow = conn.execute("SELECT * FROM books WHERE id = ?", (edit_id,)).fetchone()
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
        edit_book=edit_book,
        q=request.args.get("q", ""),
        cat_filter=cat_filter,
        avail_filter=avail_filter,
        show_archived=show_archived,
    )


# ----------------------------------------------------------------------
# Reservations, Checkout & Returns Management
# ----------------------------------------------------------------------

@librarian_bp.route("/reservations", methods=["GET", "POST"])
@librarian_required
def reservations():
    conn = get_db()
    librarian = get_current_user()
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()

    loan_days_row = conn.execute(
        "SELECT value FROM library_settings WHERE key = 'loan_period_days'"
    ).fetchone()
    default_loan_days = int(loan_days_row["value"]) if loan_days_row and loan_days_row["value"].isdigit() else 14

    if request.method == "POST":
        action = request.form.get("action")
        book_id = request.form.get("book_id", type=int)
        borrowing_id = request.form.get("borrowing_id", type=int)

        if action == "approve_checkout":
            due_days = request.form.get("loan_days", type=int) or default_loan_days
            due_date = (now_dt + timedelta(days=max(1, min(due_days, 90)))).isoformat()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
                if not book or book["availability"] != "Reserved":
                    conn.rollback()
                    flash("This book is no longer in Reserved status.", "error")
                    conn.close()
                    return redirect(url_for("librarian.reservations"))

                existing_active = conn.execute(
                    "SELECT id FROM borrowings WHERE book_id = ? AND status = 'Checked Out'",
                    (book_id,),
                ).fetchone()
                if existing_active:
                    conn.rollback()
                    flash("This book is already checked out to another reader.", "error")
                    conn.close()
                    return redirect(url_for("librarian.reservations"))

                pending_b = conn.execute(
                    "SELECT * FROM borrowings WHERE book_id = ? AND status = 'Reserved' ORDER BY id DESC LIMIT 1",
                    (book_id,),
                ).fetchone()

                if pending_b:
                    conn.execute(
                        """
                        UPDATE borrowings
                        SET status = 'Checked Out', approved_at = ?, checkout_date = ?, due_date = ?, librarian_id = ?
                        WHERE id = ?
                        """,
                        (now_iso, now_iso, due_date, librarian["id"], pending_b["id"]),
                    )
                    target_uid = pending_b["user_id"]
                else:
                    uid = None
                    if (book["reserved_by"] or "").startswith("user:"):
                        uid = int(book["reserved_by"].split(":", 1)[1])
                    conn.execute(
                        """
                        INSERT INTO borrowings (
                            book_id, user_id, borrower_key, borrower_name, status,
                            reserved_at, approved_at, checkout_date, due_date, librarian_id
                        )
                        VALUES (?, ?, ?, ?, 'Checked Out', ?, ?, ?, ?, ?)
                        """,
                        (
                            book_id,
                            uid,
                            book["reserved_by"] or "",
                            book["reserved_by_name"] or "Reader",
                            book["reserved_at"] or now_iso,
                            now_iso,
                            now_iso,
                            due_date,
                            librarian["id"],
                        ),
                    )
                    target_uid = uid

                conn.execute(
                    "UPDATE books SET availability = 'Borrowed / Checked Out', updated_at = ? WHERE id = ?",
                    (now_iso, book_id),
                )
                create_notification(
                    conn,
                    target_uid,
                    "Book Checked Out",
                    f'Your reservation for "{book["title"]}" was approved and checked out. Due date: {due_date[:10]}.',
                    "/account",
                )
                log_activity(
                    conn,
                    librarian,
                    "approve_checkout",
                    "book",
                    book_id,
                    f'Checked out "{book["title"]}" to {book["reserved_by_name"] or "Reader"} (due {due_date[:10]})',
                )
                conn.commit()
                flash(f'Approved and checked out "{book["title"]}". Due on {due_date[:10]}.', "success")
            except Exception:
                conn.rollback()
                flash("Could not complete checkout due to a database conflict.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

        if action == "reject_reservation":
            try:
                conn.execute("BEGIN IMMEDIATE;")
                book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
                if not book or book["availability"] != "Reserved":
                    conn.rollback()
                    flash("Book is not currently reserved.", "error")
                    conn.close()
                    return redirect(url_for("librarian.reservations"))

                pending_b = conn.execute(
                    "SELECT * FROM borrowings WHERE book_id = ? AND status = 'Reserved' ORDER BY id DESC LIMIT 1",
                    (book_id,),
                ).fetchone()
                target_uid = pending_b["user_id"] if pending_b else None
                if pending_b:
                    conn.execute(
                        "UPDATE borrowings SET status = 'Rejected', librarian_id = ?, notes = 'Rejected by librarian' WHERE id = ?",
                        (librarian["id"], pending_b["id"]),
                    )

                conn.execute(
                    """
                    UPDATE books
                    SET availability = 'Available', reserved_by = NULL, reserved_by_name = NULL, reserved_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (now_iso, book_id),
                )
                create_notification(
                    conn,
                    target_uid,
                    "Reservation Declined",
                    f'Your reservation request for "{book["title"]}" was declined by the librarian.',
                    "/books",
                )
                log_activity(conn, librarian, "reject_reservation", "book", book_id, f'Rejected reservation for "{book["title"]}"')
                conn.commit()
                flash(f'Reservation for "{book["title"]}" rejected; book is Available again.', "success")
            except Exception:
                conn.rollback()
                flash("Error rejecting reservation.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

        if action == "direct_checkout":
            user_id = request.form.get("user_id", type=int)
            due_days = request.form.get("loan_days", type=int) or default_loan_days
            due_date = (now_dt + timedelta(days=max(1, min(due_days, 90)))).isoformat()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                book = conn.execute("SELECT * FROM books WHERE id = ? AND is_archived = 0", (book_id,)).fetchone()
                borrower = conn.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (user_id,)).fetchone()
                if not book or not borrower:
                    conn.rollback()
                    flash("Please select a valid available book and active reader.", "error")
                    conn.close()
                    return redirect(url_for("librarian.reservations"))
                if book["availability"] != "Available":
                    conn.rollback()
                    flash(f'"{book["title"]}" is currently {book["availability"]} and cannot be checked out.', "error")
                    conn.close()
                    return redirect(url_for("librarian.reservations"))

                conn.execute(
                    """
                    INSERT INTO borrowings (
                        book_id, user_id, borrower_key, borrower_name, borrower_email, status,
                        reserved_at, approved_at, checkout_date, due_date, librarian_id
                    )
                    VALUES (?, ?, ?, ?, ?, 'Checked Out', ?, ?, ?, ?, ?)
                    """,
                    (
                        book_id,
                        borrower["id"],
                        f"user:{borrower['id']}",
                        borrower["full_name"],
                        borrower["email"],
                        now_iso,
                        now_iso,
                        now_iso,
                        due_date,
                        librarian["id"],
                    ),
                )
                conn.execute(
                    """
                    UPDATE books
                    SET availability = 'Borrowed / Checked Out', reserved_by = ?, reserved_by_name = ?, reserved_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (f"user:{borrower['id']}", borrower["full_name"], now_iso, now_iso, book_id),
                )
                create_notification(
                    conn,
                    borrower["id"],
                    "Book Checked Out",
                    f'"{book["title"]}" has been checked out to your card. Due date: {due_date[:10]}.',
                    "/account",
                )
                log_activity(
                    conn,
                    librarian,
                    "direct_checkout",
                    "book",
                    book_id,
                    f'Checked out "{book["title"]}" to {borrower["full_name"]}',
                )
                conn.commit()
                flash(f'Checked out "{book["title"]}" to {borrower["full_name"]}.', "success")
            except Exception:
                conn.rollback()
                flash("Could not check out book.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

        if action == "mark_returned":
            try:
                conn.execute("BEGIN IMMEDIATE;")
                borrowing = conn.execute("SELECT * FROM borrowings WHERE id = ?", (borrowing_id,)).fetchone()
                if not borrowing or borrowing["status"] != "Checked Out":
                    conn.rollback()
                    flash("Active borrowing record not found.", "error")
                    conn.close()
                    return redirect(url_for("librarian.reservations"))

                book = conn.execute("SELECT * FROM books WHERE id = ?", (borrowing["book_id"],)).fetchone()
                conn.execute(
                    "UPDATE borrowings SET status = 'Returned', returned_at = ?, librarian_id = ? WHERE id = ?",
                    (now_iso, librarian["id"], borrowing_id),
                )
                conn.execute(
                    """
                    UPDATE books
                    SET availability = 'Available', reserved_by = NULL, reserved_by_name = NULL, reserved_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (now_iso, borrowing["book_id"]),
                )
                create_notification(
                    conn,
                    borrowing["user_id"],
                    "Book Returned",
                    f'Thank you for returning "{book["title"] if book else "your book"}".',
                    "/account",
                )
                log_activity(
                    conn,
                    librarian,
                    "mark_returned",
                    "book",
                    borrowing["book_id"],
                    f'Marked "{book["title"] if book else borrowing["book_id"]}" returned by {borrowing["borrower_name"]}',
                )
                conn.commit()
                flash("Book marked as returned and is now Available.", "success")
            except Exception:
                conn.rollback()
                flash("Error marking book as returned.", "error")
            conn.close()
            return redirect(url_for("librarian.reservations"))

    reserved_books = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM books WHERE is_archived = 0 AND availability = 'Reserved' ORDER BY reserved_at DESC"
        ).fetchall()
    ]

    borrowed_rows = conn.execute(
        """
        SELECT br.*, b.title AS book_title, b.author AS book_author
        FROM borrowings br
        JOIN books b ON b.id = br.book_id
        WHERE br.status = 'Checked Out'
        ORDER BY br.due_date ASC
        """
    ).fetchall()
    currently_borrowed = []
    for r in borrowed_rows:
        item = dict(r)
        due_dt = parse_iso_date(item["due_date"])
        item["is_overdue"] = bool(due_dt and due_dt < now_dt)
        currently_borrowed.append(item)

    history_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT br.*, b.title AS book_title
            FROM borrowings br
            JOIN books b ON b.id = br.book_id
            ORDER BY br.id DESC LIMIT 20
            """
        ).fetchall()
    ]

    available_books = [
        dict(r)
        for r in conn.execute(
            "SELECT id, title, author FROM books WHERE is_archived = 0 AND availability = 'Available' ORDER BY title ASC"
        ).fetchall()
    ]
    active_users = [
        dict(r)
        for r in conn.execute(
            "SELECT id, full_name, email FROM users WHERE role = 'user' AND is_active = 1 ORDER BY full_name ASC"
        ).fetchall()
    ]
    conn.close()

    return render_template(
        "librarian/reservations.html",
        reserved_books=reserved_books,
        currently_borrowed=currently_borrowed,
        history_rows=history_rows,
        available_books=available_books,
        active_users=active_users,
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
        conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_state, user_id))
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
                    SELECT br.*, bk.title AS book_title
                    FROM borrowings br
                    JOIN books bk ON bk.id = br.book_id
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
# Reports
# ----------------------------------------------------------------------

@librarian_bp.route("/reports")
@librarian_required
def reports():
    conn = get_db()
    now_dt = datetime.now(timezone.utc)

    total_books = conn.execute("SELECT COUNT(*) FROM books WHERE is_archived = 0").fetchone()[0]
    most_borrowed = [
        dict(r)
        for r in conn.execute(
            """
            SELECT b.title, b.author, b.category, COUNT(br.id) AS borrow_count
            FROM books b
            LEFT JOIN borrowings br ON br.book_id = b.id
            WHERE b.is_archived = 0
            GROUP BY b.id
            ORDER BY borrow_count DESC, b.id ASC
            LIMIT 8
            """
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
            LIMIT 10
            """
        ).fetchall()
    ]
    borrowed_rows = conn.execute(
        """
        SELECT br.*, b.title AS book_title
        FROM borrowings br
        JOIN books b ON b.id = br.book_id
        WHERE br.status = 'Checked Out'
        ORDER BY br.due_date ASC
        """
    ).fetchall()
    currently_borrowed = []
    overdue_books = []
    for r in borrowed_rows:
        item = dict(r)
        due_dt = parse_iso_date(item["due_date"])
        if due_dt and due_dt < now_dt:
            overdue_books.append(item)
        currently_borrowed.append(item)

    completed_exchanges = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM exchanges WHERE status = 'Completed' ORDER BY updated_at DESC LIMIT 15"
        ).fetchall()
    ]
    recent_donations = [
        dict(r)
        for r in conn.execute("SELECT * FROM donations ORDER BY id DESC LIMIT 15").fetchall()
    ]
    conn.close()

    return render_template(
        "librarian/reports.html",
        total_books=total_books,
        most_borrowed=most_borrowed,
        popular_categories=popular_categories,
        currently_borrowed=currently_borrowed,
        overdue_books=overdue_books,
        completed_exchanges=completed_exchanges,
        recent_donations=recent_donations,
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
            for key in ("library_name", "loan_period_days", "max_reservations_per_user", "exchange_meeting_note"):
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
            if len(name) < 2:
                flash("Category name must be at least 2 characters.", "error")
            else:
                exists = conn.execute("SELECT id FROM categories WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
                if exists:
                    conn.execute("UPDATE categories SET is_active = 1 WHERE id = ?", (exists["id"],))
                    flash(f'Category "{name}" reactivated.', "success")
                else:
                    conn.execute(
                        "INSERT INTO categories (name, is_active, created_at) VALUES (?, 1, ?)",
                        (name, now),
                    )
                    log_activity(conn, librarian, "add_category", "category", None, f'Added category "{name}"')
                    flash(f'Category "{name}" added.', "success")
                conn.commit()

        elif action == "edit_category":
            cat_id = request.form.get("category_id", type=int)
            new_name = (request.form.get("category_name") or "").strip()
            old_row = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
            if old_row and len(new_name) >= 2:
                conn.execute("UPDATE categories SET name = ? WHERE id = ?", (new_name, cat_id))
                conn.execute("UPDATE books SET category = ? WHERE category = ?", (new_name, old_row["name"]))
                log_activity(conn, librarian, "edit_category", "category", cat_id, f'Renamed "{old_row["name"]}" to "{new_name}"')
                conn.commit()
                flash(f'Category renamed to "{new_name}".', "success")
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
