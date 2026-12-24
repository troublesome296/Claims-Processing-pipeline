from fastapi.testclient import TestClient
from app.main import app
from app.rules_engine import adjudicate_claim
from app.fraud import detect_fraud_signals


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
