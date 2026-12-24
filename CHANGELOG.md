# Changelog

## [1.1.0] - 2026-12-24 (M7 Change Request)
### Added
- **Date-versioned rules engine** (`app/rules_engine.py`): Rules effective for `admission_date >= 2027-01-01` while preserving pre-2027 rules for earlier admissions.
- **Day-care claim type (`daycare` | `inpatient`)**: Automatically classifies same-day admissions or `"day care"`/`"day-care"` discharge summaries on/after `2027-01-01`, skipping room-rent capping & proportionate deduction while retaining non-payables, waiting periods, cataract sub-limit, and co-pay.
- **Non-network 15% co-pay**: Applies an additional 15% co-pay when `network=false` on/after `2027-01-01`, capped at 30% total co-pay across age/plan/network.
- **Eval hook & UI**: Added `claim_type` to `GET /api/eval/claims/{claim_id}` and `claim_type` + `network` badges to the Officer Workbench.
