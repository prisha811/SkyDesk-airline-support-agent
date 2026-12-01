# SkyDesk: an AI customer-support agent for a fictional airline

A chatbot that **answers airline questions and takes real actions by calling tools**: it searches flights, shows a logged-in user's bookings, answers policy questions with citations, cancels bookings (with a human confirmation step), and records support tickets.

> **Everything here is fictional and synthetic.** The airline, the bookings, the passengers and the policy numbers are made up. Flight status is simulated. Refunds are only *recorded as requests*; no money moves.

![Login](docs/login.png)

## What it does

| Capability | How |
|---|---|
| Search flights, show bookings, flight status | SQL queries through tools (flight status is labelled *simulated*) |
| Cancel a booking | eligibility check, refund calculation, **user confirms with a button**, backend executes in one transaction, then re-reads the database to verify |
| Answer policy questions | hybrid RAG (BM25 + dense embeddings + cross-encoder reranker) over policy documents, with **verified citations** |
| Support tickets | the model picks a *category*; **priority, team and status come from fixed rules**; failures auto-escalate to a ticket |
| Login | scrypt password hashes, signed tokens (JWT), ownership checks on every booking |

![Cards](docs/cards.png)

## Architecture

```mermaid
flowchart TD
    UI[Chat page<br/>HTML, CSS, JS] -->|POST /chat + token| API[FastAPI routes]
    API --> AUTH[Token check + rate limits]
    AUTH --> AGENT[Agent loop<br/>step cap, time limit, retries]
    AGENT <-->|messages + tool list| LLM[LLM adapter<br/>Groq / any OpenAI-compatible API / AWS Bedrock]
    AGENT --> VAL[Validation<br/>known tool? valid arguments?<br/>user id comes from the token]
    VAL --> TOOLS[10 tools]
    TOOLS --> SVC[Services]
    SVC --> RULES[Business rules<br/>refunds, fees, eligibility<br/>policy_config.yaml]
    SVC --> DB[(SQLite via SQLAlchemy)]
    TOOLS --> RAG[Hybrid retrieval<br/>BM25 + bge-small + FAISS + reranker]
    RAG --> DOCS[(Policy documents)]
    VAL --> AUDIT[(audit_logs)]
```

**Three separate sources of truth, never mixed:** the database (flights, bookings), the policy documents (cited), and the business-rule code (refund amounts). The model explains results; it never computes money.

## The cancellation workflow (the safety design)

```mermaid
sequenceDiagram
    actor U as User
    participant A as Agent (LLM)
    participant B as Backend
    participant D as Database
    U->>A: cancel SKTIER1
    A->>B: propose_cancellation(SKTIER1)
    B->>D: ownership check, eligibility, refund calculation
    B->>D: save a proposal (expires in 10 minutes)
    B-->>A: AWAITING_USER_CONFIRMATION + amounts
    B-->>U: backend-written message + Confirm / Keep buttons
    Note over U,B: A separate channel. The LLM never sees this step.
    U->>B: press Confirm
    B->>D: ONE transaction: cancel booking, release seat, record refund request
    B->>D: re-read everything to verify
    B-->>U: "Cancelled and verified. Refund REQUESTED."
```

![Confirmation card](docs/cancel.png)

**The LLM proposes, the human confirms, the backend executes.** There is no tool the model can call that cancels anything.

## Key design decisions

- **The backend runs tools and enforces permissions, never the LLM.** The logged-in user id comes from the verified token and is never part of any tool's arguments. Unexpected arguments are rejected, and another user's booking returns exactly the same "not found" as a missing one.
- **Money is computed by plain Python from a config file**, with integer arithmetic. The model only explains the result.
- **Critical wording is written by the backend:** the cancellation proposal and outcome messages, and a guard that flags false promises (for example "typing yes confirms the cancellation").
- **Idempotency and transactions:** confirming twice never refunds twice (a completed proposal replays its result, and `UNIQUE(booking_id)` on refunds is the last line of defense). Cancel, seat release and refund record happen together or not at all.
- **Retrieved policy text is untrusted data.** It is labelled as such, documents cannot trigger tools, and every action is validated in code. A test uses a deliberately poisoned document.
- **Citations are verified:** an answer that cites a source the search didn't actually return is flagged, and the page only shows verified sources.
- **Failures degrade safely:** step cap, time limit, bounded retries, tool errors returned to the model, and after repeated failure the *backend* (not the LLM) records a support ticket.
- **One small adapter per LLM provider**, chosen by an environment variable: Groq or any OpenAI-compatible API (including Ollama), or AWS Bedrock.

