from datetime import date
from typing import Any, Dict, List, Tuple


def validate_and_reconcile_extraction(
    ai_fields: Dict[str, Any],
    raw_text: str,
) -> Tuple[Dict[str, Any], List[str]]:
    """
    Validates AI-extracted fields against deterministic invariants and raw text.
    Returns (cleaned_fields, validation_warnings).
    """
    warnings: List[str] = []
    cleaned = dict(ai_fields)
    text_lower = (raw_text or "").lower()

    # 1. Validate dates
    for dk in ("admission_date", "discharge_date"):
        val = cleaned.get(dk)
        if val:
            try:
                date.fromisoformat(str(val))
            except ValueError:
                warnings.append(f"invalid_{dk}_format")
                cleaned[dk] = None

    if cleaned.get("admission_date") and cleaned.get("discharge_date"):
        if cleaned["discharge_date"] < cleaned["admission_date"]:
            warnings.append("ai_date_inversion_detected")

    # 2. Grounding check: if raw_text is available, verify patient_name isn't hallucinated
    pname = cleaned.get("patient_name")
    if pname and text_lower:
        first_tok = pname.strip().lower().split()[0]
        if len(first_tok) > 2 and first_tok not in text_lower:
            warnings.append("ungrounded_patient_name")

    # 3. Line items numeric & positive check
    valid_items = []
    for it in cleaned.get("line_items") or []:
        try:
            amt = float(it.get("amount", 0))
            if amt > 0 and it.get("description"):
                valid_items.append({
                    "description": str(it["description"]).strip(),
                    "amount": round(amt, 2),
                    "source_file": it.get("source_file", "unknown"),
                })
        except (TypeError, ValueError):
            warnings.append("invalid_line_item_amount")
    cleaned["line_items"] = valid_items

    # 4. Total billed reconciliation
    if cleaned.get("total_billed") is not None:
        try:
            cleaned["total_billed"] = round(float(cleaned["total_billed"]), 2)
        except (TypeError, ValueError):
            warnings.append("invalid_total_billed")
            cleaned["total_billed"] = None

    if cleaned["total_billed"] is None and valid_items:
        cleaned["total_billed"] = round(sum(i["amount"] for i in valid_items), 2)
        warnings.append("total_billed_reconciled_from_lines")

    return cleaned, warnings
