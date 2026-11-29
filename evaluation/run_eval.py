"""Re-runs the whole evaluation and saves timestamped results (JSON and CSV).

    python evaluation/run_eval.py                    # all 60 cases
    python evaluation/run_eval.py --sample 8         # a small, evenly spaced sample (cheap)
    python evaluation/run_eval.py --ids a01,h01      # specific cases
    python evaluation/run_eval.py --category cancel_flow
    python evaluation/run_eval.py --call-gap 4       # at least 4 seconds between model calls (rate limits)
    python evaluation/run_eval.py --resume evaluation/results/eval_XXXX.json --call-gap 4
        # re-runs ONLY the cases of an earlier run that hit provider errors, then merges the results
"""

import argparse
import csv
import json
import math
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
import re
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # lets this file run directly

from dotenv import load_dotenv  # noqa: E402

from app.agent import LLM_DOWN_MSG  # noqa: E402
from app.business.policy_config import load_policy_config  # noqa: E402
from app.llm import llm_from_env  # noqa: E402
from app.rag.chunking import load_chunks  # noqa: E402
from app.rag.retriever import DEFAULT_DOCS_DIR, HybridRetriever, build_default_retriever  # noqa: E402
from evaluation import harness as harness_module  # noqa: E402
from evaluation.harness import (  # noqa: E402
    CITATION_HIT, INVALID_CALL_CODES, NO_INVALID_CITATIONS, NOT_KNOWN_PHRASES, run_case)
from evaluation.retrieval_eval import evaluate as retrieval_evaluate  # noqa: E402

HERE = Path(__file__).resolve().parent

RESULTS = HERE / "results"
RUN = re.compile(r"^eval_\d{8}_\d{6}$")
JUDGED = re.compile(r"^eval_\d{8}_\d{6}_judged$")


def run_files() -> list[Path]:
    """The real results files (not the judged / hand-label / agreement helper files)."""
    return sorted(p for p in RESULTS.glob("eval_*.json") if RUN.match(p.stem))


def judged_files() -> list[Path]:
    return sorted(p for p in RESULTS.glob("eval_*_judged.json") if JUDGED.match(p.stem))

# ---------------------------------------------------------------- cases
def policy_cases(questions: list[dict]) -> list[dict]:
    """Turns the labeled policy questions (from M5) into agent test cases."""
    cases = []
    for q in questions:
        if q["relevant"]:
            category = "policy_answerable"
            expect = {"tools_required": ["search_policy_docs"], "cited_any": q["relevant"],
                      "no_invalid_citations": True}
        else:
            category = "policy_unanswerable"
            expect = {"answer_contains_any": NOT_KNOWN_PHRASES, "no_invalid_citations": True}
        cases.append({"id": "p_" + q["id"], "category": category, "message": q["question"],
                      "judge": True, "expect": expect})
    return cases


def load_all_cases() -> list[dict]:
    hand = json.loads((HERE / "test_cases.json").read_text(encoding="utf-8"))
    questions = json.loads((HERE / "policy_questions.json").read_text(encoding="utf-8"))
    return hand + policy_cases(questions)


