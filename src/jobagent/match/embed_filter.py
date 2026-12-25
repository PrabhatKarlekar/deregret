"""Pass-1 local embedding similarity filter using Ollama `nomic-embed-text`."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import httpx
import numpy as np

EmbedFn = Callable[[str], list[float]]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity in [-1, 1], returning 0.0 for empty or zero vectors."""
    a = np.asarray(vec_a, dtype=np.float64)
    b = np.asarray(vec_b, dtype=np.float64)
    if a.size == 0 or b.size == 0 or a.shape != b.shape:
        return 0.0
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom == 0.0:
        return 0.0
    return float(np.dot(a, b) / denom)


def ollama_embed(text: str, *, ollama_host: str, model: str, timeout: float = 30.0) -> list[float]:
    """Generate a local embedding vector via Ollama's /api/embed endpoint."""
    resp = httpx.post(
        f"{ollama_host.rstrip('/')}/api/embed",
        json={"model": model, "input": text},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    embeddings = data.get("embeddings")
    if not embeddings or not isinstance(embeddings[0], list):
        raise ValueError(f"Unexpected embedding response from Ollama model {model!r}")
    return [float(x) for x in embeddings[0]]


def score_embedding_similarity(
    profile_text: str,
    jd_text: str,
    *,
    embed_fn: EmbedFn,
    min_threshold: float = 0.60,
    cached_profile_vec: list[float] | None = None,
) -> tuple[float, bool]:
    """Return (cosine_similarity, passes_threshold) for a profile/JD pair."""
    profile_vec = cached_profile_vec if cached_profile_vec is not None else embed_fn(profile_text)
    jd_vec = embed_fn(jd_text)
    score = cosine_similarity(profile_vec, jd_vec)
    return score, score >= min_threshold
