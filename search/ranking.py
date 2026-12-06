"""Combined relevance scoring, configurable weights, and match explanations."""

from search.fuzzy_search import compute_fuzzy_scores
from search.normalizer import normalize_isbn, normalize_text, split_csv_terms
from search.synonyms import (
    CHARACTER_SYNONYMS,
    GENRE_SYNONYMS,
    SETTING_SYNONYMS,
    THEME_SYNONYMS,
    TROPE_SYNONYMS,
)

DEFAULT_WEIGHTS = {
    "isbn_exact": 100.0,
    "exact_title": 50.0,
    "partial_title": 28.0,
    "fuzzy_title": 26.0,
    "author": 30.0,
    "fuzzy_author": 22.0,
    "category_genre": 18.0,
    "theme": 16.0,
    "trope": 16.0,
    "setting": 14.0,
    "character_trait": 16.0,
    "tag_keyword": 10.0,
    "description": 12.0,
    "reference_similarity": 20.0,
    "semantic": 22.0,
    "exclusion_penalty": 45.0,
}


def _collect_field_terms(book, field_name):
    return split_csv_terms(book.get(field_name, ""))


def _expand_concepts(concepts, syn_dict):
    expanded = set()
    for c in concepts:
        expanded.add(normalize_text(c))
        for syn in syn_dict.get(c, []):
            expanded.add(normalize_text(syn))
    return {x for x in expanded if x}


