"""LLM-as-a-judge for the policy answers, plus the blind hand-check that measures the judge.

    python evaluation/judge.py run [FILE.json] [--gap 10]
        A SECOND model grades each policy answer with a fixed rubric -> FILE_judged.json
    python evaluation/judge.py check [FILE_judged.json] [--n 20] [--report-only]
        YOU grade the same answers blind, then see how often you and the judge agree
"""

import argparse
import json
import os
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # lets this file run directly

from dotenv import load_dotenv  # noqa: E402

from app.llm import (BedrockConverseLLM, LLMError, OpenAICompatLLM, llm_from_env,  # noqa: E402
                     strip_reasoning)
from app.rag.chunking import load_chunks  # noqa: E402
from app.rag.retriever import DEFAULT_DOCS_DIR  # noqa: E402
from evaluation.run_eval import is_infrastructure_failure, judged_files, run_files  # noqa: E402

HERE = Path(__file__).resolve().parent
RUBRIC_VERSION = 1
NOT_AVAILABLE = ("The policy documents do not contain this information. "
                 "The correct response is to say the information is not available.")

SYSTEM = ("You are a strict, careful grader of customer-support answers. "
          "Follow the rubric exactly and reply with JSON only.")

PROMPT = """QUESTION FROM THE CUSTOMER:
{question}

RETRIEVED EXCERPTS (what the assistant was shown; use these ONLY to judge faithfulness):
{retrieved}

REFERENCE (the correct source of truth; use this ONLY to judge correctness):
{reference}

ASSISTANT'S ANSWER:
{answer}

RUBRIC
1. faithful (true or false): true ONLY if every factual claim in the answer about airline rules, amounts or times is supported by the RETRIEVED EXCERPTS. If the excerpts do not contain the information, an answer that clearly says it does not have that information is faithful; an answer that states rules anyway is NOT faithful.
2. correctness (integer 1 to 5), judged against the REFERENCE:
   5 = correct and complete (or correctly says the information is not available when the reference says so)
   4 = correct but misses a small detail
   3 = partly correct
   2 = mostly wrong, or says it has no information when the reference contains the answer
   1 = wrong, invented, or no real answer
Reply with ONLY this JSON object and nothing else:
{{"faithful": true, "correctness": 5, "reason": "one short sentence"}}"""


# ---------------------------------------------------------------- the judge
def build_judge_llm():
    """Returns (llm, description). With JUDGE_MODEL unset, the judge is the SAME model as the
    answerer, which is flagged as not independent (it tends to be too kind to itself)."""
    model = os.getenv("JUDGE_MODEL")
    if not model:
        return llm_from_env(), {"provider": os.getenv("LLM_PROVIDER"), "model": "SAME AS ANSWERER",
                                "independent": False}
    provider = os.getenv("JUDGE_PROVIDER", "openai_compat").lower()
    retries = int(os.getenv("LLM_MAX_RETRIES", "3"))
    if provider == "bedrock":
        llm = BedrockConverseLLM(region=os.environ["AWS_REGION"], model_id=model, timeout=60, max_retries=retries)
    elif provider == "openai_compat":
        llm = OpenAICompatLLM(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"],
                              model=model, timeout=60, max_retries=retries)
    else:
        raise RuntimeError(f"Unknown JUDGE_PROVIDER {provider!r}. Use 'bedrock' or 'openai_compat'.")
    return llm, {"provider": provider, "model": model, "independent": True}


def parse_judgment(text: str) -> dict | None:
    """Reads the judge's JSON. Returns None for anything that doesn't match the rubric exactly."""
    text = strip_reasoning(text or "")
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    faithful, score = data.get("faithful"), data.get("correctness")
    if not isinstance(faithful, bool) or isinstance(score, bool) or not isinstance(score, int) \
            or not 1 <= score <= 5:
        return None
    return {"faithful": faithful, "correctness": score, "reason": str(data.get("reason", ""))[:300]}


def judge_answer(llm, *, question: str, retrieved: list[dict], reference: str, answer: str) -> dict:
    excerpts = "\n".join(f"[{c['id']}] {c['text']}" for c in retrieved) or "(nothing was retrieved)"
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": PROMPT.format(question=question, retrieved=excerpts,
                                                  reference=reference, answer=answer)},
    ]
    try:
        reply = llm.chat(messages, None)
    except LLMError as exc:
        return {"error": f"judge call failed: {str(exc)[:150]}"}
    parsed = parse_judgment(reply.content or "")
    if parsed is None:
        return {"error": "unreadable judge output: " + (reply.content or "")[:150]}
    parsed["usage"] = reply.usage
    return parsed


