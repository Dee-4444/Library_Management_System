"""CLI utility to safely create a librarian account in library.db
without storing credentials in source code."""

import argparse
import getpass
import os
from datetime import datetime, timezone
from werkzeug.security import generate_password_hash

from database import DB_PATH, get_db_connection, init_db


def create_librarian(full_name, email, password, db_path=None, branch_id=None, super_admin=True):
    db_path = db_path or os.environ.get("DATABASE_PATH") or DB_PATH
    init_db(db_path)
    email = email.strip().lower()
    if len(full_name.strip()) < 2:
        raise ValueError("Full name must be at least 2 characters.")
    if "@" not in email or "." not in email:
        raise ValueError("Please provide a valid email address.")
    if len(password) < 8:
        raise ValueError("Librarian password must be at least 8 characters long.")

    conn = get_db_connection(db_path)
    existing = conn.execute("SELECT id, role FROM users WHERE email = ?", (email,)).fetchone()
    now = datetime.now(timezone.utc).isoformat()
    is_super = 1 if (super_admin and branch_id is None) else 0

    if existing:
        conn.execute(
            """
            UPDATE users
            SET full_name = ?, password_hash = ?, role = 'librarian', is_active = 1,
                is_super_admin = ?, updated_at = ?
            WHERE id = ?
            """,
            (full_name.strip(), generate_password_hash(password), is_super, now, existing["id"]),
        )
        lib_id = existing["id"]
        msg = f"Updated existing account '{email}' to active librarian."
    else:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO users (
                full_name, email, password_hash, neighborhood, role, is_active,
                is_super_admin, created_at, updated_at
            )
            VALUES (?, ?, ?, 'Main Reading Room', 'librarian', 1, ?, ?, ?)
            """,
            (full_name.strip(), email, generate_password_hash(password), is_super, now, now),
        )
        lib_id = cur.lastrowid
        msg = f"Created new librarian account '{email}'."

    if branch_id is not None:
        branch = conn.execute("SELECT id, name FROM libraries WHERE id = ?", (branch_id,)).fetchone()
        if not branch:
            conn.close()
            raise ValueError(f"Library branch ID {branch_id} does not exist.")
        conn.execute(
            """
            INSERT OR IGNORE INTO librarian_branches (user_id, library_id, is_primary, assigned_at)
            VALUES (?, ?, 1, ?)
            """,
            (lib_id, branch_id, now),
        )
        msg += f" Assigned to branch '{branch['name']}'."

    conn.commit()
    conn.close()
    return msg


def _require_existing_librarian(email, db_path):
    normalized_email = (email or "").strip().lower()
    if not normalized_email:
        raise ValueError("Librarian email is required.")
    if not os.path.isfile(db_path):
        raise ValueError("Configured library database does not exist.")

    conn = get_db_connection(db_path)
    try:
        account = conn.execute(
            "SELECT id, role FROM users WHERE email = ?", (normalized_email,)
        ).fetchone()
    finally:
        conn.close()

    if not account:
        raise ValueError("No account exists for that email.")
    if account["role"] != "librarian":
        raise ValueError("That account does not have the librarian role.")
    return account["id"], normalized_email


def reset_librarian_password(email, new_password, db_path=None):
    db_path = db_path or os.environ.get("DATABASE_PATH") or DB_PATH
    user_id, _ = _require_existing_librarian(email, db_path)
    if len(new_password) < 8:
        raise ValueError("Librarian password must be at least 8 characters long.")

    conn = get_db_connection(db_path)
    try:
        result = conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ? AND role = 'librarian'",
            (generate_password_hash(new_password), user_id),
        )
        if result.rowcount != 1:
            raise RuntimeError("Librarian account changed before the password could be reset.")
        conn.commit()
    finally:
        conn.close()
    return "Librarian password reset successfully."


def main():
    parser = argparse.ArgumentParser(description="Create a librarian account safely.")
    parser.add_argument(
        "--reset-password",
        action="store_true",
        help="Safely reset the password for an existing librarian account",
    )
    parser.add_argument("--name", help="Librarian full name")
    parser.add_argument("--email", help="Librarian email address")
    parser.add_argument("--password", help="Librarian password (omit to enter interactively)")
    parser.add_argument("--branch-id", type=int, default=None, help="Optional branch ID to scope librarian access")
    args = parser.parse_args()

    if args.reset_password:
        if args.name or args.email or args.password or args.branch_id is not None:
            parser.error("--reset-password cannot be combined with account creation options.")
        email = input("Librarian Email: ").strip()
        db_path = os.environ.get("DATABASE_PATH") or DB_PATH
        try:
            _require_existing_librarian(email, db_path)
        except ValueError as error:
            parser.error(str(error))

        new_password = getpass.getpass("New Librarian Password (min 8 chars): ")
        confirmation = getpass.getpass("Confirm New Librarian Password: ")
        if new_password != confirmation:
            parser.error("Passwords do not match.")
        try:
            print(reset_librarian_password(email, new_password, db_path))
        except ValueError as error:
            parser.error(str(error))
        return

    name = args.name or input("Librarian Full Name: ")
    email = args.email or input("Librarian Email: ")
    password = args.password or getpass.getpass("Librarian Password (min 8 chars): ")
    print(create_librarian(name, email, password, branch_id=args.branch_id, super_admin=(args.branch_id is None)))


if __name__ == "__main__":
    main()
