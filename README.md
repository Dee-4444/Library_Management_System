# Digital Public Library and Book Exchange System

A traditional, vintage-themed community library and peer-to-peer book exchange web application built with **Python (Flask)**, **SQLite**, **HTML/Jinja2**, **CSS**, and **JavaScript**.

## Key Features

- **Vintage Library Design**: Traditional mahogany header and footer, custom book illustration logo, warm parchment/cream reading room surfaces, wooden bookshelves, and classic serif typography.
- **Availability Statuses & Filtering**: Filter books by `All Books`, `Available`, `Reserved`, `Borrowed / Checked Out`, `Exchange Pending`, and `Exchanged`.
- **20+ Book Categories & Tags**: Expanded genre support (*Horror*, *Romance*, *Fantasy*, *Science Fiction*, *Mystery*, *Thriller*, *Historical Fiction*, *Contemporary*, *Young Adult*, *Paranormal*, *Dystopian*, *Memoir*, *Biography*, *Self-Help*, *Classics*, *Adventure*, *Cozy Mystery*, *Dark Romance*, *Magical Realism*, *Non-Fiction*, plus legacy community categories) and multi-tag support.
- **Complete Book Exchange Workflow & Private Messaging**:
  - Post exchange offers with optional cover image upload, preferred location, and strict `+91XXXXXXXXXX` Indian mobile validation.
  - Browse active exchange listings without exposing private phone numbers publicly.
  - Send exchange requests, accept/decline competing requests, chat privately with the other reader, unlock contact phone numbers only after acceptance, and complete swaps with dual confirmation.
- **Separate Librarian Portal (`/librarian/*`)**:
  - Role-protected staff portal with separate authentication (`/librarian/login`).
  - Dashboard statistics, catalog add/edit/archive/safe-delete, reservation approval, book checkouts & returns with due dates/overdue detection, exchange moderation, user management, reports, and category/policy settings.
- **Extended Reader Account (`/account`)**: Profile management, notifications, reservations, borrowed books, exchange offers, incoming/outgoing exchange requests, private conversations, completed swaps, and donations.

## Demo Reader Credentials

- **Email:** `reader@library.local`
- **Password:** `Library123!`

## Creating the First Librarian Account

No librarian credentials are hardcoded in the source code. To create your first librarian account safely, choose either method:

1. **Interactive CLI (Recommended):**
   ```powershell
   python create_librarian.py
   ```
2. **One-Time Web Setup:** Start the app and visit `http://127.0.0.1:5000/librarian/setup` (automatically locks down as soon as the first librarian account is created).

## Running in Visual Studio Code

1. Open the project folder in VS Code and open the integrated terminal (`Ctrl + ~`).
2. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
3. Start the Flask development server:
   ```powershell
   python app.py
   ```
4. Open `http://127.0.0.1:5000` in your browser (or `http://127.0.0.1:5000/librarian/login` for the Librarian Portal).

## Running Automated Tests

```powershell
python -m unittest discover -s tests -v
```