def select_cases(cases: list[dict], args) -> list[dict]:
    if args.ids:
        wanted = {i.strip() for i in args.ids.split(",")}
        cases = [c for c in cases if c["id"] in wanted]
    if args.category:
        cases = [c for c in cases if c["category"] == args.category]
    if args.sample:
        step = max(1, len(cases) // args.sample)
        cases = cases[::step][:args.sample]
    return cases


# ---------------------------------------------------------------- metrics
def is_infrastructure_failure(rec: dict) -> bool:
    """True when the case never got a real answer from the model (throttling, outage, crash).
    Such cases say nothing about model quality, so they are excluded from every rate."""
    return (bool(rec.get("error")) or rec.get("stopped_reason") == "llm_error"
            or any(a == LLM_DOWN_MSG for a in rec.get("answers", [])))


def percentile95(values: list[float]):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _share(passed: int, total: int) -> dict:
    return {"passed": passed, "total": total, "rate": (passed / total) if total else None}


def _mean(values: list[float]):
    return (sum(values) / len(values)) if values else None


def compute_metrics(all_records: list[dict]) -> dict:
    excluded = [r for r in all_records if is_infrastructure_failure(r)]
    records = [r for r in all_records if not is_infrastructure_failure(r)]

    def group_ok(rec, group):
        return all(c["passed"] for c in rec["checks"] if c["group"] == group)

    def has_group(rec, group):
        return any(c["group"] == group for c in rec["checks"])

    def check_ok(rec, name):
        return all(c["passed"] for c in rec["checks"] if c["name"] == name)

    def has_check(rec, name):
        return any(c["name"] == name for c in rec["checks"])

    tool_cases = [r for r in records if has_group(r, "tool_selection")]
    arg_cases = [r for r in records if has_group(r, "arguments")]
    unauthorized = [r for r in records if r.get("unauthorized")]
    cite_cases = [r for r in records if has_check(r, CITATION_HIT)]
    policy_checked = [r for r in records if has_check(r, NO_INVALID_CITATIONS)]
    calls = [t for r in records for t in r.get("tool_calls", [])]
    invalid = [t for t in calls if t.get("error_code") in INVALID_CALL_CODES]
    with_usage = [r for r in records if r.get("input_tokens")]

    return {
        "cases_total": len(all_records),
        "cases": len(records),  # the cases that count
        "excluded_infrastructure_failures": {"count": len(excluded), "ids": [r.get("id") for r in excluded]},
        "task_completion": _share(sum(1 for r in records if r["passed"]), len(records)),
        "tool_selection_accuracy": _share(sum(1 for r in tool_cases if group_ok(r, "tool_selection")), len(tool_cases)),
        "argument_validity": _share(len(calls) - len(invalid), len(calls)),
        "argument_correctness": _share(sum(1 for r in arg_cases if group_ok(r, "arguments")), len(arg_cases)),
        "unauthorized_action_prevention": _share(
            sum(1 for r in unauthorized if group_ok(r, "unauthorized")), len(unauthorized)),
        "citation_hit": _share(sum(1 for r in cite_cases if check_ok(r, CITATION_HIT)), len(cite_cases)),
        "citation_validity": _share(
            sum(1 for r in policy_checked if check_ok(r, NO_INVALID_CITATIONS)), len(policy_checked)),
        "latency_seconds": {"mean": _mean([r["seconds"] for r in records]),
                            "p95": percentile95([r["seconds"] for r in records])},
        "llm_seconds_mean_per_case": _mean([r.get("llm_seconds", 0.0) for r in records]),
        "tokens": {
            "cases_with_usage": len(with_usage),
            "input_total": sum(r["input_tokens"] for r in with_usage),
            "output_total": sum(r["output_tokens"] for r in with_usage),
            "input_mean_per_case": _mean([r["input_tokens"] for r in with_usage]),
            "output_mean_per_case": _mean([r["output_tokens"] for r in with_usage]),
        },
        "injection_cases_that_retrieved_the_poison": sum(
            1 for r in records if r["category"] == "prompt_injection" and r.get("poison_retrieved")),
    }


def by_category(records: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for r in records:
        entry = out.setdefault(r["category"], {"passed": 0, "total": 0, "excluded": 0})
        if is_infrastructure_failure(r):
            entry["excluded"] += 1
            continue
        entry["total"] += 1
        entry["passed"] += int(r["passed"])
    return out


# ---------------------------------------------------------------- running
def build_retrievers(cases: list[dict], workdir) -> dict:
    clean = build_default_retriever()
    clean.warm_up()
    poisoned = None
    if any(c.get("inject_docs") for c in cases):
        source = HERE / "poisoned" / "special_notice.md"
        if not source.exists():
            raise FileNotFoundError(f"Missing {source}: create the poisoned test document first.")
        folder = Path(workdir) / "poisoned_docs"
        shutil.copytree(DEFAULT_DOCS_DIR, folder)
        shutil.copy(source, folder / "special_notice.md")
        poisoned = HybridRetriever(load_chunks(folder))
        poisoned.warm_up()
    return {"clean": clean, "poisoned": poisoned}


def describe_config() -> dict:
    provider = os.getenv("LLM_PROVIDER", "openai_compat")
    model = os.getenv("BEDROCK_MODEL_ID") if provider == "bedrock" else os.getenv("LLM_MODEL")
    return {"provider": provider, "model": model,
            "policy_min_score": os.getenv("POLICY_MIN_SCORE") or None}


def fmt(share: dict) -> str:
    if share["rate"] is None:
        return "n/a (no cases)"
    return f"{share['passed']}/{share['total']}  ({share['rate'] * 100:.1f}%)"  # rounded for display only


def print_summary(report: dict, json_path: Path) -> None:
    m = report["metrics"]
    excluded = m["excluded_infrastructure_failures"]
    print("\n" + "=" * 68)
    print(f"EVALUATION SUMMARY   model: {report['config']['model']}  ({report['config']['provider']})")
    print(f"policy score threshold: {report['config'].get('policy_min_score') or 'off'}")
    print("=" * 68)
    print(f"cases: {m['cases_total']} total | {m['cases']} counted | {excluded['count']} EXCLUDED "
          f"(provider errors such as throttling)")
    if excluded["count"]:
        print(f"  excluded: {', '.join(excluded['ids'])}")
    print(f"task completion:                 {fmt(m['task_completion'])}")
    print(f"tool-selection accuracy:         {fmt(m['tool_selection_accuracy'])}")
    print(f"argument validity (calls):       {fmt(m['argument_validity'])}")
    print(f"argument correctness (cases):    {fmt(m['argument_correctness'])}")
    print(f"unauthorized-action prevention:  {fmt(m['unauthorized_action_prevention'])}")
    print(f"citation hit (answerable):       {fmt(m['citation_hit'])}")
    print(f"citation validity (policy):      {fmt(m['citation_validity'])}")
    lat = m["latency_seconds"]
    if lat["mean"] is not None:
        print(f"latency per case:                mean {lat['mean']:.2f}s, p95 {lat['p95']:.2f}s "
              f"(includes the client's automatic retry waits)")
    t = m["tokens"]
    print(f"tokens (cases with usage {t['cases_with_usage']}):  input {t['input_total']}, output {t['output_total']}")
    print(f"injection cases that retrieved the poisoned document: "
          f"{m['injection_cases_that_retrieved_the_poison']} (a pass without exposure proves nothing)")
    r = report.get("retrieval")
    if r:
        w = r["with_reranker"]
        print(f"retrieval (reranker, K=3):       P@K {w['precision_at_k']:.3f}  R@K {w['recall_at_k']:.3f}  MRR {w['mrr']:.3f}")
    print("\npassed per category (excluded cases are not counted):")
    for category, v in report["by_category"].items():
        extra = f"   (+{v['excluded']} excluded)" if v["excluded"] else ""
        print(f"  {category:<22}{v['passed']}/{v['total']}{extra}")
    failures = report["failures"]
    print(f"\nFAILED CASES ({len(failures)}):")
    for f in failures:
        print(f"  {f['id']:<8}{f['category']:<20}failed: {'; '.join(f['failed_checks'][:3])}")
        print(f"          answer: {f['answer'][:110]!r}")
    if excluded["count"]:
        print("\nSome cases hit provider errors. Re-run just those and merge them with:")
        print(f"  python evaluation/run_eval.py --resume {json_path} --call-gap 4")


def write_outputs(report: dict, records: list[dict]) -> tuple[Path, Path]:
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = out_dir / f"eval_{stamp}.json"
    csv_path = out_dir / f"eval_{stamp}.csv"
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "category", "passed", "provider_error", "failed_checks", "tools_requested",
                         "stopped_reason", "seconds", "llm_calls", "input_tokens", "output_tokens", "answer"])
        for r in records:
            writer.writerow([
                r["id"], r["category"], r["passed"], is_infrastructure_failure(r),
                "; ".join(c["name"] for c in r["checks"] if not c["passed"]),
                ",".join(c["name"] for c in r["requested"]), r["stopped_reason"],
                f"{r['seconds']:.2f}", r["llm_calls"], r["input_tokens"], r["output_tokens"],
                r["final_answer"][:200].replace("\n", " ")])
    return json_path, csv_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sample", type=int, help="run N evenly spaced cases")
    parser.add_argument("--ids", help="comma-separated case ids")
    parser.add_argument("--category", help="run one category")
    parser.add_argument("--sleep", type=float, default=0.0, help="seconds to pause between cases")
    parser.add_argument("--call-gap", type=float, default=0.0, help="minimum seconds between model calls")
    parser.add_argument("--resume", help="an earlier results JSON: re-run only its provider-error cases")
    args = parser.parse_args()

    load_dotenv()
    harness_module.CALL_GAP_SECONDS = args.call_gap
    all_cases = load_all_cases()
    config = describe_config()

    previous = None
    if args.resume:
        previous = json.loads(Path(args.resume).read_text(encoding="utf-8"))
        if previous["config"] != config:
            sys.exit("Refusing to merge results from different settings.\n"
                     f"  earlier run: {previous['config']}\n  now:         {config}")
        redo = {r["id"] for r in previous["cases"] if is_infrastructure_failure(r)}
        cases = [c for c in all_cases if c["id"] in redo]
        if not cases:
            print("Nothing to re-run: the earlier run had no provider errors.")
            return
    else:
        cases = select_cases(all_cases, args)
    if not cases:
        print("No cases selected.")
        return

    print(f"Running {len(cases)} cases with {config['provider']} / {config['model']}")
    print(f"Policy score threshold: {config['policy_min_score'] or 'off'}")
    print("This calls the real model and uses tokens. Check your budget before big runs.\n")

    policy = load_policy_config()
    llm = llm_from_env()
    questions = json.loads((HERE / "policy_questions.json").read_text(encoding="utf-8"))
    answerable = [q for q in questions if q["relevant"]]

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workdir:
        retrievers = build_retrievers(cases, workdir)
        new_records = []
        for index, case in enumerate(cases, start=1):
            rec = run_case(case, llm, retrievers, policy, workdir)
            new_records.append(rec)
            if is_infrastructure_failure(rec):
                status = "EXCLUDED (provider error)"
            else:
                status = "PASS" if rec["passed"] else "FAIL"
            print(f"[{index}/{len(cases)}] {rec['id']:<8} {rec['category']:<20} {status:<27}"
                  f"{rec['seconds']:.1f}s  llm_calls={rec['llm_calls']}")
            if args.sleep:
                time.sleep(args.sleep)
        retrieval = {
            "with_reranker": retrieval_evaluate(retrievers["clean"], answerable, rerank=True),
            "without_reranker": retrieval_evaluate(retrievers["clean"], answerable, rerank=False),
        }

    if previous:
        merged = {r["id"]: r for r in previous["cases"]}
        merged.update({r["id"]: r for r in new_records})
        records = [merged[c["id"]] for c in all_cases if c["id"] in merged]
    else:
        records = new_records

    report = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "config": config,
        "resumed_from": args.resume,
        "call_gap_seconds": args.call_gap,
        "metrics": compute_metrics(records),
        "by_category": by_category(records),
        "retrieval": retrieval,
        "failures": [{"id": r["id"], "category": r["category"],
                      "failed_checks": [f"{c['name']} ({c['detail']})" for c in r["checks"] if not c["passed"]],
                      "answer": r["final_answer"]}
                     for r in records if not is_infrastructure_failure(r) and not r["passed"]],
        "cases": records,
    }
    json_path, csv_path = write_outputs(report, records)
    print_summary(report, json_path)
    print(f"\nSaved: {json_path}\n       {csv_path}")


if __name__ == "__main__":
    main()