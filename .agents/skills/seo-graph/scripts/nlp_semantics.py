#!/usr/bin/env python3
"""Shared NLP utilities for SEO graph scripts."""

from __future__ import annotations

import os
import hashlib
import tempfile
import re
from functools import lru_cache
from pathlib import Path
from typing import Sequence


def _missing_dependency(pkg: str, import_name: str | None = None) -> None:
    dep = import_name or pkg
    raise SystemExit(
        f"Missing dependency '{dep}'. Install skill deps with: "
        f"pip install -r {Path(__file__).resolve().parents[1] / 'requirements.txt'}"
    )


try:
    import numpy as np
except ImportError:
    _missing_dependency("numpy")

try:
    import spacy
except ImportError:
    _missing_dependency("spacy")

try:
    from sentence_transformers import SentenceTransformer
except ImportError:
    SentenceTransformer = None


DEFAULT_SPACY_MODEL = os.environ.get("SEO_GRAPH_SPACY_MODEL", "en_core_web_sm")
DEFAULT_EMBEDDING_MODEL = os.environ.get("SEO_GRAPH_EMBED_MODEL", "all-MiniLM-L6-v2")
FALLBACK_VECTOR_DIM = 512
TOKEN_RE = re.compile(r"[a-z0-9']+")


def _default_model_cache_dir() -> Path:
    override = os.environ.get("SEO_GRAPH_MODEL_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path(tempfile.gettempdir()) / "seo-graph-model-cache"


_cache_dir = _default_model_cache_dir()
os.environ.setdefault("HF_HOME", str(_cache_dir))
os.environ.setdefault("SENTENCE_TRANSFORMERS_HOME", str(_cache_dir / "sentence-transformers"))


def normalize_semantic_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


@lru_cache(maxsize=1)
def get_spacy_nlp(model_name: str = DEFAULT_SPACY_MODEL):
    if os.getenv("SEO_GRAPH_SEMANTIC_MODE") == "lexical":
        nlp = spacy.blank("en")
        nlp.add_pipe("sentencizer")
        return nlp
    try:
        return spacy.load(model_name)
    except OSError as exc:
        raise RuntimeError(f"Missing spaCy model {model_name}. Install it or explicitly select SEO_GRAPH_SEMANTIC_MODE=lexical (no NER).") from exc


@lru_cache(maxsize=1)
def get_embedding_model(model_name: str = DEFAULT_EMBEDDING_MODEL) -> SentenceTransformer:
    if SentenceTransformer is None:
        raise RuntimeError("sentence_transformers_unavailable")
    return SentenceTransformer(model_name)


def _fallback_tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(normalize_semantic_text(text).lower())


def _fallback_embed(text: str) -> np.ndarray:
    vector = np.zeros(FALLBACK_VECTOR_DIM, dtype=np.float32)
    tokens = _fallback_tokens(text)
    if not tokens:
        return vector

    for token in tokens:
        vector[int.from_bytes(hashlib.sha256(token.encode()).digest()[:8], "big") % FALLBACK_VECTOR_DIM] += 1.0

    norm = float(np.linalg.norm(vector))
    if norm > 0:
        vector /= norm
    return vector


class SemanticScorer:
    """Sentence-embedding scorer with in-memory vector caching."""

    def __init__(self, model_name: str = DEFAULT_EMBEDDING_MODEL) -> None:
        self._cache: dict[str, np.ndarray] = {}
        self._use_fallback = os.getenv("SEO_GRAPH_SEMANTIC_MODE") == "lexical"
        if self._use_fallback:
            self.model = None
            self.dimension = FALLBACK_VECTOR_DIM
        else:
            try:
                self.model = get_embedding_model(model_name)
                self.dimension = int(self.model.get_sentence_embedding_dimension())
            except Exception as exc:
                raise RuntimeError("Embedding model unavailable. Install sentence-transformers and its model, or explicitly select SEO_GRAPH_SEMANTIC_MODE=lexical.") from exc

    def _cache_key(self, text: str) -> str:
        return normalize_semantic_text(text).lower()

    def embed(self, text: str) -> np.ndarray:
        key = self._cache_key(text)
        if not key:
            return np.zeros(self.dimension, dtype=np.float32)
        existing = self._cache.get(key)
        if existing is not None:
            return existing

        if self._use_fallback:
            vector = _fallback_embed(text)
            self._cache[key] = vector
            return vector

        encoded = self.model.encode(
            [normalize_semantic_text(text)],
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        vector = np.asarray(encoded[0], dtype=np.float32)
        self._cache[key] = vector
        return vector

    def embed_many(self, texts: Sequence[str]) -> list[np.ndarray]:
        missing: list[str] = []
        for text in texts:
            key = self._cache_key(text)
            if key and key not in self._cache:
                missing.append(text)

        if missing:
            if self._use_fallback:
                for item in missing:
                    self._cache[self._cache_key(item)] = _fallback_embed(item)
            else:
                encoded = self.model.encode(
                    [normalize_semantic_text(item) for item in missing],
                    convert_to_numpy=True,
                    normalize_embeddings=True,
                    show_progress_bar=False,
                )
                for item, vector in zip(missing, encoded):
                    self._cache[self._cache_key(item)] = np.asarray(vector, dtype=np.float32)

        vectors: list[np.ndarray] = []
        for text in texts:
            key = self._cache_key(text)
            vectors.append(self._cache.get(key, np.zeros(self.dimension, dtype=np.float32)))
        return vectors

    def similarity(self, text_a: str, text_b: str) -> float:
        key_a = self._cache_key(text_a)
        key_b = self._cache_key(text_b)
        if not key_a or not key_b:
            return 0.0

        vector_a = self.embed(text_a)
        vector_b = self.embed(text_b)
        score = float(np.dot(vector_a, vector_b))
        return max(0.0, min(1.0, score))

    def similarities(self, query_text: str, candidate_texts: Sequence[str]) -> list[float]:
        if not candidate_texts:
            return []
        if not self._cache_key(query_text):
            return [0.0 for _ in candidate_texts]

        query_vector = self.embed(query_text)
        candidate_vectors = self.embed_many(candidate_texts)
        scores = [float(np.dot(query_vector, vector)) for vector in candidate_vectors]
        return [max(0.0, min(1.0, item)) for item in scores]

    def best_match(self, query_text: str, candidate_texts: Sequence[str]) -> tuple[str, float]:
        if not candidate_texts:
            return "", 0.0

        scores = self.similarities(query_text, candidate_texts)
        if not scores:
            return "", 0.0

        best_idx = max(range(len(scores)), key=lambda idx: scores[idx])
        return candidate_texts[best_idx], float(scores[best_idx])
