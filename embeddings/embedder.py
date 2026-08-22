"""Pluggable embedding providers.

Three providers are supported and selected through EMBEDDING_PROVIDER:

* ``sentence-transformers`` (default) — local model, best quality, needs the model files;
* ``openai`` — hosted embeddings, needs OPENAI_API_KEY;
* ``hashing`` — a dependency-free lexical fallback (hashed word and character n-grams).

The hashing provider keeps the platform runnable offline, but it is lexical rather than
semantic. Anything built on it is labelled as degraded in the interface so that retrieval
quality is never overstated.
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Iterable, List, Optional, Sequence

import numpy as np

from config.settings import settings
from utils.logging_utils import get_logger
from utils.text import STOPWORDS, tokenise

log = get_logger(__name__)
_TOKEN_RE = re.compile(r"[a-z0-9]+")


class BaseEmbedder:
    name: str = "base"
    dim: int = 0
    degraded: bool = False

    def encode(self, texts: Sequence[str]) -> np.ndarray:  # pragma: no cover - interface
        raise NotImplementedError

    def encode_one(self, text: str) -> np.ndarray:
        return self.encode([text])[0]

    @staticmethod
    def _normalise(matrix: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return matrix / norms


class HashingEmbedder(BaseEmbedder):
    """Hashed bag-of-features embedding: words, bigrams and character 4-grams."""

    degraded = True

    def __init__(self, dim: Optional[int] = None):
        self.dim = int(dim or settings.hashing_dim)
        self.name = f"hashing-{self.dim}"

    def _bucket(self, feature: str) -> int:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        return int.from_bytes(digest, "big") % self.dim

    def _features(self, text: str) -> Iterable[tuple[str, float]]:
        tokens = [t for t in tokenise(text) if t not in STOPWORDS]
        for token in tokens:
            yield token, 1.0
        for first, second in zip(tokens, tokens[1:]):
            yield f"{first}_{second}", 1.2
        compact = "".join(_TOKEN_RE.findall((text or "").lower()))
        for index in range(0, max(0, len(compact) - 3), 2):
            yield compact[index : index + 4], 0.4

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        matrix = np.zeros((len(texts), self.dim), dtype="float32")
        for row, text in enumerate(texts):
            for feature, weight in self._features(text or ""):
                matrix[row, self._bucket(feature)] += weight
        matrix = np.sign(matrix) * np.log1p(np.abs(matrix))  # damp frequent features
        return self._normalise(matrix)


class SentenceTransformerEmbedder(BaseEmbedder):
    def __init__(self, model_name: Optional[str] = None):
        from sentence_transformers import SentenceTransformer  # imported lazily

        self.model_name = model_name or settings.embedding_model
        self._model = SentenceTransformer(self.model_name)
        # The accessor was renamed in sentence-transformers 5; support both.
        getter = getattr(self._model, "get_embedding_dimension", None) or self._model.get_sentence_embedding_dimension
        self.dim = int(getter())
        self.name = self.model_name

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        vectors = self._model.encode(
            list(texts),
            batch_size=settings.embedding_batch_size,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return np.asarray(vectors, dtype="float32")


class OpenAIEmbedder(BaseEmbedder):
    def __init__(self, model_name: Optional[str] = None):
        from openai import OpenAI  # imported lazily

        if not settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        self._client = OpenAI(api_key=settings.openai_api_key)
        self.model_name = model_name or (
            settings.embedding_model if "text-embedding" in settings.embedding_model else "text-embedding-3-small"
        )
        self.name = self.model_name
        self.dim = 1536 if "3-small" in self.model_name else 3072

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        vectors: List[List[float]] = []
        batch = max(1, settings.embedding_batch_size)
        for start in range(0, len(texts), batch):
            window = [t or " " for t in texts[start : start + batch]]
            response = self._client.embeddings.create(model=self.model_name, input=window)
            vectors.extend([item.embedding for item in response.data])
        matrix = np.asarray(vectors, dtype="float32")
        self.dim = matrix.shape[1]
        return self._normalise(matrix)


_CACHE: dict[str, BaseEmbedder] = {}


def get_embedder(provider: Optional[str] = None, allow_fallback: bool = True) -> BaseEmbedder:
    """Return the configured embedder, falling back to hashing when unavailable."""
    choice = (provider or settings.embedding_provider or "hashing").lower()
    if choice in _CACHE:
        return _CACHE[choice]

    embedder: BaseEmbedder
    try:
        if choice in {"sentence-transformers", "st", "local"}:
            embedder = SentenceTransformerEmbedder()
        elif choice == "openai":
            embedder = OpenAIEmbedder()
        elif choice == "hashing":
            embedder = HashingEmbedder()
        else:
            raise ValueError(f"Unknown embedding provider: {choice}")
    except Exception as exc:
        if not allow_fallback:
            raise
        log.warning("Embedding provider '%s' unavailable (%s). Falling back to hashing.", choice, exc)
        embedder = HashingEmbedder()

    _CACHE[choice] = embedder
    return embedder


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denominator == 0:
        return 0.0
    return float(np.dot(a, b) / denominator)


def softmax(scores: Sequence[float]) -> List[float]:
    if not scores:
        return []
    largest = max(scores)
    exponentials = [math.exp(score - largest) for score in scores]
    total = sum(exponentials) or 1.0
    return [value / total for value in exponentials]