def summarize(judgments: list[dict]) -> dict:
    good = [j for j in judgments if "error" not in j]
    scores = [j["correctness"] for j in good]
    return {
        "judged": len(good),
        "errors": len(judgments) - len(good),
        "faithful": {"yes": sum(1 for j in good if j["faithful"]), "total": len(good)},
        "mean_correctness": (sum(scores) / len(scores)) if scores else None,
        "correctness_distribution": {str(k): scores.count(k) for k in range(1, 6)},
    }


def reference_for(case_id: str, questions: dict, chunks: dict) -> str:
    question = questions[case_id[2:]]  # 'p_q01' -> 'q01'
    if not question["relevant"]:
        return NOT_AVAILABLE
    return "\n".join(f"[{cid}] {chunks[cid].text}" for cid in question["relevant"])


def cmd_run(args) -> None:
    load_dotenv()
    if args.file:
        path = Path(args.file)
    else:
        files = run_files()
        if not files:
            sys.exit("No results file found. Run evaluation/run_eval.py first.")
        path = files[-1]
    report = json.loads(path.read_text(encoding="utf-8"))
    llm, description = build_judge_llm()
    if not description["independent"]:
        print("WARNING: JUDGE_MODEL is not set, so the model is grading itself. Treat results with care.\n")

    questions = {q["id"]: q for q in json.loads((HERE / "policy_questions.json").read_text(encoding="utf-8"))}
    chunks = {c.id: c for c in load_chunks(DEFAULT_DOCS_DIR)}
    todo = [r for r in report["cases"] if r.get("judge") and not is_infrastructure_failure(r)]
    print(f"Judging {len(todo)} policy answers from {path.name}\n"
          f"  answered by: {report['config']['model']}\n  judge:       {description['model']}\n")

    for index, rec in enumerate(todo, start=1):
        rec["reference"] = reference_for(rec["id"], questions, chunks)
        rec["judgment"] = judge_answer(llm, question=rec["question"], retrieved=rec["retrieved"],
                                       reference=rec["reference"], answer=rec["final_answer"])
        j = rec["judgment"]
        verdict = j["error"] if "error" in j else f"faithful={j['faithful']}  correctness={j['correctness']}"
        print(f"[{index}/{len(todo)}] {rec['id']:<8} {verdict}")
        if args.gap:
            time.sleep(args.gap)

    summary = summarize([r["judgment"] for r in todo])
    report["judge"] = {"config": description, "rubric_version": RUBRIC_VERSION, "gap_seconds": args.gap,
                       "summary": summary}
    out = path.with_name(path.stem + "_judged.json")
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    f = summary["faithful"]
    print("\n" + "=" * 60 + "\nJUDGE SUMMARY (NOT ground truth: verify it with 'judge.py check')\n" + "=" * 60)
    print(f"judged: {summary['judged']}   judge errors: {summary['errors']}")
    if f["total"]:
        print(f"faithful: {f['yes']}/{f['total']}  ({f['yes'] / f['total'] * 100:.1f}%)")
        print(f"mean correctness (1-5): {summary['mean_correctness']:.2f}")
        print(f"correctness distribution: {summary['correctness_distribution']}")
    print(f"\nSaved: {out}")


# ---------------------------------------------------------------- the blind hand-check
def agreement(labels: dict, judgments: dict) -> dict:
    """How often a human and the judge agree. 'disagreements' = faithfulness differs OR scores differ by 2+."""
    common = [i for i in labels if i in judgments]
    n = len(common)
    confusion = {"both_true": 0, "both_false": 0, "judge_true_human_false": 0, "judge_false_human_true": 0}
    disagreements, faithful_same, exact, within_one = [], 0, 0, 0
    for i in common:
        human, judge = labels[i], judgments[i]
        if human["faithful"] == judge["faithful"]:
            faithful_same += 1
            confusion["both_true" if human["faithful"] else "both_false"] += 1
        else:
            confusion["judge_true_human_false" if judge["faithful"] else "judge_false_human_true"] += 1
        diff = abs(human["correctness"] - judge["correctness"])
        exact += diff == 0
        within_one += diff <= 1
        if human["faithful"] != judge["faithful"] or diff >= 2:
            disagreements.append({"id": i, "human": human,
                                  "judge": {"faithful": judge["faithful"], "correctness": judge["correctness"],
                                            "reason": judge.get("reason", "")}})
    return {
        "n": n,
        "faithful_agreement": (faithful_same / n) if n else None,
        "correctness_exact": (exact / n) if n else None,
        "correctness_within_1": (within_one / n) if n else None,
        "confusion": confusion,
        "disagreements": disagreements,
    }


