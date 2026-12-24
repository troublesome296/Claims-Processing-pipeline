from fastapi.testclient import TestClient
from app.main import app
from app.rules_engine import adjudicate_claim
from app.fraud import detect_fraud_signals
from app.validator import validate_and_reconcile_extraction


def test_non_payable_and_copay():
    fields = {
        "admission_date": "2026-10-01",
        "discharge_date": "2026-10-03",
        "diagnosis": "Pneumonia",
        "total_billed": 11000,
        "line_items": [
            {"description": "Room Rent", "amount": 8000},
            {"description": "Admission Kit", "amount": 1000},
            {"description": "Medicines", "amount": 2000},
        ],
    }
    policy = {"Plan": "Starr Senior Care", "SumInsured": 500000, "Age": 68, "FirstPolicyStartDate": "2020-01-01"}
    res = adjudicate_claim(fields, policy, [])
    # Room rent 8000/2 = 4000 <= 5000 limit; Admission kit 1000 excluded; 10000 * 0.8 (20% copay) = 8000
    assert res["decision"] == "partial"
    assert res["payable_amount"] == 8000.0
    assert "5.1" in res["citations"]
    assert "6.1" in res["citations"]


def test_fraud_impossible_dates():
    flags = detect_fraud_signals(
        "CLM_TEST",
        {"admission_date": "2026-10-05", "discharge_date": "2026-10-01"},
        [],
        None,
    )
    assert "impossible_dates" in flags


def test_eval_hook_endpoint():
    client = TestClient(app)
    r = client.get("/api/metrics")
    assert r.status_code == 200


def test_validator_catches_hallucination_and_reconciles():
    ai_fields = {
        "patient_name": "Hallucinated Person",
        "admission_date": "2026-10-05",
        "discharge_date": "2026-10-01",
        "total_billed": None,
        "line_items": [{"description": "Room Rent", "amount": 5000}],
    }
    cleaned, warnings = validate_and_reconcile_extraction(ai_fields, "Patient Name: Geeta Menon\nRoom Rent 5000")
    assert "ai_date_inversion_detected" in warnings
    assert "ungrounded_patient_name" in warnings
    assert "total_billed_reconciled_from_lines" in warnings
    assert cleaned["total_billed"] == 5000.0


def test_m7_daycare_and_non_network_2027_cutoff():
    # Before 2027-01-01: no non-network co-pay, room rent deduction applies
    fields_pre = {
        "admission_date": "2026-12-31",
        "discharge_date": "2026-12-31",
        "diagnosis": "Cataract",
        "total_billed": 20000,
        "line_items": [{"description": "Medicines", "amount": 20000}],
    }
    pol_senior = {"Plan": "Starr Senior Care", "SumInsured": 500000, "Age": 68, "FirstPolicyStartDate": "2020-01-01"}
    r_pre = adjudicate_claim(fields_pre, pol_senior, [], network=False)
    assert r_pre["claim_type"] == "inpatient"
    assert r_pre["payable_amount"] == 16000.0  # 20% senior co-pay only

    # On/after 2027-01-01: same-day -> daycare, non-network +15% capped at 30% (20% + 15% = 35% -> 30%)
    fields_2027 = dict(fields_pre, admission_date="2027-01-01", discharge_date="2027-01-01")
    r_2027 = adjudicate_claim(fields_2027, pol_senior, [], network=False, raw_text="day care cataract")
    assert r_2027["claim_type"] == "daycare"
    assert r_2027["payable_amount"] == 14000.0  # 30% capped co-pay on 20000


def test_db_audit_and_dup_hash_and_chat():
    import uuid
    from app.db import init_db, upsert_claim, add_audit, register_bill_hash
    init_db()
    h = f"hash_{uuid.uuid4().hex}"
    upsert_claim("TEST_DB_1", policy_number="P1", status="ready", decision="approve", payable_amount=1000, total_billed=1000)
    add_audit("TEST_DB_1", "tester", "unit_check", {"ok": True})
    assert register_bill_hash(h, "TEST_DB_1", "bill.pdf") == []
    assert "TEST_DB_1" in register_bill_hash(h, "TEST_DB_2", "bill.pdf")
    client = TestClient(app)
    r = client.post("/api/claims/TEST_DB_1/chat", json={"question": "What is the payable amount?"})
    assert r.status_code == 200
    assert r.json()["grounded"] is True


def test_hindi_devanagari_extraction():
    from app.ingestion import _extract_structured_from_text
    hindi_doc = "रोगी का नाम Ramesh Kumar\nभर्ती तिथि 2027-01-10\nछुट्टी तिथि 2027-01-10\nनिदान मोतियाबिंद\nकुल राशि 35000"
    ext = _extract_structured_from_text(hindi_doc, "hindi_bill.jpg")
    assert "Ramesh Kumar" in (ext["patient_name"] or "")
    assert ext["admission_date"] == "2027-01-10"
    assert ext["discharge_date"] == "2027-01-10"
    assert "cataract" in (ext["diagnosis"] or "").lower()
    assert ext["total_billed"] == 35000.0


def test_security_headers_health_and_upload_validation():
    client = TestClient(app)
    rh = client.get("/health")
    assert rh.status_code == 200
    assert rh.json()["rules_version"] == "2027-01-01"
    assert rh.headers["X-Content-Type-Options"] == "nosniff"
    assert rh.headers["X-Frame-Options"] == "DENY"
    rb = client.post("/api/claims/upload", data={"claim_id": "../evil", "policy_number": "P1"}, files=[("files", ("a.pdf", b"%PDF", "application/pdf"))])
    assert rb.status_code == 400
    rb2 = client.post("/api/claims/upload", data={"claim_id": "CLM_OK", "policy_number": "P1"}, files=[("files", ("evil.exe", b"MZ", "application/octet-stream"))])
    assert rb2.status_code == 400


def test_clause_reasoner_with_citations():
    from app.clause_reasoner import reason_clauses_with_citations
    res = reason_clauses_with_citations(
        claim_id="CLM_R1",
        decision="partial",
        claim_type="daycare",
        payable_amount=40000,
        citations=["4.3", "5.1"],
        diagnosis="Cataract",
    )
    assert res["citations"] and res["citations"][0]["clause"] == "4.3"
    assert "40,000" in res["explanation"]
    assert res["provider"] in ("deterministic_clause_fallback",) or res["provider"].startswith("ollama:")
