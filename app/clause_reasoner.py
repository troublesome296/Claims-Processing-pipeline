import httpx
from typing import Any, Dict, List
from app.config import LLM_PROVIDER, OLLAMA_MODEL, OLLAMA_URL

POLICY_CLAUSE_TEXT: Dict[str, str] = {
    "2.1": "In-patient treatment: room rent, nursing, doctor and surgeon fees, OT charges, medicines, implants, consumables and diagnostics incurred during hospitalisation, subject to Section 4 limits.",
    "3.1": "Initial waiting period: expenses for any illness contracted within 30 days of the first policy start date are not payable (does not apply to accidents).",
    "3.2": "Specific waiting period: cataract, inguinal hernia, knee replacement, hysterectomy and kidney stones are payable only after 24 months of continuous coverage.",
    "4.1": "Room rent limit: payable up to 1% SI/day normal & 2% SI/day ICU (Smart), INR 6,000/12,000 (Family), or INR 5,000/10,000 (Senior).",
    "4.2": "Proportionate deduction: if room rent exceeds 4.1 limit, room rent, nursing, doctor, surgeon, anaesthetist and OT charges are reduced proportionally; pharmacy, implants, consumables and diagnostics are not reduced.",
    "4.3": "Cataract sub-limit: payable up to INR 40,000 (Smart), INR 35,000 (Family), or INR 30,000 (Senior) per eye after other deductions.",
    "5.1": "Non-payable items: admission kit, toiletries, attendant charges, documentation charges, gloves, diet charges for attendant, telephone charges, cosmetic charges.",
    "6.1": "Co-payment: 20% (Senior), 10% at age 61+ (Smart), 0% (Family). From 2027-01-01, non-network hospitals add 15% co-pay, capped at 30% total.",
    "7.4": "Fraud and misrepresentation: claims supported by duplicate, altered or inconsistent documents will be investigated and may be denied.",
}


def reason_clauses_with_citations(
    claim_id: str,
    decision: str,
    claim_type: str,
    payable_amount: float,
    citations: List[str],
    diagnosis: str = "",
    fraud_flags: List[str] = None,
) -> Dict[str, Any]:
    """
    Produces human-readable policy clause reasoning with exact citations.
    Uses local Ollama LLM when LLM_PROVIDER=ollama; falls back deterministically
    to verbatim policy clauses so adjudication never fails or hallucinates math.
    """
    cited = [{"clause": c, "text": POLICY_CLAUSE_TEXT.get(c, "See policy wording.")} for c in citations]
    summary_prompt = (
        f"Explain in 2 short sentences why claim {claim_id} ({claim_type}, diagnosis={diagnosis or 'N/A'}) "
        f"received decision={decision}, payable=INR {payable_amount}, fraud_flags={fraud_flags or []}. "
        f"Cite only these clauses: {cited}. Do NOT change any numbers."
    )

    if LLM_PROVIDER == "ollama":
        try:
            r = httpx.post(
                f"{OLLAMA_URL}/api/generate",
                json={"model": OLLAMA_MODEL, "prompt": summary_prompt, "stream": False},
                timeout=30.0,
            )
            if r.status_code == 200 and r.json().get("response"):
                return {
                    "provider": f"ollama:{OLLAMA_MODEL}",
                    "explanation": r.json()["response"].strip(),
                    "citations": cited,
                }
        except Exception:
            pass

    # Deterministic grounded fallback using verbatim policy clause text
    reasons = [f"Clause {c['clause']}: {c['text']}" for c in cited]
    flag_note = f" Fraud/quality flags ({', '.join(fraud_flags)}) routed claim to officer review." if fraud_flags else ""
    explanation = (
        f"Claim {claim_id} ({claim_type}) adjudicated as {decision.upper()} with payable ₹{payable_amount:,.0f}."
        f"{flag_note} Basis: " + " | ".join(reasons)
    )
    return {
        "provider": "deterministic_clause_fallback",
        "explanation": explanation,
        "citations": cited,
    }
