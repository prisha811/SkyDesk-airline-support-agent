"""Hybrid retriever: BM25 + dense (bge-small + FAISS) -> Reciprocal Rank Fusion -> cross-encoder.
Heavy libraries are imported lazily, so unit tests and BM25-only use don't need the models."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from rank_bm25 import BM25Okapi

from app.rag.chunking import Chunk, load_chunks

EMBED_MODEL = "BAAI/bge-small-en-v1.5"
RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "  # recommended for bge queries
DEFAULT_DOCS_DIR = Path(__file__).resolve().parents[2] / "data" / "policies"


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float  # reranker score if reranking was used, otherwise the fused RRF score


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def rrf_fuse(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion: each list gives an item 1/(k+rank); add them up."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, idx in enumerate(ranking, start=1):
            scores[idx] = scores.get(idx, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)


class HybridRetriever:
    def __init__(self, chunks: list[Chunk], embed_model: str = EMBED_MODEL,
                 rerank_model: str = RERANK_MODEL, candidates: int = 8):
        self.chunks = chunks
        self.candidates = candidates
        self._embed_name, self._rerank_name = embed_model, rerank_model
        self._bm25 = BM25Okapi([tokenize(f"{c.title} {c.section} {c.text}") for c in chunks])
        self._embedder = self._index = self._reranker = None

    # ---- the two first-stage rankers (each returns chunk positions, best first) ----
    def _bm25_ranking(self, query: str, n: int) -> list[int]:
        scores = self._bm25.get_scores(tokenize(query))
        order = np.argsort(scores)[::-1]
        return [int(i) for i in order[:n] if scores[i] > 0]

    def _ensure_dense(self) -> None:
        if self._index is None:
            import faiss
            from sentence_transformers import SentenceTransformer

            self._embedder = SentenceTransformer(self._embed_name)
            vectors = self._embedder.encode(
                [f"{c.section}. {c.text}" for c in self.chunks], normalize_embeddings=True)
            self._index = faiss.IndexFlatIP(vectors.shape[1])  # inner product = cosine (normalized)
            self._index.add(np.asarray(vectors, dtype="float32"))

    def _dense_ranking(self, query: str, n: int) -> list[int]:
        self._ensure_dense()
        vector = self._embedder.encode([QUERY_PREFIX + query], normalize_embeddings=True)
        _, ids = self._index.search(np.asarray(vector, dtype="float32"), min(n, len(self.chunks)))
        return [int(i) for i in ids[0] if i >= 0]

    def _ensure_reranker(self) -> None:
        if self._reranker is None:
            from sentence_transformers import CrossEncoder

            self._reranker = CrossEncoder(self._rerank_name)

    # ---- public API ----
    def search(self, query: str, k: int = 3, rerank: bool = True) -> list[Hit]:
        fused = rrf_fuse([self._bm25_ranking(query, self.candidates),
                          self._dense_ranking(query, self.candidates)])[: self.candidates]
        if not rerank:
            return [Hit(self.chunks[i], score) for i, score in fused[:k]]

        self._ensure_reranker()
        pairs = [(query, f"{self.chunks[i].section}. {self.chunks[i].text}") for i, _ in fused]
        scores = self._reranker.predict(pairs)
        ranked = sorted(zip((i for i, _ in fused), scores), key=lambda t: t[1], reverse=True)
        return [Hit(self.chunks[i], float(score)) for i, score in ranked[:k]]

    def warm_up(self) -> None:
        self.search("warm up")


def build_default_retriever(folder: str | Path | None = None) -> HybridRetriever:
    folder = Path(folder or os.getenv("POLICY_DOCS_DIR") or DEFAULT_DOCS_DIR)
    return HybridRetriever(load_chunks(folder))