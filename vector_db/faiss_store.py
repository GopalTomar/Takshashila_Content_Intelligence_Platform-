"""Persistent vector store.

Uses FAISS (inner product on L2-normalised vectors) when the library is installed and
falls back to a NumPy brute-force index otherwise. Both back-ends persist to disk and
expose the same interface, so the rest of the platform does not care which is active.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import numpy as np

from config.settings import settings
from utils.logging_utils import get_logger

log = get_logger(__name__)

try:  # pragma: no cover - optional dependency
    import faiss  # type: ignore

    FAISS_AVAILABLE = True
except Exception:  # pragma: no cover
    faiss = None  # type: ignore
    FAISS_AVAILABLE = False


class VectorStore:
    def __init__(self, name: str = "kb", dim: Optional[int] = None, directory: Optional[Path] = None):
        self.name = name
        self.directory = Path(directory or settings.vector_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.meta_path = self.directory / f"{name}.meta.json"
        self.vectors_path = self.directory / f"{name}.vectors.npy"
        self.index_path = self.directory / f"{name}.faiss"
        self.ids: List[str] = []
        self.dim = dim or 0
        self.model = ""
        self._matrix: Optional[np.ndarray] = None
        self._index = None
        self.backend = "faiss" if FAISS_AVAILABLE else "numpy"
        self.load()

    # ------------------------------------------------------------------ io --
    def load(self) -> None:
        if self.meta_path.exists():
            meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
            self.ids = meta.get("ids", [])
            self.dim = meta.get("dim", self.dim)
            self.model = meta.get("model", "")
            self.backend = meta.get("backend", self.backend)
        if self.vectors_path.exists():
            self._matrix = np.load(self.vectors_path).astype("float32")
        if FAISS_AVAILABLE and self.index_path.exists():
            try:
                self._index = faiss.read_index(str(self.index_path))
                self.backend = "faiss"
            except Exception as exc:  # pragma: no cover
                log.warning("Could not read FAISS index (%s); using NumPy back-end", exc)
                self._index = None
                self.backend = "numpy"

    def save(self) -> None:
        self.meta_path.write_text(
            json.dumps({"ids": self.ids, "dim": self.dim, "model": self.model, "backend": self.backend}, ensure_ascii=False),
            encoding="utf-8",
        )
        if self._matrix is not None:
            np.save(self.vectors_path, self._matrix)
        if FAISS_AVAILABLE and self._index is not None:
            faiss.write_index(self._index, str(self.index_path))

    # --------------------------------------------------------------- build --
    def rebuild(self, ids: Sequence[str], vectors: np.ndarray, model: str) -> None:
        """Replace the index wholesale. Rows of `vectors` align with `ids`."""
        matrix = np.ascontiguousarray(np.asarray(vectors, dtype="float32"))
        if matrix.ndim != 2 or matrix.shape[0] != len(ids):
            raise ValueError("Vector matrix does not align with the id list")
        self.ids = list(ids)
        self.dim = int(matrix.shape[1])
        self.model = model
        self._matrix = matrix
        if FAISS_AVAILABLE and len(ids):
            index = faiss.IndexFlatIP(self.dim)
            index.add(matrix)
            self._index = index
            self.backend = "faiss"
        else:
            self._index = None
            self.backend = "numpy"
        self.save()
        log.info("Vector store '%s' rebuilt: %s vectors, dim %s, backend %s", self.name, len(ids), self.dim, self.backend)

    def add(self, ids: Sequence[str], vectors: np.ndarray, model: str) -> None:
        """Append vectors, replacing any ids already present."""
        matrix = np.asarray(vectors, dtype="float32")
        if self._matrix is None or not self.ids:
            self.rebuild(ids, matrix, model)
            return
        keep = [i for i, existing in enumerate(self.ids) if existing not in set(ids)]
        base_ids = [self.ids[i] for i in keep]
        base_matrix = self._matrix[keep] if keep else np.zeros((0, matrix.shape[1]), dtype="float32")
        self.rebuild(base_ids + list(ids), np.vstack([base_matrix, matrix]), model)

    # -------------------------------------------------------------- search --
    def search(self, query_vector: np.ndarray, top_k: int = 10) -> List[Tuple[str, float]]:
        if self._matrix is None or not len(self.ids):
            return []
        query = np.asarray(query_vector, dtype="float32").reshape(1, -1)
        norm = float(np.linalg.norm(query))
        if norm:
            query = query / norm
        limit = min(top_k, len(self.ids))
        if self._index is not None:
            scores, indices = self._index.search(query, limit)
            return [(self.ids[idx], float(score)) for idx, score in zip(indices[0], scores[0]) if idx >= 0]
        scores = (self._matrix @ query.T).ravel()
        order = np.argsort(-scores)[:limit]
        return [(self.ids[int(idx)], float(scores[int(idx)])) for idx in order]

    def vector_for(self, item_id: str) -> Optional[np.ndarray]:
        if self._matrix is None or item_id not in self.ids:
            return None
        return self._matrix[self.ids.index(item_id)]

    @property
    def size(self) -> int:
        return len(self.ids)

    def clear(self) -> None:
        self.ids = []
        self._matrix = None
        self._index = None
        for path in (self.meta_path, self.vectors_path, self.index_path):
            if path.exists():
                path.unlink()
