"""Multi-library branch inventory and physical copy management service."""

import uuid
from database import COPY_CONDITIONS, COPY_STATUSES, recompute_book_availability
from utils import get_librarian_branch_ids, librarian_can_access_branch, log_activity, utc_now_iso


def get_all_libraries(conn, active_only=True):
    """Return participating library branches with copy count summaries."""
    where = "WHERE l.is_active = 1" if active_only else ""
    rows = conn.execute(
        f"""
        SELECT l.*,
               COUNT(bc.id) AS total_copies,
               SUM(CASE WHEN bc.copy_status = 'Available' THEN 1 ELSE 0 END) AS available_copies,
               SUM(CASE WHEN bc.copy_status = 'Reserved' THEN 1 ELSE 0 END) AS reserved_copies,
               SUM(CASE WHEN bc.copy_status = 'Borrowed / Checked Out' THEN 1 ELSE 0 END) AS borrowed_copies,
               COUNT(DISTINCT CASE WHEN b.is_archived = 0 THEN bc.book_id END) AS distinct_titles
        FROM libraries l
        LEFT JOIN book_copies bc ON bc.library_id = l.id
        LEFT JOIN books b ON b.id = bc.book_id
        {where}
        GROUP BY l.id
        ORDER BY l.id ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_library_by_id(conn, library_id):
    row = conn.execute("SELECT * FROM libraries WHERE id = ?", (library_id,)).fetchone()
    return dict(row) if row else None


def get_book_branch_availability(conn, book_id):
    """Return branch-by-branch physical copy counts and copy records for a book."""
    rows = conn.execute(
        """
        SELECT l.id AS library_id, l.name AS library_name, l.address, l.city, l.state,
               l.postal_code, l.contact_phone, l.email, l.opening_hours, l.is_sample,
               COUNT(bc.id) AS total_copies,
               SUM(CASE WHEN bc.copy_status = 'Available' THEN 1 ELSE 0 END) AS available_copies,
               SUM(CASE WHEN bc.copy_status = 'Reserved' THEN 1 ELSE 0 END) AS reserved_copies,
               SUM(CASE WHEN bc.copy_status = 'Borrowed / Checked Out' THEN 1 ELSE 0 END) AS borrowed_copies
        FROM libraries l
        LEFT JOIN book_copies bc ON bc.library_id = l.id AND bc.book_id = ?
        WHERE l.is_active = 1
        GROUP BY l.id
        ORDER BY l.id ASC
        """,
        (book_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_book_copies_map(conn, book_ids=None):
    """Batch fetch branch availability summaries keyed by book_id."""
    if book_ids is not None and len(book_ids) == 0:
        return {}
    if book_ids:
        placeholders = ",".join("?" for _ in book_ids)
        sql = f"""
            SELECT bc.book_id, bc.library_id, l.name AS library_name,
                   COUNT(bc.id) AS total_copies,
                   SUM(CASE WHEN bc.copy_status = 'Available' THEN 1 ELSE 0 END) AS available_copies,
                   SUM(CASE WHEN bc.copy_status = 'Reserved' THEN 1 ELSE 0 END) AS reserved_copies,
                   SUM(CASE WHEN bc.copy_status = 'Borrowed / Checked Out' THEN 1 ELSE 0 END) AS borrowed_copies
            FROM book_copies bc
            JOIN libraries l ON l.id = bc.library_id
            WHERE l.is_active = 1 AND bc.book_id IN ({placeholders})
            GROUP BY bc.book_id, bc.library_id
            ORDER BY bc.library_id ASC
        """
        rows = conn.execute(sql, tuple(book_ids)).fetchall()
    else:
        sql = """
            SELECT bc.book_id, bc.library_id, l.name AS library_name,
                   COUNT(bc.id) AS total_copies,
                   SUM(CASE WHEN bc.copy_status = 'Available' THEN 1 ELSE 0 END) AS available_copies,
                   SUM(CASE WHEN bc.copy_status = 'Reserved' THEN 1 ELSE 0 END) AS reserved_copies,
                   SUM(CASE WHEN bc.copy_status = 'Borrowed / Checked Out' THEN 1 ELSE 0 END) AS borrowed_copies
            FROM book_copies bc
            JOIN libraries l ON l.id = bc.library_id
            WHERE l.is_active = 1
            GROUP BY bc.book_id, bc.library_id
            ORDER BY bc.library_id ASC
        """
        rows = conn.execute(sql).fetchall()

    result = {}
    for r in rows:
        item = dict(r)
        result.setdefault(item["book_id"], []).append(item)
    return result


def generate_accession_number(conn, book_id, library_id):
    """Generate a unique accession number for a physical copy."""
    count = conn.execute(
        "SELECT COUNT(*) FROM book_copies WHERE book_id = ? AND library_id = ?",
        (book_id, library_id),
    ).fetchone()[0]
    candidate = f"LIB{library_id}-BK{book_id}-C{count + 1}"
    existing = conn.execute(
        "SELECT id FROM book_copies WHERE accession_number = ?", (candidate,)
    ).fetchone()
    if not existing:
        return candidate
    return f"LIB{library_id}-BK{book_id}-{uuid.uuid4().hex[:6].upper()}"


def add_book_copies(
    conn,
    actor_user,
    book_id,
    library_id,
    quantity=1,
    condition="Good",
    copy_status="Available",
    accession_number=None,
    notes="",
):
    """Add one or more physical copies of a book to a library branch."""
    if actor_user and actor_user.get("role") == "librarian":
        if not librarian_can_access_branch(conn, actor_user, library_id):
            raise PermissionError("You are not authorized to manage inventory for this branch.")

    book = conn.execute("SELECT id, title FROM books WHERE id = ?", (book_id,)).fetchone()
    if not book:
        raise ValueError("Book not found.")
    branch = conn.execute("SELECT id, name FROM libraries WHERE id = ?", (library_id,)).fetchone()
    if not branch:
        raise ValueError("Library branch not found.")

    if condition not in COPY_CONDITIONS:
        condition = "Good"
    if copy_status not in COPY_STATUSES:
        copy_status = "Available"

    quantity = max(1, min(int(quantity), 50))
    now = utc_now_iso()
    created_ids = []

    for idx in range(quantity):
        acc = (
            accession_number.strip()
            if accession_number and quantity == 1 and idx == 0
            else generate_accession_number(conn, book_id, library_id)
        )
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO book_copies (
                book_id, library_id, accession_number, copy_status, condition, notes, added_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (book_id, library_id, acc, copy_status, condition, notes.strip(), now, now),
        )
        created_ids.append(cur.lastrowid)

    recompute_book_availability(conn, book_id)
    log_activity(
        conn,
        actor_user,
        "add_book_copies",
        "book",
        book_id,
        f'Added {quantity} copy/copies of "{book["title"]}" to {branch["name"]}',
    )
    return created_ids


def update_book_copy(conn, actor_user, copy_id, condition=None, copy_status=None, notes=None):
    """Update a physical copy's condition, status, or notes with branch authorization."""
    copy_row = conn.execute("SELECT * FROM book_copies WHERE id = ?", (copy_id,)).fetchone()
    if not copy_row:
        raise ValueError("Physical copy not found.")

    if not librarian_can_access_branch(conn, actor_user, copy_row["library_id"]):
        raise PermissionError("You are not authorized to modify copies at this branch.")

    # Guard active loans/reservations from arbitrary manual overwrite
    active_loan = conn.execute(
        "SELECT id FROM borrowings WHERE book_copy_id = ? AND status = 'Checked Out'",
        (copy_id,),
    ).fetchone()
    if active_loan and copy_status and copy_status != "Borrowed / Checked Out":
        raise ValueError("Cannot change copy status while it has an active checked-out loan. Process return first.")

    active_res = conn.execute(
        "SELECT id FROM reservations WHERE book_copy_id = ? AND reservation_status = 'Active'",
        (copy_id,),
    ).fetchone()
    if active_res and copy_status and copy_status != "Reserved":
        raise ValueError("Cannot change copy status while an active reservation exists. Approve or reject the reservation first.")

    new_cond = condition if condition in COPY_CONDITIONS else copy_row["condition"]
    new_status = copy_status if copy_status in COPY_STATUSES else copy_row["copy_status"]
    new_notes = notes if notes is not None else copy_row["notes"]
    now = utc_now_iso()

    conn.execute(
        """
        UPDATE book_copies
        SET condition = ?, copy_status = ?, notes = ?, updated_at = ?
        WHERE id = ?
        """,
        (new_cond, new_status, new_notes.strip(), now, copy_id),
    )
    recompute_book_availability(conn, copy_row["book_id"])
    log_activity(
        conn,
        actor_user,
        "update_book_copy",
        "book_copy",
        copy_id,
        f"Updated copy {copy_row['accession_number']} -> {new_status} ({new_cond})",
    )


def get_authorized_branches_for_librarian(conn, librarian):
    """Return list of library branches this librarian is permitted to manage."""
    branch_ids = get_librarian_branch_ids(conn, librarian)
    if branch_ids is None:
        return get_all_libraries(conn, active_only=False)
    if not branch_ids:
        return []
    placeholders = ",".join("?" for _ in branch_ids)
    rows = conn.execute(
        f"SELECT * FROM libraries WHERE id IN ({placeholders}) ORDER BY id ASC",
        tuple(branch_ids),
    ).fetchall()
    return [dict(r) for r in rows]
