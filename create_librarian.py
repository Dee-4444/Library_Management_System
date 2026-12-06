"""CLI utility to safely create a librarian account in library.db
without storing credentials in source code."""

import argparse
import getpass
from datetime import datetime, timezone
from werkzeug.security import generate_password_hash

from database import DB_PATH, get_db_connection, init_db


def create_librarian(full_name, email, password, db_path=DB_PATH):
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
    if existing:
        conn.execute(
            """
            UPDATE users
            SET full_name = ?, password_hash = ?, role = 'librarian', is_active = 1
            WHERE id = ?
            """,
            (full_name.strip(), generate_password_hash(password), existing["id"]),
        )
        msg = f"Updated existing account '{email}' to active librarian."
    else:
        conn.execute(
            """
            INSERT INTO users (full_name, email, password_hash, neighborhood, role, is_active, created_at)
            VALUES (?, ?, ?, 'Main Reading Room', 'librarian', 1, ?)
            """,
            (full_name.strip(), email, generate_password_hash(password), now),
        )
        msg = f"Created new librarian account '{email}'."
    conn.commit()
    conn.close()
    return msg


def main():
    parser = argparse.ArgumentParser(description="Create a librarian account safely.")
    parser.add_argument("--name", help="Librarian full name")
    parser.add_argument("--email", help="Librarian email address")
    parser.add_argument("--password", help="Librarian password (omit to enter interactively)")
    args = parser.parse_args()

    name = args.name or input("Librarian Full Name: ")
    email = args.email or input("Librarian Email: ")
    password = args.password or getpass.getpass("Librarian Password (min 8 chars): ")
    print(create_librarian(name, email, password))


if __name__ == "__main__":
    main()
