"""Transactional reservation, borrowing, renewal, return, and overdue engine."""

from datetime import datetime, timedelta, timezone
from database import recompute_book_availability
from utils import (
    create_notification,
    get_library_policies,
    librarian_can_access_branch,
    log_activity,
    parse_iso_date,
    utc_now_iso,
)


class BorrowingError(Exception):
    """Domain error with an HTTP status code for clean API/route handling."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def expire_stale_reservations(conn):
    """Expire active reservations whose expiry_date has passed and free their copies."""
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    active_res = conn.execute(
        "SELECT * FROM reservations WHERE reservation_status = 'Active'"
    ).fetchall()
    expired_count = 0
    for res in active_res:
        exp_dt = parse_iso_date(res["expiry_date"])
        if exp_dt and exp_dt < now_dt:
            conn.execute(
                "UPDATE reservations SET reservation_status = 'Expired', resolved_at = ? WHERE id = ?",
                (now_iso, res["id"]),
            )
            conn.execute(
                """
                UPDATE book_copies
                SET copy_status = 'Available', updated_at = ?
                WHERE id = ? AND copy_status = 'Reserved'
                """,
                (now_iso, res["book_copy_id"]),
            )
            conn.execute(
                """
                UPDATE borrowings
                SET status = 'Expired', borrowing_status = 'Expired', notes = 'Reservation expired automatically'
                WHERE reservation_id = ? AND status = 'Reserved'
                """,
                (res["id"],),
            )
            recompute_book_availability(conn, res["book_id"])
            if res["user_id"]:
                book = conn.execute("SELECT title FROM books WHERE id = ?", (res["book_id"],)).fetchone()
                create_notification(
                    conn,
                    res["user_id"],
                    "Reservation Expired",
                    f'Your hold for "{book["title"] if book else "your book"}" expired and the copy is back on the shelf.',
                    "/books",
                )
            expired_count += 1
    return expired_count


def reserve_book_copy(
    conn,
    book_id,
    user,
    actor_id,
    reader_name,
    library_id=None,
    book_copy_id=None,
):
    """Reserve a specific physical copy (or best available copy at requested/preferred branch).
    Caller should execute inside a transaction (BEGIN IMMEDIATE).
    """
    expire_stale_reservations(conn)
    policies = get_library_policies(conn)

    book = conn.execute(
        "SELECT * FROM books WHERE id = ? AND is_archived = 0", (book_id,)
    ).fetchone()
    if not book:
        raise BorrowingError("Book not found.", 404)

    # Check if user/session already holds an active reservation for this exact book
    if user:
        existing_same = conn.execute(
            """
            SELECT id FROM reservations
            WHERE book_id = ? AND user_id = ? AND reservation_status = 'Active'
            """,
            (book_id, user["id"]),
        ).fetchone()
    else:
        existing_same = conn.execute(
            """
            SELECT id FROM reservations
            WHERE book_id = ? AND borrower_key = ? AND reservation_status = 'Active'
            """,
            (book_id, actor_id),
        ).fetchone()
    if existing_same:
        raise BorrowingError(f'You already have an active reservation for "{book["title"]}".', 409)

    # Enforce max active reservations per user/session
    if user:
        active_res_count = conn.execute(
            "SELECT COUNT(*) FROM reservations WHERE user_id = ? AND reservation_status = 'Active'",
            (user["id"],),
        ).fetchone()[0]
    else:
        active_res_count = conn.execute(
            "SELECT COUNT(*) FROM reservations WHERE borrower_key = ? AND reservation_status = 'Active'",
            (actor_id,),
        ).fetchone()[0]
    if active_res_count >= policies["max_reservations_per_user"]:
        raise BorrowingError(
            f"Reservation limit reached ({policies['max_reservations_per_user']} active holds maximum).",
            409,
        )

    # Choose the physical copy
    copy_row = None
    if book_copy_id:
        copy_row = conn.execute(
            """
            SELECT bc.*, l.name AS library_name, l.is_active AS library_active
            FROM book_copies bc
            JOIN libraries l ON l.id = bc.library_id
            WHERE bc.id = ? AND bc.book_id = ?
            """,
            (book_copy_id, book_id),
        ).fetchone()
        if not copy_row or not copy_row["library_active"]:
            raise BorrowingError("Selected copy or library branch is unavailable.", 404)
        if copy_row["copy_status"] != "Available":
            raise BorrowingError(
                f'Copy {copy_row["accession_number"]} at {copy_row["library_name"]} is currently {copy_row["copy_status"]}.',
                409,
            )
    elif library_id:
        branch = conn.execute(
            "SELECT id, name, is_active FROM libraries WHERE id = ?", (library_id,)
        ).fetchone()
        if not branch or not branch["is_active"]:
            raise BorrowingError("Selected library branch was not found or is inactive.", 404)
        copy_row = conn.execute(
            """
            SELECT bc.*, l.name AS library_name
            FROM book_copies bc
            JOIN libraries l ON l.id = bc.library_id
            WHERE bc.book_id = ? AND bc.library_id = ? AND bc.copy_status = 'Available'
            ORDER BY bc.id ASC LIMIT 1
            """,
            (book_id, library_id),
        ).fetchone()
        if not copy_row:
            raise BorrowingError(
                f'No available copies of "{book["title"]}" at {branch["name"]}. Check another branch.',
                409,
            )
    else:
        # Try user's preferred branch first, then any active branch
        pref_lib = user.get("preferred_library_id") if user else None
        if pref_lib:
            copy_row = conn.execute(
                """
                SELECT bc.*, l.name AS library_name
                FROM book_copies bc
                JOIN libraries l ON l.id = bc.library_id
                WHERE bc.book_id = ? AND bc.library_id = ? AND bc.copy_status = 'Available' AND l.is_active = 1
                ORDER BY bc.id ASC LIMIT 1
                """,
                (book_id, pref_lib),
            ).fetchone()
        if not copy_row:
            copy_row = conn.execute(
                """
                SELECT bc.*, l.name AS library_name
                FROM book_copies bc
                JOIN libraries l ON l.id = bc.library_id
                WHERE bc.book_id = ? AND bc.copy_status = 'Available' AND l.is_active = 1
                ORDER BY bc.id ASC LIMIT 1
                """,
                (book_id,),
            ).fetchone()

    if not copy_row:
        raise BorrowingError(
            f'"{book["title"]}" is currently {book["availability"]} and has no available copies to reserve.',
            409,
        )

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    expiry_iso = (now_dt + timedelta(days=policies["reservation_expiry_days"])).isoformat()

    conn.execute(
        "UPDATE book_copies SET copy_status = 'Reserved', updated_at = ? WHERE id = ?",
        (now_iso, copy_row["id"]),
    )
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO reservations (
            user_id, book_id, book_copy_id, library_id, borrower_key, borrower_name,
            reservation_status, reserved_at, expiry_date
        )
        VALUES (?, ?, ?, ?, ?, ?, 'Active', ?, ?)
        """,
        (
            user["id"] if user else None,
            book_id,
            copy_row["id"],
            copy_row["library_id"],
            actor_id,
            reader_name,
            now_iso,
            expiry_iso,
        ),
    )
    reservation_id = cur.lastrowid

    cur.execute(
        """
        INSERT INTO borrowings (
            book_id, book_copy_id, library_id, reservation_id,
            user_id, borrower_key, borrower_name, borrower_email,
            status, borrowing_status, reserved_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Reserved', 'Reserved', ?)
        """,
        (
            book_id,
            copy_row["id"],
            copy_row["library_id"],
            reservation_id,
            user["id"] if user else None,
            actor_id,
            reader_name,
            user["email"] if user else "",
            now_iso,
        ),
    )

    recompute_book_availability(conn, book_id)
    # Keep legacy reserved_by fields populated for single-copy / guest UI compatibility
    conn.execute(
        """
        UPDATE books
        SET reserved_by = ?, reserved_by_name = ?, reserved_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (actor_id, reader_name, now_iso, now_iso, book_id),
    )

    if user:
        create_notification(
            conn,
            user["id"],
            "Reservation Confirmed",
            f'Your hold on "{book["title"]}" ({copy_row["accession_number"]}) at {copy_row["library_name"]} is active until {expiry_iso[:10]}.',
            "/account#reservations",
        )
    log_activity(
        conn,
        user,
        "reserve_book",
        "reservation",
        reservation_id,
        f'Reserved "{book["title"]}" ({copy_row["accession_number"]}) at {copy_row["library_name"]} for {reader_name}',
    )
    return {
        "reservation_id": reservation_id,
        "book_copy_id": copy_row["id"],
        "accession_number": copy_row["accession_number"],
        "library_id": copy_row["library_id"],
        "library_name": copy_row["library_name"],
        "expiry_date": expiry_iso,
    }


def cancel_reservation(conn, book_id=None, reservation_id=None, user=None, actor_id=None):
    """Cancel an active reservation owned by the current user/session."""
    res_row = None
    if reservation_id:
        res_row = conn.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
    elif book_id:
        if user:
            res_row = conn.execute(
                """
                SELECT * FROM reservations
                WHERE book_id = ? AND reservation_status = 'Active' AND (user_id = ? OR borrower_key = ?)
                ORDER BY id DESC LIMIT 1
                """,
                (book_id, user["id"], actor_id),
            ).fetchone()
        if not res_row:
            res_row = conn.execute(
                """
                SELECT * FROM reservations
                WHERE book_id = ? AND reservation_status = 'Active'
                ORDER BY id DESC LIMIT 1
                """,
                (book_id,),
            ).fetchone()

    # Fallback for legacy reserved books without a reservations row
    if not res_row and book_id:
        book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not book:
            raise BorrowingError("Book not found.", 404)
        if book["availability"] != "Reserved":
            raise BorrowingError("This book is not currently reserved.", 400)
        if book["reserved_by"] != actor_id:
            raise BorrowingError("You can only cancel reservations placed from your account or session.", 403)
        now_iso = utc_now_iso()
        conn.execute(
            """
            UPDATE books
            SET availability = 'Available', reserved_by = NULL, reserved_by_name = NULL, reserved_at = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now_iso, book_id),
        )
        conn.execute(
            "UPDATE book_copies SET copy_status = 'Available', updated_at = ? WHERE book_id = ? AND copy_status = 'Reserved'",
            (now_iso, book_id),
        )
        conn.execute(
            """
            UPDATE borrowings
            SET status = 'Cancelled', borrowing_status = 'Cancelled', notes = 'Cancelled by reader'
            WHERE book_id = ? AND status = 'Reserved' AND borrower_key = ?
            """,
            (book_id, actor_id),
        )
        log_activity(conn, user, "cancel_reservation", "book", book_id, f'Cancelled reservation for "{book["title"]}"')
        return {"book_id": book_id, "title": book["title"]}

    if not res_row:
        if book_id:
            book = conn.execute("SELECT id, availability FROM books WHERE id = ?", (book_id,)).fetchone()
            if not book:
                raise BorrowingError("Book not found.", 404)
            raise BorrowingError("This book is not currently reserved.", 400)
        raise BorrowingError("Reservation not found.", 404)

    if res_row["reservation_status"] != "Active":
        raise BorrowingError(f'Reservation is already {res_row["reservation_status"]}.', 400)

    is_owner = (user and res_row["user_id"] == user["id"]) or (actor_id and res_row["borrower_key"] == actor_id)
    if not is_owner:
        raise BorrowingError("You can only cancel reservations placed from your account or session.", 403)

    now_iso = utc_now_iso()
    conn.execute(
        "UPDATE reservations SET reservation_status = 'Cancelled', resolved_at = ? WHERE id = ?",
        (now_iso, res_row["id"]),
    )
    conn.execute(
        "UPDATE book_copies SET copy_status = 'Available', updated_at = ? WHERE id = ?",
        (now_iso, res_row["book_copy_id"]),
    )
    conn.execute(
        """
        UPDATE borrowings
        SET status = 'Cancelled', borrowing_status = 'Cancelled', notes = 'Cancelled by reader'
        WHERE reservation_id = ? AND status = 'Reserved'
        """,
        (res_row["id"],),
    )
    recompute_book_availability(conn, res_row["book_id"])

    book = conn.execute("SELECT title FROM books WHERE id = ?", (res_row["book_id"],)).fetchone()
    log_activity(
        conn,
        user,
        "cancel_reservation",
        "reservation",
        res_row["id"],
        f'Cancelled reservation for "{book["title"] if book else res_row["book_id"]}"',
    )
    return {"book_id": res_row["book_id"], "title": book["title"] if book else "", "reservation_id": res_row["id"]}