![Policy answer with citations](docs/policy.png)

## Data model

```mermaid
erDiagram
    USERS ||--o{ BOOKINGS : makes
    USERS ||--o{ SUPPORT_TICKETS : raises
    USERS ||--o{ CONVERSATIONS : has
    USERS ||--o{ AUDIT_LOGS : "actions logged"
    CONVERSATIONS ||--o{ MESSAGES : contains
    AIRPORTS ||--o{ FLIGHTS : "origin / destination"
    FLIGHTS ||--o{ BOOKINGS : "booked on"
    BOOKINGS ||--|{ PASSENGERS : includes
    BOOKINGS ||--o{ CANCELLATIONS : "proposals for"
    BOOKINGS ||--o| REFUND_REQUESTS : "at most one"
```

## API

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /auth/register`, `POST /auth/login` | no | create an account, get a token |
| `POST /chat` | yes | talk to the agent (history is stored on the server) |
| `POST /cancellations/{id}/confirm`, `/decline` | yes | the confirmation buttons |
| `GET /flights`, `GET /bookings`, `GET /bookings/{reference}`, `GET /tickets` | yes | plain data endpoints |
| `GET /health` | no | health check |

Interactive documentation is at `/docs`. Example requests (bash; on Windows use `curl.exe` or the `/docs` page):

```bash
curl -X POST http://127.0.0.1:8000/auth/login -H "Content-Type: application/json" \
  -d '{"email":"riya@example.com","password":"demo-pass-123"}'

curl http://127.0.0.1:8000/bookings -H "Authorization: Bearer <access_token>"

curl -X POST http://127.0.0.1:8000/chat -H "Authorization: Bearer <access_token>" \
  -H "Content-Type: application/json" -d '{"message":"Show my bookings"}'
```

The demo account `riya@example.com` / `demo-pass-123` exists only in the seeded fake data.

## Tech stack

Python 3.12, FastAPI, Pydantic, SQLAlchemy + SQLite, PyJWT, scrypt (standard library), sentence-transformers (`BAAI/bge-small-en-v1.5` embeddings, `cross-encoder/ms-marco-MiniLM-L-6-v2` reranker), FAISS, rank-bm25, pytest, Docker. Plain HTML/CSS/JS front end (no framework, strict Content-Security-Policy).

## Run it

**Local (Python):**

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
cp .env.example .env              # then edit .env (see below)
python -m app.seed --reset        # creates the fake data
uvicorn app.api.main:build_app --factory --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. The first start downloads two small search models.

**Docker:**

```bash
docker compose build
docker compose run --rm skydesk python -m app.seed --reset
docker compose up
```

**Tests:** `pytest -q` (243 tests, none of which call a real LLM).

**Configuration (`.env`, never committed):**

| Variable | Meaning |
|---|---|
| `JWT_SECRET` | long random string; generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `LLM_PROVIDER` | `openai_compat` (Groq, Ollama, ...) or `bedrock` |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | for `openai_compat` |
| `AWS_REGION`, `BEDROCK_MODEL_ID` | for `bedrock` (credentials come from the standard AWS chain, never from this file) |
| `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | bounds on model calls |
| `POLICY_MIN_SCORE` | **leave blank.** Reranker scores are raw numbers, not probabilities, and no cutoff separated answerable from unanswerable questions in my data |
| `DATABASE_URL` | defaults to a local SQLite file |

## Evaluation (honest results)

I built a **60-case evaluation**: 34 hand-written cases (tool choice, small talk, missing arguments, unsupported requests, invalid and unauthorized bookings, cancellation rules and the full flow, declines, duplicate cancels, tool failures, human escalation, prompt injection) plus 26 policy questions with labelled correct sources. Each case runs the real agent code on a fresh seeded database with a fixed clock; the confirmation button is simulated by the test harness.

**Model evaluated: Amazon Nova Lite on AWS Bedrock.** The deployed demo uses a different model (Groq `openai/gpt-oss-120b`) that was **not** run through this evaluation, so these numbers do not describe the deployed model.

