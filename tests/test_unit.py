"""Unit tests for query normalization, parsing, fuzzy search, ranking, semantic fallback, ISBN, dates, permissions, and inventory."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from database import get_db_connection, init_db, recompute_book_availability
from search.fuzzy_search import compute_fuzzy_scores
from search.normalizer import normalize_isbn, normalize_text, tokenize
from search.query_parser import parse_query
from search.ranking import score_book
from search.semantic_search import compute_semantic_similarities, reset_semantic_cache
from services.inventory_service import add_book_copies, get_book_branch_availability
from utils import librarian_can_access_branch, parse_iso_date, validate_indian_phone, validate_isbn


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        init_db(self.db_path)

    def tearDown(self):
        os.close(self.db_fd)
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_normalization_and_isbn_extraction(self):
        self.assertEqual(normalize_text("Slow-Burn: Enemies-to-Lovers!"), "slow burn enemies to lovers")
        self.assertEqual(normalize_text("Café & Déjà Vu"), "cafe deja vu")
        tokens = tokenize("Books about artificial intelligence without romance", remove_stopwords=True)
        self.assertIn("artificial", tokens)
        self.assertIn("intelligence", tokens)
        self.assertIn("without", tokens)  # negation preserved
        self.assertNotIn("books", tokens)

        self.assertEqual(normalize_isbn("978-0-547-92822-7"), "9780547928227")
        self.assertEqual(normalize_isbn("0-306-40615-2"), "0306406152")

    def test_isbn_validation_checksums(self):
        ok13, clean13, _ = validate_isbn("978-0-547-92822-7")
        self.assertTrue(ok13)
        self.assertEqual(clean13, "9780547928227")

        ok10, clean10, _ = validate_isbn("0-306-40615-2")
        self.assertTrue(ok10)
        self.assertEqual(clean10, "0306406152")

        bad13, _, err13 = validate_isbn("978-0-547-92822-0")
        self.assertFalse(bad13)
        self.assertIn("checksum", err13.lower())

        bad_len, _, _ = validate_isbn("12345")
        self.assertFalse(bad_len)

        empty_ok, empty_val, _ = validate_isbn("")
        self.assertTrue(empty_ok)
        self.assertEqual(empty_val, "")

    def test_indian_phone_validation(self):
        ok, val = validate_indian_phone("+919876543210")
        self.assertTrue(ok)
        self.assertEqual(val, "+919876543210")
        self.assertFalse(validate_indian_phone("+910000000000")[0])
        self.assertFalse(validate_indian_phone("9876543210")[0])

    def test_query_parser_intents_and_exclusions(self):
        parsed = parse_query("Mystery novels without romance.")
        self.assertIn("mystery", parsed["genres"])
        self.assertIn("romance", parsed["exclusions"])

        parsed2 = parse_query("Dark fantasy with political intrigue and betrayal.")
        self.assertIn("dark fantasy", parsed2["genres"])
        self.assertIn("political intrigue", parsed2["themes"])
        self.assertIn("betrayal", parsed2["themes"])

        parsed3 = parse_query("Books similar to Harry Potter but darker.")
        self.assertTrue(any("harry potter" in r for r in parsed3["reference_titles"]))
        self.assertIn("darker", parsed3["modifiers"])
        self.assertIn("dark fantasy", parsed3["genres"])

    def test_fuzzy_matching_and_ranking(self):
        hobbit = {
            "id": 12,
            "title": "The Hobbit",
            "author": "J.R.R. Tolkien",
            "category": "Fantasy",
            "tags": "Adventure, Classics, Dragons",
            "description": "Bilbo Baggins leaves his comfortable hobbit-hole.",
            "genres": "Fantasy, Adventure",
            "themes": "courage, quest",
            "tropes": "reluctant hero",
            "settings": "middle-earth",
            "character_traits": "reluctant hobbit hero",
        }
        parsed = parse_query("the hobit")
        fuzzy = compute_fuzzy_scores(parsed, hobbit)
        self.assertGreaterEqual(fuzzy["title_fuzzy"], 0.8)

        rank = score_book(parsed, hobbit)
        self.assertGreater(rank["score"], 20.0)
        self.assertIn("fuzzy_title", rank["matched_attributes"])

    def test_semantic_fallback_when_disabled(self):
        reset_semantic_cache()
        conn = get_db_connection(self.db_path)
        books = [dict(r) for r in conn.execute("SELECT * FROM books LIMIT 5").fetchall()]
        scores, active = compute_semantic_similarities(conn, "fantasy adventure", books, mode="false")
        conn.close()
        self.assertFalse(active)
        self.assertEqual(scores, {})

    def test_date_parsing_and_branch_permissions(self):
        dt = parse_iso_date("2026-12-01T10:00:00Z")
        self.assertIsNotNone(dt)
        self.assertEqual(dt.tzinfo, timezone.utc)
        self.assertIsNone(parse_iso_date("not-a-date"))

        conn = get_db_connection(self.db_path)
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO users (full_name, email, password_hash, role, is_active, is_super_admin, created_at) VALUES (?, ?, ?, 'librarian', 1, 0, ?)",
            ("Branch Staff", "branch1@lib.local", "hash", now),
        )
        staff_id = cur.lastrowid
        cur.execute(
            "INSERT INTO librarian_branches (user_id, library_id, is_primary, assigned_at) VALUES (?, 1, 1, ?)",
            (staff_id, now),
        )
        conn.commit()
        staff_user = dict(conn.execute("SELECT * FROM users WHERE id = ?", (staff_id,)).fetchone())
        self.assertTrue(librarian_can_access_branch(conn, staff_user, 1))
        self.assertFalse(librarian_can_access_branch(conn, staff_user, 2))
        conn.close()

    def test_inventory_calculations(self):
        conn = get_db_connection(self.db_path)
        hobbit = conn.execute("SELECT id FROM books WHERE title = 'The Hobbit'").fetchone()
        branches = get_book_branch_availability(conn, hobbit["id"])
        by_id = {b["library_id"]: b for b in branches}
        self.assertEqual(by_id[1]["total_copies"], 4)
        self.assertEqual(by_id[2]["total_copies"], 2)
        self.assertEqual(by_id[3]["total_copies"], 0)

        super_admin = {"id": None, "full_name": "Admin", "role": "librarian", "is_super_admin": 1}
        add_book_copies(conn, super_admin, hobbit["id"], 3, quantity=1)
        recompute_book_availability(conn, hobbit["id"])
        conn.commit()
        branches_after = {b["library_id"]: b for b in get_book_branch_availability(conn, hobbit["id"])}
        self.assertEqual(branches_after[3]["total_copies"], 1)
        conn.close()


if __name__ == "__main__":
    unittest.main()
