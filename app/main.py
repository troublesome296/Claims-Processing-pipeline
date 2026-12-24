import json
import os
import re
from typing import Any, Dict, List, Optional
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from app.config import ENABLE_EVAL_HOOK
from app.db import add_audit, get_claim, get_conn, init_db, list_audit, list_claims, upsert_claim
from app.soap_client import soap_client
from app.worker import process_claim_job

app = FastAPI(title="ScaleStarr Health Claims Copilot", version="1.1.0")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
ALLOWED_EXTS = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/health")
def health_check() -> Dict[str, Any]:
    conn = get_conn()
    conn.execute("SELECT 1")
    conn.close()
    return {"status": "ok", "version": "1.1.0", "rules_version": "2027-01-01", "data_residency": "IN"}


@app.on_event("startup")
def on_startup() -> None:
    init_db()


class EvalClaimRequest(BaseModel):
    claim_id: str
    policy_number: str
    files: List[str]
    network: bool = True


class OverrideRequest(BaseModel):
    decision: str
    payable_amount: float
    reason: str
    officer: str = "officer_1"


class ChatRequest(BaseModel):
    question: str


class NetworkRequest(BaseModel):
    network: bool
    officer: str = "officer_1"


@app.post("/api/eval/claims")
def eval_submit_claim(req: EvalClaimRequest, bg: BackgroundTasks) -> Dict[str, str]:
    if not ENABLE_EVAL_HOOK:
        raise HTTPException(status_code=404, detail="Eval hook disabled")
    upsert_claim(req.claim_id, policy_number=req.policy_number, status="queued", progress=f"0/{len(req.files)}", network=1 if req.network else 0)
    bg.add_task(process_claim_job, req.claim_id, req.policy_number, req.files, req.network)
    return {"status_url": f"/api/eval/claims/{req.claim_id}"}


@app.get("/api/eval/claims/{claim_id}")
def eval_get_claim(claim_id: str) -> Dict[str, Any]:
    if not ENABLE_EVAL_HOOK:
        raise HTTPException(status_code=404, detail="Eval hook disabled")
    c = get_claim(claim_id)
    if not c:
        raise HTTPException(status_code=404, detail="Claim not found")
    resp: Dict[str, Any] = {"status": c["status"]}
    if c["status"] == "ready":
        resp["result"] = {
            "decision": c["decision"],
            "claim_type": c.get("claim_type") or "inpatient",
            "payable_amount": c["payable_amount"],
            "fields": c["fields"] or {},
            "fraud_flags": c["fraud_flags"] or [],
        }
    elif c["status"] == "failed":
        resp["error"] = c.get("error")
    return resp


@app.get("/api/claims")
def api_list_claims() -> List[Dict[str, Any]]:
    return list_claims()


@app.get("/api/claims/{claim_id}")
def api_get_claim(claim_id: str) -> Dict[str, Any]:
    c = get_claim(claim_id)
    if not c:
        raise HTTPException(status_code=404, detail="Claim not found")
    return c


@app.post("/api/claims/{claim_id}/override")
def api_override_claim(claim_id: str, req: OverrideRequest) -> Dict[str, Any]:
    c = get_claim(claim_id)
    if not c:
        raise HTTPException(status_code=404, detail="Claim not found")
    upsert_claim(claim_id, decision=req.decision.lower(), payable_amount=req.payable_amount)
    add_audit(
        claim_id,
        req.officer,
        "officer_override",
        {"decision": req.decision.lower(), "payable_amount": req.payable_amount, "reason": req.reason},
    )
    return {"status": "ok", "claim_id": claim_id, "decision": req.decision.lower(), "payable_amount": req.payable_amount}


@app.post("/api/claims/{claim_id}/push-core")
def api_push_core(claim_id: str) -> Dict[str, Any]:
    c = get_claim(claim_id)
    if not c:
        raise HTTPException(status_code=404, detail="Claim not found")
    res = soap_client.submit_claim_decision(
        claim_id=claim_id,
        decision=c["decision"] or "query",
        payable_amount=c["payable_amount"] or 0.0,
        remarks=f"Copilot decision; citations={c.get('citations') or []}",
        request_id=f"starr-{claim_id}",
    )
    upsert_claim(claim_id, core_ref=res.get("ReferenceNumber"), core_status=res.get("Status"))
    add_audit(claim_id, "system", "soap_submit_decision", res)
    return res


@app.get("/api/audit")
def api_audit(claim_id: Optional[str] = None) -> List[Dict[str, Any]]:
    return list_audit(claim_id)


@app.get("/api/metrics")
def api_metrics() -> Dict[str, Any]:
    claims = list_claims()
    ready = [c for c in claims if c["status"] == "ready"]
    avg_ms = int(sum(c.get("latency_ms", 0) for c in ready) / len(ready)) if ready else 0
    return {
        "total_claims": len(claims),
        "ready": len(ready),
        "queued_or_processing": len([c for c in claims if c["status"] in ("queued", "processing")]),
        "avg_latency_ms": avg_ms,
    }


