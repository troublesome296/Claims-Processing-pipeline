# ScaleStarr Health Claims Copilot — Discovery, Architecture & Rollout Plan (M1)

## 1. System Diagram
```mermaid
flowchart LR
  A[Upload / Eval Hook] --> B[Async Queue & RapidOCR]
  B --> C[AI Validator & Fallback]
  C --> D[SOAP Core: GetPolicy]
  D --> E[Fraud & Quality Signals]
  E --> F[Deterministic Rules Engine v2027-01-01]
  F --> G[SQLite DB & Audit Log]
  G --> H[Officer Workbench & Grounded Chat]
  H --> I[SOAP Core: SubmitClaimDecision]
```

## 2. Data Model (SQLite)
- **`claims`**: `claim_id (PK)`, `policy_number`, `status`, `progress`, `decision`, `claim_type`, `network`, `payable_amount`, `total_billed`, `fields_json`, `line_items_json`, `fraud_flags_json`, `citations_json`, `pages_json`, `policy_json`, `core_ref`, `core_status`, `error`, `created_at`, `updated_at`, `latency_ms`.
- **`audit_log`**: `id (PK)`, `claim_id`, `actor`, `action`, `details_json`, `created_at` (immutable trail of automated & human actions).
- **`bill_hashes`**: `(file_hash, claim_id) PK`, `filename`, `created_at` (cross-claim duplicate bill detection).

## 3. Architecture Trade-Offs
- **Deterministic Rules vs. LLM Math**: Kept all arithmetic, policy clauses, waiting periods, co-pays, and M7 2027 rules in Python for 100% reproducibility, ₹0/claim cost, and auditability.
- **Offline RapidOCR vs. Cloud VLM**: Chosen for strict India data residency (DPDP/IRDAI) and zero API cost; optional Ollama `qwen2.5vl:7b` handles degraded/handwritten scans on GPU servers.
- **Render Docker vs. Serverless (Vercel)**: Required for long-lived background tasks, persistent SQLite/file hashes, and ONNX OCR binaries.

## 4. Architecture Overview
- **Ingestion & Extraction (`app/ingestion.py`)**: Async background queue processes multi-file claim packets (PDFs & phone photos), classifies pages (`bill`, `discharge`, `prescription`, `id`, `other`), computes SHA-256 hashes, and extracts structured fields + line items. Supports local offline VLM (`Ollama qwen2.5vl`) with a deterministic regex/heuristic fallback.
- **Deterministic Rules Engine (`app/rules_engine.py`)**: Keeps all arithmetic, waiting periods (30-day & 24-month), room-rent limits, proportionate deductions, cataract sub-limits, non-payable items, and co-pays **out of the LLM** for 100% reproducibility and auditability, citing exact policy clauses.
- **Fraud & Quality Signals (`app/fraud.py`)**: Detects cross-claim duplicate bills, impossible dates, total-vs-line-item mismatches, and name/age mismatches.
- **Core SOAP Adapter (`app/soap_client.py`)**: Integrates with Starr Health Core v1 (`Login`, `GetPolicy`, `SubmitClaimDecision`, `GetClaimStatus`) with session caching, `SESSION_EXPIRED` auto-relogin, `SYSTEM_BUSY` backoff retries, and `RequestId` idempotency.
- **Officer Workbench & Audit Log (`ui/index.html`, `app/db.py`)**: Queue, source-linked fields, line-item citations, approve/override with mandatory reason, and immutable audit trail.

## 2. India Data Residency & On-Premises Approach
- Packaged via `docker-compose.yml` with local **Ollama** and **SQLite/Postgres** so **zero PHI/PII leaves Starr Health's India VPC/on-prem servers**.

## 3. 5-Officer Pilot Rollout Plan (5 Days)
- **Days 1–2**: Shadow mode on 200 historical claims alongside 5 senior officers; measure field F1, payable MAE, and false-positive fraud rate.
- **Days 3–4**: Copilot-assisted mode (officers review pre-filled workbench + citations, override if needed, push to SOAP Core).
- **Day 5**: Sign-off on turnaround SLA (< 4 hours vs 4 days) and handover.

## 4. Success Metrics & Risks
- **Metrics**: Turnaround time (< 4h), Decision Accuracy (> 90%), Payable MAE (< ₹1,500), Override Rate (< 15%).
- **Risks & Mitigations**:
  - *Legacy SOAP timeouts/expiry*: Mitigated via `RequestId` idempotency and automatic session refresh.
  - *Handwritten/blurry scans*: Mitigated by routing low-confidence/fraud-flagged claims to `query` for human review.
