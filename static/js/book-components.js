/**
 * Reusable BookCard and BookDetails Components
 * Shared across Browse Books shelf, Reserve & Exchange shelf,
 * Search Results, and the full Book Catalog page.
 */
(function (window) {
  "use strict";

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  function getStatusClass(availability) {
    switch ((availability || "").toLowerCase()) {
      case "available":
        return "status-available";
      case "reserved":
        return "status-reserved";
      case "exchange pending":
        return "status-exchange-pending";
      case "exchanged":
        return "status-exchanged";
      case "borrowed / checked out":
      case "checked out":
        return "status-borrowed";
      default:
        return "status-checkedout";
    }
  }

  /**
   * Build the vintage book cover element (uploaded image if set, else styled antique cloth cover).
   */
  function createBookCoverElement(book) {
    if (book.cover_image) {
      const wrap = document.createElement("div");
      wrap.className = "book-cover-photo";
      const src = book.cover_image.startsWith("/") ? book.cover_image : `/static/${book.cover_image}`;
      wrap.innerHTML = `<img src="${escapeHtml(src)}" alt="Cover of ${escapeHtml(book.title)}">`;
      return wrap;
    }

    const theme = book.cover_theme || "burgundy";
    const cover = document.createElement("div");
    cover.className = `book-cover cover-${theme}`;
    cover.innerHTML = `
      <span class="book-cover-category">${escapeHtml(book.category)}</span>
      <span class="book-cover-title">${escapeHtml(book.title)}</span>
      <span class="book-cover-ornament" aria-hidden="true">&#10086;</span>
      <span class="book-cover-author">${escapeHtml(book.author)}</span>
    `;
    return cover;
  }

  /**
   * Reusable BookCard Component
   * @param {Object} book - Book data object from backend
   * @param {Object} options - { variant: 'shelf' | 'catalog', onSelect: fn(book) }
   */
  function createBookCard(book, options) {
    const opts = options || {};
    const variant = opts.variant || "shelf";
    const onSelect = opts.onSelect || function () {};

    const card = document.createElement("article");
    card.className = variant === "catalog" ? "book-card book-card-catalog" : "book-card";
    card.tabIndex = 0;
    card.setAttribute("role", "button");
    card.setAttribute("aria-label", `View details for ${book.title} by ${book.author}`);
    card.dataset.bookId = String(book.id);

    const coverEl = createBookCoverElement(book);
    card.appendChild(coverEl);

    const plaque = document.createElement("div");
    plaque.className = "book-plaque";
    const badgeLabel = book.is_reserved_by_me ? "Reserved by You" : book.availability;
    plaque.innerHTML = `
      <h3 class="book-plaque-title">${escapeHtml(book.title)}</h3>
      <p class="book-plaque-author">${escapeHtml(book.author)}</p>
      <div class="book-plaque-footer">
        <span class="status-badge ${getStatusClass(book.availability)}">${escapeHtml(badgeLabel)}</span>
        <span class="book-view-link">View Details</span>
      </div>
    `;
    card.appendChild(plaque);

    function handleOpen(event) {
      event.preventDefault();
      onSelect(book);
    }

    card.addEventListener("click", handleOpen);
    card.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        handleOpen(event);
      }
    });

    return card;
  }

  /**
   * Reusable BookDetails Component
   * Renders book metadata, tags, availability, inline confirmation, and reserve/cancel actions.
   */
  function renderBookDetails(book, container, handlers) {
    const callbacks = handlers || {};
    const currentUserName = document.body.dataset.userName || "";
    const badgeClass = getStatusClass(book.availability);
    const statusLabel = book.is_reserved_by_me ? "Reserved (Your Hold)" : book.availability;
    const tagsHtml =
      Array.isArray(book.tags_list) && book.tags_list.length
        ? `<li><strong>Tags:</strong> ${book.tags_list.map(function (t) { return `<span class="tag-chip">${escapeHtml(t)}</span>`; }).join("")}</li>`
        : "";

    let actionAreaHtml = "";
    if (book.can_reserve) {
      actionAreaHtml = `
        <div class="modal-actions-row" id="reserve-initial-actions">
          <button type="button" class="btn btn-primary" id="btn-initiate-reserve">Reserve Book</button>
          <button type="button" class="btn btn-secondary" data-close-modal="book-details-modal">Close</button>
        </div>
        <div class="reserve-confirm-box" id="reserve-confirm-box" style="display: none;">
          <p style="margin-bottom: 10px;"><strong>Confirm Reservation:</strong> Would you like to place a community hold on <em>${escapeHtml(book.title)}</em>?</p>
          <div class="form-group" style="margin-bottom: 12px;">
            <label class="form-label" for="reserve-reader-name">Reader Name *</label>
            <input class="form-control" type="text" id="reserve-reader-name" value="${escapeHtml(currentUserName)}" placeholder="Enter your full name to hold this book">
            <span class="field-error" id="reserve-reader-error"></span>
          </div>
          <div class="modal-actions-row">
            <button type="button" class="btn btn-primary" id="btn-confirm-reserve">Confirm Reservation</button>
            <button type="button" class="btn btn-secondary" id="btn-cancel-confirm">Back</button>
          </div>
        </div>
      `;
    } else if (book.is_reserved_by_me) {
      actionAreaHtml = `
        <div class="alert alert-info" style="margin-bottom: 14px;">
          This volume is currently held under <strong>${escapeHtml(book.reserved_by_name || "your reader card")}</strong>.
        </div>
        <div class="modal-actions-row">
          <button type="button" class="btn btn-gold" disabled>Reserved</button>
          <button type="button" class="btn btn-danger-outline" id="btn-cancel-reservation">Cancel Reservation</button>
          <button type="button" class="btn btn-secondary" data-close-modal="book-details-modal">Close</button>
        </div>
      `;
    } else if (book.availability === "Exchange Pending") {
      actionAreaHtml = `
        <div class="alert alert-info" style="margin-bottom: 14px;">
          This book is offered on the <strong>Community Exchange Board</strong> rather than standard borrowing.
        </div>
        <div class="modal-actions-row">
          <a href="/exchange" class="btn btn-primary">Go to Exchange Board</a>
          <button type="button" class="btn btn-secondary" data-close-modal="book-details-modal">Close</button>
        </div>
      `;
    } else {
      actionAreaHtml = `
        <div class="alert alert-error" style="margin-bottom: 14px;">
          This book is currently marked <strong>${escapeHtml(book.availability)}</strong>${book.reserved_by_name ? " (" + escapeHtml(book.reserved_by_name) + ")" : ""} and is unavailable for reservation at the moment.
        </div>
        <div class="modal-actions-row">
          <button type="button" class="btn btn-secondary" disabled>Unavailable to Reserve</button>
          <button type="button" class="btn btn-secondary" data-close-modal="book-details-modal">Close</button>
        </div>
      `;
    }

    container.innerHTML = `
      <div id="book-details-feedback"></div>
      <div class="book-details-layout">
        <div class="book-details-cover-wrap" id="book-details-cover-slot"></div>
        <div>
          <ul class="book-meta-list">
            <li><strong>Title:</strong> ${escapeHtml(book.title)}</li>
            <li><strong>Author:</strong> ${escapeHtml(book.author)}</li>
            <li><strong>Category:</strong> ${escapeHtml(book.category)}</li>
            ${tagsHtml}
            ${book.edition_year ? `<li><strong>Edition / Provenance:</strong> ${escapeHtml(book.edition_year)}</li>` : ""}
            <li><strong>Availability:</strong> <span class="status-badge ${badgeClass}">${escapeHtml(statusLabel)}</span></li>
          </ul>
          <div class="book-details-desc">
            ${escapeHtml(book.description)}
          </div>
          ${actionAreaHtml}
        </div>
      </div>
    `;

    const coverSlot = container.querySelector("#book-details-cover-slot");
    coverSlot.appendChild(createBookCoverElement(book));

    container.querySelectorAll("[data-close-modal]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (typeof callbacks.onClose === "function") {
          callbacks.onClose();
        }
      });
    });

    const initiateBtn = container.querySelector("#btn-initiate-reserve");
    const confirmBox = container.querySelector("#reserve-confirm-box");
    const initialActions = container.querySelector("#reserve-initial-actions");
    const backBtn = container.querySelector("#btn-cancel-confirm");
    const confirmBtn = container.querySelector("#btn-confirm-reserve");

    if (initiateBtn && confirmBox) {
      initiateBtn.addEventListener("click", function () {
        initialActions.style.display = "none";
        confirmBox.style.display = "block";
        const nameInput = container.querySelector("#reserve-reader-name");
        if (nameInput && !nameInput.value.trim()) {
          nameInput.focus();
        }
      });
    }

    if (backBtn && confirmBox) {
      backBtn.addEventListener("click", function () {
        confirmBox.style.display = "none";
        initialActions.style.display = "flex";
      });
    }

    if (confirmBtn) {
      confirmBtn.addEventListener("click", function () {
        const nameInput = container.querySelector("#reserve-reader-name");
        const errorSpan = container.querySelector("#reserve-reader-error");
        const readerName = (nameInput ? nameInput.value : "").trim();
        if (readerName.length < 2) {
          if (errorSpan) {
            errorSpan.textContent = "Please enter your name (at least 2 characters) to confirm.";
          }
          if (nameInput) nameInput.focus();
          return;
        }
        if (errorSpan) errorSpan.textContent = "";
        confirmBtn.disabled = true;
        confirmBtn.textContent = "Reserving...";
        if (typeof callbacks.onReserve === "function") {
          callbacks.onReserve(book.id, readerName);
        }
      });
    }

    const cancelResBtn = container.querySelector("#btn-cancel-reservation");
    if (cancelResBtn) {
      cancelResBtn.addEventListener("click", function () {
        cancelResBtn.disabled = true;
        cancelResBtn.textContent = "Cancelling...";
        if (typeof callbacks.onCancelReservation === "function") {
          callbacks.onCancelReservation(book.id);
        }
      });
    }
  }

  window.LibraryComponents = {
    createBookCard: createBookCard,
    renderBookDetails: renderBookDetails,
    escapeHtml: escapeHtml,
    getStatusClass: getStatusClass,
  };
})(window);
