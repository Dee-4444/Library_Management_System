"""Fuzzy string matching using RapidFuzz without distorting proper nouns."""

from rapidfuzz import fuzz
from search.normalizer import normalize_text, tokenize


def compute_fuzzy_scores(parsed_query, book_record):
    """Compute fuzzy similarity scores (0.0 - 1.0) for title, author, category, and tags."""
    query_text = parsed_query["positive_text"] or parsed_query["normalized"]
    if not query_text:
        return {"title_fuzzy": 0.0, "author_fuzzy": 0.0, "category_fuzzy": 0.0, "matched_fields": []}

    title_norm = normalize_text(book_record.get("title", ""))
    author_norm = normalize_text(book_record.get("author", ""))
    cat_norm = normalize_text(book_record.get("category", ""))
    tags_norm = normalize_text(book_record.get("tags", ""))

    # Combine partial, token_set, and WRatio carefully
    title_score = 0.0
    if title_norm:
        w = fuzz.WRatio(query_text, title_norm)
        tset = fuzz.token_set_ratio(query_text, title_norm)
        part = fuzz.partial_ratio(query_text, title_norm) if len(query_text) >= 4 else 0
        # Guard short queries against inflated partial ratios
        best_title = max(w, tset * 0.96, part * (0.9 if len(query_text) >= 6 else 0.7))
        if best_title >= 68:
            title_score = min(1.0, best_title / 100.0)

    # Also evaluate reference titles ("similar to Harry Potter")
    for ref in parsed_query.get("reference_titles", []):
        if title_norm:
            ref_sim = max(fuzz.token_set_ratio(ref, title_norm), fuzz.WRatio(ref, title_norm))
            if ref_sim >= 70:
                title_score = max(title_score, min(1.0, (ref_sim / 100.0) * 0.9))

    author_score = 0.0
    if author_norm:
        # Check full query and individual keyword chunks against author (handles "Agatha cristie mystery")
        candidates = [query_text] + [
            " ".join(parsed_query["keywords"][i : i + 2])
            for i in range(max(0, len(parsed_query["keywords"]) - 1))
        ] + parsed_query["keywords"]
        best_author = 0.0
        for cand in candidates:
            if len(cand) < 4:
                continue
            sim = max(fuzz.WRatio(cand, author_norm), fuzz.token_set_ratio(cand, author_norm))
            if sim > best_author:
                best_author = sim
        if best_author >= 72:
            author_score = min(1.0, best_author / 100.0)

    cat_score = 0.0
    cat_hay = f"{cat_norm} {tags_norm}".strip()
    if cat_hay:
        for kw in parsed_query["keywords"]:
            if len(kw) < 4:
                continue
            sim = fuzz.partial_ratio(kw, cat_hay) if len(kw) >= 5 else fuzz.ratio(kw, cat_norm)
            if sim >= 80:
                cat_score = max(cat_score, min(1.0, sim / 100.0))

    matched_fields = []
    if title_score >= 0.68:
        matched_fields.append("fuzzy_title")
    if author_score >= 0.72:
        matched_fields.append("fuzzy_author")
    if cat_score >= 0.80:
        matched_fields.append("fuzzy_category")

    return {
        "title_fuzzy": round(title_score, 4),
        "author_fuzzy": round(author_score, 4),
        "category_fuzzy": round(cat_score, 4),
        "matched_fields": matched_fields,
    }
