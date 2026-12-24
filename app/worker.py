import json
import time
from typing import List
from app.clause_reasoner import reason_clauses_with_citations
from app.db import add_audit, upsert_claim
from app.fraud import detect_fraud_signals
from app.ingestion import ingest_claim_files
from app.rules_engine import adjudicate_claim
from app.soap_client import soap_client


def process_claim_job(claim_id: str, policy_number: str, files: List[str], network: bool = True) -> None:
    t0 = time.time()
    try:
        upsert_claim(claim_id, policy_number=policy_number, status="processing", progress=f"0/{len(files)}")
        add_audit(claim_id, "system", "processing_started", {"policy_number": policy_number, "file_count": len(files)})

        ingested = ingest_claim_files(claim_id, files)
        fields = ingested["fields"]
        pages = ingested["pages"]
        upsert_claim(claim_id, progress=f"{len(files)}/{len(files)}")

        policy = None
        if policy_number:
            try:
                policy = soap_client.get_policy(policy_number)
            except Exception as e:
                add_audit(claim_id, "system", "soap_get_policy_warning", {"error": str(e)})

        fraud_flags = detect_fraud_signals(claim_id, fields, ingested["file_hashes"], policy)
        raw_text = "\n".join(p.get("text_preview", "") for p in pages)
        adj = adjudicate_claim(fields, policy, fraud_flags, network=network, raw_text=raw_text)
        reasoning = reason_clauses_with_citations(
            claim_id=claim_id,
            decision=adj["decision"],
            claim_type=adj.get("claim_type", "inpatient"),
            payable_amount=adj["payable_amount"],
            citations=adj["citations"],
            diagnosis=fields.get("diagnosis") or "",
            fraud_flags=fraud_flags,
        )

        latency_ms = int((time.time() - t0) * 1000)
        upsert_claim(
            claim_id,
            status="ready",
            decision=adj["decision"],
            claim_type=adj.get("claim_type", "inpatient"),
            network=1 if network else 0,
            payable_amount=adj["payable_amount"],
            total_billed=fields.get("total_billed") or 0.0,
            fields_json=json.dumps({
                "patient_name": fields.get("patient_name"),
                "admission_date": fields.get("admission_date"),
                "discharge_date": fields.get("discharge_date"),
                "diagnosis": fields.get("diagnosis"),
                "total_billed": fields.get("total_billed"),
            }),
            line_items_json=json.dumps(adj["line_items"]),
            fraud_flags_json=json.dumps(fraud_flags),
            citations_json=json.dumps(adj["citations"]),
            pages_json=json.dumps(pages),
            policy_json=json.dumps(policy) if policy else None,
            latency_ms=latency_ms,
        )
        add_audit(
            claim_id,
            "copilot",
            "adjudication_complete",
            {
                "decision": adj["decision"],
                "payable_amount": adj["payable_amount"],
                "fraud_flags": fraud_flags,
                "citations": adj["citations"],
                "clause_reasoning_provider": reasoning["provider"],
                "clause_reasoning": reasoning["explanation"],
                "latency_ms": latency_ms,
            },
        )
    except Exception as e:
        upsert_claim(claim_id, status="failed", error=str(e))
        add_audit(claim_id, "system", "processing_failed", {"error": str(e)})
