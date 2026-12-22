"""Embedding back-ends.

Production: Ollama's /api/embed with a small embedding model, so the laptop
runs one inference server for both Qwen and embeddings. The default model is
`all-minilm` (about 46 MB, 384 dimensions); it must be pulled once with
`ollama pull all-minilm`. Without it, retrieval runs keyword-only.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

import httpx

from app.core.errors import AgentError


class EmbeddingUnavailable(AgentError):
    code = "embedding_unavailable"
    retryable = True


class Embedder(Protocol):
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbedder:
    def __init__(self, base_url: str, model: str = "all-minilm", timeout: float = 60.0, batch: int = 32) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._timeout = timeout
        self._batch = batch

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self._batch):
            part = texts[i : i + self._batch]
            try:
                r = httpx.post(f"{self.base_url}/api/embed", json={"model": self.model, "input": part,
                                                                    "keep_alive": "10m"}, timeout=self._timeout)
                r.raise_for_status()
                vectors = r.json()["embeddings"]
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                raise EmbeddingUnavailable(f"Ollama embedding failed: {exc}", detail={"model": self.model}) from exc
            if len(vectors) != len(part):
                raise EmbeddingUnavailable("Ollama returned the wrong number of embeddings")
            out.extend(vectors)
        return out


class HashingEmbedder:
    """Deterministic bag-of-words hashing. A test double, not a semantic model."""

    model = "hashing-256"

    def __init__(self, dims: int = 256) -> None:
        self.dims = dims

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            v = [0.0] * self.dims
            for token in re.findall(r"[a-z0-9+#.]+", text.lower()):
                h = int(hashlib.md5(token.encode()).hexdigest(), 16)
                v[h % self.dims] += 1.0 if (h >> 8) & 1 else -1.0
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            vectors.append([x / norm for x in v])
        return vectors


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
