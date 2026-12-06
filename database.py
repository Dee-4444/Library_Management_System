"""SQLite database setup, safe non-destructive migrations, and seed data
for the Digital Public Library and Book Exchange System."""

import os
import sqlite3
from datetime import datetime, timezone
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH") or os.path.join(BASE_DIR, "library.db")

CANONICAL_AVAILABILITIES = (
    "Available",
    "Reserved",
    "Borrowed / Checked Out",
    "Exchange Pending",
    "Exchanged",
    "Unavailable",
)

COPY_STATUSES = (
    "Available",
    "Reserved",
    "Borrowed / Checked Out",
    "Unavailable",
    "Maintenance",
    "Exchange Pending",
    "Exchanged",
)

COPY_CONDITIONS = ("Like New", "Good", "Fair", "Vintage / Worn")

CORE_CATEGORIES = [
    "Horror",
    "Romance",
    "Fantasy",
    "Science Fiction",
    "Mystery",
    "Thriller",
    "Historical Fiction",
    "Contemporary",
    "Young Adult",
    "Paranormal",
    "Dystopian",
    "Memoir",
    "Biography",
    "Self-Help",
    "Classics",
    "Adventure",
    "Cozy Mystery",
    "Dark Romance",
    "Magical Realism",
    "Non-Fiction",
]

LEGACY_CATEGORIES = [
    "Classic Literature",
    "Classic Fiction",
    "Family & Classics",
    "Philosophy",
    "Science",
    "Gothic Romance",
    "Mythology & Epics",
    "Essays & Nature",
    "Children & Classics",
    "Dystopian Fiction",
    "History",
    "Philosophical Fiction",
    "Psychology",
    "Gothic Classics",
]

CATEGORY_DESCRIPTIONS = {
    "Horror": "Suspenseful, supernatural, gothic, and psychological tales of dread.",
    "Romance": "Stories centered on affection, relationships, courtship, and emotional arcs.",
    "Fantasy": "Imaginative worlds, magic systems, quests, and mythical traditions.",
    "Science Fiction": "Speculative futures, technology, artificial intelligence, and space.",
    "Mystery": "Whodunits, investigative puzzles, and detective fiction.",
    "Thriller": "High-stakes suspense, intrigue, and fast-paced twists.",
    "Historical Fiction": "Narratives rooted in richly realized historical eras.",
    "Contemporary": "Modern realistic fiction exploring everyday life and society.",
    "Young Adult": "Coming-of-age journeys and stories written for teen and crossover readers.",
    "Paranormal": "Supernatural phenomena blended with contemporary or romantic plots.",
    "Dystopian": "Societal collapse, authoritarian futures, and survival narratives.",
    "Memoir": "First-hand personal reflections and lived experiences.",
    "Biography": "In-depth portraits of notable historical and modern figures.",
    "Self-Help": "Practical guidance for habits, mindfulness, and personal growth.",
    "Classics": "Enduring works of literary heritage across centuries.",
    "Adventure": "Journeys, exploration, survival, and daring quests.",
    "Cozy Mystery": "Gentle amateur-sleuth mysteries in close-knit communities.",
    "Dark Romance": "Intense romantic fiction with morally complex themes.",
    "Magical Realism": "Everyday life subtly interwoven with wondrous elements.",
    "Non-Fiction": "History, science, philosophy, nature, and factual exploration.",
}


