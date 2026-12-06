"""Query and text normalization utilities for book search."""

import re
import unicodedata

# Common conversational filler words (negation markers are intentionally excluded so query_parser can detect exclusions)
STOPWORDS = {
    "a",
    "an",
    "the",
    "book",
    "books",
    "novel",
    "novels",
    "story",
    "stories",
    "fiction",
    "read",
    "reads",
    "reading",
    "about",
    "with",
    "featuring",
    "having",
    "that",
    "has",
    "have",
    "are",
    "is",
    "was",
    "were",
    "for",
    "from",
    "into",
    "onto",
    "and",
    "or",
    "of",
    "in",
    "on",
    "at",
    "to",
    "me",
    "find",
    "show",
    "looking",
    "want",
    "recommend",
    "recommendations",
    "something",
    "anything",
    "set",
    "setting",
    "settings",
    "protagonist",
    "protagonists",
    "character",
    "characters",
    "main",
    "lead",
    "leads",
    "style",
    "vibe",
    "vibes",
    "type",
    "kind",
    "but",
    "more",
    "very",
    "really",
}


def strip_accents(text):
    if not text:
        return ""
    norm = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def normalize_text(text):
    """Lowercase, strip accents, convert hyphens/punctuation to spaces, collapse whitespace."""
    cleaned = strip_accents(str(text or "")).lower()
    cleaned = cleaned.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    cleaned = re.sub(r"[-_/]+", " ", cleaned)
    cleaned = re.sub(r"[^\w\s']", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def tokenize(text, remove_stopwords=False):
    """Tokenize normalized text into word tokens."""
    norm = normalize_text(text)
    if not norm:
        return []
    tokens = [t.strip("'") for t in norm.split() if t.strip("'")]
    if remove_stopwords:
        tokens = [t for t in tokens if t not in STOPWORDS]
    return tokens


def normalize_isbn(text):
    """Extract candidate ISBN digits/X if the query looks like an ISBN."""
    raw = re.sub(r"[\s\-]", "", str(text or "")).upper()
    if re.match(r"^(97[89])?\d{9}[\dX]$", raw):
        return raw
    return ""


def split_csv_terms(raw_text):
    """Split comma-separated metadata strings into normalized clean terms."""
    if not raw_text:
        return []
    return [normalize_text(part) for part in str(raw_text).split(",") if normalize_text(part)]
