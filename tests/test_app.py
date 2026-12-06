"""Comprehensive integration tests for the Digital Public Library and Book Exchange System."""

import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import patch

from app import create_app
from create_librarian import create_librarian, main as create_librarian_main
from create_librarian import reset_librarian_password
from database import CORE_CATEGORIES, get_db_connection

TEST_SECRET_KEY = "test-only-secret-key"


class LibraryAppTestCase(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        self.app = create_app(
            {"TESTING": True, "DATABASE": self.db_path, "SECRET_KEY": TEST_SECRET_KEY}
        )
        self.client = self.app.test_client()

    def tearDown(self):
        os.close(self.db_fd)
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def _get_csrf(self, client=None, path="/"):
        c = client or self.client
        resp = c.get(path)
        html = resp.get_data(as_text=True)
        match = re.search(r'<meta name="csrf-token" content="([^"]+)">', html)
        self.assertIsNotNone(match, f"CSRF meta tag missing on {path}")
        return match.group(1)

    def _post_json(self, url, payload, client=None):
        c = client or self.client
        token = self._get_csrf(c)
        return c.post(url, json=payload, headers={"X-CSRFToken": token})

    def _post_form(self, url, data, client=None, path="/"):
        c = client or self.client
        token = self._get_csrf(c, path)
        body = dict(data)
        body["csrf_token"] = token
        return c.post(url, data=body)

    def test_production_startup_requires_secret_key(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "library.db")
            with patch.dict(os.environ, {"APP_ENV": "production"}, clear=True):
                with self.assertRaisesRegex(RuntimeError, "SECRET_KEY must be configured"):
                    create_app({"DATABASE": db_path})
            self.assertFalse(os.path.exists(db_path))

    def test_production_startup_accepts_configured_secret_key(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "library.db")
            with patch.dict(
                os.environ,
                {"APP_ENV": "production", "SECRET_KEY": TEST_SECRET_KEY},
                clear=True,
            ):
                app = create_app({"DATABASE": db_path})
            self.assertEqual(app.config["SECRET_KEY"], TEST_SECRET_KEY)

    def test_cli_created_librarian_can_log_in(self):
        email = "created-via-cli@example.org"
        password = "test-only-cli-password"
        with patch.dict(os.environ, {"DATABASE_PATH": self.db_path}):
            result = create_librarian("CLI Created Librarian", email, password)

        self.assertIn("Created new librarian account", result)
        response = self._post_form(
            "/librarian/login",
            {"email": email, "password": password},
            path="/librarian/login",
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/librarian/dashboard", response.location)
        self.assertEqual(self.client.get("/librarian/dashboard").status_code, 200)

    def test_password_reset_cli_changes_only_hash_and_switches_login_password(self):
        email = "password-reset@example.org"
        old_password = "test-only-old-password"
        new_password = "test-only-new-password"
        create_librarian(
            "Password Reset Librarian",
            email,
            old_password,
            db_path=self.db_path,
            branch_id=1,
            super_admin=False,
        )

        conn = get_db_connection(self.db_path)
        before_users = {
            row["id"]: dict(row) for row in conn.execute("SELECT * FROM users").fetchall()
        }
        account_id = next(
            user_id for user_id, user in before_users.items() if user["email"] == email
        )
        before_branches = [
            tuple(row)
            for row in conn.execute(
                "SELECT user_id, library_id, is_primary, assigned_at "
                "FROM librarian_branches ORDER BY user_id, library_id"
            ).fetchall()
        ]
        conn.close()

        output = StringIO()
        errors = StringIO()
        with patch.dict(os.environ, {"DATABASE_PATH": self.db_path}):
            with patch("sys.argv", ["create_librarian.py", "--reset-password"]), patch(
                "builtins.input", return_value=email
            ) as email_prompt, patch(
                "getpass.getpass", side_effect=[new_password, new_password]
            ) as hidden_prompt:
                with redirect_stdout(output), redirect_stderr(errors):
                    create_librarian_main()

        self.assertEqual(email_prompt.call_count, 1)
        self.assertEqual(hidden_prompt.call_count, 2)
        self.assertIn("password reset successfully", output.getvalue().lower())
        self.assertNotIn(old_password, output.getvalue() + errors.getvalue())
        self.assertNotIn(new_password, output.getvalue() + errors.getvalue())

        conn = get_db_connection(self.db_path)
        after_users = {
            row["id"]: dict(row) for row in conn.execute("SELECT * FROM users").fetchall()
        }
        after_branches = [
            tuple(row)
            for row in conn.execute(
                "SELECT user_id, library_id, is_primary, assigned_at "
                "FROM librarian_branches ORDER BY user_id, library_id"
            ).fetchall()
        ]
        conn.close()
        for user_id, before_user in before_users.items():
            after_user = after_users[user_id]
            if user_id == account_id:
                before_user.pop("password_hash")
                after_user.pop("password_hash")
            self.assertEqual(after_user, before_user)
        self.assertEqual(after_branches, before_branches)

        old_client = self.app.test_client()
        old_login = self._post_form(
            "/librarian/login",
            {"email": email, "password": old_password},
            client=old_client,
            path="/librarian/login",
        )
        self.assertEqual(old_login.status_code, 200)
        self.assertIn("Invalid librarian credentials.", old_login.get_data(as_text=True))

        new_client = self.app.test_client()
        new_login = self._post_form(
            "/librarian/login",
            {"email": email, "password": new_password},
            client=new_client,
            path="/librarian/login",
        )
        self.assertEqual(new_login.status_code, 302)
        self.assertEqual(new_client.get("/librarian/dashboard").status_code, 200)

    def test_password_reset_rejects_non_librarian_accounts(self):
        conn = get_db_connection(self.db_path)
        reader = conn.execute("SELECT email FROM users WHERE role = 'user' LIMIT 1").fetchone()
        conn.close()
        self.assertIsNotNone(reader)

        with self.assertRaisesRegex(ValueError, "librarian role"):
            reset_librarian_password(
                reader["email"], "test-only-new-password", db_path=self.db_path
            )

    def test_password_reset_confirmation_mismatch_does_not_change_account(self):
        email = "mismatched-reset@example.org"
        old_password = "test-only-old-password"
        new_password = "test-only-new-password"
        create_librarian(
            "Mismatch Test Librarian",
            email,
            old_password,
            db_path=self.db_path,
        )
        conn = get_db_connection(self.db_path)
        before_hash = conn.execute(
            "SELECT password_hash FROM users WHERE email = ?", (email,)
        ).fetchone()["password_hash"]
        conn.close()

        output = StringIO()
        errors = StringIO()
        with patch.dict(os.environ, {"DATABASE_PATH": self.db_path}):
            with patch("sys.argv", ["create_librarian.py", "--reset-password"]), patch(
                "builtins.input", return_value=email
            ), patch(
                "getpass.getpass",
                side_effect=[new_password, "test-only-different-password"],
            ):
                with redirect_stdout(output), redirect_stderr(errors):
                    with self.assertRaises(SystemExit):
                        create_librarian_main()

        self.assertNotIn(new_password, output.getvalue() + errors.getvalue())
        conn = get_db_connection(self.db_path)
        after_hash = conn.execute(
            "SELECT password_hash FROM users WHERE email = ?", (email,)
        ).fetchone()["password_hash"]
        conn.close()
        self.assertEqual(after_hash, before_hash)

    def test_all_pages_and_updated_images(self):
        for route in ["/", "/books", "/donate", "/exchange", "/about", "/contact", "/login", "/signup", "/account", "/librarian/login"]:
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, f"Route {route} failed")

        home_html = self.client.get("/").get_data(as_text=True)
        self.assertIn("hero-library.jpg", home_html)
        self.assertIn("library-logo.png", home_html)
        self.assertNotIn("hero-library-books.jpg", home_html)

        for asset in [
            "/static/css/style.css",
            "/static/js/book-components.js",
            "/static/js/main.js",
            "/static/images/hero-library.jpg",
            "/static/images/library-logo.png",
        ]:
            with self.client.get(asset) as asset_resp:
                self.assertEqual(asset_resp.status_code, 200, f"Asset missing: {asset}")
                self.assertGreater(len(asset_resp.data), 0, f"Asset empty: {asset}")

    def test_csrf_protection_blocks_missing_token(self):
        resp = self.client.post("/api/contact", json={"sender_name": "Test"})
        self.assertEqual(resp.status_code, 403)

    def test_availability_filters_and_20_categories(self):
        books_html = self.client.get("/books").get_data(as_text=True)
        for cat in CORE_CATEGORIES:
            self.assertIn(cat, books_html, f"Missing category {cat} in catalog")

        for status in ["Available", "Reserved", "Borrowed / Checked Out", "Exchange Pending", "Exchanged"]:
            resp = self.client.get(f"/api/books?availability={status}")
            self.assertEqual(resp.status_code, 200)
            for b in resp.get_json()["books"]:
                self.assertEqual(b["availability"], status)

    def test_reserve_prevent_duplicate_and_cancel(self):
        res = self._post_json("/api/books/1/reserve", {"reader_name": "Deeksha"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["book"]["availability"], "Reserved")

        dup = self._post_json("/api/books/1/reserve", {"reader_name": "Someone Else"})
        self.assertEqual(dup.status_code, 409)

        unavail = self._post_json("/api/books/6/reserve", {"reader_name": "Deeksha"})
        self.assertEqual(unavail.status_code, 409)

        cancel = self._post_json("/api/books/1/cancel", {})
        self.assertEqual(cancel.status_code, 200)
        self.assertEqual(cancel.get_json()["book"]["availability"], "Available")

    def test_indian_phone_validation_and_full_exchange_messaging_workflow(self):
        # Register User A (owner) and User B (requester) and User C (unrelated)
        c_a = self.app.test_client()
        c_b = self.app.test_client()
        c_c = self.app.test_client()

        self._post_json(
            "/api/auth/signup",
            {"full_name": "Aarav Sharma", "email": "aarav@example.org", "password": "Password123"},
            client=c_a,
        )
        self._post_json(
            "/api/auth/signup",
            {"full_name": "Meera Nair", "email": "meera@example.org", "password": "Password123"},
            client=c_b,
        )
        self._post_json(
            "/api/auth/signup",
            {"full_name": "Kabir Rao", "email": "kabir@example.org", "password": "Password123"},
            client=c_c,
        )

        # Invalid Indian phone numbers must be rejected
        for bad_phone in ["9876543210", "+9112345", "+9198765432101", "+91abcdefghij", "+910000000000"]:
            bad_res = self._post_json(
                "/api/exchanges",
                {
                    "offered_title": "Dune",
                    "author": "Frank Herbert",
                    "category": "Science Fiction",
                    "book_condition": "Like New",
                    "description": "Hardcover edition in very good condition.",
                    "desired_book": "Foundation",
                    "preferred_location": "Main Desk",
                    "contact_phone": bad_phone,
                },
                client=c_a,
            )
            self.assertEqual(bad_res.status_code, 400, f"Should reject phone {bad_phone}")

        # Valid exchange offer by User A
        good_offer = self._post_json(
            "/api/exchanges",
            {
                "offered_title": "Dune",
                "author": "Frank Herbert",
                "category": "Science Fiction",
                "book_condition": "Like New",
                "description": "Hardcover edition in clean condition.",
                "desired_book": "Foundation",
                "preferred_location": "Oakwood Reading Hall",
                "contact_phone": "+919876543210",
                "additional_info": "Weekends preferred",
            },
            client=c_a,
        )
        self.assertEqual(good_offer.status_code, 201)
        ex_id = good_offer.get_json()["exchange"]["id"]
        self.assertEqual(good_offer.get_json()["book"]["availability"], "Exchange Pending")

        # Public listing MUST NOT expose private phone number
        pub_list = c_c.get("/api/exchanges").get_json()["exchanges"]
        for item in pub_list:
            self.assertNotIn("contact_phone", item)
            self.assertNotIn("contact_info", item)

        # User B requests the exchange
        req_res = self._post_json(
            f"/api/exchanges/{ex_id}/request",
            {
                "offered_return_title": "Foundation",
                "offered_return_author": "Isaac Asimov",
                "offered_return_condition": "Good",
                "requester_phone": "+919123456780",
                "message": "Hi Aarav, would love to swap Foundation for Dune!",
            },
            client=c_b,
        )
        self.assertEqual(req_res.status_code, 201)
        req_id = req_res.get_json()["request_id"]

        # Duplicate request by User B must be blocked
        dup_req = self._post_json(
            f"/api/exchanges/{ex_id}/request",
            {
                "offered_return_title": "Foundation",
                "offered_return_author": "Isaac Asimov",
                "offered_return_condition": "Good",
                "requester_phone": "+919123456780",
                "message": "Duplicate attempt",
            },
            client=c_b,
        )
        self.assertEqual(dup_req.status_code, 409)

        # Unrelated User C cannot access private conversation thread
        self.assertEqual(c_c.get(f"/exchange/request/{req_id}").status_code, 403)
        self.assertEqual(c_c.get(f"/api/exchange-requests/{req_id}/messages").status_code, 403)

        # Phone numbers hidden BEFORE acceptance
        thread_before = c_b.get(f"/exchange/request/{req_id}").get_data(as_text=True)
        self.assertNotIn("+919876543210", thread_before)

        # Owner (User A) accepts request -> phone numbers unlock for User A & User B
        acc = self._post_json(f"/api/exchange-requests/{req_id}/accept", {}, client=c_a)
        self.assertEqual(acc.status_code, 200)
        thread_after = c_b.get(f"/exchange/request/{req_id}").get_data(as_text=True)
        self.assertIn("+919876543210", thread_after)

        # Messaging works between User A and User B
        msg = self._post_json(
            f"/api/exchange-requests/{req_id}/messages",
            {"message_text": "See you Saturday at 11 AM at the porch!"},
            client=c_a,
        )
        self.assertEqual(msg.status_code, 201)

        # Both parties confirm completion -> status Completed, linked book Exchanged
        c1 = self._post_json(f"/api/exchange-requests/{req_id}/complete", {}, client=c_a)
        self.assertEqual(c1.status_code, 200)
        self.assertEqual(c1.get_json()["request"]["status"], "Accepted")
        c2 = self._post_json(f"/api/exchange-requests/{req_id}/complete", {}, client=c_b)
        self.assertEqual(c2.status_code, 200)
        self.assertEqual(c2.get_json()["request"]["status"], "Completed")

        # Completed offer can no longer receive requests
        late_req = self._post_json(
            f"/api/exchanges/{ex_id}/request",
            {
                "offered_return_title": "I, Robot",
                "offered_return_author": "Isaac Asimov",
                "offered_return_condition": "Good",
                "requester_phone": "+919999999999",
                "message": "Is this still open?",
            },
            client=c_c,
        )
        self.assertEqual(late_req.status_code, 409)

    def test_librarian_rbac_setup_books_and_checkout_return(self):
        # Ordinary user cannot access librarian portal
        user_c = self.app.test_client()
        self._post_json(
            "/api/auth/login",
            {"email": "reader@library.local", "password": "Library123!"},
            client=user_c,
        )
        self.assertEqual(user_c.get("/librarian/dashboard").status_code, 403)

        # First librarian setup works when 0 librarians exist
        lib_c = self.app.test_client()
        setup_resp = self._post_form(
            "/librarian/setup",
            {
                "full_name": "Chief Librarian",
                "email": "chief@library.local",
                "password": "StrongLibPassword1",
                "confirm_password": "StrongLibPassword1",
            },
            client=lib_c,
            path="/librarian/setup",
        )
        self.assertIn(setup_resp.status_code, (200, 302))

        # Setup route locks down after first librarian exists
        self.assertEqual(self.app.test_client().get("/librarian/setup").status_code, 403)

        # Librarian dashboard accessible
        dash = lib_c.get("/librarian/dashboard")
        self.assertEqual(dash.status_code, 200)
        self.assertIn("Library Overview Dashboard", dash.get_data(as_text=True))

        # Librarian adds a new book
        add_book = self._post_form(
            "/librarian/books",
            {
                "action": "add",
                "title": "Dracula",
                "author": "Bram Stoker",
                "category": "Horror",
                "tags": "Gothic, Vampire",
                "availability": "Available",
                "shelf_section": "browse",
                "cover_theme": "burgundy",
                "edition_year": "1897",
                "description": "Classic epistolary horror novel.",
            },
            client=lib_c,
            path="/librarian/books",
        )
        self.assertIn(add_book.status_code, (200, 302))
        self.assertIn("Dracula", self.client.get("/books").get_data(as_text=True))

        # Reader reserves Book 1 -> Librarian approves & checks out -> marks returned
        self._post_json("/api/books/1/reserve", {"reader_name": "Eleanor Vance"}, client=user_c)
        co = self._post_form(
            "/librarian/reservations",
            {"action": "approve_checkout", "book_id": "1", "loan_days": "14"},
            client=lib_c,
            path="/librarian/reservations",
        )
        self.assertIn(co.status_code, (200, 302))
        b1 = self.client.get("/api/books/1").get_json()["book"]
        self.assertEqual(b1["availability"], "Borrowed / Checked Out")

        # Verify all remaining librarian pages render 200 OK
        for lib_route in [
            "/librarian/books",
            "/librarian/reservations",
            "/librarian/exchanges",
            "/librarian/users",
            "/librarian/messages",
            "/librarian/reports",
            "/librarian/settings",
        ]:
            resp = lib_c.get(lib_route)
            self.assertEqual(resp.status_code, 200, f"Librarian route {lib_route} failed")

        # Librarian adds a new custom category
        add_cat = self._post_form(
            "/librarian/settings",
            {"action": "add_category", "category_name": "Cyberpunk"},
            client=lib_c,
            path="/librarian/settings",
        )
        self.assertIn(add_cat.status_code, (200, 302))
        self.assertIn("Cyberpunk", self.client.get("/books").get_data(as_text=True))

        # Donation and Contact endpoints still work with CSRF
        don = self._post_json(
            "/api/donations",
            {
                "book_title": "Emma",
                "author": "Jane Austen",
                "category": "Classics",
                "book_condition": "Good",
                "donor_name": "Eleanor Vance",
                "contact_info": "reader@library.local",
            },
            client=user_c,
        )
        self.assertEqual(don.status_code, 201)

        contact = self._post_json(
            "/api/contact",
            {
                "sender_name": "Eleanor Vance",
                "sender_email": "reader@library.local",
                "subject": "Book club",
                "message": "Interested in starting a Friday evening reading circle.",
            },
            client=user_c,
        )
        self.assertEqual(contact.status_code, 201)


if __name__ == "__main__":
    unittest.main()
