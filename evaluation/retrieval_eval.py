"""Measures retrieval quality on the labeled policy questions.
Run from the project root:   python -m evaluation.retrieval_eval

Metrics (K = 3, because the tool returns 3 excerpts), averaged over ANSWERABLE questions:
  Precision@K = (relevant chunks in top K) / K
  Recall@K    = (relevant chunks in top K) / (all relevant chunks for that question)
  MRR         = mean of 1 / (rank of the first relevant chunk); 0 if none was retrieved
"""

import json
import time
from datetime import datetime
from pathlib import Path

from app.rag.retriever import EMBED_MODEL, RERANK_MODEL, build_default_retriever

HERE = Path(__file__).resolve().parent
K = 3


def evaluate(retriever, questions, rerank: bool) -> dict:
    precision, recall, reciprocal_ranks, misses, seconds = [], [], [], [], []
    for q in questions:
        relevant = set(q["relevant"])
        started = time.perf_counter()
        hits = retriever.search(q["question"], k=10, rerank=rerank)  # returns up to the candidate pool
        seconds.append(time.perf_counter() - started)
        ids = [h.chunk.id for h in hits]
        found = relevant & set(ids[:K])
        precision.append(len(found) / K)
        recall.append(len(found) / len(relevant))
        first = next((rank for rank, cid in enumerate(ids, 1) if cid in relevant), None)
        reciprocal_ranks.append(1 / first if first else 0.0)
        if not found:
            misses.append({"id": q["id"], "question": q["question"],
                           "expected": sorted(relevant), "got_top_k": ids[:K]})
    n = len(questions)
    return {
        "precision_at_k": sum(precision) / n,
        "recall_at_k": sum(recall) / n,
        "mrr": sum(reciprocal_ranks) / n,
        "avg_latency_seconds": sum(seconds) / n,
        "questions_with_no_relevant_chunk_in_top_k": misses,
    }


def top_rerank_scores(retriever, questions) -> list[float]:
    return [retriever.search(q["question"], k=1, rerank=True)[0].score for q in questions]


def main() -> None:
    questions = json.loads((HERE / "policy_questions.json").read_text(encoding="utf-8"))
    answerable = [q for q in questions if q["relevant"]]
    unanswerable = [q for q in questions if not q["relevant"]]

    retriever = build_default_retriever()
    known = {c.id for c in retriever.chunks}
    for q in answerable:  # catch typos in the labels
        unknown = set(q["relevant"]) - known
        if unknown:
            raise ValueError(f"{q['id']} refers to unknown chunk ids: {sorted(unknown)}")
    retriever.warm_up()

    results = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "k": K,
        "embedding_model": EMBED_MODEL,
        "reranker_model": RERANK_MODEL,
        "answerable_questions": len(answerable),
        "unanswerable_questions": len(unanswerable),
        "with_reranker": evaluate(retriever, answerable, rerank=True),
        "without_reranker": evaluate(retriever, answerable, rerank=False),
    }
    answerable_scores = top_rerank_scores(retriever, answerable)
    unanswerable_scores = top_rerank_scores(retriever, unanswerable)
    results["top1_rerank_scores"] = {
        "answerable": {"min": min(answerable_scores), "mean": sum(answerable_scores) / len(answerable_scores)},
        "unanswerable": {"max": max(unanswerable_scores), "mean": sum(unanswerable_scores) / len(unanswerable_scores)},
        "per_question": {q["id"]: s for q, s in zip(answerable + unanswerable,
                                                    answerable_scores + unanswerable_scores)},
    }

    print(f"\nRetrieval evaluation: {len(answerable)} answerable questions, K={K}")
    print(f"{'config':<20}{'P@K':>8}{'R@K':>8}{'MRR':>8}{'latency(s)':>12}")
    for name in ("with_reranker", "without_reranker"):
        r = results[name]
        print(f"{name:<20}{r['precision_at_k']:>8.3f}{r['recall_at_k']:>8.3f}"
              f"{r['mrr']:>8.3f}{r['avg_latency_seconds']:>12.3f}")
    for name in ("with_reranker", "without_reranker"):
        for miss in results[name]["questions_with_no_relevant_chunk_in_top_k"]:
            print(f"  MISS [{name}] {miss['id']}: expected {miss['expected']}, got {miss['got_top_k']}")
    s = results["top1_rerank_scores"]
    print(f"\nTop-1 reranker score, answerable:   min {s['answerable']['min']:.3f}, mean {s['answerable']['mean']:.3f}")
    print(f"Top-1 reranker score, unanswerable: max {s['unanswerable']['max']:.3f}, mean {s['unanswerable']['mean']:.3f}")
    print("These are raw scores, not probabilities. If the answerable minimum is below the unanswerable "
          "maximum, NO cutoff separates them: leave POLICY_MIN_SCORE blank.")
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    out_file = out_dir / f"retrieval_{datetime.now():%Y%m%d_%H%M%S}.json"
    out_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nSaved: {out_file}")


if __name__ == "__main__":
    main()