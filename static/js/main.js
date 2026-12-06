/**
 * Digital Public Library and Book Exchange System
 * Client-side state, shelves, intelligent search API integration,
 * branch reservations, loan renewals, exchange workflow, and CSRF handling.
 */
(function (window, document) {
  "use strict";

  const LOCAL_STORAGE_KEY = "library_demo_reservations";
  const INDIAN_PHONE_REGEX = /^\+91\d{10}$/;

  const state = {
    books: [],
    selectedBookId: null,
    catalogPage: 1,
    catalogPerPage: 12,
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
      // Ignore storage errors
    }
  }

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
      fetchAndRenderCatalog();
    }

    const searchBand = document.getElementById("home-search-results-band");
    const searchInput = document.getElementById("hero-search-input");
    if (searchBand && searchBand.style.display !== "none" && searchInput) {
      fetchAndRenderHomeSearch(searchInput.value);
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

  async function handleReserveBook(bookId, readerName, libraryId) {
    try {
      const payload = { reader_name: readerName };
      if (libraryId) payload.library_id = Number(libraryId);

      const res = await apiFetch(`/api/books/${bookId}/reserve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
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
      }
    } catch (err) {
      const feedback = document.getElementById("book-details-feedback");
      showBanner(feedback, "error", "Network error while cancelling reservation.");
    }
  }

  // ------------------------------------------------------------------
  // Backend Search API Integration (Home & Catalog)
  // ------------------------------------------------------------------

  function debounce(fn, delayMs) {
    let timer = null;
    return function () {
      const args = arguments;
      const ctx = this;
      clearTimeout(timer);
      timer = setTimeout(function () {
        fn.apply(ctx, args);
      }, delayMs);
    };
  }

  async function fetchAndRenderHomeSearch(query) {
    const band = document.getElementById("home-search-results-band");
    const grid = document.getElementById("home-search-results-grid");
    const countLabel = document.getElementById("home-search-results-title");
    if (!band || !grid || !countLabel) return;

    const trimmed = (query || "").trim();
    if (!trimmed) {
      band.style.display = "none";
      return;
    }

    band.style.display = "block";
    countLabel.textContent = `Searching for "${trimmed}"...`;

    try {
      const params = new URLSearchParams({ q: trimmed, per_page: "16" });
      const res = await apiFetch(`/api/search?${params.toString()}`);
      const data = await res.json();
      const matches = data.books || [];

      matches.forEach(upsertBook);

      const modeTag = data.semantic_active ? " • Semantic + NLP + Fuzzy" : " • Intelligent NLP + Fuzzy";
      countLabel.textContent = `Search Results for "${trimmed}" (${data.count || matches.length} ${(data.count || matches.length) === 1 ? "book" : "books"}${modeTag})`;
      grid.innerHTML = "";

      if (!matches.length) {
        grid.innerHTML = `
          <div style="grid-column: 1 / -1; background: var(--cream); border: 1px solid var(--antique-wood); padding: 20px;">
            No books matched <strong>${window.LibraryComponents.escapeHtml(trimmed)}</strong>. Try searching by title, author, genre, or natural description (e.g., <em>Dark fantasy with political intrigue</em>).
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
    } catch (err) {
      countLabel.textContent = `Could not complete search for "${trimmed}".`;
    }
  }

  function renderCatalogPagination(totalPages, currentPage) {
    const container = document.getElementById("catalog-pagination");
    if (!container) return;
    container.innerHTML = "";
    if (totalPages <= 1) return;

    for (let p = 1; p <= totalPages; p++) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = p === currentPage ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm";
      btn.textContent = String(p);
      btn.addEventListener("click", function () {
        state.catalogPage = p;
        fetchAndRenderCatalog();
        window.scrollTo({ top: 180, behavior: "smooth" });
      });
      container.appendChild(btn);
    }
  }

  async function fetchAndRenderCatalog() {
    const grid = document.getElementById("catalog-grid");
    if (!grid) return;

    const searchInput = document.getElementById("catalog-search-input");
    const categorySelect = document.getElementById("catalog-category-select");
    const availabilitySelect = document.getElementById("catalog-availability-select");
    const librarySelect = document.getElementById("catalog-library-select");
    const languageSelect = document.getElementById("catalog-language-select");
    const countEl = document.getElementById("catalog-results-count");
    const modeEl = document.getElementById("catalog-search-mode");
    const loadingEl = document.getElementById("catalog-loading-state");

    const params = new URLSearchParams({
      q: searchInput ? searchInput.value.trim() : "",
      category: categorySelect ? categorySelect.value : "all",
      availability: availabilitySelect ? availabilitySelect.value : "all",
      library_id: librarySelect ? librarySelect.value : "",
      language: languageSelect ? languageSelect.value : "all",
      page: String(state.catalogPage),
      per_page: String(state.catalogPerPage),
    });

    if (loadingEl) loadingEl.style.display = "block";

    try {
      const res = await apiFetch(`/api/search?${params.toString()}`);
      const data = await res.json();
      const matches = data.books || [];
      matches.forEach(upsertBook);

      if (countEl) {
        countEl.textContent = `Found ${data.count || 0} matching ${(data.count || 0) === 1 ? "title" : "titles"} (page ${data.page || 1} of ${data.total_pages || 1})`;
      }
      if (modeEl) {
        modeEl.textContent = data.query
          ? data.semantic_active
            ? "Mode: Semantic AI + NLP + RapidFuzz"
            : "Mode: NLP Metadata + RapidFuzz"
          : "Mode: Browse & Branch Filters";
      }

      grid.innerHTML = "";
      if (!matches.length) {
        grid.innerHTML =
          '<div style="grid-column: 1 / -1; background: var(--parchment); border: 1.5px solid var(--antique-wood); padding: 24px; text-align: center;">No books match the selected search or filters. Try clearing your filters.</div>';
        renderCatalogPagination(1, 1);
        return;
      }

      matches.forEach(function (book) {
        const card = window.LibraryComponents.createBookCard(book, {
          variant: "catalog",
          onSelect: openBookDetails,
        });
        grid.appendChild(card);
      });
      renderCatalogPagination(data.total_pages || 1, data.page || 1);
    } catch (err) {
      grid.innerHTML =
        '<div style="grid-column: 1 / -1;" class="alert alert-error">Error searching catalog. Please try again.</div>';
    } finally {
      if (loadingEl) loadingEl.style.display = "none";
    }
  }

  // ------------------------------------------------------------------
  // Branch Direct Reserve, Account Actions, Donate, Exchange, Contact, Auth
  // ------------------------------------------------------------------

  function initBranchAndAccountActions() {
    document.querySelectorAll(".js-reserve-branch-btn").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const bookId = btn.getAttribute("data-book-id");
        const libraryId = btn.getAttribute("data-library-id");
        const libraryName = btn.getAttribute("data-library-name");
        const defaultName = document.body.dataset.userName || "";
        const readerName = defaultName || window.prompt(`Enter your name to reserve at ${libraryName}:`, "");
        if (!readerName || readerName.trim().length < 2) return;

        const feedback =
          document.getElementById("book-detail-page-feedback") ||
          document.getElementById("branch-reserve-feedback");
        btn.disabled = true;
        try {
          const res = await apiFetch(`/api/books/${bookId}/reserve`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ reader_name: readerName.trim(), library_id: Number(libraryId) }),
          });
          const data = await res.json();
          showBanner(feedback, res.ok ? "success" : "error", data.message || data.error);
          if (res.ok) {
            setTimeout(function () {
              window.location.reload();
            }, 650);
          } else {
            btn.disabled = false;
          }
        } catch (err) {
          showBanner(feedback, "error", "Network error reserving copy.");
          btn.disabled = false;
        }
      });
    });

    document.querySelectorAll(".js-cancel-reservation-id").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const resId = btn.getAttribute("data-reservation-id");
        const feedback =
          document.getElementById("book-detail-page-feedback") ||
          document.getElementById("account-action-feedback");
        btn.disabled = true;
        try {
          const res = await apiFetch(`/api/reservations/${resId}/cancel`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({}),
          });
          const data = await res.json();
          showBanner(feedback, res.ok ? "success" : "error", data.message || data.error);
          if (res.ok) {
            setTimeout(function () {
              window.location.reload();
            }, 550);
          } else {
            btn.disabled = false;
          }
        } catch (err) {
          showBanner(feedback, "error", "Network error cancelling reservation.");
          btn.disabled = false;
        }
      });
    });

    document.querySelectorAll(".js-renew-borrowing").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const borrowingId = btn.getAttribute("data-borrowing-id");
        const feedback = document.getElementById("account-action-feedback");
        btn.disabled = true;
        try {
          const res = await apiFetch(`/api/borrowings/${borrowingId}/renew`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({}),
          });
          const data = await res.json();
          showBanner(feedback, res.ok ? "success" : "error", data.message || data.error);
          if (res.ok) {
            setTimeout(function () {
              window.location.reload();
            }, 650);
          } else {
            btn.disabled = false;
          }
        } catch (err) {
          showBanner(feedback, "error", "Network error renewing loan.");
          btn.disabled = false;
        }
      });
    });
  }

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

    document.querySelectorAll("[data-exchange-action]").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const action = btn.getAttribute("data-exchange-action");
        const targetId = btn.getAttribute("data-target-id");
        const feedback =
          document.getElementById("thread-action-feedback") ||
          document.getElementById("exchange-page-feedback") ||
          document.getElementById("account-action-feedback");

        if (action === "cancel-offer" && !window.confirm("Are you sure you want to withdraw this exchange listing?")) {
          return;
        }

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
        const prefSelect = profileForm.querySelector('[name="preferred_library_id"]');
        try {
          const res = await apiFetch("/api/account/profile", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              full_name: profileForm.full_name.value.trim(),
              neighborhood: profileForm.neighborhood.value.trim(),
              phone: phoneVal,
              preferred_library_id: prefSelect ? prefSelect.value : null,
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

    const debouncedSearch = debounce(function () {
      fetchAndRenderHomeSearch(input.value);
    }, 260);

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      fetchAndRenderHomeSearch(input.value);
      const band = document.getElementById("home-search-results-band");
      if (band && band.style.display !== "none") {
        band.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });

    input.addEventListener("input", debouncedSearch);

    document.querySelectorAll("[data-search-hint]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        input.value = chip.getAttribute("data-search-hint");
        fetchAndRenderHomeSearch(input.value);
        const band = document.getElementById("home-search-results-band");
        if (band) band.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });

    if (clearBtn) {
      clearBtn.addEventListener("click", function () {
        input.value = "";
        fetchAndRenderHomeSearch("");
      });
    }
  }

  function initCatalogFilters() {
    const searchInput = document.getElementById("catalog-search-input");
    const categorySelect = document.getElementById("catalog-category-select");
    const availabilitySelect = document.getElementById("catalog-availability-select");
    const librarySelect = document.getElementById("catalog-library-select");
    const languageSelect = document.getElementById("catalog-language-select");
    const resetBtn = document.getElementById("catalog-reset-btn");

    if (!document.getElementById("catalog-grid")) return;

    const debouncedCatalog = debounce(function () {
      state.catalogPage = 1;
      fetchAndRenderCatalog();
    }, 220);

    if (searchInput) {
      searchInput.addEventListener("input", debouncedCatalog);
    }

    [categorySelect, availabilitySelect, librarySelect, languageSelect].forEach(function (el) {
      if (!el) return;
      el.addEventListener("change", function () {
        state.catalogPage = 1;
        fetchAndRenderCatalog();
      });
    });

    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        if (searchInput) searchInput.value = "";
        if (categorySelect) categorySelect.value = "all";
        if (availabilitySelect) availabilitySelect.value = "all";
        if (librarySelect) librarySelect.value = "";
        if (languageSelect) languageSelect.value = "all";
        state.catalogPage = 1;
        fetchAndRenderCatalog();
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
    initBranchAndAccountActions();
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
