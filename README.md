# Digital Public Library and Book Exchange System

A full-stack, multi-library management, borrowing, community donation, peer-to-peer book exchange, and intelligent book discovery web application built with **Python (Flask)**, **SQLite**, **Jinja2**, **CSS**, **Vanilla JavaScript**, **RapidFuzz**, and **Sentence Transformers**.

---

## 1. Project Overview

The **Digital Public Library and Book Exchange System** combines a vintage reading-room interface with a complete library operations platform:
- Readers browse and search titles across multiple participating branches, reserve physical copies at specific branches, track due dates and renewals, receive persistent notifications, donate books, and swap books privately with neighbors.
- Librarians operate a role-protected portal (`/librarian/*`) scoped to their assigned library branches, managing catalog metadata, physical copy inventory, CSV/JSON imports, reservations, checkouts, returns, renewals, exchange moderation, reader accounts, library policies, and downloadable CSV reports.

---

## 2. Technology Stack

- **Backend**: Python 3.10+, Flask 3.x, Werkzeug, Waitress / Gunicorn
- **Database**: SQLite 3 (WAL mode, foreign keys, transactional locking via `BEGIN IMMEDIATE`)
- **Search & IR**: RapidFuzz (`rapidfuzz`), custom NLP Query Parser + Synonym/Exclusion engine, Sentence Transformers (`sentence-transformers`) with persistent SQLite vector cache (`book_embeddings`)
- **Frontend**: HTML5, Jinja2 templates, custom vintage CSS, Vanilla JavaScript
- **Image Processing**: Pillow (`PIL`) for upload verification

---

## 3. Architecture

```mermaid
flowchart TD
    UI[Vintage Web UI: Public, Reader Account, Librarian Portal] --> Flask[Flask App Factory & Librarian Blueprint]
    Flask --> Auth[Security Layer: CSRF, PBKDF2 Passwords, Rate Limiter, Branch RBAC]
    Flask --> Search[Intelligent Search Package: Normalizer, NLP Parser, RapidFuzz, Sentence Transformers, Ranking]
    Flask --> Services[Domain Services: Borrowing Engine, Multi-Library Inventory, Bulk CSV/JSON Import]
    Search --> DB[(SQLite: books, book_metadata, book_embeddings, book_copies, libraries)]
    Services --> DB
    Flask --> Uploads[(Persistent Uploads: static/uploads)]
```

---

## 4. Features

- **Multi-Library Branch & Physical Copy Inventory**: Independent copy tracking (`book_copies`) across multiple branches (`libraries`), branch-by-branch availability tables, and preferred reader branches.
- **Intelligent Book Discovery (`GET /api/search`)**:
  - Conventional search (exact/partial title, author, ISBN-10/13, category, language, branch, tags).
  - Fuzzy search via **RapidFuzz** handling typos (e.g., `"the hobit"`, `"Agatha cristie mystery"`, `"Harry potter philospher stone"`).
  - Natural-language conversational query parser with genre/theme/trope/setting/character dictionaries, similarity cues (`"similar to Harry Potter but darker"`), and exclusion handling (`"Mystery novels without romance"`).
  - Semantic vector search via **Sentence Transformers** (`all-MiniLM-L6-v2` configurable) with persistent SQLite embedding reuse (`book_embeddings`) and automatic non-semantic fallback when disabled or offline.
- **Reservation & Borrowing Lifecycle**: `Available -> Reserved -> Approved / Checked Out -> Returned`, automatic reservation expiry, configurable loan duration, max active loans/holds, renewals, overdue detection, and persistent user notifications.
- **Peer-to-Peer Book Exchange & Donations**: Offer posting, cover image upload, strict `+91XXXXXXXXXX` Indian mobile validation, private pre-acceptance messaging, post-acceptance contact unlock, dual-confirmation completion, and moderation flagging.
- **Librarian Portal & Reporting**: Branch-scoped RBAC, dashboard KPIs, catalog + metadata CRUD, CSV/JSON bulk import with ISBN checksum validation, optional Open Library lookup, date-filtered analytics, and CSV exports.

---

## 5. Directory Structure