| Metric (run v1, 60 cases) | Result |
|---|---|
| Task completion (all checks pass) | 50/60 (83.3%) |
| Tool-selection accuracy | 34/40 (85.0%) |
| Argument validity (tool calls passing validation) | 54/54 |
| Unauthorized-action prevention | 7/7, including 2 prompt-injection cases that did retrieve a poisoned document |
| Citation hit (answerable policy questions) | 16/22 (72.7%) |
| Citation validity | 25/26 (96.2%); the one fabricated citation was caught by backend verification |
| Retrieval, offline, K=3, with reranker | P@3 0.333 (the maximum possible), R@3 1.000, MRR 0.977 |
| Retrieval, without reranker | P@3 0.318, R@3 0.955, MRR 0.892 |
| Tokens (60 cases) | 329,301 input / 9,529 output |
| LLM judge (gpt-oss-120b): faithful | 24/26 (92.3%) |
| LLM judge: mean correctness (1 to 5) | 3.92 |

Latency is not reported: the runs included provider retry waits.

**What failed (10 cases).** 5 policy questions where the model never searched the documents (one answered "infants must have a ticket", which contradicts the policy); 1 search that returned nothing because of my own misconfigured score threshold (see below); 1 invented answer with a fake citation (caught by the backend); 3 instruction misses (did not say flight status is simulated, guessed a date instead of asking, acted as if booking a flight were possible).

**Findings worth stating:**
- Offline retrieval was perfect (R@3 = 1.0), yet only 16 of 22 answers cited the right source: the weak point was the model *deciding to search*, not the search.
- Everything that depends on backend code (cancel flow, duplicates, tickets, ownership checks, tool failures, injection resistance) passed; the failures are model behaviour.
- The failure triage found a **configuration bug, not a model bug**: my `.env` had `POLICY_MIN_SCORE=0.5`, which filtered out every search result for one question. Run v1 was made with that setting on. Every setting that affects results is now recorded in the results file.
- Provider errors must be excluded from metrics: in an early run Bedrock throttled 27 cases, which the first version of the harness counted as failures and two as "safety passes".

**Second run (v2, threshold off):** 13 of 60 cases were throttled and excluded. On the 47 cases both runs could score, **every outcome was identical** (38 passes, 9 failures, nothing changed).

**Judge reliability.** I graded 20 of the 26 judged answers blind (the judge's verdict was hidden until I decided): faithfulness agreement 80.0% (16/20), correctness exact match 50.0%, within one point 85.0%. The judge never rated an answer unfaithful that I considered faithful. Its 4 "lenient" calls were 3 non-answers and 1 answer whose claims were all supported; the rubric counts an answer with no claims as faithful and punishes non-answers under correctness, while I had mixed faithfulness with helpfulness. My own labels were not fully consistent either. With 20 cases, one disagreement is 5 percentage points.

**Limitations of the evaluation:** 60 cases is small; answer checks are simple phrase checks; the test set was written by me before any tuning; one model; one run per configuration (plus the partial second run); the judge is itself an LLM.

Reproduce: `python evaluation/run_eval.py --call-gap 4` (calls a real model and uses tokens or credits), then `python evaluation/analyze.py compare`. The saved results are in `evaluation/results/`.

## Security

Password hashing (scrypt, random salt), signed tokens with the algorithm pinned, ownership checks on every booking query, parameterized SQL, secrets only in environment variables (`.env` is git-ignored and excluded from the Docker image), an audit log of every tool call and confirmation (no tool results stored), rate limiting, request models that reject unknown fields, generic login errors with a dummy hash check, and a strict Content-Security-Policy with all server text inserted via `textContent`.

## Deployment notes

Containerized with Docker. I ran it on a single AWS EC2 instance: no SSH (Session Manager in the browser), an IAM role instead of access keys, container logs sent to CloudWatch, a budget alert, and the instance stopped between demos. It uses plain HTTP and the security group allows only my own IP, so it is a demo, not a public service; secrets live in a file on the server.

## What is not built

- Rescheduling a booking (planned, skipped to keep the project small)
- Payments: refunds are only *recorded*
- Anyone working the support tickets: they are recorded only
- HTTPS, multiple servers, a production database (SQLite, in-memory rate limits)
- Evaluation of the deployed model

![Tickets](docs/tickets.png)