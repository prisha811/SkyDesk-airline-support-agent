"""Small tools for reading evaluation results. They never call a model, so they cost nothing.

    python evaluation/analyze.py compare                  # key metrics of saved runs, side by side
    python evaluation/analyze.py diff OLD.json NEW.json   # which cases changed between two runs
    python evaluation/analyze.py case p_q21 [FILE.json]   # everything recorded about one case
    python evaluation/analyze.py triage [FILE.json]       # why policy questions failed
    python evaluation/analyze.py docs                     # looks for glued words in the policy documents
"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # lets this file run directly

from evaluation.run_eval import fmt, is_infrastructure_failure, run_files  # noqa: E402

HERE = Path(__file__).resolve().parent
DOCS = HERE.parent / "data" / "policies"


def load(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pick(file_arg) -> Path:
    if file_arg:
        return Path(file_arg)
    files = run_files()
    if not files:
        sys.exit("No results file found.")
    return files[-1]


# ---------------------------------------------------------------- compare
def pct(share) -> str:
    if not share or share.get("rate") is None:
        return "n/a"
    return f"{share['rate'] * 100:.1f}%"


def cmd_compare(args) -> None:
    files = [Path(f) for f in args.files] or run_files()
    headers = ["run", "model", "threshold", "counted", "completion", "tool sel.", "unauth.", "cite hit"]
    rows = []
    for f in files:
        r = load(f)
        m = r["metrics"]
        rows.append([f.stem.replace("eval_", ""), str(r["config"].get("model") or "?"),
                    (str(r["config"]["policy_min_score"] or "off")
                    if "policy_min_score" in r["config"] else "not recorded"),
                     f"{m['cases']}/{m.get('cases_total', m['cases'])}", pct(m["task_completion"]),
                     pct(m["tool_selection_accuracy"]), pct(m["unauthorized_action_prevention"]),
                     pct(m["citation_hit"])])
    if not rows:
        print("No results files found.")
        return
    widths = [max(len(h), *(len(row[i]) for row in rows)) for i, h in enumerate(headers)]
    print("  ".join(h.ljust(w) for h, w in zip(headers, widths)))
    for row in rows:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths)))


# ---------------------------------------------------------------- diff
def compare_runs(old: list[dict], new: list[dict]) -> dict:
    """Groups cases by what happened between two runs. Cases with provider errors are not comparable."""
    old_by_id = {r["id"]: r for r in old}
    names = {(True, True): "both_pass", (False, False): "both_fail", (False, True): "fixed", (True, False): "broke"}
    result = {"both_pass": [], "both_fail": [], "fixed": [], "broke": [], "not_comparable": []}
    for rec in new:
        before = old_by_id.get(rec["id"])
        if before is None or is_infrastructure_failure(before) or is_infrastructure_failure(rec):
            result["not_comparable"].append(rec["id"])
            continue
        result[names[(bool(before["passed"]), bool(rec["passed"]))]].append(rec["id"])
    return result


def cmd_diff(args) -> None:
    old, new = load(args.old), load(args.new)
    for label, report in (("OLD", old), ("NEW", new)):
        print(f"{label}: {report['config']}   task completion {fmt(report['metrics']['task_completion'])}")
    diff = compare_runs(old["cases"], new["cases"])
    print()
    for key in ("both_pass", "both_fail", "fixed", "broke", "not_comparable"):
        print(f"{key:<15}{len(diff[key]):>3}   {', '.join(diff[key]) if key != 'both_pass' else ''}")


# ---------------------------------------------------------------- one case
def cmd_case(args) -> None:
    path = pick(args.file)
    rec = next((r for r in load(path)["cases"] if r["id"] == args.case_id), None)
    if rec is None:
        sys.exit(f"No case {args.case_id} in {path.name}")
    print(f"case {rec['id']} ({rec['category']}) in {path.name}\n")
    print("question:", rec["question"])
    print("stopped:", rec["stopped_reason"], "| llm calls:", rec["llm_calls"])
    print("\nthe model asked for these tools:")
    for call in rec["requested"]:
        print("  ", call["name"], call["arguments"])
    print("\nwhat the backend did with them:")
    for tool in rec["tool_calls"]:
        print("  ", tool)
    print("\nexcerpts retrieved:", [c["id"] for c in rec["retrieved"]])
    print("cited:", rec["cited_ids"], "| invalid:", rec["invalid_citations"])
    print("\nanswer:", rec["final_answer"])
    print("\nchecks:")
    for c in rec["checks"]:
        print("  ", "PASS" if c["passed"] else "FAIL", "-", c["name"], "|", c["detail"])


# ---------------------------------------------------------------- triage
def classify(rec: dict, expected: list[str]) -> str:
    if set(rec["cited_ids"]) & set(expected):
        return "ok: cited an expected source"
    if not any(c["name"] == "search_policy_docs" for c in rec["requested"]):
        return "never searched"
    if any(t["name"] == "search_policy_docs" and not t["ok"] for t in rec.get("tool_calls", [])):
        return "searched, but the search tool returned an error"
    if not ({c["id"] for c in rec["retrieved"]} & set(expected)):
        return "searched, but the expected chunk was not retrieved"
    return "retrieved the expected chunk but did not cite it"


def search_queries(rec: dict) -> list[str]:
    queries = []
    for call in rec["requested"]:
        if call["name"] == "search_policy_docs":
            try:
                queries.append(str(json.loads(call["arguments"]).get("query")))
            except json.JSONDecodeError:
                queries.append(call["arguments"][:80])
    return queries


def cmd_triage(args) -> None:
    path = pick(args.file)
    report = load(path)
    questions = {q["id"]: q for q in json.loads((HERE / "policy_questions.json").read_text(encoding="utf-8"))}
    counts: dict[str, int] = {}
    problems, skipped = [], []
    for rec in report["cases"]:
        if rec["category"] != "policy_answerable":
            continue
        if is_infrastructure_failure(rec):  # throttled cases say nothing about the model
            skipped.append(rec["id"])
            continue
        expected = questions[rec["id"][2:]]["relevant"]
        kind = classify(rec, expected)
        counts[kind] = counts.get(kind, 0) + 1
        if not kind.startswith("ok"):
            problems.append((rec, expected, kind))
    print(f"Policy-question triage for {path.name}\n")
    for kind, number in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {number:>3}  {kind}")
    if skipped:
        print(f"\n  ({len(skipped)} case(s) skipped because of provider errors: {', '.join(skipped)})")
    for rec, expected, kind in problems:
        print(f"\n{rec['id']}: {kind}")
        print(f"  question:  {rec['question']}")
        print(f"  the model searched for: {search_queries(rec) or 'nothing'}")
        print(f"  expected chunk(s): {expected}   retrieved: {[c['id'] for c in rec['retrieved']]}")
        print(f"  answer: {rec['final_answer'][:140]!r}")


# ---------------------------------------------------------------- docs check
def cmd_docs(args) -> None:
    texts = {p.name: p.read_text(encoding="utf-8") for p in sorted(DOCS.glob("*.md"))}
    word_counts = Counter(w.lower() for t in texts.values() for w in re.findall(r"[A-Za-z]+", t))
    found = 0
    for name, text in texts.items():
        for number, line in enumerate(text.splitlines(), start=1):
            for match in re.finditer(r"[A-Za-z]+\d+|\d+[A-Za-z]+", line):
                print(f"{name}:{number}: letters and digits stuck together: {match.group(0)!r}")
                found += 1
            for word in re.findall(r"[A-Za-z]+", line):
                if len(word) >= 12 and word_counts[word.lower()] == 1:
                    print(f"{name}:{number}: rare long word, maybe two words glued: {word!r}")
                    found += 1
    print(f"\n{found} suspect(s). Open each file and line, and fix real problems by hand.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("compare")
    p.add_argument("files", nargs="*")
    p.set_defaults(func=cmd_compare)
    p = sub.add_parser("diff")
    p.add_argument("old")
    p.add_argument("new")
    p.set_defaults(func=cmd_diff)
    p = sub.add_parser("case")
    p.add_argument("case_id")
    p.add_argument("file", nargs="?")
    p.set_defaults(func=cmd_case)
    p = sub.add_parser("triage")
    p.add_argument("file", nargs="?")
    p.set_defaults(func=cmd_triage)
    p = sub.add_parser("docs")
    p.set_defaults(func=cmd_docs)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()