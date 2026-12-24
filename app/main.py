import json
import os
from typing import Any, Dict, List, Optional
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from app.config import ENABLE_EVAL_HOOK
from app.db import add_audit, get_claim, init_db, list_audit, list_claims, upsert_claim
from app.soap_client import soap_client
from app.worker import process_claim_job

app = FastAPI(title="ScaleStarr Health Claims Copilot", version="1.0.0")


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


@app.post("/api/eval/claims")
def eval_submit_claim(req: EvalClaimRequest, bg: BackgroundTasks) -> Dict[str, str]:
    if not ENABLE_EVAL_HOOK:
        raise HTTPException(status_code=404, detail="Eval hook disabled")
    upsert_claim(req.claim_id, policy_number=req.policy_number, status="queued", progress=f"0/{len(req.files)}")
    bg.add_task(process_claim_job, req.claim_id, req.policy_number, req.files)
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


@app.get("/")
def serve_ui() -> FileResponse:
    return FileResponse(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html"))
