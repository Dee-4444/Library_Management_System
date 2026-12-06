"""Genuine semantic search using Sentence Transformers with persistent SQLite embedding cache
and graceful fallback when models are unavailable or disabled."""

import hashlib
import logging
import os
import threading
import numpy as np

from utils import utc_now_iso

logger = logging.getLogger(__name__)

_MODEL_LOCK = threading.Lock()
_CACHED_MODEL = None
_CACHED_MODEL_NAME = None
_MODEL_LOAD_FAILED = False


def is_semantic_enabled(mode="auto"):
    """Determine whether semantic search should be attempted."""
    if mode in ("false", "0", "off", False):
        return False
    env_flag = os.environ.get("SEMANTIC_SEARCH_ENABLED", "auto").strip().lower()
    if env_flag in ("false", "0", "off", "no"):
        return False
    return True


def get_configured_model_name():
    return os.environ.get("SEMANTIC_MODEL_NAME", "all-MiniLM-L6-v2").strip() or "all-MiniLM-L6-v2"


def reset_semantic_cache():
    """Reset cached model state (useful for testing)."""
    global _CACHED_MODEL, _CACHED_MODEL_NAME, _MODEL_LOAD_FAILED
    with _MODEL_LOCK:
        _CACHED_MODEL = None
        _CACHED_MODEL_NAME = None
        _MODEL_LOAD_FAILED = False


def _load_model():
    """Lazy-load and cache SentenceTransformer model, returning None on failure."""
    global _CACHED_MODEL, _CACHED_MODEL_NAME, _MODEL_LOAD_FAILED
    model_name = get_configured_model_name()

    with _MODEL_LOCK:
        if _CACHED_MODEL is not None and _CACHED_MODEL_NAME == model_name:
            return _CACHED_MODEL
        if _MODEL_LOAD_FAILED and _CACHED_MODEL_NAME == model_name:
            return None

        try:
            from sentence_transformers import SentenceTransformer

            local_only = os.environ.get("SEMANTIC_LOCAL_FILES_ONLY", "false").strip().lower() in ("1", "true", "yes")
            try:
                model = SentenceTransformer(model_name, local_files_only=local_only)
            except TypeError:
                model = SentenceTransformer(model_name)
            _CACHED_MODEL = model
            _CACHED_MODEL_NAME = model_name
            _MODEL_LOAD_FAILED = False
            return model
        except Exception as exc:
            logger.warning("Semantic search model '%s' unavailable (%s); falling back to metadata/fuzzy search.", model_name, exc)
            _CACHED_MODEL = None
            _CACHED_MODEL_NAME = model_name
            _MODEL_LOAD_FAILED = True
            return None


def build_book_document_text(book):
    """Build rich descriptive text for embedding a book record."""
    parts = [
        f"Title: {book.get('title', '')}",
        f"Author: {book.get('author', '')}",
        f"Category: {book.get('category', '')}",
        f"Genres: {book.get('genres', '')} {book.get('subgenres', '')}",
        f"Themes: {book.get('themes', '')}",
        f"Tropes: {book.get('tropes', '')}",
        f"Settings: {book.get('settings', '')}",
        f"Characters: {book.get('character_traits', '')}",
        f"Tags: {book.get('tags', '')}",
        f"Description: {book.get('description', '')}",
    ]
    return " | ".join(p for p in parts if p.split(": ", 1)[1].strip())


def compute_semantic_similarities(conn, query_text, books, mode="auto"):
    """Return ({book_id: cosine_similarity_float}, semantic_active: bool).
    Persists and reuses book embeddings in `book_embeddings` so embeddings are not recomputed per query.
    Gracefully returns ({}, False) if disabled or model cannot initialize.
    """
    if not query_text or not books or not is_semantic_enabled(mode):
        return {}, False

    model = _load_model()
    if model is None:
        return {}, False

    model_name = get_configured_model_name()

    try:
        existing_rows = conn.execute(
            "SELECT book_id, model_name, embedding_blob, source_hash FROM book_embeddings"
        ).fetchall()
        cached_map = {r["book_id"]: r for r in existing_rows}

        to_encode = []
        vectors = {}

        for b in books:
            bid = b["id"]
            doc_text = build_book_document_text(b)
            src_hash = hashlib.sha256(doc_text.encode("utf-8")).hexdigest()[:32]
            cached = cached_map.get(bid)
            if cached and cached["model_name"] == model_name and cached["source_hash"] == src_hash:
                vec = np.frombuffer(cached["embedding_blob"], dtype=np.float32)
                if vec.size > 0:
                    vectors[bid] = vec
                    continue
            to_encode.append((bid, doc_text, src_hash))

        if to_encode:
            texts = [item[1] for item in to_encode]
            encoded = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
            now = utc_now_iso()
            for idx, (bid, _, src_hash) in enumerate(to_encode):
                vec = np.asarray(encoded[idx], dtype=np.float32)
                vectors[bid] = vec
                conn.execute(
                    """
                    INSERT INTO book_embeddings (book_id, model_name, embedding_blob, source_hash, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(book_id) DO UPDATE SET
                        model_name = excluded.model_name,
                        embedding_blob = excluded.embedding_blob,
                        source_hash = excluded.source_hash,
                        updated_at = excluded.updated_at
                    """,
                    (bid, model_name, vec.tobytes(), src_hash, now),
                )
            conn.commit()

        q_vec = np.asarray(
            model.encode([query_text], normalize_embeddings=True, show_progress_bar=False)[0],
            dtype=np.float32,
        )

        scores = {}
        for bid, b_vec in vectors.items():
            if b_vec.shape == q_vec.shape:
                sim = float(np.dot(q_vec, b_vec))
                scores[bid] = max(0.0, min(1.0, sim))
        return scores, True
    except Exception as exc:
        logger.warning("Semantic similarity computation failed (%s); falling back.", exc)
        return {}, False