@app.post("/api/claims/upload")
async def api_upload_claim(
    bg: BackgroundTasks,
    claim_id: str = Form(...),
    policy_number: str = Form(...),
    files: List[UploadFile] = File(...),
) -> Dict[str, str]:
    if not SAFE_ID_RE.match(claim_id):
        raise HTTPException(status_code=400, detail="Invalid claim_id format")
    from pathlib import Path
    from app.config import UPLOAD_DIR
    dest_dir = Path(UPLOAD_DIR) / claim_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    saved_paths: List[str] = []
    for f in files:
        safe_name = os.path.basename(f.filename or "upload.pdf")
        ext = os.path.splitext(safe_name)[1].lower()
        if ext not in ALLOWED_EXTS:
            raise HTTPException(status_code=400, detail=f"Unsupported file type: {ext}")
        content = await f.read()
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"File too large: {safe_name}")
        dest = dest_dir / safe_name
        dest.write_bytes(content)
        saved_paths.append(str(dest))
    upsert_claim(claim_id, policy_number=policy_number, status="queued", progress=f"0/{len(saved_paths)}")
    bg.add_task(process_claim_job, claim_id, policy_number, saved_paths)
    return {"status_url": f"/api/eval/claims/{claim_id}", "claim_id": claim_id}


@app.post("/api/claims/{claim_id}/network")
def api_set_network(claim_id: str, req: NetworkRequest) -> Dict[str, Any]:
    """Lets an officer set network/non-network status and immediately re-adjudicate."""
    from app.rules_engine import adjudicate_claim
    c = get_claim(claim_id)
    if not c:
        raise HTTPException(status_code=404, detail="Claim not found")
    fields = dict(c.get("fields") or {})
    fields["line_items"] = [
        {"description": l.get("description"), "amount": l.get("billed", l.get("amount", 0))}
        for l in (c.get("line_items") or [])
    ]
    raw_text = "\n".join(p.get("text_preview", "") for p in (c.get("pages") or []))
    adj = adjudicate_claim(fields, c.get("policy"), c.get("fraud_flags") or [], network=req.network, raw_text=raw_text)
    upsert_claim(
        claim_id,
        network=1 if req.network else 0,
        decision=adj["decision"],
        claim_type=adj.get("claim_type", "inpatient"),
        payable_amount=adj["payable_amount"],
        line_items_json=json.dumps(adj["line_items"]),
        citations_json=json.dumps(adj["citations"]),
    )
    add_audit(claim_id, req.officer, "network_updated", {"network": req.network, "payable_amount": adj["payable_amount"]})
    return {"status": "ok", "claim_id": claim_id, "network": req.network, "decision": adj["decision"], "payable_amount": adj["payable_amount"]}


@app.get("/api/claims/{claim_id}/reasoning")
def api_claim_reasoning(claim_id: str) -> Dict[str, Any]:
    """Returns LLM (or deterministic policy-text fallback) clause reasoning with verbatim citations."""
    from app.clause_reasoner import reason_clauses_with_citations
    c = get_claim(claim_id)
    if not c:
        raise HTTPException(status_code=404, detail="Claim not found")
    f = c.get("fields") or {}
    return reason_clauses_with_citations(
        claim_id=claim_id,
        decision=c.get("decision") or "query",
        claim_type=c.get("claim_type") or "inpatient",
        payable_amount=float(c.get("payable_amount") or 0.0),
        citations=c.get("citations") or ["2.1"],
        diagnosis=f.get("diagnosis") or "",
        fraud_flags=c.get("fraud_flags") or [],
    )


@app.post("/api/claims/{claim_id}/chat")
def api_claim_chat(claim_id: str, req: ChatRequest) -> Dict[str, Any]:
    """Grounded officer chat on a single claim's documents and adjudication."""
    c = get_claim(claim_id)
    if not c:
        raise HTTPException(status_code=404, detail="Claim not found")
    f = c.get("fields") or {}
    lines = c.get("line_items") or []
    flags = c.get("fraud_flags") or []
    q = req.question.lower()
    if "fraud" in q or "flag" in q:
        ans = f"Fraud/quality signals for {claim_id}: {', '.join(flags) if flags else 'None detected'}."
    elif "payable" in q or "amount" in q or "deduct" in q:
        ans = (
            f"Decision: {c.get('decision')}, Payable: ₹{c.get('payable_amount')} "
            f"(Billed: ₹{c.get('total_billed')}). Citations: {', '.join(c.get('citations') or [])}."
        )
    elif "line" in q or "item" in q:
        ans = "; ".join(f"{l['description']}: ₹{l['payable']}/{l['billed']} ({l['reason']})" for l in lines) or "No line items."
    else:
        ans = (
            f"Claim {claim_id} | Patient: {f.get('patient_name')}, Diagnosis: {f.get('diagnosis')}, "
            f"Stay: {f.get('admission_date')} to {f.get('discharge_date')}, "
            f"Decision: {c.get('decision')} (₹{c.get('payable_amount')})."
        )
    return {"claim_id": claim_id, "answer": ans, "grounded": True}


@app.get("/")
def serve_ui() -> FileResponse:
    return FileResponse(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html"))
