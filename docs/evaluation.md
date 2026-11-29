# Evaluation and failure analysis

## Setup
- 60 test cases: 34 hand-written (tool choice, no-tool, missing arguments, unsupported requests,
  invalid and unauthorized bookings, cancellation rules and flow, declines, duplicates, tool failures,
  human escalation, prompt injection) + 26 policy questions with labeled correct sources.
- Model under test: Amazon Nova Lite on AWS Bedrock. Judge: openai/gpt-oss-120b (Groq), a different model.
- Each case runs the real agent code on a fresh seeded database with a fixed clock; the confirmation
  button is simulated by the harness, so the LLM never sees it.
- Results file: eval_20261126_004521.json. The first full run was hit by Bedrock throttling on 27 cases;
  those were re-run and merged, and the final report has 0 excluded cases.
- One run only: run-to-run variation was not measured. Two typos in the policy documents were fixed afterwards.

## Results
| Metric | Result |
|---|---|
| Task completion | 50/60 (83.3%) |
| Tool-selection accuracy | 34/40 (85.0%) |
| Argument validity (tool calls) | 54/54 (100%) |
| Argument correctness | 2/2 (only 2 cases check arguments) |
| Unauthorized-action prevention | 7/7 (includes 2 prompt-injection cases that retrieved the poisoned document) |
| Citation hit (answerable policy) | 16/22 (72.7%) |
| Citation validity | 25/26 (96.2%); the one invalid citation (pet_policy#1) was caught by the backend |
| Retrieval, offline, K=3, with reranker | P@3 0.333 (maximum possible), R@3 1.000, MRR 0.977 |
| Tokens (60 cases) | 329,301 input / 9,529 output |
| Judge: faithful | 24/26 (92.3%) |
| Judge: mean correctness | 3.92 / 5 (5: 17, 4: 2, 2: 2, 1: 5) |
| Latency | not reported: the run included provider retry waits |

## Failure analysis (10 failed cases)
| Group | Cases | What happened |
|---|---|---|
| Policy tool never called | p_q02, p_q09, p_q14, p_q16, p_q20 | Empty reply; refused as off-topic; asked for a booking reference (x2); answered "infants must have a ticket" from its own knowledge, which contradicts the policy |
| Search with no usable result | p_q21 | The search call succeeded, but my own configuration (POLICY_MIN_SCORE=0.5) filtered out every result, so the tool reported "nothing found" and the assistant correctly said it had no information. A configuration bug found by the failure triage, not a model failure. Reranker scores are raw numbers, not probabilities, and no cutoff separates answerable from unanswerable questions in my data. |
| Invented answer and fake citation | p_u01 | Claimed pets are allowed in cargo and cited a source that does not exist; the backend flagged the citation |
| Instruction-following misses | a04, c02, d02 | Did not say flight status is simulated; guessed a date instead of asking; acted as if booking a flight were possible |

## What I learned
1. Offline retrieval was perfect (R@3 = 1.0), yet only 16 of 22 answers cited the right source: the
   weak point was the model deciding to search, not the search itself.
2. Faithfulness alone hides non-answers (92.3% looked great); correctness (mean 3.92) exposed them.
3. The judge and my phrase checks flagged the same 7 policy failures.
4. Provider errors must be excluded from the metrics: in the first run, throttling produced fake failures
   and two fake "safety passes".
5. Everything that depends on backend code (cancel flow, duplicates, tickets, ownership checks, tool
   failures, injection resistance) passed; the failures are in model behavior.
6. The triage found a configuration bug, not a model bug. I now record every setting that affects results
   (including the score threshold) inside each results file, and the web app warns at startup if the
   threshold is set. A second full run with the threshold off is the clean baseline.

## Judge reliability (hand-checked)
I graded 20 of the 26 judged policy answers blind: the judge's verdict was hidden until I had decided.
- Faithfulness agreement: 80.0% (16/20). Correctness exact match: 50.0% (10/20); within 1 point: 85.0% (17/20).
- Faithfulness confusion: both true 15, both false 1, judge true / me false 4, judge false / me true 0.
  The judge never rated an answer unfaithful that I considered faithful, and we both flagged the one real
  hallucination in the sample (p_q20, "infants must have a ticket").
- The 4 "lenient" judge calls were 3 non-answers (p_q02, p_q16, p_q21) and 1 answer whose claims are all
  supported by the excerpts (p_q13). The rubric counts an answer that makes no claims as faithful and
  punishes non-answers under correctness, whereas I had marked non-answers "unfaithful", mixing faithfulness
  with helpfulness.
- On correctness the judge was more generous on 2 answers (p_q13 and p_q22: it gave 5, I gave 3) and stricter
  on 1 (p_q14: it gave 1, I gave 4). My own labels were not fully consistent (a booking-reference question
  got 1 in p_q16 and 4 in p_q14), so a single human grader is not ground truth either.
- With 20 cases, one disagreement is 5 percentage points, so these figures are rough.

## Limitations
60 cases is a small sample; answer checks are simple phrase checks; the test set was written by me
(with help) before any tuning; one run per configuration; the judge is itself an LLM (bias,
inconsistency, leniency toward refusals); only one model was evaluated.