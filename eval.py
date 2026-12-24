import json
import os
import time
from app.db import init_db, get_claim
from app.worker import process_claim_job


def run_eval(limit: int = 20) -> None:
    init_db()
    with open("data/gold_set_20.json") as f:
        gold = json.load(f)[:limit]
    with open("data/claims_index.json") as f:
        idx = {c["claim_id"]: c for c in json.load(f)}

    dec_correct = 0
    abs_errors = []
    latencies = []

    for g in gold:
        cid = g["claim_id"]
        meta = idx[cid]
        files = [os.path.join("data", "claims", cid, fn) for fn in meta["files"]]
        t0 = time.time()
        process_claim_job(cid, meta["policy_number"], files)
        latencies.append((time.time() - t0) * 1000)
        res = get_claim(cid)
        if res and res.get("decision") == g["decision"]:
            dec_correct += 1
        pred_amt = float((res or {}).get("payable_amount") or 0.0)
        abs_errors.append(abs(pred_amt - float(g["payable_amount"])))
        print(f"{cid}: pred=({res.get('decision')}, ₹{pred_amt}) | gold=({g['decision']}, ₹{g['payable_amount']})")

    n = len(gold)
    print("\n--- Eval Summary ---")
    print(f"Decision Accuracy: {dec_correct}/{n} ({dec_correct/n:.1%})")
    print(f"Payable MAE: ₹{sum(abs_errors)/n:,.2f}")
    print(f"Avg Latency: {sum(latencies)/n:,.0f} ms")
    print("Estimated Cost/Claim: ₹0.00 (local/deterministic)")


if __name__ == "__main__":
    run_eval(5)