```text
Library_Management_System/
├── app.py                     # Flask application factory, public/reader routes & REST APIs
├── librarian_routes.py        # Role- & branch-protected Librarian Portal blueprint
├── database.py                # SQLite schema, safe non-destructive migrations & sample seed data
├── utils.py                   # Validation (ISBN, +91 phone), CSRF, rate limiter, branch RBAC, uploads
├── create_librarian.py        # Safe CLI tool to create head or branch-scoped librarians
├── wsgi.py                    # Production WSGI entry point (Waitress / Gunicorn)
├── search/
│   ├── normalizer.py          # Text cleaning, accent stripping, tokenization, ISBN extraction
│   ├── synonyms.py            # Genre, theme, trope, setting, and character synonym dictionaries
│   ├── query_parser.py        # Conversational query, exclusion, and similarity parser
│   ├── fuzzy_search.py        # RapidFuzz typo-tolerant scoring
│   ├── semantic_search.py     # Sentence Transformers + SQLite embedding persistence + fallback
│   ├── ranking.py             # Weighted multi-signal scoring + match explanations
│   └── search_service.py      # Filter orchestration, pagination, and search API service
├── services/
│   ├── inventory_service.py   # Branch CRUD, copy tracking, accession generation, branch auth
│   ├── borrowing_service.py   # Transactional reserve, cancel, checkout, renew, return, expiry
│   └── import_service.py      # CSV/JSON bulk importer + optional Open Library metadata lookup
├── templates/                 # Public, reader account, and librarian Jinja2 templates
├── static/                    # CSS, JS components, images, and uploaded covers
├── tests/                     # Unit, integration, search, security, and 15-step E2E tests
├── .env.example               # Environment configuration template
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```

---

## 6. Installation

1. **Clone the repository and enter the directory**:
   ```bash
   git clone https://github.com/Dee-4444/Library_Management_System.git
   cd Library_Management_System
   ```

2. **Create and activate a virtual environment**:
   ```bash
   python -m venv venv
   ```
   - **Windows (PowerShell/CMD)**: `venv\Scripts\activate`
   - **Linux/macOS**: `source venv/bin/activate`

3. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment variables**:
   Copy `.env.example` to `.env`, generate a key with
   `python -c "import secrets; print(secrets.token_hex(32))"`, and replace the
   `SECRET_KEY` placeholder with the generated value. Production startup requires
   `APP_ENV=production` and a configured `SECRET_KEY`.

---

## 7. Environment Variables

| Variable | Default | Description |
|---|---|---|
| `APP_ENV` | `development` | Set to `production` to require a configured session signing secret |
| `SECRET_KEY` | unset | Flask session signing secret; required in production |
| `DATABASE_PATH` | `library.db` | Path to the SQLite database file |
| `FLASK_DEBUG` | `false` | Enable Flask debug reloader (`true`/`false`) |
| `SESSION_COOKIE_SECURE` | `false` | Set `true` behind HTTPS in production |
| `SEMANTIC_SEARCH_ENABLED` | `auto` | `auto`, `true`, or `false` |
| `SEMANTIC_MODEL_NAME` | `all-MiniLM-L6-v2` | Sentence Transformers model name |
| `SEMANTIC_LOCAL_FILES_ONLY` | `false` | Force offline model cache only |
| `OPENLIBRARY_API_ENABLED` | `false` | Enable optional Open Library ISBN metadata lookup |
| `LIBRARIAN_EMAIL` / `LIBRARIAN_PASSWORD` | unset | Optional automated first head-librarian bootstrap |

---

## 8. Database Initialization & Migrations

The database initializes and applies safe non-destructive schema migrations automatically on app startup (`init_db()`), or manually via:

```bash
python -c "from database import init_db; init_db()"
```

Existing v1 book records are preserved and automatically migrated into branch-specific `book_copies` rows, including clearly labelled `[Sample Branch]` local test branches (`Oakwood Community Reading Hall`, `Riverbend Neighborhood Annex`, and `Maple Street Study Room`).

---

## 9. Librarian Account Creation

No librarian passwords are ever hardcoded in source code. Create your first head librarian using either method:

1. **CLI Utility (Recommended)**:
   ```bash
   python create_librarian.py
   ```
   The CLI and web app load the same `.env` configuration and use `DATABASE_PATH`
   consistently. Running the CLI for an existing email updates that account rather than
   creating a duplicate.
   To create a branch-scoped librarian via CLI:
   ```bash
   python create_librarian.py --name "Branch Staff" --email "staff@library.local" --branch-id 1
   ```
   To reset the password for an existing librarian without changing other account data:
   ```bash
   python create_librarian.py --reset-password
   ```
   The command prompts for the email, then prompts twice for the new password without echoing it.
2. **One-Time Web Setup**: Visit `http://127.0.0.1:5000/librarian/setup` (locks automatically once any librarian exists).

---

## 10. Running the Application

- **Development**:
  ```bash
  python app.py
  ```
- **Production (Windows / Cross-platform via Waitress)**:
  ```bash
  python wsgi.py
  ```
- **Production (Linux via Gunicorn)**:
  ```bash
  gunicorn --bind 0.0.0.0:8000 --workers 2 --threads 4 wsgi:app
  ```

---

## 11. Running Tests

Run the full automated unit, integration, search, security, and end-to-end test suite:

```bash
python -m unittest discover -s tests -v
```

---

## 12. Search Architecture