def approve_and_checkout(conn, librarian, reservation_id=None, book_id=None, loan_days=None):
    """Approve an active reservation and check out the physical copy."""
    policies = get_library_policies(conn)
    days = max(1, min(int(loan_days or policies["loan_period_days"]), 90))
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    due_iso = (now_dt + timedelta(days=days)).isoformat()

    res_row = None
    if reservation_id:
        res_row = conn.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
    elif book_id:
        res_row = conn.execute(
            "SELECT * FROM reservations WHERE book_id = ? AND reservation_status = 'Active' ORDER BY id ASC LIMIT 1",
            (book_id,),
        ).fetchone()

    if res_row:
        if res_row["reservation_status"] != "Active":
            raise BorrowingError("This reservation is no longer Active.", 409)
        if not librarian_can_access_branch(conn, librarian, res_row["library_id"]):
            raise BorrowingError("Access denied: you are not assigned to this branch.", 403)

        # Enforce max active loans if registered user
        if res_row["user_id"]:
            active_loans = conn.execute(
                "SELECT COUNT(*) FROM borrowings WHERE user_id = ? AND status = 'Checked Out'",
                (res_row["user_id"],),
            ).fetchone()[0]
            if active_loans >= policies["max_active_loans_per_user"]:
                raise BorrowingError(
                    f"Reader has reached the maximum active loans limit ({policies['max_active_loans_per_user']}).",
                    409,
                )

        existing_active = conn.execute(
            "SELECT id FROM borrowings WHERE book_copy_id = ? AND status = 'Checked Out'",
            (res_row["book_copy_id"],),
        ).fetchone()
        if existing_active:
            raise BorrowingError("This copy is already checked out.", 409)

        conn.execute(
            "UPDATE reservations SET reservation_status = 'Approved', resolved_at = ? WHERE id = ?",
            (now_iso, res_row["id"]),
        )
        conn.execute(
            "UPDATE book_copies SET copy_status = 'Borrowed / Checked Out', updated_at = ? WHERE id = ?",
            (now_iso, res_row["book_copy_id"]),
        )

        borrowing_row = conn.execute(
            "SELECT id FROM borrowings WHERE reservation_id = ? AND status = 'Reserved'",
            (res_row["id"],),
        ).fetchone()
        if borrowing_row:
            conn.execute(
                """
                UPDATE borrowings
                SET status = 'Checked Out', borrowing_status = 'Checked Out',
                    approved_at = ?, checkout_date = ?, due_date = ?, librarian_id = ?
                WHERE id = ?
                """,
                (now_iso, now_iso, due_iso, librarian["id"], borrowing_row["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO borrowings (
                    book_id, book_copy_id, library_id, reservation_id,
                    user_id, borrower_key, borrower_name, status, borrowing_status,
                    reserved_at, approved_at, checkout_date, due_date, librarian_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'Checked Out', 'Checked Out', ?, ?, ?, ?, ?)
                """,
                (
                    res_row["book_id"],
                    res_row["book_copy_id"],
                    res_row["library_id"],
                    res_row["id"],
                    res_row["user_id"],
                    res_row["borrower_key"],
                    res_row["borrower_name"],
                    res_row["reserved_at"],
                    now_iso,
                    now_iso,
                    due_iso,
                    librarian["id"],
                ),
            )

        recompute_book_availability(conn, res_row["book_id"])
        book = conn.execute("SELECT title FROM books WHERE id = ?", (res_row["book_id"],)).fetchone()
        branch = conn.execute("SELECT name FROM libraries WHERE id = ?", (res_row["library_id"],)).fetchone()
        create_notification(
            conn,
            res_row["user_id"],
            "Reservation Approved & Checked Out",
            f'Your reservation for "{book["title"] if book else "your book"}" at {branch["name"] if branch else "the library"} was approved. Due date: {due_iso[:10]}.',
            "/account#borrowed",
        )
        log_activity(
            conn,
            librarian,
            "approve_checkout",
            "reservation",
            res_row["id"],
            f'Approved & checked out "{book["title"] if book else res_row["book_id"]}" to {res_row["borrower_name"]} (due {due_iso[:10]})',
        )
        return {"book_id": res_row["book_id"], "title": book["title"] if book else "", "due_date": due_iso}

    # Legacy fallback when book was marked Reserved without a reservations row
    if not book_id:
        raise BorrowingError("Reservation record not found.", 404)
    book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if not book or book["availability"] != "Reserved":
        raise BorrowingError("This book is no longer in Reserved status.", 409)

    copy_row = conn.execute(
        "SELECT * FROM book_copies WHERE book_id = ? AND copy_status = 'Reserved' ORDER BY id ASC LIMIT 1",
        (book_id,),
    ).fetchone()
    if copy_row and not librarian_can_access_branch(conn, librarian, copy_row["library_id"]):
        raise BorrowingError("Access denied: you are not assigned to this branch.", 403)

    uid = None
    if (book["reserved_by"] or "").startswith("user:"):
        uid = int(book["reserved_by"].split(":", 1)[1])

    pending_b = conn.execute(
        "SELECT * FROM borrowings WHERE book_id = ? AND status = 'Reserved' ORDER BY id DESC LIMIT 1",
        (book_id,),
    ).fetchone()
    if pending_b:
        conn.execute(
            """
            UPDATE borrowings
            SET status = 'Checked Out', borrowing_status = 'Checked Out',
                approved_at = ?, checkout_date = ?, due_date = ?, librarian_id = ?
            WHERE id = ?
            """,
            (now_iso, now_iso, due_iso, librarian["id"], pending_b["id"]),
        )
        uid = pending_b["user_id"]
    else:
        conn.execute(
            """
            INSERT INTO borrowings (
                book_id, book_copy_id, library_id, user_id, borrower_key, borrower_name,
                status, borrowing_status, reserved_at, approved_at, checkout_date, due_date, librarian_id
            )
            VALUES (?, ?, ?, ?, ?, ?, 'Checked Out', 'Checked Out', ?, ?, ?, ?, ?)
            """,
            (
                book_id,
                copy_row["id"] if copy_row else None,
                copy_row["library_id"] if copy_row else None,
                uid,
                book["reserved_by"] or "",
                book["reserved_by_name"] or "Reader",
                book["reserved_at"] or now_iso,
                now_iso,
                now_iso,
                due_iso,
                librarian["id"],
            ),
        )

    if copy_row:
        conn.execute(
            "UPDATE book_copies SET copy_status = 'Borrowed / Checked Out', updated_at = ? WHERE id = ?",
            (now_iso, copy_row["id"]),
        )
    recompute_book_availability(conn, book_id)
    create_notification(
        conn,
        uid,
        "Book Checked Out",
        f'Your reservation for "{book["title"]}" was approved and checked out. Due date: {due_iso[:10]}.',
        "/account#borrowed",
    )
    log_activity(
        conn,
        librarian,
        "approve_checkout",
        "book",
        book_id,
        f'Checked out "{book["title"]}" to {book["reserved_by_name"] or "Reader"} (due {due_iso[:10]})',
    )
    return {"book_id": book_id, "title": book["title"], "due_date": due_iso}


def reject_reservation(conn, librarian, reservation_id=None, book_id=None, reason="Rejected by librarian"):
    """Reject an active reservation and return the physical copy to Available."""
    now_iso = utc_now_iso()
    res_row = None
    if reservation_id:
        res_row = conn.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
    elif book_id:
        res_row = conn.execute(
            "SELECT * FROM reservations WHERE book_id = ? AND reservation_status = 'Active' ORDER BY id ASC LIMIT 1",
            (book_id,),
        ).fetchone()

    if res_row:
        if res_row["reservation_status"] != "Active":
            raise BorrowingError("Reservation is no longer Active.", 409)
        if not librarian_can_access_branch(conn, librarian, res_row["library_id"]):
            raise BorrowingError("Access denied: you are not assigned to this branch.", 403)
        conn.execute(
            "UPDATE reservations SET reservation_status = 'Rejected', resolved_at = ?, notes = ? WHERE id = ?",
            (now_iso, reason, res_row["id"]),
        )
        conn.execute(
            "UPDATE book_copies SET copy_status = 'Available', updated_at = ? WHERE id = ?",
            (now_iso, res_row["book_copy_id"]),
        )
        conn.execute(
            "UPDATE borrowings SET status = 'Rejected', borrowing_status = 'Rejected', librarian_id = ?, notes = ? WHERE reservation_id = ?",
            (librarian["id"], reason, res_row["id"]),
        )
        recompute_book_availability(conn, res_row["book_id"])
        book = conn.execute("SELECT title FROM books WHERE id = ?", (res_row["book_id"],)).fetchone()
        create_notification(
            conn,
            res_row["user_id"],
            "Reservation Declined",
            f'Your reservation request for "{book["title"] if book else "your book"}" was declined: {reason}.',
            "/books",
        )
        log_activity(
            conn,
            librarian,
            "reject_reservation",
            "reservation",
            res_row["id"],
            f'Rejected reservation for "{book["title"] if book else res_row["book_id"]}"',
        )
        return {"book_id": res_row["book_id"], "title": book["title"] if book else ""}

    # Legacy fallback
    book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if not book or book["availability"] != "Reserved":
        raise BorrowingError("Book is not currently reserved.", 409)
    pending_b = conn.execute(
        "SELECT * FROM borrowings WHERE book_id = ? AND status = 'Reserved' ORDER BY id DESC LIMIT 1",
        (book_id,),
    ).fetchone()
    target_uid = pending_b["user_id"] if pending_b else None
    if pending_b:
        conn.execute(
            "UPDATE borrowings SET status = 'Rejected', borrowing_status = 'Rejected', librarian_id = ?, notes = ? WHERE id = ?",
            (librarian["id"], reason, pending_b["id"]),
        )
    conn.execute(
        "UPDATE book_copies SET copy_status = 'Available', updated_at = ? WHERE book_id = ? AND copy_status = 'Reserved'",
        (now_iso, book_id),
    )
    recompute_book_availability(conn, book_id)
    create_notification(
        conn,
        target_uid,
        "Reservation Declined",
        f'Your reservation request for "{book["title"]}" was declined by the librarian.',
        "/books",
    )
    log_activity(conn, librarian, "reject_reservation", "book", book_id, f'Rejected reservation for "{book["title"]}"')
    return {"book_id": book_id, "title": book["title"]}


def direct_checkout(conn, librarian, book_id, borrower_user_id, library_id=None, book_copy_id=None, loan_days=None):
    """Directly check out an available physical copy to an active registered reader."""
    policies = get_library_policies(conn)
    days = max(1, min(int(loan_days or policies["loan_period_days"]), 90))
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    due_iso = (now_dt + timedelta(days=days)).isoformat()

    book = conn.execute("SELECT * FROM books WHERE id = ? AND is_archived = 0", (book_id,)).fetchone()
    borrower = conn.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (borrower_user_id,)).fetchone()
    if not book or not borrower:
        raise BorrowingError("Please select a valid available book and active reader.", 400)

    active_loans = conn.execute(
        "SELECT COUNT(*) FROM borrowings WHERE user_id = ? AND status = 'Checked Out'",
        (borrower["id"],),
    ).fetchone()[0]
    if active_loans >= policies["max_active_loans_per_user"]:
        raise BorrowingError(
            f'{borrower["full_name"]} already has {active_loans} active loans (limit {policies["max_active_loans_per_user"]}).',
            409,
        )

    if book_copy_id:
        copy_row = conn.execute("SELECT * FROM book_copies WHERE id = ? AND book_id = ?", (book_copy_id, book_id)).fetchone()
    elif library_id:
        copy_row = conn.execute(
            "SELECT * FROM book_copies WHERE book_id = ? AND library_id = ? AND copy_status = 'Available' ORDER BY id ASC LIMIT 1",
            (book_id, library_id),
        ).fetchone()
    else:
        copy_row = conn.execute(
            "SELECT * FROM book_copies WHERE book_id = ? AND copy_status = 'Available' ORDER BY id ASC LIMIT 1",
            (book_id,),
        ).fetchone()

    if not copy_row or copy_row["copy_status"] != "Available":
        raise BorrowingError(f'No available copy of "{book["title"]}" at the selected branch.', 409)

    if not librarian_can_access_branch(conn, librarian, copy_row["library_id"]):
        raise BorrowingError("Access denied: you are not assigned to this branch.", 403)

    conn.execute(
        "UPDATE book_copies SET copy_status = 'Borrowed / Checked Out', updated_at = ? WHERE id = ?",
        (now_iso, copy_row["id"]),
    )
    conn.execute(
        """
        INSERT INTO borrowings (
            book_id, book_copy_id, library_id, user_id, borrower_key, borrower_name, borrower_email,
            status, borrowing_status, reserved_at, approved_at, checkout_date, due_date, librarian_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'Checked Out', 'Checked Out', ?, ?, ?, ?, ?)
        """,
        (
            book_id,
            copy_row["id"],
            copy_row["library_id"],
            borrower["id"],
            f"user:{borrower['id']}",
            borrower["full_name"],
            borrower["email"],
            now_iso,
            now_iso,
            now_iso,
            due_iso,
            librarian["id"],
        ),
    )
    recompute_book_availability(conn, book_id)
    branch = conn.execute("SELECT name FROM libraries WHERE id = ?", (copy_row["library_id"],)).fetchone()
    create_notification(
        conn,
        borrower["id"],
        "Book Checked Out",
        f'"{book["title"]}" ({copy_row["accession_number"]}) from {branch["name"] if branch else "the library"} has been checked out to your card. Due date: {due_iso[:10]}.',
        "/account#borrowed",
    )
    log_activity(
        conn,
        librarian,
        "direct_checkout",
        "book_copy",
        copy_row["id"],
        f'Checked out "{book["title"]}" ({copy_row["accession_number"]}) to {borrower["full_name"]}',
    )
    return {"book_id": book_id, "copy_id": copy_row["id"], "due_date": due_iso, "borrower_name": borrower["full_name"]}


def process_return(conn, librarian, borrowing_id):
    """Mark an active Checked Out borrowing as Returned and restore copy availability."""
    borrowing = conn.execute("SELECT * FROM borrowings WHERE id = ?", (borrowing_id,)).fetchone()
    if not borrowing:
        raise BorrowingError("Borrowing record not found.", 404)
    if borrowing["status"] != "Checked Out":
        raise BorrowingError("Cannot return a book that is not currently checked out.", 409)

    branch_id = borrowing["library_id"]
    if not branch_id and borrowing["book_copy_id"]:
        cp = conn.execute("SELECT library_id FROM book_copies WHERE id = ?", (borrowing["book_copy_id"],)).fetchone()
        branch_id = cp["library_id"] if cp else None
    if branch_id and not librarian_can_access_branch(conn, librarian, branch_id):
        raise BorrowingError("Access denied: you are not assigned to this branch.", 403)

    now_iso = utc_now_iso()
    conn.execute(
        """
        UPDATE borrowings
        SET status = 'Returned', borrowing_status = 'Returned', returned_at = ?, librarian_id = ?
        WHERE id = ?
        """,
        (now_iso, librarian["id"], borrowing_id),
    )
    if borrowing["book_copy_id"]:
        conn.execute(
            "UPDATE book_copies SET copy_status = 'Available', updated_at = ? WHERE id = ?",
            (now_iso, borrowing["book_copy_id"]),
        )
    else:
        conn.execute(
            "UPDATE book_copies SET copy_status = 'Available', updated_at = ? WHERE book_id = ? AND copy_status = 'Borrowed / Checked Out'",
            (now_iso, borrowing["book_id"]),
        )
    recompute_book_availability(conn, borrowing["book_id"])

    book = conn.execute("SELECT title FROM books WHERE id = ?", (borrowing["book_id"],)).fetchone()
    create_notification(
        conn,
        borrowing["user_id"],
        "Book Returned",
        f'Thank you for returning "{book["title"] if book else "your book"}".',
        "/account#history",
    )
    log_activity(
        conn,
        librarian,
        "mark_returned",
        "borrowing",
        borrowing_id,
        f'Marked "{book["title"] if book else borrowing["book_id"]}" returned by {borrowing["borrower_name"]}',
    )
    return {"book_id": borrowing["book_id"], "title": book["title"] if book else ""}


def renew_borrowing(conn, borrowing_id, actor_user, is_librarian=False):
    """Renew an active Checked Out loan if allowed by renewal policy."""
    policies = get_library_policies(conn)
    borrowing = conn.execute("SELECT * FROM borrowings WHERE id = ?", (borrowing_id,)).fetchone()
    if not borrowing:
        raise BorrowingError("Borrowing record not found.", 404)
    if borrowing["status"] != "Checked Out":
        raise BorrowingError("Only currently checked-out books can be renewed.", 409)

    if not is_librarian and borrowing["user_id"] != actor_user["id"]:
        raise BorrowingError("You can only renew your own borrowed books.", 403)

    if is_librarian and borrowing["library_id"] and not librarian_can_access_branch(conn, actor_user, borrowing["library_id"]):
        raise BorrowingError("Access denied: you are not assigned to this branch.", 403)

    if (borrowing["renewal_count"] or 0) >= policies["max_renewals"]:
        raise BorrowingError(f'Renewal limit ({policies["max_renewals"]}) reached for this loan.', 409)

    now_dt = datetime.now(timezone.utc)
    due_dt = parse_iso_date(borrowing["due_date"]) or now_dt
    if not is_librarian and due_dt < now_dt:
        raise BorrowingError("Overdue loans cannot be self-renewed. Please contact a librarian.", 409)

    base_dt = max(now_dt, due_dt)
    new_due_iso = (base_dt + timedelta(days=policies["loan_period_days"])).isoformat()
    new_count = (borrowing["renewal_count"] or 0) + 1

    conn.execute(
        "UPDATE borrowings SET due_date = ?, renewal_count = ? WHERE id = ?",
        (new_due_iso, new_count, borrowing_id),
    )
    book = conn.execute("SELECT title FROM books WHERE id = ?", (borrowing["book_id"],)).fetchone()
    create_notification(
        conn,
        borrowing["user_id"],
        "Loan Renewed",
        f'Loan for "{book["title"] if book else "your book"}" was renewed. New due date: {new_due_iso[:10]}.',
        "/account#borrowed",
    )
    log_activity(
        conn,
        actor_user,
        "renew_loan",
        "borrowing",
        borrowing_id,
        f'Renewed "{book["title"] if book else borrowing["book_id"]}" until {new_due_iso[:10]}',
    )
    return {"new_due_date": new_due_iso, "renewal_count": new_count}