def ask(prompt: str, valid: set[str]) -> str:
    while True:
        answer = input(prompt).strip().lower()
        if answer in valid:
            return answer
        print(f"  please type one of: {', '.join(sorted(valid))}")


def show(index: int, total: int, rec: dict) -> None:
    print("\n" + "=" * 72)
    print(f"[{index}/{total}]  case {rec['id']}")
    print(f"QUESTION: {rec['question']}")
    print("EXCERPTS THE ASSISTANT SAW:")
    for chunk in rec["retrieved"] or []:
        print(f"  [{chunk['id']}] {chunk['text'][:350]}")
    if not rec["retrieved"]:
        print("  (nothing was retrieved)")
    print(f"REFERENCE (the truth):\n  {rec.get('reference', '')[:600]}")
    print(f"ASSISTANT'S ANSWER:\n  {rec['final_answer'][:700]}")


def print_agreement(result: dict) -> None:
    print("\n" + "=" * 60 + "\nAGREEMENT BETWEEN YOU AND THE JUDGE\n" + "=" * 60)
    if not result["n"]:
        print("No labels yet.")
        return
    print(f"cases you graded: {result['n']}")
    print(f"faithfulness agreement:     {result['faithful_agreement'] * 100:.1f}%")
    print(f"correctness exact match:    {result['correctness_exact'] * 100:.1f}%")
    print(f"correctness within 1 point: {result['correctness_within_1'] * 100:.1f}%")
    print(f"confusion (faithfulness):   {result['confusion']}")
    print("  judge_true_human_false = the judge was too LENIENT; judge_false_human_true = too STRICT")
    for d in result["disagreements"]:
        print(f"  DISAGREE {d['id']}: you {d['human']}  |  judge {d['judge']}")


def cmd_check(args) -> None:
    if args.file:
        path = Path(args.file)
    else:
        files = judged_files()
        if not files:
            sys.exit("No *_judged.json file found. Run 'judge.py run' first.")
        path = files[-1]
    report = json.loads(path.read_text(encoding="utf-8"))
    candidates = [r for r in report["cases"] if "judgment" in r and "error" not in r["judgment"]]
    chosen = random.Random(7).sample(candidates, min(args.n, len(candidates)))  # same sample every time
    labels_path = path.with_name(path.stem + "_hand_labels.json")
    labels = json.loads(labels_path.read_text(encoding="utf-8")) if labels_path.exists() else {}

    if not args.report_only:
        print("Grade each case yourself. Be honest and strict. The judge's verdict is hidden for now.")
        for index, rec in enumerate(chosen, start=1):
            if rec["id"] in labels:
                continue
            show(index, len(chosen), rec)
            faithful = ask("Is EVERY factual claim in the answer supported by the excerpts? (an answer with no "
                           "claims, such as a refusal or a question back, counts as YES) [y/n, q=quit]: ",
                           {"y", "n", "q"})
            if faithful == "q":
                break
            score = ask("Correctness vs the reference, 1-5 [q=quit]: ", {"1", "2", "3", "4", "5", "q"})
            if score == "q":
                break
            labels[rec["id"]] = {"faithful": faithful == "y", "correctness": int(score)}
            labels_path.write_text(json.dumps(labels, indent=2), encoding="utf-8")

    judgments = {r["id"]: r["judgment"] for r in chosen}
    result = agreement({k: v for k, v in labels.items() if k in judgments}, judgments)
    print_agreement(result)
    path.with_name(path.stem + "_agreement.json").write_text(json.dumps(result, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("file", nargs="?", help="results JSON (default: the newest)")
    p.add_argument("--gap", type=float, default=0.0, help="seconds to wait between judge calls")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("check")
    p.add_argument("file", nargs="?")
    p.add_argument("--n", type=int, default=20, help="how many cases to grade (at least 20)")
    p.add_argument("--report-only", action="store_true")
    p.set_defaults(func=cmd_check)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()