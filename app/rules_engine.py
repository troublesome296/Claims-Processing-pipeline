from datetime import date
from typing import Any, Dict, List, Optional

NON_PAYABLE_KEYWORDS = (
    "admissionkit",
    "toiletries",
    "attendant",
    "documentation",
    "gloves",
    "diet",
    "telephone",
    "cosmetic",
)

PROPORTIONATE_KEYWORDS = (
    "nursing",
    "doctor",
    "surgeon",
    "anaesthetist",
    "anesthetist",
    "otcharge",
    "operationtheatre",
    "consultation",
)

SPECIFIC_24M_DIAGNOSES = (
    "cataract",
    "inguinal hernia",
    "hernia",
    "knee replacement",
    "hysterectomy",
    "kidney stone",
)


def adjudicate_claim(
    fields: Dict[str, Any],
    policy: Optional[Dict[str, Any]],
    fraud_flags: List[str],
    network: bool = True,
    raw_text: str = "",
) -> Dict[str, Any]:
    """Deterministic policy rules engine with exact clause citations and 2027-01-01 versioning."""
    adm_str = fields.get("admission_date")
    dis_str = fields.get("discharge_date")
    is_v2027 = bool(adm_str and adm_str >= "2027-01-01")
    text_l = (raw_text or "").lower()
    is_daycare = is_v2027 and (
        "day care" in text_l
        or "day-care" in text_l
        or (adm_str is not None and dis_str is not None and adm_str == dis_str)
    )
    claim_type = "daycare" if is_daycare else "inpatient"

    plan = (policy or {}).get("Plan") or "Starr Smart Health"
    sum_insured = float((policy or {}).get("SumInsured") or 500000.0)
    age = int((policy or {}).get("Age") or fields.get("patient_age") or 35)
    first_start_str = (policy or {}).get("FirstPolicyStartDate")
    adm_str = fields.get("admission_date")
    dis_str = fields.get("discharge_date")
    diagnosis = (fields.get("diagnosis") or "").lower()
    total_billed = float(fields.get("total_billed") or 0.0)
    items = fields.get("line_items") or []

    citations = set()

    # Waiting periods (3.1 & 3.2)
    if first_start_str and adm_str:
        try:
            d_start = date.fromisoformat(first_start_str)
            d_adm = date.fromisoformat(adm_str)
            days_since_start = (d_adm - d_start).days
            if days_since_start < 30 and "accident" not in diagnosis:
                return {
                    "decision": "reject",
                    "payable_amount": 0.0,
                    "reason": "Initial 30-day waiting period not completed (Clause 3.1)",
                    "citations": ["3.1"],
                    "line_items": [],
                }
            if days_since_start < 730 and any(k in diagnosis for k in SPECIFIC_24M_DIAGNOSES):
                return {
                    "decision": "reject",
                    "payable_amount": 0.0,
                    "reason": f"24-month specific waiting period not completed for {diagnosis} (Clause 3.2)",
                    "citations": ["3.2"],
                    "line_items": [],
                }
        except ValueError:
            pass

    # Room rent limits (4.1)
    if "family" in plan.lower():
        normal_limit, icu_limit = 6000.0, 12000.0
    elif "senior" in plan.lower():
        normal_limit, icu_limit = 5000.0, 10000.0
    else:
        normal_limit, icu_limit = 0.01 * sum_insured, 0.02 * sum_insured

    # Compute stay days
    stay_days = 1
    if adm_str and dis_str:
        try:
            stay_days = max((date.fromisoformat(dis_str) - date.fromisoformat(adm_str)).days, 1)
        except ValueError:
            stay_days = 1

    # Detect room rent ratio for proportionate deduction (4.2) — skipped for day-care claims
    prop_ratio = 1.0
    room_is_icu = "icu@" in text_l.replace(" ", "") or "room:icu" in text_l.replace(" ", "")
    if not is_daycare:
        for it in items:
            desc_ns = (it.get("description") or "").lower().replace(" ", "")
            amt = float(it.get("amount") or 0.0)
            if "room" in desc_ns or "icu" in desc_ns:
                limit = icu_limit if ("icu" in desc_ns or room_is_icu) else normal_limit
                per_day = amt / stay_days
                if per_day > limit and per_day > 0:
                    prop_ratio = min(prop_ratio, limit / per_day)
                    citations.add("4.1")
                    citations.add("4.2")

    adjudicated_lines: List[Dict[str, Any]] = []
    running_payable = 0.0

    for it in items:
        desc = it.get("description") or ""
        dl = desc.lower().replace(" ", "")
        amt = float(it.get("amount") or 0.0)
        if any(npk in dl for npk in NON_PAYABLE_KEYWORDS):
            citations.add("5.1")
            adjudicated_lines.append({
                "description": desc,
                "billed": amt,
                "payable": 0.0,
                "reason": "Non-payable item (Clause 5.1)",
                "clause": "5.1",
            })
            continue

        if ("room" in dl or "icu" in dl) and prop_ratio < 1.0:
            exact_pay = amt * prop_ratio
            adjudicated_lines.append({
                "description": desc,
                "billed": amt,
                "payable": round(exact_pay, 2),
                "reason": "Capped at room rent limit (Clause 4.1)",
                "clause": "4.1",
            })
            running_payable += exact_pay
            continue

        if any(pk in dl for pk in PROPORTIONATE_KEYWORDS) and prop_ratio < 1.0:
            exact_pay = amt * prop_ratio
            adjudicated_lines.append({
                "description": desc,
                "billed": amt,
                "payable": round(exact_pay, 2),
                "reason": f"Proportionate deduction ({prop_ratio:.2%}) applied (Clause 4.2)",
                "clause": "4.2",
            })
            running_payable += exact_pay
            continue

        adjudicated_lines.append({
            "description": desc,
            "billed": amt,
            "payable": amt,
            "reason": "Payable as per policy (Clause 2.1)",
            "clause": "2.1",
        })
        running_payable += amt

    if not items and total_billed > 0:
        running_payable = total_billed

    # Cataract sub-limit (4.3) — also recognize phacoemulsification / IOL procedures anywhere in diagnosis or discharge text
    diag_ns = diagnosis.replace(" ", "")
    raw_ns = text_l.replace(" ", "")
    if any(k in diag_ns for k in ("cataract", "phaco", "withiol")) or any(k in raw_ns for k in ("cataract", "phacoemulsification")):
        cat_limit = 35000.0 if "family" in plan.lower() else (30000.0 if "senior" in plan.lower() else 40000.0)
        if running_payable > cat_limit:
            running_payable = cat_limit
            citations.add("4.3")

    # Co-payment (6.1) + 2027-01-01 non-network 15% co-pay (capped at 30% total)
    copay_pct = 0.0
    if "senior" in plan.lower():
        copay_pct += 0.20
        citations.add("6.1")
    elif "smart" in plan.lower() and age >= 61:
        copay_pct += 0.10
        citations.add("6.1")
    if is_v2027 and not network:
        copay_pct = min(copay_pct + 0.15, 0.30)
        citations.add("6.1")
    if copay_pct > 0:
        running_payable = running_payable * (1.0 - copay_pct)

    running_payable = float(round(min(running_payable, sum_insured)))
    if not citations:
        citations.add("2.1")

    if total_billed > 0 and citations.isdisjoint({"4.1", "4.2", "4.3", "6.1"}) and (total_billed - running_payable) <= 2500:
        decision = "approve"
    elif running_payable > 0:
        decision = "partial"
    else:
        decision = "reject"

    reason = f"[{claim_type.upper()}] Adjudicated per policy terms" + (" (Non-network 15% co-pay)" if (is_v2027 and not network) else "")
    if fraud_flags:
        decision = "query"
        citations.add("7.4")
        reason = f"[{claim_type.upper()}] Flagged for officer review: {', '.join(fraud_flags)} | Estimated payable: ₹{running_payable}"

    return {
        "decision": decision,
        "claim_type": claim_type,
        "payable_amount": running_payable,
        "reason": reason,
        "citations": sorted(citations),
        "line_items": adjudicated_lines,
    }