def score_book(parsed_query, book, semantic_score=0.0, weights=None):
    """Score a book against a parsed query and return (score, matched_attributes, explanation)."""
    w = weights or DEFAULT_WEIGHTS
    norm_q = parsed_query["normalized"]
    pos_q = parsed_query["positive_text"] or norm_q

    title_norm = normalize_text(book.get("title", ""))
    author_norm = normalize_text(book.get("author", ""))
    cat_norm = normalize_text(book.get("category", ""))
    desc_norm = normalize_text(book.get("description", ""))
    tags_norm = normalize_text(book.get("tags", ""))
    isbn_norm = normalize_isbn(book.get("isbn", ""))

    genres_text = normalize_text(f"{book.get('category', '')} {book.get('genres', '')} {book.get('subgenres', '')}")
    themes_text = normalize_text(f"{book.get('themes', '')} {book.get('tags', '')}")
    tropes_text = normalize_text(f"{book.get('tropes', '')} {book.get('tags', '')}")
    settings_text = normalize_text(f"{book.get('settings', '')} {book.get('description', '')}")
    traits_text = normalize_text(f"{book.get('character_traits', '')} {book.get('tags', '')} {book.get('description', '')}")

    combined_haystack = f"{title_norm} {author_norm} {genres_text} {themes_text} {tropes_text} {settings_text} {traits_text} {desc_norm}"

    score = 0.0
    matched_attributes = []
    reasons = []

    # 1. ISBN exact match
    if parsed_query["isbn"] and isbn_norm and parsed_query["isbn"] == isbn_norm:
        score += w["isbn_exact"]
        matched_attributes.append("isbn")
        reasons.append(f"ISBN match ({book.get('isbn')})")

    # 2. Exact / partial title match
    if pos_q and title_norm:
        if pos_q == title_norm:
            score += w["exact_title"]
            matched_attributes.append("exact_title")
            reasons.append("exact title match")
        elif pos_q in title_norm or (len(title_norm) >= 4 and title_norm in pos_q):
            score += w["partial_title"]
            matched_attributes.append("partial_title")
            reasons.append("title match")

    # 3. Author exact / partial match
    if pos_q and author_norm:
        if pos_q in author_norm or author_norm in pos_q:
            score += w["author"]
            matched_attributes.append("author")
            reasons.append(f"author match ({book.get('author')})")

    # 4. Fuzzy matching (handles typos and misspellings)
    fuzzy = compute_fuzzy_scores(parsed_query, book)
    if fuzzy["title_fuzzy"] >= 0.68 and "exact_title" not in matched_attributes:
        score += w["fuzzy_title"] * fuzzy["title_fuzzy"]
        matched_attributes.append("fuzzy_title")
        if "title match" not in reasons:
            reasons.append("close title match")
    if fuzzy["author_fuzzy"] >= 0.72 and "author" not in matched_attributes:
        score += w["fuzzy_author"] * fuzzy["author_fuzzy"]
        matched_attributes.append("fuzzy_author")
        if not any(r.startswith("author match") for r in reasons):
            reasons.append(f"close author match ({book.get('author')})")
    if fuzzy["category_fuzzy"] >= 0.80:
        score += w["category_genre"] * 0.6 * fuzzy["category_fuzzy"]
        matched_attributes.append("category")

    # 5. Structured NLP attribute overlaps
    genre_hits = []
    for g in parsed_query["genres"]:
        syns = _expand_concepts([g], GENRE_SYNONYMS)
        if any(s in genres_text or s in tags_norm for s in syns):
            genre_hits.append(g)
    if genre_hits:
        score += w["category_genre"] * min(2.0, len(genre_hits))
        matched_attributes.append("genre")
        reasons.append(f"genres: {', '.join(genre_hits)}")

    theme_hits = []
    for th in parsed_query["themes"]:
        syns = _expand_concepts([th], THEME_SYNONYMS)
        if any(s in themes_text or s in desc_norm for s in syns):
            theme_hits.append(th)
    if theme_hits:
        score += w["theme"] * min(2.5, len(theme_hits))
        matched_attributes.append("themes")
        reasons.append(f"themes: {', '.join(theme_hits)}")

    trope_hits = []
    for tr in parsed_query["tropes"]:
        syns = _expand_concepts([tr], TROPE_SYNONYMS)
        if any(s in tropes_text or s in desc_norm for s in syns):
            trope_hits.append(tr)
    if trope_hits:
        score += w["trope"] * min(2.5, len(trope_hits))
        matched_attributes.append("tropes")
        reasons.append(f"tropes: {', '.join(trope_hits)}")

    setting_hits = []
    for st in parsed_query["settings"]:
        syns = _expand_concepts([st], SETTING_SYNONYMS)
        if any(s in settings_text for s in syns):
            setting_hits.append(st)
    if setting_hits:
        score += w["setting"] * min(2.0, len(setting_hits))
        matched_attributes.append("settings")
        reasons.append(f"setting: {', '.join(setting_hits)}")

    trait_hits = []
    for ch in parsed_query["character_traits"]:
        syns = _expand_concepts([ch], CHARACTER_SYNONYMS)
        if any(s in traits_text for s in syns):
            trait_hits.append(ch)
    if trait_hits:
        score += w["character_trait"] * min(2.0, len(trait_hits))
        matched_attributes.append("character_traits")
        reasons.append(f"characters: {', '.join(trait_hits)}")

    # 6. Reference-title similarity ("similar to Harry Potter but darker")
    for ref in parsed_query["reference_titles"]:
        ref_tokens = [t for t in ref.split() if len(t) >= 3]
        if ref in tags_norm or ref in desc_norm:
            score += w["reference_similarity"]
            matched_attributes.append("similar_reference")
            reasons.append(f"similar to {ref}")
        elif ref_tokens and all(rt in combined_haystack for rt in ref_tokens):
            score += w["reference_similarity"] * 0.75
            matched_attributes.append("similar_reference")
            reasons.append(f"similar to {ref}")
        elif "harry potter" in ref and ("magic school" in tropes_text or "magical boarding school" in settings_text or "dark academia" in tropes_text):
            score += w["reference_similarity"] * 0.9
            matched_attributes.append("similar_reference")
            reasons.append("magic academy theme similar to Harry Potter")

    # 7. Residual keyword hits across title, author, category, tags, description
    kw_hits = 0
    desc_hits = 0
    for kw in parsed_query["keywords"]:
        if len(kw) < 2:
            continue
        if kw in title_norm or kw in author_norm or kw in cat_norm or kw in tags_norm:
            kw_hits += 1
        elif kw in desc_norm or kw in themes_text or kw in tropes_text:
            desc_hits += 1

    if kw_hits:
        score += w["tag_keyword"] * min(3.0, kw_hits * 0.85)
        if "keywords" not in matched_attributes:
            matched_attributes.append("keywords")
    if desc_hits:
        score += w["description"] * min(2.0, desc_hits * 0.65)
        if "description" not in matched_attributes:
            matched_attributes.append("description")
        if not reasons:
            reasons.append("description and metadata match")

    # 8. Semantic similarity (when model active)
    if semantic_score > 0.25:
        score += w["semantic"] * semantic_score
        matched_attributes.append("semantic")
        if not reasons:
            reasons.append("semantic meaning match")

    # 9. Exclusions ("without romance", "no horror")
    excluded_hit = False
    for ex in parsed_query["exclusions"]:
        ex_norm = normalize_text(ex)
        if not ex_norm:
            continue
        # If book explicitly notes "no romance", don't treat "no romance" in tags as having romance
        cleaned_meta_for_excl = combined_haystack.replace(f"no {ex_norm}", "").replace(f"without {ex_norm}", "")
        if f" {ex_norm} " in f" {cleaned_meta_for_excl} ":
            excluded_hit = True
            score -= w["exclusion_penalty"]
            reasons.append(f"excluded term '{ex_norm}' present")

    # Deduplicate matched_attributes
    dedup_attrs = []
    for a in matched_attributes:
        if a not in dedup_attrs:
            dedup_attrs.append(a)

    explanation = "; ".join(reasons) if reasons else "catalog match"
    return {
        "score": round(score, 2),
        "matched_attributes": dedup_attrs,
        "explanation": explanation,
        "excluded": excluded_hit,
    }
