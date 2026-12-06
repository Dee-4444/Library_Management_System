"""SQLite database setup, safe non-destructive migrations, and seed data
for the Digital Public Library and Book Exchange System."""

import os
import sqlite3
from datetime import datetime, timezone
from werkzeug.security import generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "library.db")

CANONICAL_AVAILABILITIES = (
    "Available",
    "Reserved",
    "Borrowed / Checked Out",
    "Exchange Pending",
    "Exchanged",
)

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


def get_db_connection(db_path=None):
    """Return a SQLite connection with dictionary-like row access."""
    conn = sqlite3.connect(db_path or DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _table_columns(cur, table_name):
    return {row["name"] for row in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _add_column_if_missing(cur, table_name, column_name, column_def):
    cols = _table_columns(cur, table_name)
    if column_name not in cols:
        cur.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_def};")


def init_db(db_path=None):
    """Create tables if missing, apply non-destructive migrations, and seed missing defaults."""
    conn = get_db_connection(db_path)
    cur = conn.cursor()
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

    _add_column_if_missing(cur, "books", "tags", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "books", "cover_image", "TEXT DEFAULT ''")
    _add_column_if_missing(cur, "books", "is_archived", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(cur, "books", "updated_at", "TEXT DEFAULT ''")

    _add_column_if_missing(cur, "donations", "user_id", "INTEGER DEFAULT NULL")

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

    # 3. New tables for categories, borrowings, exchange requests, messages, notifications, logs, settings
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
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

    # 4. Normalize legacy statuses without losing any existing book or exchange records
    cur.execute(
        "UPDATE books SET availability = 'Borrowed / Checked Out' WHERE availability = 'Checked Out'"
    )
    cur.execute(
        "UPDATE books SET availability = 'Exchanged' WHERE availability = 'Recently Exchanged'"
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

    # 5. Seed all 20 required categories + any legacy categories already present in books
    existing_book_cats = [
        r[0] for r in cur.execute("SELECT DISTINCT category FROM books WHERE category != ''").fetchall()
    ]
    for cat_name in CORE_CATEGORIES + LEGACY_CATEGORIES + existing_book_cats:
        cur.execute(
            """
            INSERT OR IGNORE INTO categories (name, is_active, created_at)
            VALUES (?, 1, ?)
            """,
            (cat_name.strip(), now),
        )

    # 6. Seed default settings
    default_settings = [
        ("library_name", "Digital Public Library and Book Exchange System"),
        ("loan_period_days", "14"),
        ("max_reservations_per_user", "5"),
        ("exchange_meeting_note", "Oakwood Reading Hall Front Porch or Neighborhood Commons"),
    ]
    for k, v in default_settings:
        cur.execute(
            "INSERT OR IGNORE INTO library_settings (key, value, updated_at) VALUES (?, ?, ?)",
            (k, v, now),
        )

    # 7. Seed default demo user only if no users exist yet
    user_count = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if user_count == 0:
        cur.execute(
            """
            INSERT INTO users (full_name, email, password_hash, neighborhood, role, is_active, created_at)
            VALUES (?, ?, ?, ?, 'user', 1, ?)
            """,
            (
                "Eleanor Vance",
                "reader@library.local",
                generate_password_hash("Library123!"),
                "Oakwood Reading Circle",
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
                INSERT INTO users (full_name, email, password_hash, neighborhood, role, is_active, created_at)
                VALUES (?, ?, ?, 'Main Reading Room', 'librarian', 1, ?)
                """,
                (env_lib_name, env_lib_email, generate_password_hash(env_lib_pass), now),
            )

    # 8. Seed initial books if catalog is empty
    book_count = cur.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    if book_count == 0:
        initial_books = [
            (
                "Pride and Prejudice",
                "Jane Austen",
                "Classics",
                "A witty and enduring novel of manners, family pride, and quiet affection set in Regency-era Hertfordshire.",
                "browse",
                "Available",
                None,
                None,
                None,
                "burgundy",
                "1813",
                "Romance, Regency",
            ),
            (
                "To Kill a Mockingbird",
                "Harper Lee",
                "Classics",
                "Through the eyes of young Scout Finch, a small Southern town confronts conscience, empathy, and moral courage.",
                "browse",
                "Available",
                None,
                None,
                None,
                "forest",
                "1960",
                "Historical Fiction, Drama",
            ),
            (
                "The Great Gatsby",
                "F. Scott Fitzgerald",
                "Classics",
                "A luminous portrait of aspiration, memory, and illusion along the gilded shores of 1920s Long Island.",
                "browse",
                "Available",
                None,
                None,
                None,
                "navy",
                "1925",
                "Historical Fiction, Romance",
            ),
            (
                "Little Women",
                "Louisa May Alcott",
                "Classics",
                "The cherished chronicle of the four March sisters growing up with warmth, ambition, and resilience in New England.",
                "browse",
                "Available",
                None,
                None,
                None,
                "ochre",
                "1868",
                "Young Adult, Family",
            ),
            (
                "Meditations",
                "Marcus Aurelius",
                "Non-Fiction",
                "Private reflections of the Roman emperor on duty, clarity of mind, and living with quiet virtue amidst change.",
                "browse",
                "Available",
                None,
                None,
                None,
                "walnut",
                "180 AD",
                "Philosophy, Self-Help",
            ),
            (
                "A Brief History of Time",
                "Stephen Hawking",
                "Non-Fiction",
                "An accessible voyage from ancient cosmology to black holes, relativity, and the architecture of the universe.",
                "browse",
                "Borrowed / Checked Out",
                "community-borrower",
                "Arthur Pendelton",
                "2026-11-28T10:00:00+00:00",
                "slate",
                "1988",
                "Science, Cosmology",
            ),
            (
                "Jane Eyre",
                "Charlotte Bronte",
                "Romance",
                "An orphaned governess defends her dignity and independence within the shadowed halls of Thornfield Hall.",
                "browse",
                "Available",
                None,
                None,
                None,
                "plum",
                "1847",
                "Classics, Gothic",
            ),
            (
                "The Odyssey",
                "Homer",
                "Adventure",
                "Odysseus's ten-year journey across perilous seas back to Ithaca, told with timeless poetic grandeur.",
                "browse",
                "Available",
                None,
                None,
                None,
                "sienna",
                "8th C. BC",
                "Classics, Mythology",
            ),
            (
                "Walden",
                "Henry David Thoreau",
                "Memoir",
                "A contemplative account of simple living, woodland seasons, and self-reliance beside Walden Pond.",
                "browse",
                "Available",
                None,
                None,
                None,
                "sage",
                "1854",
                "Non-Fiction, Nature",
            ),
            (
                "The Secret Garden",
                "Frances Hodgson Burnett",
                "Young Adult",
                "A neglected walled garden on the Yorkshire moors awakens friendship, renewal, and quiet wonder.",
                "browse",
                "Available",
                None,
                None,
                None,
                "teal",
                "1911",
                "Classics, Healing",
            ),
            (
                "1984",
                "George Orwell",
                "Dystopian",
                "Winston Smith struggles to preserve memory and independent thought beneath the watchful gaze of Oceania.",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "charcoal",
                "1949",
                "Classics, Science Fiction",
            ),
            (
                "The Hobbit",
                "J.R.R. Tolkien",
                "Fantasy",
                "Bilbo Baggins leaves his comfortable hobbit-hole for an unexpected journey to the Lonely Mountain.",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "forest",
                "1937",
                "Adventure, Classics",
            ),
            (
                "Sapiens",
                "Yuval Noah Harari",
                "Non-Fiction",
                "A sweeping narrative tracing how human storytelling, agriculture, and science reshaped our shared world.",
                "reserve_exchange",
                "Exchanged",
                None,
                None,
                None,
                "ochre",
                "2011",
                "History, Anthropology",
            ),
            (
                "The Alchemist",
                "Paulo Coelho",
                "Magical Realism",
                "An Andalusian shepherd travels across the desert in search of treasure and the wisdom of listening to his heart.",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "sienna",
                "1988",
                "Adventure, Self-Help",
            ),
            (
                "Anne of Green Gables",
                "L.M. Montgomery",
                "Young Adult",
                "An imaginative orphan wins the hearts of Prince Edward Island with her spirit, curiosity, and warmth.",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "sage",
                "1908",
                "Classics, Contemporary",
            ),
            (
                "The Art of Thinking Clearly",
                "Rolf Dobelli",
                "Self-Help",
                "Ninety-nine concise chapters uncovering everyday cognitive biases and practical habits for wiser judgment.",
                "reserve_exchange",
                "Exchange Pending",
                None,
                None,
                None,
                "navy",
                "2013",
                "Non-Fiction, Psychology",
            ),
            (
                "Frankenstein",
                "Mary Shelley",
                "Horror",
                "A cautionary masterpiece about scientific ambition, creation, and the longing for companionship.",
                "reserve_exchange",
                "Available",
                None,
                None,
                None,
                "plum",
                "1818",
                "Classics, Science Fiction",
            ),
            (
                "A Tale of Two Cities",
                "Charles Dickens",
                "Historical Fiction",
                "Love, sacrifice, and upheaval intertwined between London and Paris on the eve of revolution.",
                "reserve_exchange",
                "Borrowed / Checked Out",
                "community-borrower-2",
                "Clara Bennett",
                "2026-12-01T14:30:00+00:00",
                "burgundy",
                "1859",
                "Classics, Drama",
            ),
        ]
        cur.executemany(
            """
            INSERT INTO books (
                title, author, category, description, shelf_section,
                availability, reserved_by, reserved_by_name, reserved_at,
                cover_theme, edition_year, tags
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            initial_books,
        )

    # Ensure existing checked-out books have a corresponding active borrowing record for librarian tracking
    checked_out_books = cur.execute(
        "SELECT id, title, reserved_by_name, reserved_at FROM books WHERE availability = 'Borrowed / Checked Out' AND is_archived = 0"
    ).fetchall()
    for b in checked_out_books:
        has_borrowing = cur.execute(
            "SELECT id FROM borrowings WHERE book_id = ? AND status = 'Checked Out'",
            (b["id"],),
        ).fetchone()
        if not has_borrowing:
            checkout_ts = b["reserved_at"] or now
            cur.execute(
                """
                INSERT INTO borrowings (
                    book_id, borrower_key, borrower_name, status,
                    reserved_at, approved_at, checkout_date, due_date, notes
                )
                VALUES (?, 'seed-borrower', ?, 'Checked Out', ?, ?, ?, ?, 'Existing community loan')
                """,
                (
                    b["id"],
                    b["reserved_by_name"] or "Community Borrower",
                    checkout_ts,
                    checkout_ts,
                    checkout_ts,
                    "2026-12-15T18:00:00+00:00",
                ),
            )

    # 9. Seed initial donations ledger if empty
    donation_count = cur.execute("SELECT COUNT(*) FROM donations").fetchone()[0]
    if donation_count == 0:
        cur.executemany(
            """
            INSERT INTO donations (
                book_title, author, category, book_condition,
                donor_name, contact_info, additional_description, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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
                    now,
                ),
            ],
        )

    # 10. Seed initial exchange board if empty (using +91XXXXXXXXXX placeholder, never fake live phone numbers)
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
                    "Oakwood Reading Hall Front Desk",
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
