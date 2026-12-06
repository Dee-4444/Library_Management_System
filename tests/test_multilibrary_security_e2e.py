"""Security, branch-authorization, multi-library borrowing lifecycle, reporting, and end-to-end tests."""

import io
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app import create_app
from database import get_db_connection
from utils import rate_limiter

TEST_SECRET_KEY = "test-only-secret-key"


class MultiLibrarySecurityE2ETestCase(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.environ["SEMANTIC_SEARCH_ENABLED"] = "false"
        rate_limiter.reset()
        self.app = create_app(
            {"TESTING": True, "DATABASE": self.db_path, "SECRET_KEY": TEST_SECRET_KEY}
        )
        self.client = self.app.test_client()

    def tearDown(self):
        os.environ.pop("SEMANTIC_SEARCH_ENABLED", None)
        rate_limiter.reset()
        os.close(self.db_fd)
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def _get_csrf(self, client, path="/"):
        html = client.get(path).get_data(as_text=True)
        match = re.search(r'<meta name="csrf-token" content="([^"]+)">', html)
        self.assertIsNotNone(match, f"Missing CSRF token on {path}")
        return match.group(1)

    def _post_json(self, client, url, payload):
        token = self._get_csrf(client)
        return client.post(url, json=payload, headers={"X-CSRFToken": token})

    def _post_form(self, client, url, data, path="/"):
        token = self._get_csrf(client, path)
        body = dict(data)
        body["csrf_token"] = token
        return client.post(url, data=body)

    def _setup_head_librarian(self):
        lib = self.app.test_client()
        self._post_form(
            lib,
            "/librarian/setup",
            {
                "full_name": "Head Librarian",
                "email": "head@library.local",
                "password": "HeadLibPassword1!",
                "confirm_password": "HeadLibPassword1!",
            },
            path="/librarian/setup",
        )
        return lib

    def test_multi_branch_independent_copy_availability(self):
        # The Hobbit has 4 copies at Branch 1 and 2 copies at Branch 2
        conn = get_db_connection(self.db_path)
        hobbit_id = conn.execute("SELECT id FROM books WHERE title = 'The Hobbit'").fetchone()["id"]
        conn.close()

        r1 = self.app.test_client()
        r2 = self.app.test_client()
        self._post_json(r1, "/api/auth/signup", {"full_name": "Reader One", "email": "r1@example.org", "password": "Password123"})
        self._post_json(r2, "/api/auth/signup", {"full_name": "Reader Two", "email": "r2@example.org", "password": "Password123"})

        # Reader 1 reserves at Branch 1
        res1 = self._post_json(r1, f"/api/books/{hobbit_id}/reserve", {"reader_name": "Reader One", "library_id": 1})
        self.assertEqual(res1.status_code, 200)

        # Branch 1 now has 3 available; Branch 2 STILL has 2 available!
        book_data = self.client.get(f"/api/books/{hobbit_id}").get_json()["book"]
        by_branch = {b["library_id"]: b for b in book_data["branch_availability"]}
        self.assertEqual(by_branch[1]["available_copies"], 3)
        self.assertEqual(by_branch[1]["reserved_copies"], 1)
        self.assertEqual(by_branch[2]["available_copies"], 2)

        # Reader 2 can still reserve at Branch 2
        res2 = self._post_json(r2, f"/api/books/{hobbit_id}/reserve", {"reader_name": "Reader Two", "library_id": 2})
        self.assertEqual(res2.status_code, 200)

        # Cross-user cancellation blocked
        res1_id = res1.get_json()["reservation"]["reservation_id"]
        bad_cancel = self._post_json(r2, f"/api/reservations/{res1_id}/cancel", {})
        self.assertEqual(bad_cancel.status_code, 403)

    def test_branch_level_librarian_authorization_and_security(self):
        head = self._setup_head_librarian()

        # Head librarian creates a branch-scoped librarian assigned ONLY to Branch 1
        resp = self._post_form(
            head,
            "/librarian/libraries",
            {
                "action": "create_branch_librarian",
                "full_name": "Branch One Staff",
                "email": "b1staff@library.local",
                "password": "BranchPassword1!",
                "library_id": "1",
            },
            path="/librarian/libraries",
        )
        self.assertIn(resp.status_code, (200, 302))

        b1_client = self.app.test_client()
        self._post_form(
            b1_client,
            "/librarian/login",
            {"email": "b1staff@library.local", "password": "BranchPassword1!"},
            path="/librarian/login",
        )

        # Branch librarian cannot access super-admin library management
        self.assertEqual(b1_client.get("/librarian/libraries").status_code, 403)

        # Branch librarian CAN add copies to Branch 1, CANNOT add copies to Branch 2
        ok_inv = self._post_form(
            b1_client,
            "/librarian/inventory",
            {"action": "add_copies", "book_id": "1", "library_id": "1", "quantity": "1", "condition": "Good"},
            path="/librarian/inventory",
        )
        self.assertIn(ok_inv.status_code, (200, 302))

        forbidden_inv = self._post_form(
            b1_client,
            "/librarian/inventory",
            {"action": "add_copies", "book_id": "1", "library_id": "2", "quantity": "1", "condition": "Good"},
            path="/librarian/inventory",
        )
        self.assertEqual(forbidden_inv.status_code, 403)

    def test_invalid_upload_and_rate_limiting(self):
        # Invalid image upload on exchange offer
        u = self.app.test_client()
        self._post_json(u, "/api/auth/signup", {"full_name": "Uploader", "email": "up@example.org", "password": "Password123"})
        token = self._get_csrf(u, "/exchange")
        bad_upload = u.post(
            "/api/exchanges",
            data={
                "csrf_token": token,
                "offered_title": "Test Book",
                "author": "Author Name",
                "category": "Classics",
                "book_condition": "Good",
                "description": "A valid length description.",
                "desired_book": "Another Book",
                "preferred_location": "Main Desk",
                "contact_phone": "+919876543210",
                "cover_image": (io.BytesIO(b"not an image"), "fake.jpg"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_upload.status_code, 400)

        # Rate limiting check when enabled in tests
        rl_app = create_app(
            {
                "TESTING": True,
                "DATABASE": self.db_path,
                "SECRET_KEY": TEST_SECRET_KEY,
                "RATE_LIMIT_IN_TESTS": True,
            }
        )
        rl_client = rl_app.test_client()
        rate_limiter.reset()
        for _ in range(20):
            self._post_json(rl_client, "/api/auth/login", {"email": "nobody@example.org", "password": "wrong"})
        blocked = self._post_json(rl_client, "/api/auth/login", {"email": "nobody@example.org", "password": "wrong"})
        self.assertEqual(blocked.status_code, 429)

    def test_renewal_overdue_expiry_and_safe_delete(self):
        head = self._setup_head_librarian()
        reader = self.app.test_client()
        self._post_json(reader, "/api/auth/signup", {"full_name": "Borrow Tester", "email": "bt@example.org", "password": "Password123"})

        # Reserve Book 1 and check out
        self._post_json(reader, "/api/books/1/reserve", {"reader_name": "Borrow Tester", "library_id": 1})
        self._post_form(
            head,
            "/librarian/reservations",
            {"action": "approve_checkout", "book_id": "1", "loan_days": "14"},
            path="/librarian/reservations",
        )

        # Cannot delete Book 1 while it has borrowing history
        del_resp = self._post_form(
            head,
            "/librarian/books",
            {"action": "delete", "book_id": "1"},
            path="/librarian/books",
            )
        self.assertIn(del_resp.status_code, (200, 302))
        self.assertEqual(self.client.get("/api/books/1").status_code, 200)

        # Reader renews loan
        conn = get_db_connection(self.db_path)
        br_id = conn.execute("SELECT id FROM borrowings WHERE book_id = 1 AND status = 'Checked Out'").fetchone()["id"]
        conn.close()
        ren = self._post_json(reader, f"/api/borrowings/{br_id}/renew", {})
        self.assertEqual(ren.status_code, 200)
        self.assertEqual(ren.get_json()["renewal_count"], 1)

        # Simulate overdue date and test overdue reminders + CSV export
        conn = get_db_connection(self.db_path)
        past_due = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        conn.execute("UPDATE borrowings SET due_date = ? WHERE id = ?", (past_due, br_id))
        conn.commit()
        conn.close()

        # Overdue self-renewal is blocked
        bad_ren = self._post_json(reader, f"/api/borrowings/{br_id}/renew", {})
        self.assertEqual(bad_ren.status_code, 409)

        # Librarian sends overdue reminders and exports overdue CSV
        self._post_form(head, "/librarian/reservations", {"action": "send_overdue_reminders"}, path="/librarian/reservations")
        csv_resp = head.get("/librarian/reports/export?report=overdue")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("Pride and Prejudice", csv_resp.get_data(as_text=True))

    def test_complete_end_to_end_15_step_workflow(self):
        # 1. Create a librarian
        head = self._setup_head_librarian()

        # 2. Create two new library branches
        for b_name in ("Eastside Sample Branch", "Westside Sample Branch"):
            self._post_form(
                head,
                "/librarian/libraries",
                {
                    "action": "add_library",
                    "name": b_name,
                    "address": "123 Sample Rd",
                    "city": "Sample City",
                    "is_sample": "1",
                },
                path="/librarian/libraries",
            )
        libs = self.client.get("/api/libraries").get_json()["libraries"]
        branch_a = next(l["id"] for l in libs if l["name"] == "Eastside Sample Branch")
        branch_b = next(l["id"] for l in libs if l["name"] == "Westside Sample Branch")

        # 3 & 4. Add a new book and add physical copies at both branches
        self._post_form(
            head,
            "/librarian/books",
            {
                "action": "add",
                "title": "Dune Chronicles Sample",
                "author": "Frank Herbert",
                "category": "Science Fiction",
                "isbn": "9780441172719",
                "description": "Desert planet political intrigue and ecology.",
                "themes": "political intrigue, ecology",
                "initial_library_id": str(branch_a),
                "initial_copies": "2",
            },
            path="/librarian/books",
        )
        found = self.client.get("/api/search?q=Dune Chronicles Sample").get_json()["books"]
        self.assertEqual(len(found), 1)
        book_id = found[0]["id"]

        self._post_form(
            head,
            "/librarian/inventory",
            {"action": "add_copies", "book_id": str(book_id), "library_id": str(branch_b), "quantity": "1", "condition": "Like New"},
            path="/librarian/inventory",
        )

        # 5. Register two readers
        c1 = self.app.test_client()
        c2 = self.app.test_client()
        self._post_json(c1, "/api/auth/signup", {"full_name": "Alice Reader", "email": "alice@e2e.org", "password": "Password123"})
        self._post_json(c2, "/api/auth/signup", {"full_name": "Bob Reader", "email": "bob@e2e.org", "password": "Password123"})

        # 6 & 7. Search and filter by branch
        filtered = self.client.get(f"/api/search?q=9780441172719&library_id={branch_a}").get_json()
        self.assertEqual(filtered["count"], 1)

        # 8. Alice reserves a copy at Branch A
        res = self._post_json(c1, f"/api/books/{book_id}/reserve", {"reader_name": "Alice Reader", "library_id": branch_a})
        self.assertEqual(res.status_code, 200)
        res_id = res.get_json()["reservation"]["reservation_id"]

        # 9 & 10. Librarian approves reservation (checks out copy)
        self._post_form(
            head,
            "/librarian/reservations",
            {"action": "approve_checkout", "reservation_id": str(res_id), "book_id": str(book_id), "loan_days": "14"},
            path="/librarian/reservations",
        )

        # 11. Alice views her borrowing record on /account
        acct_html = c1.get("/account").get_data(as_text=True)
        self.assertIn("Dune Chronicles Sample", acct_html)
        self.assertIn("Eastside Sample Branch", acct_html)

        # 12. Return the book
        conn = get_db_connection(self.db_path)
        borrowing_id = conn.execute(
            "SELECT id FROM borrowings WHERE book_id = ? AND status = 'Checked Out'", (book_id,)
        ).fetchone()["id"]
        conn.close()
        self._post_form(
            head,
            "/librarian/reservations",
            {"action": "mark_returned", "borrowing_id": str(borrowing_id)},
            path="/librarian/reservations",
        )

        # 13. Verify inventory updates
        updated_book = self.client.get(f"/api/books/{book_id}").get_json()["book"]
        by_br = {b["library_id"]: b for b in updated_book["branch_availability"]}
        self.assertEqual(by_br[branch_a]["available_copies"], 2)
        self.assertEqual(by_br[branch_b]["available_copies"], 1)

        # 14. Confirm notifications persisted for Alice
        acct_after = c1.get("/account").get_data(as_text=True)
        self.assertIn("Book Returned", acct_after)

        # 15. Complete an exchange between Alice and Bob
        offer = self._post_json(
            c1,
            "/api/exchanges",
            {
                "offered_title": "The Hobbit",
                "author": "J.R.R. Tolkien",
                "category": "Fantasy",
                "book_condition": "Good",
                "description": "Clean paperback edition.",
                "desired_book": "1984",
                "preferred_location": "Eastside Sample Branch",
                "contact_phone": "+919876543210",
            },
        )
        self.assertEqual(offer.status_code, 201)
        ex_id = offer.get_json()["exchange"]["id"]

        req = self._post_json(
            c2,
            f"/api/exchanges/{ex_id}/request",
            {
                "offered_return_title": "1984",
                "offered_return_author": "George Orwell",
                "offered_return_condition": "Good",
                "requester_phone": "+919123456780",
                "message": "Happy to swap at Eastside branch!",
            },
        )
        req_id = req.get_json()["request_id"]
        self._post_json(c1, f"/api/exchange-requests/{req_id}/accept", {})
        self._post_json(c1, f"/api/exchange-requests/{req_id}/complete", {})
        done = self._post_json(c2, f"/api/exchange-requests/{req_id}/complete", {})
        self.assertEqual(done.get_json()["request"]["status"], "Completed")


if __name__ == "__main__":
    unittest.main()
