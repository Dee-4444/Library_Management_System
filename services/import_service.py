"""CSV and JSON catalogue import tools plus optional external metadata lookup."""

import csv
import io
import json
import os
import urllib.error
import urllib.request

from services.inventory_service import add_book_copies
from utils import COVER_THEMES, log_activity, utc_now_iso, validate_isbn


def fetch_external_metadata_by_isbn(isbn):
    """Optional external metadata lookup via Open Library API.
    Never alters local inventory or availability, and gracefully falls back if disabled or offline.
    """
    enabled = os.environ.get("OPENLIBRARY_API_ENABLED", "false").strip().lower() in ("1", "true", "yes")
    ok, cleaned, err = validate_isbn(isbn)
    if not enabled or not ok or not cleaned:
        return None
    url = f"https://openlibrary.org/api/books?bibkeys=ISBN:{cleaned}&format=json&jscmd=data"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DigitalPublicLibrary/2.0"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        info = payload.get(f"ISBN:{cleaned}")
        if not info:
            return None
        authors = [a.get("name", "") for a in info.get("authors", []) if a.get("name")]
        publishers = [p.get("name", "") for p in info.get("publishers", []) if p.get("name")]
        subjects = [s.get("name", "") for s in info.get("subjects", [])[:6] if s.get("name")]
        return {
            "isbn": cleaned,
            "title": info.get("title", ""),
            "author": ", ".join(authors),
            "publisher": publishers[0] if publishers else "",
            "publication_year": str(info.get("publish_date", "")),
            "tags": ", ".join(subjects),
        }
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def _parse_csv_records(raw_text):
    reader = csv.DictReader(io.StringIO(raw_text))
    if not reader.fieldnames:
        raise ValueError("CSV file is empty or missing header row.")
    return [dict(row) for row in reader]


def _parse_json_records(raw_text):
    data = json.loads(raw_text)
    if isinstance(data, dict) and isinstance(data.get("books"), list):
        data = data["books"]
    if not isinstance(data, list):
        raise ValueError("JSON import must be a list of book objects (or {'books': [...]}).")
    return data


def import_catalogue_records(conn, actor_user, raw_text, fmt="csv", default_library_id=None, copies_per_title=1):
    """Validate and transactionally import book catalogue entries from CSV or JSON.
    Returns a detailed summary dictionary with created, skipped_duplicates, and errors.
    """
    fmt = (fmt or "csv").strip().lower()
    if fmt == "json":
        records = _parse_json_records(raw_text)
    elif fmt == "csv":
        records = _parse_csv_records(raw_text)
    else:
        raise ValueError("Unsupported import format. Choose 'csv' or 'json'.")

    if not default_library_id:
        row = conn.execute("SELECT id FROM libraries WHERE is_active = 1 ORDER BY id ASC LIMIT 1").fetchone()
        default_library_id = row["id"] if row else None

    existing_cats = {
        r["name"].lower(): r["id"]
        for r in conn.execute("SELECT id, name FROM categories").fetchall()
    }
    now = utc_now_iso()
    created = []
    skipped_duplicates = []
    errors = []

    for idx, rec in enumerate(records, start=1):
        if not isinstance(rec, dict):
            errors.append({"row": idx, "error": "Record must be an object."})
            continue

        title = str(rec.get("title") or "").strip()
        author = str(rec.get("author") or "").strip()
        category = str(rec.get("category") or "Non-Fiction").strip() or "Non-Fiction"
        description = str(rec.get("description") or "").strip()
        isbn_raw = str(rec.get("isbn") or "").strip()
        publisher = str(rec.get("publisher") or "").strip()
        pub_year = str(rec.get("publication_year") or rec.get("edition_year") or "").strip()
        language = str(rec.get("language") or "English").strip() or "English"
        tags = str(rec.get("tags") or "").strip()
        genres = str(rec.get("genres") or category).strip()
        subgenres = str(rec.get("subgenres") or "").strip()
        themes = str(rec.get("themes") or "").strip()
        tropes = str(rec.get("tropes") or "").strip()
        settings = str(rec.get("settings") or "").strip()
        traits = str(rec.get("character_traits") or "").strip()
        shelf_section = str(rec.get("shelf_section") or "browse").strip()
        if shelf_section not in ("browse", "reserve_exchange"):
            shelf_section = "browse"

        if len(title) < 2 or len(author) < 2:
            errors.append({"row": idx, "title": title, "error": "Title and author (min 2 chars each) are required."})
            continue

        isbn_ok, clean_isbn, isbn_err = validate_isbn(isbn_raw)
        if not isbn_ok:
            errors.append({"row": idx, "title": title, "error": isbn_err})
            continue

        if not description:
            description = f"{title} by {author} ({category})."

        # Duplicate detection by ISBN or normalized title + author
        dup = None
        if clean_isbn:
            dup = conn.execute(
                "SELECT id, title FROM books WHERE isbn = ? AND isbn != ''",
                (clean_isbn,),
            ).fetchone()
        if not dup:
            dup = conn.execute(
                "SELECT id, title FROM books WHERE LOWER(title) = LOWER(?) AND LOWER(author) = LOWER(?)",
                (title, author),
            ).fetchone()
        if dup:
            skipped_duplicates.append({"row": idx, "title": title, "existing_id": dup["id"]})
            continue

        cat_id = existing_cats.get(category.lower())
        if not cat_id:
            cur_c = conn.cursor()
            cur_c.execute(
                "INSERT INTO categories (name, description, is_active, created_at) VALUES (?, '', 1, ?)",
                (category, now),
            )
            cat_id = cur_c.lastrowid
            existing_cats[category.lower()] = cat_id

        theme = COVER_THEMES[(idx + len(created)) % len(COVER_THEMES)]
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO books (
                isbn, title, author, category, category_id, description,
                publisher, publication_year, language, shelf_section, availability,
                cover_theme, edition_year, tags, is_archived, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Available', ?, ?, ?, 0, ?, ?)
            """,
            (
                clean_isbn,
                title,
                author,
                category,
                cat_id,
                description,
                publisher,
                pub_year,
                language,
                shelf_section,
                theme,
                pub_year,
                tags,
                now,
                now,
            ),
        )
        book_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO book_metadata (
                book_id, genres, subgenres, themes, tropes, settings, character_traits, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (book_id, genres, subgenres, themes, tropes, settings, traits, now),
        )

        lib_id = rec.get("library_id") or default_library_id
        try:
            qty = max(1, min(int(rec.get("copies") or copies_per_title or 1), 20))
        except (TypeError, ValueError):
            qty = 1

        if lib_id:
            add_book_copies(conn, actor_user, book_id, int(lib_id), quantity=qty, condition="Good", copy_status="Available")

        created.append({"row": idx, "book_id": book_id, "title": title, "isbn": clean_isbn})

    log_activity(
        conn,
        actor_user,
        "import_catalogue",
        "book",
        None,
        f"Imported {len(created)} books ({len(skipped_duplicates)} duplicates skipped, {len(errors)} errors)",
    )
    return {
        "total_rows": len(records),
        "created_count": len(created),
        "skipped_count": len(skipped_duplicates),
        "error_count": len(errors),
        "created": created,
        "skipped_duplicates": skipped_duplicates,
        "errors": errors,
    }
