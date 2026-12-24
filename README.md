# ScaleStarr Health Claims Copilot

An India-first, on-premises health insurance claims copilot that ingests scanned PDFs & phone photos, extracts structured data offline, runs a **deterministic date-versioned rules engine** with exact policy clause citations, detects fraud signals, provides an **Officer Workbench** with grounded claim chat, and integrates with the legacy **Starr Health Core SOAP v1** service.

## Architecture
```
Multi-file Upload / Eval Hook (/api/eval/claims)
   → Async Queue + Offline RapidOCR / Optional Ollama VLM (app/ingestion.py)
   → AI Validator & Preemptive Fallback (app/validator.py)
   → SOAP Core Adapter: GetPolicy (app/soap_client.py)
   → Fraud & Quality Signals (app/fraud.py)
   → Deterministic Date-Versioned Rules Engine + Clause Citations (app/rules_engine.py)
   → SQLite Audit Trail (app/db.py) & Officer Workbench + Grounded Chat (ui/index.html)
   → SOAP Core Adapter: SubmitClaimDecision (RequestId idempotent)
```

## Quick Start
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```
Open `http://localhost:8000` for the Officer Workbench.

### Docker Compose (On-Prem Bonus)
```bash
docker-compose up --build
```
Includes an optional local **Ollama** container so **zero PHI/PII leaves India**.

## Test Hook (Automated Evaluation)
Enabled with `ENABLE_EVAL_HOOK=true` (default):
- `POST /api/eval/claims` — `{"claim_id", "policy_number", "files": ["<url>", ...], "network": true}` → `{"status_url": "/api/eval/claims/<claim_id>"}`
- `GET /api/eval/claims/<claim_id>` → `{"status": "queued|processing|ready|failed", "result": {"decision", "claim_type", "payable_amount", "fields": {...}, "fraud_flags": [...]}}`

## Reproducible Evaluations & Tests
```bash
PYTHONPATH=. .venv/bin/pytest -q      # Unit tests (rules, fraud, validator, M7 2027 cut-off)
.venv/bin/python eval.py 20           # Gold-set eval + 5 M7 cases
.venv/bin/python eval.py --m7-only    # Fast M7 change-request eval (5 cases)
```

### Gold-Set Evaluation Progress (100% Offline OCR + Deterministic Rules)
| Run | Scope | Decision Accuracy | Payable MAE | Cost / Claim | Avg Latency |
|---|---|---|---|---|---|
| Initial (no OCR) | 5 claims | 0/5 (0.0%) | ₹46,880.00 | ₹0.00 | 5,216 ms |
| RapidOCR v1 | 5 claims | 2/5 (40.0%) | ₹27,795.56 | ₹0.00 | 9,442 ms |
| RapidOCR v2 | 5 claims | **5/5 (100.0%)** | **₹2,844.44** | ₹0.00 | 8,533 ms |
| Full Gold Set v1 | 20 claims | 9/20 (45.0%) | ₹39,373.50 | ₹0.00 | 7,784 ms |
| Full Gold Set v2 | 20 claims | 13/20 (65.0%) | ₹25,202.67 | ₹0.00 | 8,368 ms |
| Full Gold Set v3 | 20 claims | 17/20 (85.0%) | ₹16,260.55 | ₹0.00 | 8,447 ms |
| **Full Gold Set v4 (current)** | **20 claims** | **17/20 (85.0%)** | **₹4,133.41** | **₹0.00** | **7,864 ms** |

- **17/20 (85%) exact / near-exact (< ₹1) payable matches**: `CLM001`, `CLM002`, `CLM003`, `CLM004`, `CLM006`, `CLM007`, `CLM008`, `CLM009`, `CLM010`, `CLM011`, `CLM012`, `CLM013`, `CLM014`, `CLM016`, `CLM018`, `CLM019`, `CLM020`.
- **100% planted fraud recall on gold set**: `CLM008` (`total_mismatch`) and `CLM016` (`impossible_dates`).
- **20-claim Field-Level F1**: `discharge_date` **0.95 (19/20)**, `admission_date` **0.90 (18/20)**, `patient_name` **0.85 (17/20)**, `diagnosis` **0.85 (17/20)**.
- **Avg Latency Breakdown**: `7,864 ms` (OCR ~60%, SOAP `GetPolicy` ~38%, deterministic rules <1%).

### M7 Change Request Eval (Before vs After)
| Metric | Before M7 | After M7 (5 new cases) |
|---|---|---|
| Day-care classification (`>= 2027-01-01`) | Not supported | **5/5 (100%)** |
| Non-network 15% co-pay & 30% cap | Not supported | **5/5 (100%)** |
| Pre-2027 cut-off preserved (`2026-12-31`) | N/A | **Pass (inpatient, 20% only)** |

## Walkthrough Q&A
1. **Which decisions did you keep out of the LLM and why?**
   All arithmetic, waiting periods (30-day & 24-month), room-rent capping & proportionate deductions, cataract sub-limits, non-payable exclusions (Clause 5.1), co-pay (Clause 6.1), and M7 2027 rules live strictly in `app/rules_engine.py`. LLMs/VLMs are only used for noisy document reading—and every output passes through `app/validator.py`.
2. **How can an officer trust a number?**
   Every line item displays billed amount, payable amount, reason, and policy clause citation. Every extracted field is traceable to its source page (`pages` list). Overrides require a reason and are immutably logged in `audit_log`.
3. **How did you roll out M7 without breaking in-queue claims?**
   Rules are **versioned by `admission_date`** (`>= 2027-01-01`). Claims already in the queue from 2026 automatically stay on pre-2027 rules. Database migration uses safe `ALTER TABLE` defaults (`claim_type='inpatient'`, `network=1`). Officers can also override `network` status per claim via the workbench (`POST /api/claims/{id}/network`).

## Feature Status & Environment
- Copy [`.env.example`](.env.example) to `.env` (no secrets are committed).
- **SOAP Sandbox Test Login**: `sandbox` / `starr-sandbox` (`https://d1zpa9eaxy19y4.cloudfront.net/core`).
- **M1–M7**: All implemented & verified | **G1–G2**: Evals (field F1, MAE, latency, ₹ cost) & audit log | **Bonus**: Hindi Devanagari extraction, grounded officer chat, Docker Compose on-prem.
- **AI Usage Log**: Built with AI coding assistance for rapid scaffolding, OCR regex iteration, and documentation; all business rules, edge cases, and evals were verified directly against `gold_set_20.json`, the live SOAP sandbox, and `pytest`.

## Bonus Features Working Live
- **Handwritten Hindi (Devanagari) support**: `_normalize_hindi_text()` in `app/ingestion.py` maps Hindi medical/claim labels (`रोगी का नाम`, `भर्ती तिथि`, `छुट्टी तिथि`, `निदान`, `मोतियाबिंद`, `डे केयर`, `कुल राशि`) into structured extraction + optional Ollama `qwen2.5vl:7b` VLM for handwritten pages. Covered by unit test `test_hindi_devanagari_extraction`.
- **Docker Compose on-prem install** (`Dockerfile`, `docker-compose.yml` with local Ollama service for India data residency).
- **Grounded Officer Chat** per claim (`POST /api/claims/{id}/chat`, integrated into the Workbench UI).
- **Preemptive Fallback + AI Validator** (`app/validator.py`) ensuring 100% uptime and ₹0/claim cost even with zero external API keys.
