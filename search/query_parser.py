"""Natural-language query parser extracting structured search intents and exclusions."""

import re
from search.normalizer import normalize_isbn, normalize_text, tokenize
from search.synonyms import (
    CHARACTER_SYNONYMS,
    DARKER_MODIFIERS,
    EXCLUSION_PATTERNS,
    GENRE_SYNONYMS,
    LIGHTER_MODIFIERS,
    SETTING_SYNONYMS,
    SIMILARITY_CUES,
    THEME_SYNONYMS,
    TROPE_SYNONYMS,
)


def _match_dictionary_concepts(text, dictionary):
    """Return canonical keys whose synonym phrases appear in normalized text."""
    matched = []
    padded = f" {text} "
    for canonical, variants in dictionary.items():
        for variant in variants:
            v_norm = normalize_text(variant)
            if v_norm and f" {v_norm} " in padded:
                matched.append(canonical)
                break
    return matched


def parse_query(raw_query):
    """Parse a user query (keyword, ISBN, title, or conversational natural-language)
    into structured intents, exclusions, reference titles, and residual keywords.
    """
    raw = str(raw_query or "").strip()
    norm = normalize_text(raw)
    isbn_candidate = normalize_isbn(raw)

    exclusions = []
    positive_text = norm

    # Extract exclusion clauses such as "without romance", "no horror", "not YA"
    exclusion_regex = re.compile(
        r"\b(?:" + "|".join(EXCLUSION_PATTERNS) + r")\s+([a-z0-9\s]{2,35}?)(?=$|\b(?:and|or|with|but)\b)"
    )
    for match in exclusion_regex.finditer(norm):
        phrase = match.group(1).strip()
        if phrase:
            exclusions.append(phrase)
            # Also map excluded phrase to canonical genres/themes if applicable
            exclusions.extend(_match_dictionary_concepts(phrase, GENRE_SYNONYMS))
            exclusions.extend(_match_dictionary_concepts(phrase, THEME_SYNONYMS))
            exclusions.extend(_match_dictionary_concepts(phrase, TROPE_SYNONYMS))

    if exclusions:
        positive_text = exclusion_regex.sub(" ", norm)
        positive_text = re.sub(r"\s+", " ", positive_text).strip()

    # Extract "similar to <title>" / "like <title>" cues
    reference_titles = []
    modifiers = []
    for cue in SIMILARITY_CUES:
        cue_match = re.search(
            rf"\b{re.escape(cue)}\s+([a-z0-9'\s]{{2,50}}?)(?=$|\b(?:but|with|without|except|and\s+darker|and\s+lighter)\b)",
            positive_text,
        )
        if cue_match:
            ref = cue_match.group(1).strip()
            if ref:
                reference_titles.append(ref)

    for mod in DARKER_MODIFIERS:
        if re.search(rf"\b{re.escape(mod)}\b", positive_text):
            modifiers.append(mod)
    for mod in LIGHTER_MODIFIERS:
        if re.search(rf"\b{re.escape(mod)}\b", positive_text):
            modifiers.append(mod)

    genres = _match_dictionary_concepts(positive_text, GENRE_SYNONYMS)
    themes = _match_dictionary_concepts(positive_text, THEME_SYNONYMS)
    tropes = _match_dictionary_concepts(positive_text, TROPE_SYNONYMS)
    settings = _match_dictionary_concepts(positive_text, SETTING_SYNONYMS)
    character_traits = _match_dictionary_concepts(positive_text, CHARACTER_SYNONYMS)

    # If user says "similar to X but darker", also boost dark fantasy / dark academia / morally grey
    if any(m in DARKER_MODIFIERS for m in modifiers):
        if "dark fantasy" not in genres:
            genres.append("dark fantasy")
        if "dark academia" not in tropes:
            tropes.append("dark academia")

    keywords = tokenize(positive_text, remove_stopwords=True)
    # Deduplicate while preserving order
    def _dedup(seq):
        seen = set()
        out = []
        for item in seq:
            if item and item not in seen:
                seen.add(item)
                out.append(item)
        return out

    is_natural_language = bool(
        len(tokenize(norm)) >= 4
        or genres
        or themes
        or tropes
        or settings
        or character_traits
        or exclusions
        or reference_titles
    )

    return {
        "raw": raw,
        "normalized": norm,
        "positive_text": positive_text,
        "isbn": isbn_candidate,
        "genres": _dedup(genres),
        "themes": _dedup(themes),
        "tropes": _dedup(tropes),
        "settings": _dedup(settings),
        "character_traits": _dedup(character_traits),
        "exclusions": _dedup(exclusions),
        "reference_titles": _dedup(reference_titles),
        "modifiers": _dedup(modifiers),
        "keywords": _dedup(keywords),
        "is_natural_language": is_natural_language,
    }
