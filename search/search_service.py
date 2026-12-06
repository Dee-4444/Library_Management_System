"""Unified intelligent search service orchestrating filters, NLP parsing,
fuzzy matching, semantic similarity, ranking, and pagination."""

from search.normalizer import normalize_text
from search.query_parser import parse_query
from search.ranking import score_book
from search.semantic_search import compute_semantic_similarities
from services.inventory_service import get_book_copies_map


def _fetch_enriched_books(conn, include_archived=False):
    """Load non-archived books joined with structured book_metadata."""
    where = "" if include_archived else "WHERE b.is_archived = 0"
    rows = conn.execute(
        f"""
        SELECT b.*,
               COALESCE(bm.genres, '') AS genres,
               COALESCE(bm.subgenres, '') AS subgenres,
               COALESCE(bm.themes, '') AS themes,
               COALESCE(bm.tropes, '') AS tropes,
               COALESCE(bm.settings, '') AS settings,
               COALESCE(bm.character_traits, '') AS character_traits
        FROM books b
        LEFT JOIN book_metadata bm ON bm.book_id = b.id
        {where}
        ORDER BY b.id ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def _passes_structured_filters(book, branch_copies, filters):
    """Apply exact/structured filters before or alongside relevance ranking."""
    category = normalize_text(filters.get("category", ""))
    if category and category != "all":
        if normalize_text(book.get("category", "")) != category:
            return False

    genre = normalize_text(filters.get("genre", ""))
    if genre and genre != "all":
        genre_hay = normalize_text(
            f"{book.get('category', '')} {book.get('genres', '')} {book.get('subgenres', '')}"
        )
        if genre not in genre_hay:
            return False

    author = normalize_text(filters.get("author", ""))
    if author:
        if author not in normalize_text(book.get("author", "")):
            return False

    language = normalize_text(filters.get("language", ""))
    if language and language != "all":
        if normalize_text(book.get("language", "English")) != language:
            return False

    themes_filter = normalize_text(filters.get("themes", ""))
    if themes_filter:
        th_hay = normalize_text(f"{book.get('themes', '')} {book.get('tags', '')} {book.get('tropes', '')}")
        if themes_filter not in th_hay:
            return False

    tags_filter = normalize_text(filters.get("tags", ""))
    if tags_filter:
        tg_hay = normalize_text(f"{book.get('tags', '')} {book.get('themes', '')} {book.get('tropes', '')}")
        if tags_filter not in tg_hay:
            return False

    shelf = normalize_text(filters.get("shelf", ""))
    if shelf:
        if normalize_text(book.get("shelf_section", "")) != shelf:
            return False

    library_id = filters.get("library_id")
    availability = normalize_text(filters.get("availability", ""))

    if library_id:
        try:
            lib_id_int = int(library_id)
        except (TypeError, ValueError):
            lib_id_int = None
        if lib_id_int:
            matching_branch = [c for c in branch_copies if c["library_id"] == lib_id_int]
            if not matching_branch or sum(c["total_copies"] or 0 for c in matching_branch) == 0:
                return False
            if availability and availability != "all":
                b_stat = matching_branch[0]
                if availability == "available" and (b_stat.get("available_copies") or 0) <= 0:
                    return False
                if availability == "reserved" and (b_stat.get("reserved_copies") or 0) <= 0:
                    return False
                if availability in ("borrowed / checked out", "checked out") and (b_stat.get("borrowed_copies") or 0) <= 0:
                    return False
        return True

    if availability and availability != "all":
        if normalize_text(book.get("availability", "")) != availability:
            return False

    return True


def search_books(
    conn,
    query="",
    filters=None,
    actor_id=None,
    semantic_mode="auto",
    page=1,
    per_page=50,
):
    """Search books using structured filters, NLP parsing, RapidFuzz fuzzy matching,
    and optional Sentence Transformer semantic similarity with graceful fallback.
    """
    filters = filters or {}
    raw_query = (query or "").strip()
    page = max(1, int(page or 1))
    per_page = max(1, min(int(per_page or 50), 100))

    all_books = _fetch_enriched_books(conn, include_archived=False)
    copies_map = get_book_copies_map(conn, [b["id"] for b in all_books])

    # Apply hard filters first
    filtered_books = [
        b for b in all_books if _passes_structured_filters(b, copies_map.get(b["id"], []), filters)
    ]

    parsed = parse_query(raw_query) if raw_query else None
    semantic_scores = {}
    semantic_active = False

    if raw_query and filtered_books:
        semantic_scores, semantic_active = compute_semantic_similarities(
            conn, raw_query, filtered_books, mode=semantic_mode
        )

    scored_results = []
    for b in filtered_books:
        branches = copies_map.get(b["id"], [])
        total_copies = sum(c["total_copies"] or 0 for c in branches)
        available_copies = sum(c["available_copies"] or 0 for c in branches)

        book_item = dict(b)
        book_item["is_reserved_by_me"] = (
            book_item["availability"] == "Reserved" and book_item.get("reserved_by") == actor_id
        )
        book_item["can_reserve"] = available_copies > 0 or book_item["availability"] == "Available"
        book_item["tags_list"] = [t.strip() for t in (book_item.get("tags") or "").split(",") if t.strip()]
        book_item["branch_availability"] = branches
        book_item["total_copies"] = total_copies
        book_item["available_copies"] = available_copies

        if not raw_query:
            book_item["relevance_score"] = 1.0
            book_item["matched_attributes"] = ["filter"]
            book_item["match_explanation"] = "Matched catalog filters"
            scored_results.append(book_item)
            continue

        sem_s = semantic_scores.get(b["id"], 0.0)
        rank = score_book(parsed, b, semantic_score=sem_s)

        # Keep threshold reasonable so weak unrelated noise is filtered out
        min_threshold = 7.0 if not semantic_active else 6.5
        if rank["excluded"] or rank["score"] < min_threshold:
            continue

        book_item["relevance_score"] = rank["score"]
        book_item["matched_attributes"] = rank["matched_attributes"]
        book_item["match_explanation"] = rank["explanation"]
        scored_results.append(book_item)

    if raw_query:
        scored_results.sort(key=lambda item: (-item["relevance_score"], item["id"]))

    total = len(scored_results)
    total_pages = max(1, (total + per_page - 1) // per_page)
    start = (page - 1) * per_page
    paginated = scored_results[start : start + per_page]

    return {
        "books": paginated,
        "count": total,
        "page": page,
        "per_page": per_page,
        "total_pages": total_pages,
        "query": raw_query,
        "parsed_intent": parsed,
        "semantic_active": semantic_active,
    }
