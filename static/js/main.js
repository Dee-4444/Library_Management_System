/**
 * Digital Public Library and Book Exchange System
 * Client-side state, shelves, search, reservations, exchange workflow,
 * Indian phone validation (+91XXXXXXXXXX), private messaging, and CSRF handling.
 */
(function (window, document) {
  "use strict";

  const LOCAL_STORAGE_KEY = "library_demo_reservations";
  const INDIAN_PHONE_REGEX = /^\+91\d{10}$/;

  const state = {
    books: [],
    selectedBookId: null,
  };

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  function apiFetch(url, options) {
    const opts = options ? Object.assign({}, options) : {};
    const method = (opts.method || "GET").toUpperCase();
    const headers = Object.assign({}, opts.headers || {});
    if (method !== "GET" && method !== "HEAD") {
      headers["X-CSRFToken"] = getCsrfToken();
    }
    opts.headers = headers;
    return fetch(url, opts);
  }

  /**
   * Validate Indian phone number in +91XXXXXXXXXX format.
   * If the input belongs to a "+91" prefixed box where user types 10 digits,
   * prefix "+91" only if they didn't already include "+91".
   */
  function validateIndianPhoneInput(rawValue, hasPrefixBadge) {
    let cleaned = (rawValue || "").trim();
    if (!cleaned) {
      return { valid: false, value: "", error: "Phone number is required in +91XXXXXXXXXX format." };
    }
    if (hasPrefixBadge && !cleaned.startsWith("+")) {
      cleaned = "+91" + cleaned;
    }
    if (!INDIAN_PHONE_REGEX.test(cleaned) || cleaned === "+910000000000") {
      return {
        valid: false,
        value: cleaned,
        error: "Enter a valid Indian phone number: +91 followed by exactly 10 digits (e.g. +919876543210).",
      };
    }
    return { valid: true, value: cleaned, error: "" };
  }

  // ------------------------------------------------------------------
  // Utilities & Modal Management
  // ------------------------------------------------------------------

  function openModal(modalId) {
    const modal = document.getElementById(modalId);
    if (!modal) return;
    modal.classList.add("open");
    document.body.style.overflow = "hidden";
    const firstInput = modal.querySelector("input:not([type='hidden']), select, textarea, button");
    if (firstInput) {
      setTimeout(function () {
        firstInput.focus();
      }, 30);
    }
  }

  function closeModal(modalId) {
    const modal = document.getElementById(modalId);
    if (!modal) return;
    modal.classList.remove("open");
    const stillOpen = document.querySelector(".modal-backdrop.open");
    if (!stillOpen) {
      document.body.style.overflow = "";
    }
  }

  function showBanner(container, type, message) {
    if (!container) return;
    const cssClass = type === "success" ? "alert alert-success" : "alert alert-error";
    container.innerHTML = `<div class="${cssClass}" role="status">${window.LibraryComponents.escapeHtml(message)}</div>`;
  }

  function clearFieldErrors(form) {
    form.querySelectorAll(".field-error").forEach(function (el) {
      el.textContent = "";
    });
  }

  function applyFieldErrors(form, fields) {
    if (!fields) return;
    Object.keys(fields).forEach(function (fieldName) {
      const span = form.querySelector(`[data-error-for="${fieldName}"]`);
      if (span) {
        span.textContent = fields[fieldName];
      }
    });
  }

  function syncLocalReservationSnapshot() {
    try {
      const reserved = state.books
        .filter(function (b) {
          return b.availability === "Reserved";
        })
        .map(function (b) {
          return {
            id: b.id,
            title: b.title,
            reserved_by_name: b.reserved_by_name,
            reserved_at: b.reserved_at,
          };
        });
      window.localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(reserved));
    } catch (err) {
      // Ignore storage quota / privacy mode errors
    }
  }

  // ------------------------------------------------------------------
  // Book Data & Rendering
  // ------------------------------------------------------------------

  function upsertBook(updatedBook) {
    const idx = state.books.findIndex(function (b) {
      return b.id === updatedBook.id;
    });
    if (idx >= 0) {
      state.books[idx] = updatedBook;
    } else {
      state.books.push(updatedBook);
    }
    syncLocalReservationSnapshot();
  }

  function renderShelfTrack(containerId, booksList) {
    const track = document.getElementById(containerId);
    if (!track) return;
    track.innerHTML = "";
    if (!booksList.length) {
      track.innerHTML =
        '<p style="color: #f4e8cc; padding: 24px 12px; font-style: italic;">No books currently match this shelf.</p>';
      return;
    }
    booksList.forEach(function (book) {
      const card = window.LibraryComponents.createBookCard(book, {
        variant: "shelf",
        onSelect: openBookDetails,
      });
      track.appendChild(card);
    });
  }

  function renderAllBookViews() {
    const browseBooks = state.books.filter(function (b) {
      return b.shelf_section === "browse";
    });
    const reserveBooks = state.books.filter(function (b) {
      return b.shelf_section === "reserve_exchange";
    });

    renderShelfTrack("browse-shelf-track", browseBooks);
    renderShelfTrack("reserve-shelf-track", reserveBooks);

    if (document.getElementById("catalog-grid")) {
      renderCatalogGrid();
    }

    const searchBand = document.getElementById("home-search-results-band");
    const searchInput = document.getElementById("hero-search-input");
    if (searchBand && searchBand.style.display !== "none" && searchInput) {
      renderHomeSearchResults(searchInput.value);
    }
  }

  function openBookDetails(bookOrId) {
    const bookId = typeof bookOrId === "object" ? bookOrId.id : Number(bookOrId);
    const book =
      state.books.find(function (b) {
        return b.id === bookId;
      }) || (typeof bookOrId === "object" ? bookOrId : null);

    if (!book) return;
    state.selectedBookId = book.id;

    const titleEl = document.getElementById("modal-book-title");
    const bodyEl = document.getElementById("book-details-body");
    if (titleEl) {
      titleEl.textContent = book.title;
    }
    if (bodyEl) {
      window.LibraryComponents.renderBookDetails(book, bodyEl, {
        onClose: function () {
          closeModal("book-details-modal");
        },
        onReserve: handleReserveBook,
        onCancelReservation: handleCancelReservation,
      });
    }
    openModal("book-details-modal");
  }

  async function handleReserveBook(bookId, readerName) {
    try {
      const res = await apiFetch(`/api/books/${bookId}/reserve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reader_name: readerName }),
      });
      const data = await res.json();
      if (!res.ok) {
        const feedback = document.getElementById("book-details-feedback");
        showBanner(feedback, "error", data.error || "Unable to reserve this book.");
        return;
      }

      upsertBook(data.book);
      renderAllBookViews();

      const bodyEl = document.getElementById("book-details-body");
      window.LibraryComponents.renderBookDetails(data.book, bodyEl, {
        onClose: function () {
          closeModal("book-details-modal");
        },
        onReserve: handleReserveBook,
        onCancelReservation: handleCancelReservation,
      });
      showBanner(document.getElementById("book-details-feedback"), "success", data.message);
    } catch (err) {
      const feedback = document.getElementById("book-details-feedback");
      showBanner(feedback, "error", "Network error while reserving book. Please try again.");
    }
  }

  async function handleCancelReservation(bookId) {
    try {
      const res = await apiFetch(`/api/books/${bookId}/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      const data = await res.json();
      if (!res.ok) {
        const feedback = document.getElementById("book-details-feedback");
        showBanner(feedback, "error", data.error || "Unable to cancel reservation.");
        return;
      }

      upsertBook(data.book);
      renderAllBookViews();

      const bodyEl = document.getElementById("book-details-body");
      window.LibraryComponents.renderBookDetails(data.book, bodyEl, {
        onClose: function () {
          closeModal("book-details-modal");
        },
        onReserve: handleReserveBook,
        onCancelReservation: handleCancelReservation,
      });
      showBanner(document.getElementById("book-details-feedback"), "success", data.message);

      const accountCard = document.querySelector(`[data-account-book-id="${bookId}"]`);
      if (accountCard) {
        accountCard.remove();
        const accountGrid = document.getElementById("account-reservations-grid");
        if (accountGrid && accountGrid.children.length === 0) {
          accountGrid.innerHTML =
            '<p style="color: var(--ink-muted);">You currently have no active book reservations. Visit the <a href="/books">Book Catalog</a> to reserve a title.</p>';
        }
      }
    } catch (err) {
      const feedback = document.getElementById("book-details-feedback");
      showBanner(feedback, "error", "Network error while cancelling reservation.");
    }
  }

  // ------------------------------------------------------------------
  // Search & Catalog Filtering
  // ------------------------------------------------------------------

  function filterBooks(query, category, availability) {
    const q = (query || "").trim().toLowerCase();
    const cat = (category || "").trim().toLowerCase();
    const avail = (availability || "").trim().toLowerCase();

    return state.books.filter(function (book) {
      if (q) {
        const hay = `${book.title} ${book.author} ${book.category} ${book.tags || ""}`.toLowerCase();
        if (hay.indexOf(q) === -1) return false;
      }
      if (cat && cat !== "all" && book.category.toLowerCase() !== cat) {
        return false;
      }
      if (avail && avail !== "all") {
        if (book.availability.toLowerCase() !== avail) {
          return false;
        }
      }
      return true;
    });
  }

  function renderHomeSearchResults(query) {
    const band = document.getElementById("home-search-results-band");
    const grid = document.getElementById("home-search-results-grid");
    const countLabel = document.getElementById("home-search-results-title");
    if (!band || !grid || !countLabel) return;

    const trimmed = (query || "").trim();
    if (!trimmed) {
      band.style.display = "none";
      return;
    }

    const matches = filterBooks(trimmed, "all", "all");
    band.style.display = "block";
    countLabel.textContent = `Search Results for "${trimmed}" (${matches.length} ${matches.length === 1 ? "book" : "books"})`;
    grid.innerHTML = "";

    if (!matches.length) {
      grid.innerHTML = `
        <div style="grid-column: 1 / -1; background: var(--cream); border: 1px solid var(--antique-wood); padding: 20px;">
          No books matched <strong>${window.LibraryComponents.escapeHtml(trimmed)}</strong>. Try searching by title (e.g., <em>1984</em>), author (e.g., <em>Jane Austen</em>), or category (e.g., <em>Horror</em>, <em>Fantasy</em>).
        </div>
      `;
      return;
    }

    matches.forEach(function (book) {
      const card = window.LibraryComponents.createBookCard(book, {
        variant: "catalog",
        onSelect: openBookDetails,
      });
      grid.appendChild(card);
    });
  }

  function renderCatalogGrid() {
    const grid = document.getElementById("catalog-grid");
    if (!grid) return;

    const searchInput = document.getElementById("catalog-search-input");
    const categorySelect = document.getElementById("catalog-category-select");
    const availabilitySelect = document.getElementById("catalog-availability-select");
    const countEl = document.getElementById("catalog-results-count");

    const matches = filterBooks(
      searchInput ? searchInput.value : "",
      categorySelect ? categorySelect.value : "all",
      availabilitySelect ? availabilitySelect.value : "all"
    );

    if (countEl) {
      countEl.textContent = `Showing ${matches.length} of ${state.books.length} community volumes`;
    }

    grid.innerHTML = "";
    if (!matches.length) {
      grid.innerHTML =
        '<div style="grid-column: 1 / -1; background: var(--parchment); border: 1.5px solid var(--antique-wood); padding: 24px; text-align: center;">No books match the selected search or filters. Try clearing your filters.</div>';
      return;
    }

    matches.forEach(function (book) {
      const card = window.LibraryComponents.createBookCard(book, {
        variant: "catalog",
        onSelect: openBookDetails,
      });
      grid.appendChild(card);
    });
  }

  // ------------------------------------------------------------------
  // Donate, Exchange, Request Exchange, Messaging, Contact, Auth
  // ------------------------------------------------------------------

  function initDonateForms() {
    document.querySelectorAll(".js-donate-form").forEach(function (form) {
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        clearFieldErrors(form);

        const feedback =
          form.id === "donate-modal-form"
            ? document.getElementById("donate-modal-feedback")
            : document.getElementById("donate-page-feedback");

        const payload = {
          book_title: form.book_title.value.trim(),
          author: form.author.value.trim(),
          category: form.category.value.trim(),
          book_condition: form.book_condition.value.trim(),
          donor_name: form.donor_name.value.trim(),
          contact_info: form.contact_info.value.trim(),
          additional_description: form.additional_description.value.trim(),
        };

        const clientErrors = {};
        if (payload.book_title.length < 2) clientErrors.book_title = "Please enter the book title.";
        if (payload.author.length < 2) clientErrors.author = "Please enter the author name.";
        if (!payload.category) clientErrors.category = "Please select a category.";
        if (!payload.book_condition) clientErrors.book_condition = "Please select the book condition.";
        if (payload.donor_name.length < 2) clientErrors.donor_name = "Please enter the donor's name.";
        if (payload.contact_info.length < 4) clientErrors.contact_info = "Please enter an email or phone number.";

        if (Object.keys(clientErrors).length > 0) {
          applyFieldErrors(form, clientErrors);
          showBanner(feedback, "error", "Please complete all required donation fields.");
          return;
        }

        const submitBtn = form.querySelector('button[type="submit"]');
        if (submitBtn) submitBtn.disabled = true;

        try {
          const res = await apiFetch("/api/donations", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json();
          if (!res.ok) {
            applyFieldErrors(form, data.fields);
            showBanner(feedback, "error", data.error || "Could not submit donation.");
            return;
          }

          showBanner(feedback, "success", data.message);
          form.reset();

          if (data.book) {
            upsertBook(data.book);
            renderAllBookViews();
          }

          const ledger = document.getElementById("donations-ledger-list");
          if (ledger && data.donation) {
            const li = document.createElement("li");
            li.className = "ledger-item";
            const esc = window.LibraryComponents.escapeHtml;
            li.innerHTML = `
              <h3>${esc(data.donation.book_title)}</h3>
              <p class="ledger-meta">By ${esc(data.donation.author)} &bull; ${esc(data.donation.category)} &bull; Condition: ${esc(data.donation.book_condition)}</p>
              <p style="margin-bottom: 0; font-size: 0.88rem;">Donated by <strong>${esc(data.donation.donor_name)}</strong>${data.donation.additional_description ? " &mdash; " + esc(data.donation.additional_description) : ""}</p>
            `;
            ledger.prepend(li);
          }
        } catch (err) {
          showBanner(feedback, "error", "Network error submitting donation. Please try again.");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    });
  }

  function initExchangeForms() {
    document.querySelectorAll(".js-exchange-form").forEach(function (form) {
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        clearFieldErrors(form);

        const feedback =
          form.id === "exchange-modal-form"
            ? document.getElementById("exchange-modal-feedback")
            : document.getElementById("exchange-page-feedback");

        if (document.body.dataset.authenticated !== "true") {
          showBanner(feedback, "error", "Please sign in to post an exchange offer so other readers can send requests and messages.");
          return;
        }

        const phoneCheck = validateIndianPhoneInput(form.contact_phone.value, true);
        const clientErrors = {};
        if (form.offered_title.value.trim().length < 2) clientErrors.offered_title = "Please enter the book you want to exchange.";
        if (form.author.value.trim().length < 2) clientErrors.author = "Please enter the author name.";
        if (!form.category.value.trim()) clientErrors.category = "Please select a category.";
        if (!form.book_condition.value.trim()) clientErrors.book_condition = "Please select the book condition.";
        if (form.description.value.trim().length < 8) clientErrors.description = "Please enter a short description (at least 8 characters).";
        if (form.desired_book.value.trim().length < 2) clientErrors.desired_book = "Please enter what you would like in exchange.";
        if (form.preferred_location.value.trim().length < 3) clientErrors.preferred_location = "Please enter a preferred exchange location.";
        if (!phoneCheck.valid) clientErrors.contact_phone = phoneCheck.error;

        if (Object.keys(clientErrors).length > 0) {
          applyFieldErrors(form, clientErrors);
          showBanner(feedback, "error", "Please fix the highlighted exchange fields.");
          return;
        }

        const formData = new FormData(form);
        formData.set("contact_phone", phoneCheck.value);

        const submitBtn = form.querySelector('button[type="submit"]');
        if (submitBtn) submitBtn.disabled = true;

        try {
          const res = await apiFetch("/api/exchanges", {
            method: "POST",
            body: formData,
          });
          const data = await res.json();
          if (!res.ok) {
            applyFieldErrors(form, data.fields);
            showBanner(feedback, "error", data.error || "Could not submit exchange offer.");
            return;
          }

          showBanner(feedback, "success", data.message);
          form.reset();

          if (data.book) {
            upsertBook(data.book);
            renderAllBookViews();
          }

          if (window.location.pathname === "/exchange") {
            setTimeout(function () {
              window.location.reload();
            }, 650);
          }
        } catch (err) {
          showBanner(feedback, "error", "Network error submitting exchange offer.");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    });
  }

  function initExchangeBoardInteractions() {
    // Open "Request Exchange" modal from listing cards
    document.querySelectorAll(".js-open-request-exchange").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (document.body.dataset.authenticated !== "true") {
          openModal("login-modal");
          return;
        }
        const exchangeId = btn.getAttribute("data-exchange-id");
        const title = btn.getAttribute("data-offer-title");
        const author = btn.getAttribute("data-offer-author");
        const owner = btn.getAttribute("data-offer-owner");
        const desired = btn.getAttribute("data-offer-desired");
        const location = btn.getAttribute("data-offer-location");

        const summary = document.getElementById("req-offer-summary");
        const idInput = document.getElementById("req-exchange-id");
        const feedback = document.getElementById("request-exchange-feedback");
        const form = document.getElementById("request-exchange-form");

        if (feedback) feedback.innerHTML = "";
        if (form) {
          form.reset();
          clearFieldErrors(form);
        }
        if (idInput) idInput.value = exchangeId;
        if (summary) {
          const esc = window.LibraryComponents.escapeHtml;
          summary.innerHTML = `
            <p style="margin-bottom: 4px;"><strong>Book Offered:</strong> ${esc(title)} by ${esc(author)}</p>
            <p style="margin-bottom: 4px;"><strong>Offered By:</strong> ${esc(owner)} &bull; <strong>Location:</strong> ${esc(location || "Neighborhood Commons")}</p>
            <p style="margin-bottom: 0;"><strong>Looking For:</strong> ${esc(desired)}</p>
          `;
        }
        openModal("request-exchange-modal");
      });
    });

    const reqForm = document.getElementById("request-exchange-form");
    if (reqForm) {
      reqForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        clearFieldErrors(reqForm);
        const feedback = document.getElementById("request-exchange-feedback");
        const exchangeId = document.getElementById("req-exchange-id").value;

        const phoneCheck = validateIndianPhoneInput(reqForm.requester_phone.value, true);
        const clientErrors = {};
        if (reqForm.offered_return_title.value.trim().length < 2) clientErrors.offered_return_title = "Enter your book title.";
        if (reqForm.offered_return_author.value.trim().length < 2) clientErrors.offered_return_author = "Enter the author name.";
        if (!reqForm.offered_return_condition.value.trim()) clientErrors.offered_return_condition = "Select your book's condition.";
        if (!phoneCheck.valid) clientErrors.requester_phone = phoneCheck.error;
        if (reqForm.message.value.trim().length < 5) clientErrors.message = "Write a brief message (at least 5 characters).";

        if (Object.keys(clientErrors).length > 0) {
          applyFieldErrors(reqForm, clientErrors);
          showBanner(feedback, "error", "Please review your exchange request details.");
          return;
        }

        const submitBtn = reqForm.querySelector('button[type="submit"]');
        if (submitBtn) submitBtn.disabled = true;

        try {
          const res = await apiFetch(`/api/exchanges/${exchangeId}/request`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              offered_return_title: reqForm.offered_return_title.value.trim(),
              offered_return_author: reqForm.offered_return_author.value.trim(),
              offered_return_condition: reqForm.offered_return_condition.value.trim(),
              offered_return_description: reqForm.offered_return_description.value.trim(),
              requester_phone: phoneCheck.value,
              message: reqForm.message.value.trim(),
            }),
          });
          const data = await res.json();
          if (!res.ok) {
            applyFieldErrors(reqForm, data.fields);
            showBanner(feedback, "error", data.error || "Could not send exchange request.");
            return;
          }
          showBanner(feedback, "success", data.message);
          setTimeout(function () {
            window.location.href = data.thread_url || "/exchange";
          }, 700);
        } catch (err) {
          showBanner(feedback, "error", "Network error sending exchange request.");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }

    // Cancel own offer, report listing, accept/decline/cancel/complete request buttons
    document.querySelectorAll("[data-exchange-action]").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const action = btn.getAttribute("data-exchange-action");
        const targetId = btn.getAttribute("data-target-id");
        const feedback =
          document.getElementById("thread-action-feedback") ||
          document.getElementById("exchange-page-feedback") ||
          document.getElementById("account-action-feedback");

        let endpoint = "";
        let payload = {};
        if (action === "cancel-offer") {
          endpoint = `/api/exchanges/${targetId}/cancel`;
        } else if (action === "report-offer") {
          const reason = window.prompt("Please describe why you are reporting this exchange listing:", "Inappropriate or misleading listing");
          if (!reason) return;
          endpoint = `/api/exchanges/${targetId}/report`;
          payload = { reason: reason };
        } else if (action === "accept-request") {
          endpoint = `/api/exchange-requests/${targetId}/accept`;
        } else if (action === "decline-request") {
          endpoint = `/api/exchange-requests/${targetId}/decline`;
        } else if (action === "cancel-request") {
          endpoint = `/api/exchange-requests/${targetId}/cancel`;
        } else if (action === "complete-exchange") {
          endpoint = `/api/exchange-requests/${targetId}/complete`;
        }
        if (!endpoint) return;

        btn.disabled = true;
        try {
          const res = await apiFetch(endpoint, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json();
          if (!res.ok) {
            showBanner(feedback, "error", data.error || "Action could not be completed.");
            btn.disabled = false;
            return;
          }
          showBanner(feedback, "success", data.message);
          if (action !== "report-offer") {
            setTimeout(function () {
              window.location.reload();
            }, 650);
          }
        } catch (err) {
          showBanner(feedback, "error", "Network error performing action.");
          btn.disabled = false;
        }
      });
    });
  }

  function initExchangeMessagingThread() {
    const msgForm = document.getElementById("exchange-message-form");
    const chatBox = document.getElementById("exchange-chat-thread");
    if (!chatBox) return;

    const reqId = chatBox.getAttribute("data-request-id");
    const currentUserName = document.body.dataset.userName || "";

    function renderMessages(msgs) {
      const esc = window.LibraryComponents.escapeHtml;
      chatBox.innerHTML = "";
      if (!msgs.length) {
        chatBox.innerHTML = '<p style="color: var(--ink-muted); font-style: italic;">No messages yet. Start discussing condition, location, and meetup timing below.</p>';
        return;
      }
      msgs.forEach(function (m) {
        const mine = m.sender_name === currentUserName;
        const div = document.createElement("div");
        div.className = mine ? "chat-bubble chat-bubble-mine" : "chat-bubble";
        const ts = (m.created_at || "").slice(0, 16).replace("T", " ");
        div.innerHTML = `
          <div class="chat-meta"><strong>${esc(m.sender_name)}</strong> &bull; ${esc(ts)} UTC</div>
          <div>${esc(m.message_text)}</div>
        `;
        chatBox.appendChild(div);
      });
      chatBox.scrollTop = chatBox.scrollHeight;
    }

    chatBox.scrollTop = chatBox.scrollHeight;

    if (msgForm) {
      msgForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const input = document.getElementById("exchange-message-input");
        const feedback = document.getElementById("thread-message-feedback");
        const text = (input.value || "").trim();
        if (!text) {
          showBanner(feedback, "error", "Please enter a message before sending.");
          return;
        }
        try {
          const res = await apiFetch(`/api/exchange-requests/${reqId}/messages`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ message_text: text }),
          });
          const data = await res.json();
          if (!res.ok) {
            showBanner(feedback, "error", data.error || "Unable to send message.");
            return;
          }
          input.value = "";
          if (feedback) feedback.innerHTML = "";
          const listRes = await apiFetch(`/api/exchange-requests/${reqId}/messages`);
          const listData = await listRes.json();
          if (listRes.ok) renderMessages(listData.messages || []);
        } catch (err) {
          showBanner(feedback, "error", "Network error sending message.");
        }
      });
    }

    // Periodic refresh for messages
    setInterval(async function () {
      try {
        const res = await apiFetch(`/api/exchange-requests/${reqId}/messages`);
        if (res.ok) {
          const data = await res.json();
          renderMessages(data.messages || []);
        }
      } catch (e) {
        // Ignore transient poll errors
      }
    }, 15000);
  }

  function initAccountProfileAndNotifications() {
    const profileForm = document.getElementById("account-profile-form");
    if (profileForm) {
      profileForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const feedback = document.getElementById("profile-feedback");
        let phoneVal = (profileForm.phone.value || "").trim();
        if (phoneVal) {
          const check = validateIndianPhoneInput(phoneVal, true);
          if (!check.valid) {
            showBanner(feedback, "error", check.error);
            return;
          }
          phoneVal = check.value;
        }
        try {
          const res = await apiFetch("/api/account/profile", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              full_name: profileForm.full_name.value.trim(),
              neighborhood: profileForm.neighborhood.value.trim(),
              phone: phoneVal,
            }),
          });
          const data = await res.json();
          showBanner(feedback, res.ok ? "success" : "error", data.message || data.error);
        } catch (err) {
          showBanner(feedback, "error", "Network error updating profile.");
        }
      });
    }

    const markNotifBtn = document.getElementById("btn-mark-notifications-read");
    if (markNotifBtn) {
      markNotifBtn.addEventListener("click", async function () {
        await apiFetch("/api/notifications/read", { method: "POST" });
        window.location.reload();
      });
    }
  }

  function initContactForm() {
    const form = document.getElementById("contact-page-form");
    if (!form) return;

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      clearFieldErrors(form);
      const feedback = document.getElementById("contact-page-feedback");

      const payload = {
        sender_name: form.sender_name.value.trim(),
        sender_email: form.sender_email.value.trim(),
        subject: form.subject.value.trim(),
        message: form.message.value.trim(),
      };

      const clientErrors = {};
      if (payload.sender_name.length < 2) clientErrors.sender_name = "Please enter your name.";
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(payload.sender_email)) clientErrors.sender_email = "Please enter a valid email address.";
      if (payload.subject.length < 3) clientErrors.subject = "Please enter a subject.";
      if (payload.message.length < 10) clientErrors.message = "Please write at least 10 characters.";

      if (Object.keys(clientErrors).length > 0) {
        applyFieldErrors(form, clientErrors);
        showBanner(feedback, "error", "Please review your inquiry fields.");
        return;
      }

      try {
        const res = await apiFetch("/api/contact", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) {
          applyFieldErrors(form, data.fields);
          showBanner(feedback, "error", data.error || "Unable to send message.");
          return;
        }
        showBanner(feedback, "success", data.message);
        form.reset();
      } catch (err) {
        showBanner(feedback, "error", "Network error sending message.");
      }
    });
  }

  function initAuthForms() {
    document.querySelectorAll(".js-login-form").forEach(function (form) {
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        const feedback =
          form.id === "login-modal-form"
            ? document.getElementById("login-modal-feedback")
            : document.getElementById("login-page-feedback");

        const payload = {
          email: form.email.value.trim(),
          password: form.password.value,
        };

        if (!payload.email || !payload.password) {
          showBanner(feedback, "error", "Please enter both your email and password.");
          return;
        }

        try {
          const res = await apiFetch("/api/auth/login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json();
          if (!res.ok) {
            showBanner(feedback, "error", data.error || "Login failed.");
            return;
          }
          showBanner(feedback, "success", data.message);
          setTimeout(function () {
            window.location.href = form.id === "login-page-form" ? "/account" : window.location.pathname;
          }, 500);
        } catch (err) {
          showBanner(feedback, "error", "Network error during login.");
        }
      });
    });

    document.querySelectorAll(".js-signup-form").forEach(function (form) {
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        clearFieldErrors(form);
        const feedback =
          form.id === "signup-modal-form"
            ? document.getElementById("signup-modal-feedback")
            : document.getElementById("signup-page-feedback");

        const payload = {
          full_name: form.full_name.value.trim(),
          email: form.email.value.trim(),
          neighborhood: form.neighborhood ? form.neighborhood.value.trim() : "",
          password: form.password.value,
        };

        const clientErrors = {};
        if (payload.full_name.length < 2) clientErrors.full_name = "Please enter your full name.";
        if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(payload.email)) clientErrors.email = "Please enter a valid email address.";
        if (payload.password.length < 6) clientErrors.password = "Password must be at least 6 characters.";

        if (Object.keys(clientErrors).length > 0) {
          applyFieldErrors(form, clientErrors);
          showBanner(feedback, "error", "Please correct the highlighted registration fields.");
          return;
        }

        try {
          const res = await apiFetch("/api/auth/signup", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json();
          if (!res.ok) {
            applyFieldErrors(form, data.fields);
            showBanner(feedback, "error", data.error || "Registration failed.");
            return;
          }
          showBanner(feedback, "success", data.message);
          setTimeout(function () {
            window.location.href = form.id === "signup-page-form" ? "/account" : window.location.pathname;
          }, 550);
        } catch (err) {
          showBanner(feedback, "error", "Network error during sign up.");
        }
      });
    });
  }

  // ------------------------------------------------------------------
  // Initialization
  // ------------------------------------------------------------------

  function initModalsAndNavigation() {
    const mobileBtn = document.getElementById("mobile-menu-toggle");
    const navBar = document.getElementById("primary-nav-bar");
    if (mobileBtn && navBar) {
      mobileBtn.addEventListener("click", function () {
        const isOpen = navBar.classList.toggle("open");
        mobileBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
      });
    }

    document.querySelectorAll("[data-open-modal]").forEach(function (trigger) {
      trigger.addEventListener("click", function (event) {
        event.preventDefault();
        openModal(trigger.getAttribute("data-open-modal"));
      });
    });

    document.querySelectorAll("[data-close-modal]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        closeModal(btn.getAttribute("data-close-modal"));
      });
    });

    document.querySelectorAll("[data-switch-modal]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        openModal(btn.getAttribute("data-switch-modal"));
      });
    });

    document.querySelectorAll(".modal-backdrop").forEach(function (backdrop) {
      backdrop.addEventListener("click", function (event) {
        if (event.target === backdrop) {
          closeModal(backdrop.id);
        }
      });
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        document.querySelectorAll(".modal-backdrop.open").forEach(function (m) {
          closeModal(m.id);
        });
      }
    });

    document.querySelectorAll("[data-scroll-shelf]").forEach(function (arrowBtn) {
      arrowBtn.addEventListener("click", function () {
        const targetId = arrowBtn.getAttribute("data-scroll-shelf");
        const direction = Number(arrowBtn.getAttribute("data-direction") || "1");
        const track = document.getElementById(targetId);
        if (track) {
          track.scrollBy({ left: direction * 380, behavior: "smooth" });
        }
      });
    });
  }

  function initHomeSearch() {
    const form = document.getElementById("hero-search-form");
    const input = document.getElementById("hero-search-input");
    const clearBtn = document.getElementById("btn-clear-home-search");
    if (!form || !input) return;

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      renderHomeSearchResults(input.value);
      const band = document.getElementById("home-search-results-band");
      if (band && band.style.display !== "none") {
        band.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });

    input.addEventListener("input", function () {
      renderHomeSearchResults(input.value);
    });

    document.querySelectorAll("[data-search-hint]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        input.value = chip.getAttribute("data-search-hint");
        renderHomeSearchResults(input.value);
        const band = document.getElementById("home-search-results-band");
        if (band) band.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });

    if (clearBtn) {
      clearBtn.addEventListener("click", function () {
        input.value = "";
        renderHomeSearchResults("");
      });
    }
  }

  function initCatalogFilters() {
    const searchInput = document.getElementById("catalog-search-input");
    const categorySelect = document.getElementById("catalog-category-select");
    const availabilitySelect = document.getElementById("catalog-availability-select");
    const resetBtn = document.getElementById("catalog-reset-btn");

    if (!document.getElementById("catalog-grid")) return;

    [searchInput, categorySelect, availabilitySelect].forEach(function (el) {
      if (!el) return;
      el.addEventListener("input", renderCatalogGrid);
      el.addEventListener("change", renderCatalogGrid);
    });

    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        if (searchInput) searchInput.value = "";
        if (categorySelect) categorySelect.value = "all";
        if (availabilitySelect) availabilitySelect.value = "all";
        renderCatalogGrid();
      });
    }
  }

  function initAccountPageActions() {
    document.querySelectorAll(".js-account-open-book").forEach(function (btn) {
      btn.addEventListener("click", function () {
        openBookDetails(Number(btn.getAttribute("data-book-id")));
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    const dataScript = document.getElementById("initial-books-data");
    if (dataScript) {
      try {
        state.books = JSON.parse(dataScript.textContent || "[]");
      } catch (e) {
        state.books = [];
      }
    }

    initModalsAndNavigation();
    initHomeSearch();
    initCatalogFilters();
    initDonateForms();
    initExchangeForms();
    initExchangeBoardInteractions();
    initExchangeMessagingThread();
    initAccountProfileAndNotifications();
    initContactForm();
    initAuthForms();
    initAccountPageActions();

    if (state.books.length > 0) {
      renderAllBookViews();
      syncLocalReservationSnapshot();
    } else if (
      document.getElementById("browse-shelf-track") ||
      document.getElementById("catalog-grid")
    ) {
      apiFetch("/api/books")
        .then(function (r) {
          return r.json();
        })
        .then(function (data) {
          state.books = data.books || [];
          renderAllBookViews();
          syncLocalReservationSnapshot();
        });
    }
  });

  window.LibraryApp = {
    openBookDetails: openBookDetails,
    openModal: openModal,
    closeModal: closeModal,
  };
})(window, document);