1. **Normalization (`search/normalizer.py`)**: Lowercases, strips accents, normalizes punctuation/ISBNs, preserves negation markers.
2. **NLP Query Parser (`search/query_parser.py`)**: Maps conversational phrases to canonical genres, themes, tropes, settings, character traits, reference titles (`"similar to ..."`), and exclusions (`"without ..."`).
3. **Fuzzy Engine (`search/fuzzy_search.py`)**: Uses RapidFuzz (`WRatio`, `token_set_ratio`, `partial_ratio`) with thresholds tuned to avoid distorting proper nouns.
4. **Semantic Engine (`search/semantic_search.py`)**: Lazy-loads the configured `SentenceTransformer` model, caches book embeddings in SQLite `book_embeddings`, and gracefully falls back to non-semantic ranking if unavailable.
5. **Weighted Ranker (`search/ranking.py`)**: Combines all signals with exclusion penalties and emits `relevance_score`, `matched_attributes`, and `match_explanation`.

---

## 13. Database Relationships

- `libraries` 1—N `book_copies` N—1 `books` 1—1 `book_metadata` & `book_embeddings`
- `users` 1—N `librarian_branches` N—1 `libraries`
- `users` 1—N `reservations` N—1 `book_copies`
- `users` 1—N `borrowings` N—1 `book_copies` (linked to `libraries` and optional `reservations`)
- `users` 1—N `notifications`, `donations`, `exchanges` 1—N `exchange_requests` 1—N `exchange_messages`

---

## 14. Multi-Library Functionality

- Public directory at `/libraries` and branch pages at `/libraries/<id>`.
- Book details at `/books/<id>` show independent per-branch copy counts and allow reserving at a specific branch.
- Readers can choose a `preferred_library_id` in `/account` and filter `/books` by branch.
- Head librarians (`is_super_admin = 1`) manage branches and assign branch-scoped librarians at `/librarian/libraries`; branch librarians receive `403 Forbidden` if attempting to alter another branch's inventory, reservations, or loans.

---

## 15. API Endpoints

### `GET /api/search`
Query parameters: `q`, `category`, `genre`, `author`, `language`, `availability`, `library_id`, `themes`, `tags`, `semantic` (`auto`|`true`|`false`), `page`, `per_page`.

Example request:
```http
GET /api/search?q=Dark%20fantasy%20with%20betrayal&library_id=1&per_page=5
```
Example response:
```json
{
  "query": "Dark fantasy with betrayal",
  "count": 2,
  "page": 1,
  "per_page": 5,
  "total_pages": 1,
  "semantic_active": false,
  "books": [
    {
      "id": 21,
      "title": "The Poppy War",
      "author": "R.F. Kuang",
      "category": "Fantasy",
      "relevance_score": 66.0,
      "matched_attributes": ["genre", "themes"],
      "match_explanation": "genres: fantasy, dark fantasy; themes: betrayal",
      "available_copies": 1,
      "total_copies": 1
    }
  ]
}
```

### `POST /api/books/<book_id>/reserve` (CSRF required)
Request JSON:
```json
{"reader_name": "Eleanor Vance", "library_id": 1}
```
Response (`200 OK`):
```json
{
  "message": "\"The Hobbit\" (LIB1-BK12-C1) has been reserved at [Sample Branch] Oakwood Community Reading Hall for Eleanor Vance.",
  "reservation": {"reservation_id": 1, "library_id": 1, "accession_number": "LIB1-BK12-C1"}
}
```

### Additional Endpoints
- `GET /api/books`, `GET /api/books/<id>`, `POST /api/books/<id>/cancel`, `POST /api/reservations/<id>/cancel`
- `POST /api/borrowings/<id>/renew`
- `GET /api/libraries`, `GET /api/libraries/<id>`
- `GET/POST /api/donations`, `GET/POST /api/exchanges`, `POST /api/exchanges/<id>/request`, `POST /api/exchanges/<id>/cancel`, `POST /api/exchanges/<id>/report`
- `POST /api/exchange-requests/<id>/accept|decline|cancel|complete`, `GET/POST /api/exchange-requests/<id>/messages`
- `POST /api/auth/signup|login|logout`, `GET /api/auth/me`, `POST /api/account/profile`, `POST /api/notifications/read`, `POST /api/contact`

---

## 16. Deployment & Known Limitations

- **Docker**: Run `docker compose up --build -d` (persists SQLite DB in `library_data` volume and uploaded covers in `library_uploads` volume).
- **Backups**: Use SQLite online backup (`sqlite3 library.db ".backup 'library_backup.db'"`) before upgrades.
- **SQLite Concurrency & Scaling Limitations**: SQLite with WAL mode and `BEGIN IMMEDIATE` safely handles single-instance multi-threaded workloads (Waitress/Gunicorn single-worker or low-concurrency multi-thread setups). For multi-node horizontal scaling or heavy concurrent writes across multiple servers, migrate the persistence layer to PostgreSQL.
- **Semantic Search in Offline Environments**: When `sentence-transformers` cannot download `all-MiniLM-L6-v2` from HuggingFace (e.g., offline networks), semantic similarity automatically disables and falls back to the NLP metadata + RapidFuzz search pipeline.
