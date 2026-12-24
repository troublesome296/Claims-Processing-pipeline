from datetime import date
from typing import Any, Dict, List, Optional, Tuple
from app.db import register_bill_hash


def detect_fraud_signals(
    claim_id: str,
    fields: Dict[str, Any],
    file_hashes: List[Tuple[str, str]],
    policy: Optional[Dict[str, Any]] = None,
) -> List[str]:
    flags: List[str] = []

    # 1. Duplicate bill across claims
    for fhash, fname in file_hashes:
        dups = register_bill_hash(fhash, claim_id, fname)
        if dups:
            if "duplicate_bill" not in flags:
                flags.append("duplicate_bill")

    # 2. Impossible dates
    adm = fields.get("admission_date")
    dis = fields.get("discharge_date")
    if adm and dis:
        try:
            d_adm = date.fromisoformat(adm)
            d_dis = date.fromisoformat(dis)
            if d_dis < d_adm:
                flags.append("impossible_dates")
        except ValueError:
            flags.append("impossible_dates")

    # 3. Total mismatch
    items = fields.get("line_items") or []
    total_billed = fields.get("total_billed")
    if items and total_billed is not None:
        line_sum = sum(float(i.get("amount", 0)) for i in items)
        if abs(line_sum - float(total_billed)) > max(10.0, 0.02 * float(total_billed)):
            flags.append("total_mismatch")

    # 4. Name / age mismatch across documents or against core policy (fuzzy match for OCR typos like Iyer/lyer)
    import re
    from difflib import SequenceMatcher
    norm = lambda s: re.sub(r"[^a-z]", "", s.lower()).replace("l", "i")
    sim = lambda a, b: SequenceMatcher(None, a, b).ratio()
    names = [norm(n) for n in (fields.get("names_seen") or []) if n and norm(n)]
    if len(names) > 1 and any(sim(names[0], n) < 0.80 for n in names[1:]):
        flags.append("name_age_mismatch")
    ages = [int(a) for a in (fields.get("ages_seen") or []) if a is not None]
    if ages and (max(ages) - min(ages) > 2):
        if "name_age_mismatch" not in flags:
            flags.append("name_age_mismatch")

    if policy and policy.get("MemberName") and fields.get("patient_name"):
        p_norm = norm(policy["MemberName"])
        c_norm = norm(fields["patient_name"])
        if sim(p_norm, c_norm) < 0.80 and p_norm not in c_norm and c_norm not in p_norm and "Family" not in (policy.get("Plan") or ""):
            if "name_age_mismatch" not in flags:
                flags.append("name_age_mismatch")

    return flags