def get_db_connection(db_path=None):
    """Return a SQLite connection with dictionary-like row access and safe concurrency pragmas."""
    conn = sqlite3.connect(db_path or DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _table_columns(cur, table_name):
    return {row["name"] for row in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _add_column_if_missing(cur, table_name, column_name, column_def):
    cols = _table_columns(cur, table_name)
    if column_name not in cols:
        cur.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_def};")


def recompute_book_availability(conn, book_id):
    """Synchronize legacy books.availability summary from physical book_copies rows."""
    copies = conn.execute(
        "SELECT copy_status FROM book_copies WHERE book_id = ?", (book_id,)
    ).fetchall()
    if not copies:
        return
    statuses = [c["copy_status"] for c in copies]
    if "Available" in statuses:
        summary = "Available"
    elif "Reserved" in statuses:
        summary = "Reserved"
    elif "Borrowed / Checked Out" in statuses:
        summary = "Borrowed / Checked Out"
    elif "Exchange Pending" in statuses:
        summary = "Exchange Pending"
    elif "Exchanged" in statuses:
        summary = "Exchanged"
    else:
        summary = "Unavailable"

    now = datetime.now(timezone.utc).isoformat()
    if summary == "Available":
        conn.execute(
            """
            UPDATE books
            SET availability = 'Available',
                reserved_by = NULL,
                reserved_by_name = NULL,
                reserved_at = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (now, book_id),
        )
    else:
        conn.execute(
            "UPDATE books SET availability = ?, updated_at = ? WHERE id = ?",
            (summary, now, book_id),
        )


def init_db(db_path=None):
    """Create tables if missing, apply non-destructive migrations, and seed missing defaults."""
    conn = get_db_connection(db_path)
    cur = conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode = WAL;")
    except sqlite3.OperationalError:
        pass
    now = datetime.now(timezone.utc).isoformat()

    # 1. Base tables (backward-compatible with existing database)
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            neighborhood TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS libraries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            address TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT '',
            postal_code TEXT NOT NULL DEFAULT '',
            latitude REAL DEFAULT NULL,
            longitude REAL DEFAULT NULL,
            contact_phone TEXT DEFAULT '',
            email TEXT DEFAULT '',
            opening_hours TEXT DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1,
            is_sample INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            category TEXT NOT NULL,
            description TEXT NOT NULL,
            shelf_section TEXT NOT NULL DEFAULT 'browse',
            availability TEXT NOT NULL DEFAULT 'Available',
            reserved_by TEXT DEFAULT NULL,
            reserved_by_name TEXT DEFAULT NULL,
            reserved_at TEXT DEFAULT NULL,
            cover_theme TEXT NOT NULL DEFAULT 'burgundy',
            edition_year TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS donations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_title TEXT NOT NULL,
            author TEXT NOT NULL,
            category TEXT NOT NULL,
            book_condition TEXT NOT NULL,
            donor_name TEXT NOT NULL,
            contact_info TEXT NOT NULL,
            additional_description TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS exchanges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            offered_title TEXT NOT NULL,
            author TEXT NOT NULL,
            category TEXT NOT NULL,
            book_condition TEXT NOT NULL,
            desired_book TEXT NOT NULL,
            contact_info TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Open',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS contact_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_name TEXT NOT NULL,
            sender_email TEXT NOT NULL,
            subject TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )

    # 2. Safe column migrations on existing tables
    _add_column_if_missing(cur, "users", "role", "TEXT NOT NULL DEFAULT 'user'")
    _add_column_if_missing(cur, "users", "is_active", "INTEGER NOT NULL DEFAULT 1")
    _add_column_if_missing(cur, "users", "phone", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "users", "updated_at", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "users", "preferred_library_id", "INTEGER DEFAULT NULL")
    _add_column_if_missing(cur, "users", "is_super_admin", "INTEGER NOT NULL DEFAULT 0")

    _add_column_if_missing(cur, "books", "tags", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "books", "cover_image", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "books", "is_archived", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(cur, "books", "updated_at", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "books", "isbn", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "books", "publisher", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "books", "publication_year", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "books", "language", "TEXT NOT NULL DEFAULT 'English'")
    _add_column_if_missing(cur, "books", "category_id", "INTEGER DEFAULT NULL")
    _add_column_if_missing(cur, "books", "created_at", "TEXT DEFAULT ''")

    _add_column_if_missing(cur, "donations", "user_id", "INTEGER DEFAULT NULL")
    _add_column_if_missing(cur, "donations", "library_id", "INTEGER DEFAULT NULL")

    _add_column_if_missing(cur, "exchanges", "owner_user_id", "INTEGER DEFAULT NULL")
    _add_column_if_missing(cur, "exchanges", "owner_name", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "exchanges", "description", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "exchanges", "cover_image", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "exchanges", "preferred_location", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "exchanges", "contact_phone", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "exchanges", "additional_info", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "exchanges", "book_id", "INTEGER DEFAULT NULL")
    _add_column_if_missing(cur, "exchanges", "is_reported", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(cur, "exchanges", "report_reason", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "exchanges", "updated_at", "TEXT DEFAULT ''")

    _add_column_if_missing(cur, "contact_messages", "is_resolved", "INTEGER NOT NULL DEFAULT 0")

    # 3. Core normalized, multi-library, reservation, search, and audit tables
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS librarian_branches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
            is_primary INTEGER NOT NULL DEFAULT 0,
            assigned_at TEXT NOT NULL,
            UNIQUE(user_id, library_id)
        );

        CREATE TABLE IF NOT EXISTS book_metadata (
            book_id INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
            genres TEXT DEFAULT '',
            subgenres TEXT DEFAULT '',
            themes TEXT DEFAULT '',
            tropes TEXT DEFAULT '',
            settings TEXT DEFAULT '',
            character_traits TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS book_embeddings (
            book_id INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
            model_name TEXT NOT NULL,
            embedding_blob BLOB NOT NULL,
            source_hash TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS book_copies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
            library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
            accession_number TEXT NOT NULL UNIQUE,
            copy_status TEXT NOT NULL DEFAULT 'Available',
            condition TEXT NOT NULL DEFAULT 'Good',
            notes TEXT DEFAULT '',
            added_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS reservations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER DEFAULT NULL REFERENCES users(id),
            book_id INTEGER NOT NULL REFERENCES books(id),
            book_copy_id INTEGER NOT NULL REFERENCES book_copies(id),
            library_id INTEGER NOT NULL REFERENCES libraries(id),
            borrower_key TEXT NOT NULL DEFAULT '',
            borrower_name TEXT NOT NULL DEFAULT '',
            reservation_status TEXT NOT NULL DEFAULT 'Active',
            reserved_at TEXT NOT NULL,
            expiry_date TEXT NOT NULL,
            resolved_at TEXT DEFAULT NULL,
            notes TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS borrowings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id INTEGER NOT NULL REFERENCES books(id),
            user_id INTEGER DEFAULT NULL REFERENCES users(id),
            borrower_key TEXT NOT NULL DEFAULT '',
            borrower_name TEXT NOT NULL,
            borrower_email TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Reserved',
            reserved_at TEXT NOT NULL,
            approved_at TEXT DEFAULT NULL,
            checkout_date TEXT DEFAULT NULL,
            due_date TEXT DEFAULT NULL,
            returned_at TEXT DEFAULT NULL,
            librarian_id INTEGER DEFAULT NULL REFERENCES users(id),
            notes TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS exchange_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exchange_id INTEGER NOT NULL REFERENCES exchanges(id),
            requester_user_id INTEGER NOT NULL REFERENCES users(id),
            requester_name TEXT NOT NULL,
            offered_return_title TEXT NOT NULL,
            offered_return_author TEXT DEFAULT '',
            offered_return_condition TEXT NOT NULL DEFAULT 'Good',
            offered_return_description TEXT DEFAULT '',
            requester_phone TEXT NOT NULL,
            message TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            owner_confirmed INTEGER NOT NULL DEFAULT 0,
            requester_confirmed INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS exchange_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exchange_request_id INTEGER NOT NULL REFERENCES exchange_requests(id),
            sender_user_id INTEGER NOT NULL REFERENCES users(id),
            sender_name TEXT NOT NULL,
            message_text TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            link TEXT DEFAULT '',
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_user_id INTEGER DEFAULT NULL,
            actor_name TEXT DEFAULT '',
            action TEXT NOT NULL,
            target_type TEXT DEFAULT '',
            target_id INTEGER DEFAULT NULL,
            details TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS library_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    # Safe column migrations on newly extended tables (for upgrades from v1)
    _add_column_if_missing(cur, "categories", "description", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "borrowings", "book_copy_id", "INTEGER DEFAULT NULL")
    _add_column_if_missing(cur, "borrowings", "library_id", "INTEGER DEFAULT NULL")
    _add_column_if_missing(cur, "borrowings", "reservation_id", "INTEGER DEFAULT NULL")
    _add_column_if_missing(cur, "borrowings", "borrowing_status", "TEXT NOT NULL DEFAULT 'Reserved'")
    _add_column_if_missing(cur, "borrowings", "renewal_count", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(cur, "notifications", "message", "TEXT DEFAULT ''")

    # 3b. Indexes for performance
    cur.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_books_title ON books(title);
        CREATE INDEX IF NOT EXISTS idx_books_author ON books(author);
        CREATE INDEX IF NOT EXISTS idx_books_isbn ON books(isbn);
        CREATE INDEX IF NOT EXISTS idx_books_category ON books(category);
        CREATE INDEX IF NOT EXISTS idx_books_archived ON books(is_archived);
        CREATE INDEX IF NOT EXISTS idx_copies_book ON book_copies(book_id);
        CREATE INDEX IF NOT EXISTS idx_copies_library ON book_copies(library_id);
        CREATE INDEX IF NOT EXISTS idx_copies_status ON book_copies(copy_status);
        CREATE INDEX IF NOT EXISTS idx_reservations_user ON reservations(user_id);
        CREATE INDEX IF NOT EXISTS idx_reservations_copy ON reservations(book_copy_id);
        CREATE INDEX IF NOT EXISTS idx_reservations_status ON reservations(reservation_status);
        CREATE INDEX IF NOT EXISTS idx_borrowings_user ON borrowings(user_id);
        CREATE INDEX IF NOT EXISTS idx_borrowings_book ON borrowings(book_id);
        CREATE INDEX IF NOT EXISTS idx_borrowings_copy ON borrowings(book_copy_id);
        CREATE INDEX IF NOT EXISTS idx_borrowings_status ON borrowings(status);
        CREATE INDEX IF NOT EXISTS idx_borrowings_library ON borrowings(library_id);
        CREATE INDEX IF NOT EXISTS idx_notifications_user_read ON notifications(user_id, is_read);
        """
    )

    # 4. Normalize legacy statuses without losing any existing records
    cur.execute(
        "UPDATE books SET availability = 'Borrowed / Checked Out' WHERE availability = 'Checked Out'"
    )
    cur.execute(
        "UPDATE books SET availability = 'Exchanged' WHERE availability = 'Recently Exchanged'"
    )
    cur.execute(
        "UPDATE books SET publication_year = edition_year WHERE (publication_year = '' OR publication_year IS NULL) AND edition_year != ''"
    )
    cur.execute(
        "UPDATE books SET created_at = ? WHERE created_at = '' OR created_at IS NULL",
        (now,),
    )
    cur.execute(
        "UPDATE books SET updated_at = ? WHERE updated_at = '' OR updated_at IS NULL",
        (now,),
    )
    cur.execute(
        "UPDATE users SET updated_at = created_at WHERE updated_at = '' OR updated_at IS NULL"
    )
    cur.execute(
        "UPDATE borrowings SET borrowing_status = status WHERE borrowing_status = 'Reserved' AND status != 'Reserved'"
    )
    cur.execute(
        "UPDATE notifications SET message = body WHERE message = '' OR message IS NULL"
    )
    cur.execute(
        "UPDATE exchanges SET status = 'Open' WHERE status = 'Open for Exchange'"
    )
    cur.execute(
        "UPDATE exchanges SET status = 'Completed' WHERE status = 'Recently Exchanged'"
    )
    cur.execute(
        "UPDATE exchanges SET owner_name = 'Community Reader' WHERE owner_name = '' OR owner_name IS NULL"
    )
    cur.execute(
        "UPDATE exchanges SET updated_at = created_at WHERE updated_at = '' OR updated_at IS NULL"
    )

    # 5. Seed categories + sync category_id on books
    existing_book_cats = [
        r[0] for r in cur.execute("SELECT DISTINCT category FROM books WHERE category != ''").fetchall()
    ]
    for cat_name in CORE_CATEGORIES + LEGACY_CATEGORIES + existing_book_cats:
        clean_name = cat_name.strip()
        desc = CATEGORY_DESCRIPTIONS.get(clean_name, "")
        cur.execute(
            """
            INSERT OR IGNORE INTO categories (name, description, is_active, created_at)
            VALUES (?, ?, 1, ?)
            """,
            (clean_name, desc, now),
        )
        if desc:
            cur.execute(
                "UPDATE categories SET description = ? WHERE name = ? AND (description = '' OR description IS NULL)",
                (desc, clean_name),
            )

    cat_rows = cur.execute("SELECT id, name FROM categories").fetchall()
    cat_map = {r["name"].lower(): r["id"] for r in cat_rows}
    for b_row in cur.execute("SELECT id, category, category_id FROM books").fetchall():
        if not b_row["category_id"] and b_row["category"]:
            cid = cat_map.get(b_row["category"].strip().lower())
            if cid:
                cur.execute("UPDATE books SET category_id = ? WHERE id = ?", (cid, b_row["id"]))

    # 6. Seed default policies and settings
    default_settings = [
        ("library_name", "Digital Public Library and Book Exchange System"),
        ("loan_period_days", "14"),
        ("max_reservations_per_user", "5"),
        ("max_active_loans_per_user", "5"),
        ("reservation_expiry_days", "3"),
        ("max_renewals", "2"),
        ("exchange_meeting_note", "Oakwood Sample Reading Hall Front Porch or Neighborhood Commons"),
    ]
    for k, v in default_settings:
        cur.execute(
            "INSERT OR IGNORE INTO library_settings (key, value, updated_at) VALUES (?, ?, ?)",
            (k, v, now),
        )

    # 7. Seed clearly-labeled sample library branches if libraries table is empty
    lib_count = cur.execute("SELECT COUNT(*) FROM libraries").fetchone()[0]
    if lib_count == 0:
        sample_libraries = [
            (
                "[Sample Branch] Oakwood Community Reading Hall",
                "Sample test branch for local development: Main wooden reading room, reserve desk, and community exchange pickup counter.",
                "100 Heritage Lane (Sample Address)",
                "Sample City",
                "Sample State",
                "100001",
                12.9716,
                77.5946,
                "+910000000001",
                "oakwood.sample@library.local",
                "Mon-Sat: 9:00 AM - 7:00 PM | Sun: 10:00 AM - 5:00 PM",
                1,
                1,
                now,
                now,
            ),
            (
                "[Sample Branch] Riverbend Neighborhood Annex",
                "Sample test branch for local development: Quiet study annex supporting neighborhood borrowing and weekend reading circles.",
                "24 Riverbend Commons (Sample Address)",
                "Sample City",
                "Sample State",
                "100002",
                12.9822,
                77.6050,
                "+910000000002",
                "riverbend.sample@library.local",
                "Tue-Sun: 10:00 AM - 6:30 PM | Mon: Closed",
                1,
                1,
                now,
                now,
            ),
            (
                "[Sample Branch] Maple Street Study Room",
                "Sample test branch for local development: Compact neighborhood branch for reservations and study desks.",
                "78 Maple Avenue (Sample Address)",
                "Sample City",
                "Sample State",
                "100003",
                12.9610,
                77.5810,
                "+910000000003",
                "maple.sample@library.local",
                "Mon-Fri: 10:00 AM - 8:00 PM | Sat: 10:00 AM - 4:00 PM",
                1,
                1,
                now,
                now,
            ),
        ]
        cur.executemany(
            """
            INSERT INTO libraries (
                name, description, address, city, state, postal_code,
                latitude, longitude, contact_phone, email, opening_hours,
                is_active, is_sample, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            sample_libraries,
        )

    default_branch = cur.execute("SELECT id FROM libraries ORDER BY id ASC LIMIT 1").fetchone()
    default_branch_id = default_branch["id"] if default_branch else 1

    # 8. Seed default demo user only if no users exist yet
    user_count = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if user_count == 0:
        cur.execute(
            """
            INSERT INTO users (
                full_name, email, password_hash, neighborhood, role, is_active,
                preferred_library_id, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'user', 1, ?, ?, ?)
            """,
            (
                "Eleanor Vance",
                "reader@library.local",
                generate_password_hash("Library123!"),
                "Oakwood Reading Circle",
                default_branch_id,
                now,
                now,
            ),
        )

    # Optional environment-configured first librarian bootstrap (never hardcoded credentials)
    env_lib_email = os.environ.get("LIBRARIAN_EMAIL", "").strip().lower()
    env_lib_pass = os.environ.get("LIBRARIAN_PASSWORD", "")
    env_lib_name = os.environ.get("LIBRARIAN_NAME", "Head Librarian").strip()
    if env_lib_email and env_lib_pass:
        existing_lib = cur.execute(
            "SELECT id FROM users WHERE email = ?", (env_lib_email,)
        ).fetchone()
        if not existing_lib:
            cur.execute(
                """
                INSERT INTO users (
                    full_name, email, password_hash, neighborhood, role, is_active,
                    is_super_admin, created_at, updated_at
                )
                VALUES (?, ?, ?, 'Main Reading Room', 'librarian', 1, 1, ?, ?)
                """,
                (env_lib_name, env_lib_email, generate_password_hash(env_lib_pass), now, now),
            )

    # Ensure existing librarians without branch assignments and without super_admin flag
    # created before multi-branch upgrade preserve head librarian access if they were the sole/first librarian
    existing_libs = cur.execute("SELECT id, is_super_admin FROM users WHERE role = 'librarian'").fetchall()
    for lib in existing_libs:
        has_branches = cur.execute(
            "SELECT COUNT(*) FROM librarian_branches WHERE user_id = ?", (lib["id"],)
        ).fetchone()[0]
        if has_branches == 0 and lib["is_super_admin"] == 0:
            # Grant super_admin only if no librarian has branch assignments yet (legacy single-library upgrade)
            total_assigned = cur.execute("SELECT COUNT(*) FROM librarian_branches").fetchone()[0]
            if total_assigned == 0:
                cur.execute("UPDATE users SET is_super_admin = 1 WHERE id = ?", (lib["id"],))

    # 9. Seed initial books if catalog is empty (preserving IDs 1..18 for test compatibility)
    book_count = cur.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    if book_count == 0:
        initial_books = [
            (
                "9780141439518",
                "Pride and Prejudice",
                "Jane Austen",
                "Classics",
                "A witty and enduring novel of manners, family pride, and quiet affection set in Regency-era Hertfordshire.",
                "Penguin Classics",
                "1813",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "burgundy",
                "1813",
                "Romance, Regency, Classic",
            ),
            (
                "9780061120084",
                "To Kill a Mockingbird",
                "Harper Lee",
                "Classics",
                "Through the eyes of young Scout Finch, a small Southern town confronts conscience, empathy, and moral courage.",
                "Harper Perennial",
                "1960",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "forest",
                "1960",
                "Historical Fiction, Drama, Justice",
            ),
            (
                "9780743273565",
                "The Great Gatsby",
                "F. Scott Fitzgerald",
                "Classics",
                "A luminous portrait of aspiration, memory, and illusion along the gilded shores of 1920s Long Island.",
                "Scribner",
                "1925",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "navy",
                "1925",
                "Historical Fiction, Romance, Jazz Age",
            ),
            (
                "9780147514011",
                "Little Women",
                "Louisa May Alcott",
                "Classics",
                "The cherished chronicle of the four March sisters growing up with warmth, ambition, and resilience in New England.",
                "Puffin Classics",
                "1868",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "ochre",
                "1868",
                "Young Adult, Family, Coming of Age",
            ),
            (
                "9780140449334",
                "Meditations",
                "Marcus Aurelius",
                "Non-Fiction",
                "Private reflections of the Roman emperor on duty, clarity of mind, and living with quiet virtue amidst change.",
                "Penguin Classics",
                "180",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "walnut",
                "180 AD",
                "Philosophy, Self-Help, Stoicism",
            ),
            (
                "9780553380163",
                "A Brief History of Time",
                "Stephen Hawking",
                "Non-Fiction",
                "An accessible voyage from ancient cosmology to black holes, relativity, and the architecture of the universe.",
                "Bantam",
                "1988",
                "English",
                "browse",
                "Borrowed / Checked Out",
                "community-borrower",
                "Arthur Pendelton",
                "2026-11-28T10:00:00+00:00",
                "slate",
                "1988",
                "Science, Cosmology, Physics",
            ),
            (
                "9780141441146",
                "Jane Eyre",
                "Charlotte Bronte",
                "Romance",
                "An orphaned governess defends her dignity and independence within the shadowed halls of Thornfield Hall.",
                "Penguin Classics",
                "1847",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "plum",
                "1847",
                "Classics, Gothic, Strong Female Lead",
            ),
            (
                "9780140268867",
                "The Odyssey",
                "Homer",
                "Adventure",
                "Odysseus's ten-year journey across perilous seas back to Ithaca, told with timeless poetic grandeur.",
                "Penguin Classics",
                "-800",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "sienna",
                "8th C. BC",
                "Classics, Mythology, Epic",
            ),
            (
                "9780140390445",
                "Walden",
                "Henry David Thoreau",
                "Memoir",
                "A contemplative account of simple living, woodland seasons, and self-reliance beside Walden Pond.",
                "Penguin Classics",
                "1854",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "sage",
                "1854",
                "Non-Fiction, Nature, Philosophy",
            ),
            (
                "9780064401883",
                "The Secret Garden",
                "Frances Hodgson Burnett",
                "Young Adult",
                "A neglected walled garden on the Yorkshire moors awakens friendship, renewal, and quiet wonder.",
                "HarperCollins",
                "1911",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "teal",
                "1911",
                "Classics, Healing, Friendship",
            ),
            (
                "9780451524935",
                "1984",
                "George Orwell",
                "Dystopian",
                "Winston Smith struggles to preserve memory and independent thought beneath the watchful gaze of Oceania.",
                "Signet Classic",
                "1949",
                "English",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "charcoal",
                "1949",
                "Classics, Science Fiction, Surveillance",
            ),
            (
                "9780547928227",
                "The Hobbit",
                "J.R.R. Tolkien",
                "Fantasy",
                "Bilbo Baggins leaves his comfortable hobbit-hole for an unexpected journey to the Lonely Mountain.",
                "Houghton Mifflin",
                "1937",
                "English",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "forest",
                "1937",
                "Adventure, Classics, Dragons, Quest",
            ),
            (
                "9780062316097",
                "Sapiens",
                "Yuval Noah Harari",
                "Non-Fiction",
                "A sweeping narrative tracing how human storytelling, agriculture, and science reshaped our shared world.",
                "Harper",
                "2011",
                "English",
                "reserve_exchange",
                "Exchanged",
                None,
                None,
                None,
                "ochre",
                "2011",
                "History, Anthropology, Science",
            ),
            (
                "9780062315007",
                "The Alchemist",
                "Paulo Coelho",
                "Magical Realism",
                "An Andalusian shepherd travels across the desert in search of treasure and the wisdom of listening to his heart.",
                "HarperOne",
                "1988",
                "English",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "sienna",
                "1988",
                "Adventure, Self-Help, Destiny",
            ),
            (
                "9780553213133",
                "Anne of Green Gables",
                "L.M. Montgomery",
                "Young Adult",
                "An imaginative orphan wins the hearts of Prince Edward Island with her spirit, curiosity, and warmth.",
                "Bantam Classics",
                "1908",
                "English",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "sage",
                "1908",
                "Classics, Contemporary, Found Family",
            ),
            (
                "9780062205698",
                "The Art of Thinking Clearly",
                "Rolf Dobelli",
                "Self-Help",
                "Ninety-nine concise chapters uncovering everyday cognitive biases and practical habits for wiser judgment.",
                "Harper",
                "2013",
                "English",
                "reserve_exchange",
                "Exchange Pending",
                None,
                None,
                None,
                "navy",
                "2013",
                "Non-Fiction, Psychology, Decision Making",
            ),
            (
                "9780141439471",
                "Frankenstein",
                "Mary Shelley",
                "Horror",
                "A cautionary masterpiece about scientific ambition, creation, and the longing for companionship.",
                "Penguin Classics",
                "1818",
                "English",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "plum",
                "1818",
                "Classics, Science Fiction, Gothic",
            ),
            (
                "9780141439600",
                "A Tale of Two Cities",
                "Charles Dickens",
                "Historical Fiction",
                "Love, sacrifice, and upheaval intertwined between London and Paris on the eve of revolution.",
                "Penguin Classics",
                "1859",
                "English",
                "reserve_exchange",
                "Borrowed / Checked Out",
                "community-borrower-2",
                "Clara Bennett",
                "2026-12-01T14:30:00+00:00",
                "burgundy",
                "1859",
                "Classics, Drama, Revolution",
            ),
            # Additional rich catalog titles (IDs 19+) to support natural-language, fuzzy, and multi-genre discovery
            (
                "9780747532699",
                "Harry Potter and the Philosopher's Stone",
                "J.K. Rowling",
                "Fantasy",
                "An eleven-year-old boy discovers he is a wizard and enters a hidden magical boarding school filled with secrets and friendship.",
                "Bloomsbury",
                "1997",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "burgundy",
                "1997",
                "Magic, Boarding School, Chosen One, Young Adult",
            ),
            (
                "9780007120840",
                "And Then There Were None",
                "Agatha Christie",
                "Mystery",
                "Ten strangers invited to an isolated island mansion face an unseen accuser in a tense classic puzzle mystery.",
                "HarperCollins",
                "1939",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "charcoal",
                "1939",
                "Detective, Locked Room, Suspense, No Romance",
            ),
            (
                "9780593158265",
                "The Poppy War",
                "R.F. Kuang",
                "Fantasy",
                "A war orphan enters an elite military academy and confronts ruthless political intrigue, betrayal, and dark shamanic power.",
                "Harper Voyager",
                "2018",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "plum",
                "2018",
                "Dark Fantasy, Morally Grey, Female Protagonist, Betrayal, Political Intrigue",
            ),
            (
                "9780593437810",
                "The Cruel Prince",
                "Holly Black",
                "Fantasy",
                "A mortal girl raised in the treacherous High Court of Faerie uses cunning and political intrigue to survive among immortals.",
                "Little, Brown",
                "2018",
                "English",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "forest",
                "2018",
                "Dark Fantasy, Morally Grey, Female Protagonist, Enemies to Lovers, Political Intrigue",
            ),
            (
                "9780525559474",
                "Klara and the Sun",
                "Kazuo Ishiguro",
                "Science Fiction",
                "An Artificial Friend powered by solar light observes human devotion while questioning artificial intelligence, empathy, and consciousness.",
                "Faber & Faber",
                "2021",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "ochre",
                "2021",
                "Artificial Intelligence, Consciousness, Literary Sci-Fi, Robotics",
            ),
            (
                "9780593135204",
                "The Scholomance: A Deadly Education",
                "Naomi Novik",
                "Fantasy",
                "At a ruthless, monster-infested magical school without teachers, a sharp-tongued young sorceress relies on dark magic to survive.",
                "Del Rey",
                "2020",
                "English",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "navy",
                "2020",
                "Dark Academia, Magic School, Morally Grey, Female Protagonist, Darker Harry Potter",
            ),
            (
                "9781524763138",
                "Apocalypse High: Surviving Detention",
                "Samira Patel",
                "Dystopian",
                "When a comedic zombie outbreak traps teenagers inside their high school during finals week, misfits band together with dry humor.",
                "Sample Press",
                "2023",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "teal",
                "2023",
                "Apocalyptic, Comedy, High School, Survival, Humor",
            ),
            (
                "9780593336823",
                "The Love Hypothesis",
                "Ali Hazelwood",
                "Romance",
                "Two stubborn researchers enter a fake dating pact in an academic lab, sparking slow-burn tension and banter.",
                "Berkley",
                "2021",
                "English",
                "browse",
                "Available",
                None,
                None,
                None,
                "sienna",
                "2021",
                "Contemporary Romance, Slow Burn, Enemies to Lovers, Academia",
            ),
        ]
        cur.executemany(
            """
            INSERT INTO books (
                isbn, title, author, category, description, publisher, publication_year, language,
                shelf_section, availability, reserved_by, reserved_by_name, reserved_at,
                cover_theme, edition_year, tags, is_archived, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            [(*row, now, now) for row in initial_books],
        )
        # Re-link category_id for newly seeded books
        for b_row in cur.execute("SELECT id, category FROM books").fetchall():
            cid = cat_map.get((b_row["category"] or "").strip().lower())
            if cid:
                cur.execute("UPDATE books SET category_id = ? WHERE id = ?", (cid, b_row["id"]))

    # 10. Seed rich book_metadata for search intelligence
    seed_metadata = {
        "Pride and Prejudice": ("Classics, Romance", "Regency Romance, Comedy of Manners", "pride, family, class, love, wit", "enemies to lovers, slow burn, banter", "regency england, countryside estate", "witty female protagonist, proud hero"),
        "To Kill a Mockingbird": ("Classics, Historical Fiction", "Southern Gothic, Legal Drama", "justice, empathy, racism, moral courage, childhood", "coming of age, courtroom trial", "small southern town, 1930s alabama", "young narrator, principled lawyer"),
        "The Great Gatsby": ("Classics, Historical Fiction", "Tragedy, Literary Fiction", "illusion, wealth, ambition, unrequited love, american dream", "unreliable perspective, tragic romance", "1920s long island, jazz age", "enigmatic millionaire, observant narrator"),
        "Little Women": ("Classics, Young Adult", "Family Saga, Coming of Age", "sisterhood, ambition, family, resilience, artistic dreams", "coming of age, found warmth", "new england, 19th century", "independent sisters, aspiring writer"),
        "Meditations": ("Non-Fiction, Philosophy", "Stoicism, Classical Philosophy", "virtue, duty, mindfulness, resilience, mortality", "personal reflections", "ancient rome", "philosopher emperor"),
        "A Brief History of Time": ("Non-Fiction, Science", "Cosmology, Astrophysics", "cosmology, black holes, time, relativity, universe", "popular science", "universe, cosmos", "theoretical physicist"),
        "Jane Eyre": ("Romance, Classics", "Gothic Romance", "independence, dignity, secrets, resilience, passion", "gothic manor, slow burn, broody hero", "victorian england, thornfield hall", "strong female protagonist, orphan governess"),
        "The Odyssey": ("Adventure, Classics", "Epic Poetry, Mythology", "homecoming, cunning, fate, perseverance, gods", "heroic quest, monster encounters", "ancient greece, mediterranean sea", "clever hero, loyal queen"),
        "Walden": ("Memoir, Non-Fiction", "Nature Writing, Transcendentalism", "solitude, nature, simplicity, self-reliance", "back to nature", "walden pond, woodland cabin", "philosophical naturalist"),
        "The Secret Garden": ("Young Adult, Classics", "Children's Literature", "healing, friendship, nature, renewal", "hidden sanctuary, grumpy to warm", "yorkshire moors, country manor", "stubborn orphan girl"),
        "1984": ("Dystopian, Science Fiction", "Political Dystopia", "surveillance, totalitarianism, truth, memory, rebellion", "dystopian resistance, tragic ending", "oceania, totalitarian city", "quiet rebel"),
        "The Hobbit": ("Fantasy, Adventure", "High Fantasy, Quest", "courage, greed, friendship, adventure, home", "reluctant hero, dragon hoard, quest", "middle-earth, lonely mountain, shire", "reluctant hobbit hero, wise wizard"),
        "Sapiens": ("Non-Fiction, History", "Anthropology, Big History", "human evolution, storytelling, agriculture, society", "sweeping history", "global history", "historian"),
        "The Alchemist": ("Magical Realism, Adventure", "Philosophical Fiction", "destiny, self-discovery, dreams, wisdom", "spiritual journey", "andalusia, sahara desert", "wandering shepherd"),
        "Anne of Green Gables": ("Young Adult, Classics", "Coming of Age", "imagination, belonging, friendship, growth", "found family, small town charm", "prince edward island, rural village", "imaginative orphan girl"),
        "The Art of Thinking Clearly": ("Self-Help, Non-Fiction", "Psychology, Behavioral Economics", "cognitive bias, critical thinking, rationality, decision making", "short essays", "everyday life", "analytical thinker"),
        "Frankenstein": ("Horror, Science Fiction", "Gothic Horror", "ambition, isolation, creation, responsibility, artificial life", "mad scientist, tragic monster", "19th century europe, arctic", "obsessed scientist, misunderstood creature"),
        "A Tale of Two Cities": ("Historical Fiction, Classics", "Revolutionary Drama", "sacrifice, revolution, resurrection, justice, love", "double identity, tragic sacrifice", "london, paris, french revolution", "selfless antihero"),
        "Harry Potter and the Philosopher's Stone": ("Fantasy, Young Adult", "Magic School Fantasy", "friendship, courage, magic, destiny, loyalty", "chosen one, magic school, hidden world", "magical boarding school, scotland, britain", "orphan wizard, loyal friends"),
        "And Then There Were None": ("Mystery, Thriller", "Classic Whodunit, Locked Room", "guilt, justice, suspense, paranoia", "locked room mystery, no romance, ticking clock", "isolated island mansion, england", "unreliable guests, clever culprit"),
        "The Poppy War": ("Fantasy, Dark Fantasy", "Military Fantasy, Grimdark", "war, betrayal, political intrigue, vengeance, trauma, power", "morally grey protagonist, magic academy, dark turn", "imperial empire, military academy, warfront", "morally grey female protagonist, ruthless strategist"),
        "The Cruel Prince": ("Fantasy, Dark Fantasy", "Political Fantasy, Faerie", "political intrigue, betrayal, ambition, power, survival", "enemies to lovers, morally grey, court intrigue, slow burn", "faerie court, royal palace", "morally grey female protagonist, cunning mortal"),
        "Klara and the Sun": ("Science Fiction, Contemporary", "Literary Science Fiction", "artificial intelligence, consciousness, love, loneliness, humanity", "nonhuman narrator, philosophical sci-fi", "near-future city", "observant ai android"),
        "The Scholomance: A Deadly Education": ("Fantasy, Dark Fantasy", "Dark Academia, Magic School", "survival, magic, isolation, dark powers, alliance", "dark academia, morally grey, prickly heroine, magic school", "cursed magic boarding school", "morally grey female protagonist, reluctant hero"),
        "Apocalypse High: Surviving Detention": ("Dystopian, Contemporary", "Apocalyptic Comedy, Teen Survival", "apocalyptic, comedy, humor, survival, teamwork, absurdity", "zombie outbreak, high school survival, found family", "high school, suburban town, post-apocalyptic", "sarcastic teen misfits"),
        "The Love Hypothesis": ("Romance, Contemporary", "Academic Romance", "love, academia, trust, career ambition", "slow burn, enemies to lovers, fake dating, grumpy sunshine", "university biology lab, california", "witty female scientist, brooding professor"),
    }
    all_books_for_meta = cur.execute("SELECT id, title, category, tags FROM books").fetchall()
    for b in all_books_for_meta:
        has_meta = cur.execute("SELECT book_id FROM book_metadata WHERE book_id = ?", (b["id"],)).fetchone()
        if not has_meta:
            meta = seed_metadata.get(b["title"])
            if meta:
                genres, subgenres, themes, tropes, settings, traits = meta
            else:
                genres = b["category"] or ""
                subgenres = ""
                themes = b["tags"] or ""
                tropes = ""
                settings = ""
                traits = ""
            cur.execute(
                """
                INSERT INTO book_metadata (
                    book_id, genres, subgenres, themes, tropes, settings, character_traits, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (b["id"], genres, subgenres, themes, tropes, settings, traits, now),
            )

    # 11. Migrate existing books into branch-specific physical copies (non-destructive)
    branch_rows = cur.execute("SELECT id FROM libraries ORDER BY id ASC").fetchall()
    branch_ids = [r["id"] for r in branch_rows]
    b1 = branch_ids[0] if len(branch_ids) > 0 else 1
    b2 = branch_ids[1] if len(branch_ids) > 1 else b1

    books_without_copies = cur.execute(
        """
        SELECT b.*
        FROM books b
        LEFT JOIN book_copies bc ON bc.book_id = b.id
        WHERE bc.id IS NULL
        """
    ).fetchall()

    for b in books_without_copies:
        book_id = b["id"]
        avail = b["availability"] or "Available"
        if b["title"] == "The Hobbit" and len(branch_ids) >= 2:
            # Explicit multi-branch example: Branch A: 4 copies, Branch B: 2 copies, Branch C: 0 copies
            for i in range(1, 5):
                cur.execute(
                    """
                    INSERT INTO book_copies (book_id, library_id, accession_number, copy_status, condition, notes, added_at, updated_at)
                    VALUES (?, ?, ?, 'Available', 'Good', 'Sample multi-branch copy', ?, ?)
                    """,
                    (book_id, b1, f"LIB{b1}-BK{book_id}-C{i}", now, now),
                )
            for i in range(5, 7):
                cur.execute(
                    """
                    INSERT INTO book_copies (book_id, library_id, accession_number, copy_status, condition, notes, added_at, updated_at)
                    VALUES (?, ?, ?, 'Available', 'Like New', 'Sample multi-branch copy', ?, ?)
                    """,
                    (book_id, b2, f"LIB{b2}-BK{book_id}-C{i}", now, now),
                )
        else:
            # First copy always mirrors existing availability so nothing breaks
            cur.execute(
                """
                INSERT INTO book_copies (book_id, library_id, accession_number, copy_status, condition, notes, added_at, updated_at)
                VALUES (?, ?, ?, ?, 'Good', 'Primary branch copy', ?, ?)
                """,
                (book_id, b1, f"LIB{b1}-BK{book_id}-C1", avail, now, now),
            )
            # For selected available classics/popular titles, also add a copy at Branch 2
            if avail == "Available" and book_id % 3 == 0 and len(branch_ids) >= 2:
                cur.execute(
                    """
                    INSERT INTO book_copies (book_id, library_id, accession_number, copy_status, condition, notes, added_at, updated_at)
                    VALUES (?, ?, ?, 'Available', 'Good', 'Secondary branch copy', ?, ?)
                    """,
                    (book_id, b2, f"LIB{b2}-BK{book_id}-C2", now, now),
                )

    # Ensure existing checked-out books have a corresponding active borrowing record
    checked_out_books = cur.execute(
        "SELECT id, title, reserved_by_name, reserved_at FROM books WHERE availability = 'Borrowed / Checked Out' AND is_archived = 0"
    ).fetchall()
    for b in checked_out_books:
        has_borrowing = cur.execute(
            "SELECT id FROM borrowings WHERE book_id = ? AND status = 'Checked Out'",
            (b["id"],),
        ).fetchone()
        copy_row = cur.execute(
            "SELECT id, library_id FROM book_copies WHERE book_id = ? ORDER BY id ASC LIMIT 1",
            (b["id"],),
        ).fetchone()
        if not has_borrowing:
            checkout_ts = b["reserved_at"] or now
            cur.execute(
                """
                INSERT INTO borrowings (
                    book_id, book_copy_id, library_id, borrower_key, borrower_name,
                    status, borrowing_status, reserved_at, approved_at, checkout_date, due_date, notes
                )
                VALUES (?, ?, ?, 'seed-borrower', ?, 'Checked Out', 'Checked Out', ?, ?, ?, ?, 'Existing community loan')
                """,
                (
                    b["id"],
                    copy_row["id"] if copy_row else None,
                    copy_row["library_id"] if copy_row else b1,
                    b["reserved_by_name"] or "Community Borrower",
                    checkout_ts,
                    checkout_ts,
                    checkout_ts,
                    "2026-12-15T18:00:00+00:00",
                ),
            )

    # Backfill book_copy_id and library_id on any legacy borrowing rows missing them
    legacy_borrowings = cur.execute(
        "SELECT id, book_id FROM borrowings WHERE book_copy_id IS NULL OR library_id IS NULL"
    ).fetchall()
    for lb in legacy_borrowings:
        c_row = cur.execute(
            "SELECT id, library_id FROM book_copies WHERE book_id = ? ORDER BY id ASC LIMIT 1",
            (lb["book_id"],),
        ).fetchone()
        if c_row:
            cur.execute(
                "UPDATE borrowings SET book_copy_id = COALESCE(book_copy_id, ?), library_id = COALESCE(library_id, ?) WHERE id = ?",
                (c_row["id"], c_row["library_id"], lb["id"]),
            )

    # 12. Seed initial donations ledger if empty
    donation_count = cur.execute("SELECT COUNT(*) FROM donations").fetchone()[0]
    if donation_count == 0:
        cur.executemany(
            """
            INSERT INTO donations (
                book_title, author, category, book_condition,
                donor_name, contact_info, additional_description, library_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "The Wind in the Willows",
                    "Kenneth Grahame",
                    "Classics",
                    "Good",
                    "Margaret Holloway",
                    "margaret.h@example.org",
                    "Hardcover cloth edition with illustrated endpapers.",
                    b1,
                    now,
                ),
                (
                    "Cosmos",
                    "Carl Sagan",
                    "Non-Fiction",
                    "Like New",
                    "Dr. Samuel Reid",
                    "s.reid@example.org",
                    "Well-kept neighborhood copy ready for curious readers.",
                    b1,
                    now,
                ),
            ],
        )

    # 13. Seed initial exchange board if empty
    exchange_count = cur.execute("SELECT COUNT(*) FROM exchanges").fetchone()[0]
    if exchange_count == 0:
        demo_user = cur.execute(
            "SELECT id, full_name FROM users WHERE role = 'user' ORDER BY id ASC LIMIT 1"
        ).fetchone()
        demo_uid = demo_user["id"] if demo_user else None
        demo_uname = demo_user["full_name"] if demo_user else "Eleanor Vance"

        cur.executemany(
            """
            INSERT INTO exchanges (
                offered_title, author, category, book_condition,
                desired_book, contact_info, owner_user_id, owner_name,
                description, preferred_location, contact_phone,
                additional_info, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "Sapiens",
                    "Yuval Noah Harari",
                    "Non-Fiction",
                    "Like New",
                    "Guns, Germs, and Steel or any world history classic",
                    "Private upon acceptance",
                    demo_uid,
                    demo_uname,
                    "Clean paperback copy read once; spine is uncreased.",
                    "Oakwood Sample Reading Hall Front Desk",
                    "+91XXXXXXXXXX",
                    "Weekend afternoon pickup preferred.",
                    "Completed",
                    now,
                    now,
                ),
                (
                    "Emma",
                    "Jane Austen",
                    "Classics",
                    "Good",
                    "Sense and Sensibility or Middlemarch",
                    "Private upon acceptance",
                    demo_uid,
                    demo_uname,
                    "Vintage clothbound edition with neat penciled margin notes.",
                    "Neighborhood Commons Porch",
                    "+91XXXXXXXXXX",
                    "Happy to exchange in person or via library shelf.",
                    "Open",
                    now,
                    now,
                ),
            ],
        )

    conn.commit()
    conn.close()
