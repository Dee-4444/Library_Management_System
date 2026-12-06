"""Integration tests for intelligent search (conventional, fuzzy, NLP, semantic caching) and catalogue imports."""

import os
import re
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from app import create_app
from database import get_db_connection
from search.semantic_search import reset_semantic_cache

TEST_SECRET_KEY = "test-only-secret-key"


class FakeSentenceTransformer:
    """Deterministic lightweight mock embedding model for testing semantic caching & similarity."""

    encode_calls = 0

    def __init__(self, model_name, **kwargs):
        self.model_name = model_name

    def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
        FakeSentenceTransformer.encode_calls += 1
        vecs = []
        for t in texts:
            low = t.lower()
            v = np.array(
                [
                    1.0 if ("artificial intelligence" in low or "consciousness" in low or "android" in low) else 0.1,
                    1.0 if ("fantasy" in low or "magic" in low or "betrayal" in low) else 0.1,
                    1.0 if ("mystery" in low or "detective" in low) else 0.1,
                    1.0 if ("romance" in low or "slow burn" in low) else 0.1,
                ],
                dtype=np.float32,
            )
            norm = np.linalg.norm(v)
            vecs.append(v / norm if norm > 0 else v)
        return np.vstack(vecs)


class SearchAndCatalogueTestCase(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.environ["SEMANTIC_SEARCH_ENABLED"] = "false"
        reset_semantic_cache()
        self.app = create_app(
            {"TESTING": True, "DATABASE": self.db_path, "SECRET_KEY": TEST_SECRET_KEY}
        )
        self.client = self.app.test_client()

    def tearDown(self):
        os.environ.pop("SEMANTIC_SEARCH_ENABLED", None)
        reset_semantic_cache()
        os.close(self.db_fd)
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def _get_csrf(self, client, path="/"):
        html = client.get(path).get_data(as_text=True)
        return re.search(r'<meta name="csrf-token" content="([^"]+)">', html).group(1)

    def test_conventional_and_isbn_search(self):
        # Exact ISBN search
        res = self.client.get("/api/search?q=9780547928227")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertGreaterEqual(data["count"], 1)
        self.assertEqual(data["books"][0]["title"], "The Hobbit")

        # Author + Branch filtering
        res_branch = self.client.get("/api/search?q=Tolkien&library_id=3")
        self.assertEqual(res_branch.get_json()["count"], 0)
        res_branch2 = self.client.get("/api/search?q=Tolkien&library_id=2")
        self.assertEqual(res_branch2.get_json()["count"], 1)

    def test_fuzzy_misspelling_queries(self):
        cases = [
            ("Harry potter philospher stone", "Harry Potter and the Philosopher's Stone"),
            ("Agatha cristie mystery", "And Then There Were None"),
            ("the hobit", "The Hobbit"),
        ]
        for query, expected_title in cases:
            res = self.client.get(f"/api/search?q={query}")
            self.assertEqual(res.status_code, 200)
            titles = [b["title"] for b in res.get_json()["books"]]
            self.assertIn(expected_title, titles, f"Expected '{expected_title}' for fuzzy query '{query}', got {titles}")

    def test_natural_language_discovery_queries(self):
        nl_cases = [
            ("Fantasy books with morally grey female protagonists.", ["The Poppy War", "The Cruel Prince", "The Scholomance: A Deadly Education"]),
            ("Apocalyptic fiction with comedy and high school settings.", ["Apocalypse High: Surviving Detention"]),
            ("Slow-burn enemies-to-lovers romance.", ["The Love Hypothesis", "Pride and Prejudice", "The Cruel Prince"]),
            ("Mystery novels without romance.", ["And Then There Were None"]),
            ("Books about artificial intelligence and consciousness.", ["Klara and the Sun"]),
            ("Dark fantasy with political intrigue and betrayal.", ["The Poppy War", "The Cruel Prince"]),
            ("Books similar to Harry Potter but darker.", ["The Scholomance: A Deadly Education"]),
        ]
        for query, expected_any in nl_cases:
            res = self.client.get(f"/api/search?q={query}")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            titles = [b["title"] for b in data["books"]]
            self.assertTrue(
                any(t in titles[:5] for t in expected_any),
                f"Expected one of {expected_any} in top results for '{query}', got {titles}",
            )
            # Ensure relevance score and explanation are provided
            self.assertGreater(data["books"][0]["relevance_score"], 0)
            self.assertTrue(data["books"][0]["match_explanation"])

        # Specifically check exclusion ("Mystery novels without romance.") excludes romance books
        excl_titles = [b["title"] for b in self.client.get("/api/search?q=Mystery novels without romance.").get_json()["books"]]
        self.assertNotIn("The Love Hypothesis", excl_titles)
        self.assertNotIn("Pride and Prejudice", excl_titles)

    def test_search_pagination_and_filters(self):
        res = self.client.get("/api/search?per_page=5&page=2")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(len(data["books"]), 5)
        self.assertEqual(data["page"], 2)
        self.assertGreater(data["total_pages"], 1)

    def test_semantic_search_embedding_persistence_and_cache(self):
        os.environ["SEMANTIC_SEARCH_ENABLED"] = "true"
        reset_semantic_cache()
        FakeSentenceTransformer.encode_calls = 0

        with patch("sentence_transformers.SentenceTransformer", FakeSentenceTransformer):
            # First semantic query computes and persists embeddings in book_embeddings
            r1 = self.client.get("/api/search?q=artificial intelligence and consciousness&semantic=true")
            self.assertEqual(r1.status_code, 200)
            d1 = r1.get_json()
            self.assertTrue(d1["semantic_active"])
            self.assertEqual(d1["books"][0]["title"], "Klara and the Sun")
            calls_after_first = FakeSentenceTransformer.encode_calls

            # Second semantic query should reuse stored SQLite embeddings (only 1 encode call for the query itself!)
            r2 = self.client.get("/api/search?q=android sentience&semantic=true")
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(r2.get_json()["semantic_active"])
            self.assertEqual(FakeSentenceTransformer.encode_calls, calls_after_first + 1)

        conn = get_db_connection(self.db_path)
        emb_count = conn.execute("SELECT COUNT(*) FROM book_embeddings").fetchone()[0]
        conn.close()
        self.assertGreaterEqual(emb_count, 18)

    def test_csv_and_json_bulk_catalogue_import(self):
        # Create librarian via setup
        token = self._get_csrf(self.client, "/librarian/setup")
        self.client.post(
            "/librarian/setup",
            data={
                "csrf_token": token,
                "full_name": "Chief Librarian",
                "email": "chief@library.local",
                "password": "StrongLibPassword1",
                "confirm_password": "StrongLibPassword1",
            },
        )

        # CSV import with 1 valid, 1 duplicate (The Hobbit), 1 invalid ISBN
        csv_payload = "\n".join(
            [
                "title,author,category,isbn,description,themes",
                "The Left Hand of Darkness,Ursula K. Le Guin,Science Fiction,9780441478125,Winter diplomacy on Gethen.,political intrigue",
                "The Hobbit,J.R.R. Tolkien,Fantasy,9780547928227,Duplicate book.,quest",
                "Bad ISBN Book,Some Author,Mystery,9780547928220,Invalid checksum.,mystery",
            ]
        )
        token = self._get_csrf(self.client, "/librarian/books/import")
        resp = self.client.post(
            "/librarian/books/import",
            data={
                "csrf_token": token,
                "format": "csv",
                "library_id": "1",
                "copies_per_title": "2",
                "raw_payload": csv_payload,
            },
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Import Summary", html)
        self.assertIn("Invalid ISBN-13 checksum", html)

        # Verify imported book is searchable and has 2 copies at Branch 1
        search_res = self.client.get("/api/search?q=Left Hand of Darkness").get_json()
        self.assertEqual(search_res["count"], 1)
        self.assertEqual(search_res["books"][0]["total_copies"], 2)


if __name__ == "__main__":
    unittest.main()
