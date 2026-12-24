import base64
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import fitz  # PyMuPDF
import httpx
from app.config import LLM_PROVIDER, OLLAMA_MODEL, OLLAMA_URL, OPENAI_API_KEY, GEMINI_API_KEY, UPLOAD_DIR
from app.validator import validate_and_reconcile_extraction

_OCR_ENGINE = None


def _run_local_ocr(image_bytes: bytes) -> str:
    global _OCR_ENGINE
    try:
        if _OCR_ENGINE is None:
            from rapidocr_onnxruntime import RapidOCR
            _OCR_ENGINE = RapidOCR()
        result, _ = _OCR_ENGINE(image_bytes)
        if result:
            return "\n".join(line[1] for line in result if len(line) > 1)
    except Exception:
        pass
    return ""


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def download_if_url(file_ref: str, claim_id: str) -> str:
    if file_ref.startswith("http://") or file_ref.startswith("https://"):
        dest_dir = Path(UPLOAD_DIR) / claim_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        fname = file_ref.split("/")[-1].split("?")[0] or "doc.pdf"
        dest = dest_dir / fname
        r = httpx.get(file_ref, timeout=30.0, follow_redirects=True)
        r.raise_for_status()
        dest.write_bytes(r.content)
        return str(dest)
    return file_ref


def classify_page_text(text: str, filename: str) -> str:
    t = re.sub(r"\s+", "", text.lower())
    if "dischargesummary" in t or "dateofadmission" in t or "dateofdischarge" in t:
        return "discharge"
    if any(k in t for k in ("finalbill", "hospitalbill", "invoice", "roomrent", "totalbilled", "billno", "particulars")):
        return "bill"
    if any(k in t for k in ("rx", "prescription", "tab.", "cap.", "syrup", "mbbs")):
        return "prescription"
    if any(k in t for k in ("memberid", "policyno", "aadhaar", "pan", "suminsured", "dob:")):
        return "id"
    return "other"


def _call_ollama_vision(image_bytes: bytes, prompt: str) -> Optional[str]:
    try:
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        r = httpx.post(
            f"{OLLAMA_URL}/api/generate",
            json={"model": OLLAMA_MODEL, "prompt": prompt, "images": [b64], "stream": False},
            timeout=60.0,
        )
        if r.status_code == 200:
            return r.json().get("response", "")
    except Exception:
        pass
    return None


def _normalize_hindi_text(text: str) -> str:
    """Translates common Hindi (Devanagari) hospital claim labels to English for deterministic extraction."""
    replacements = {
        "रोगी का नाम": "Patient Name:",
        "रोगी": "Patient Name:",
        "भर्ती तिथि": "Admission Date:",
        "भर्ती": "Admission Date:",
        "छुट्टी तिथि": "Discharge Date:",
        "छुट्टी": "Discharge Date:",
        "निदान": "Diagnosis:",
        "कुल राशि": "Total Billed:",
        "कुल": "Total:",
        "कमरे का किराया": "Room rent",
        "दवाई": "Pharmacy",
        "मोतियाबिंद": "Cataract",
        "डे केयर": "day care",
    }
    out = text
    for hi, en in replacements.items():
        if hi in out:
            out = out.replace(hi, en)
    return out


def _extract_structured_from_text(text: str, source_file: str) -> Dict[str, Any]:
    """Deterministic regex/heuristic extractor for Indian (English & Hindi) hospital bills & discharge summaries."""
    text = _normalize_hindi_text(text)
    out: Dict[str, Any] = {
        "patient_name": None,
        "patient_age": None,
        "admission_date": None,
        "discharge_date": None,
        "diagnosis": None,
        "total_billed": None,
        "line_items": [],
    }

    # Patient name
    m = re.search(r"(?:Patient\s*Name|Name\s*of\s*Patient|Name)\s*[:\-]\s*([A-Za-z][A-Za-z\s\.]{2,40})", text, re.I)
    if m:
        out["patient_name"] = m.group(1).strip().split("\n")[0].strip()

    # Age
    m = re.search(r"(?:Age)\s*[:\-]\s*(\d{1,3})\s*(?:yrs|years|y)?", text, re.I)
    if m:
        out["patient_age"] = int(m.group(1))

    # Dates (YYYY-MM-DD or DD/MM/YYYY or DD-MM-YYYY)
    def norm_date(s: str) -> str:
        s = s.strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
            return s
        m2 = re.match(r"^(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})$", s)
        if m2:
            d, mo, y = m2.groups()
            return f"{y}-{int(mo):02d}-{int(d):02d}"
        return s

    # Admission / Discharge dates (also handle reversed OCR column where date precedes label)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    amt_before_part = False
    for idx_l, ln in enumerate(lines):
        low = re.sub(r"\s+", "", ln.lower())
        if low.startswith("amount") and idx_l + 1 < len(lines) and "particulars" in lines[idx_l + 1].lower():
            amt_before_part = True
        if not out["admission_date"] and ("dateofadmission" in low or "admissiondate" in low or low.startswith("admitted")):
            dm = re.search(r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{4})", ln)
            if dm:
                out["admission_date"] = norm_date(dm.group(1))
            elif idx_l + 1 < len(lines) and re.match(r"^(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{4})$", lines[idx_l + 1]):
                out["admission_date"] = norm_date(lines[idx_l + 1])
            elif idx_l > 0 and re.match(r"^(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{4})$", lines[idx_l - 1]):
                out["admission_date"] = norm_date(lines[idx_l - 1])
        if not out["discharge_date"] and ("dateofdischarge" in low or "dischargedate" in low or low.startswith("discharged")):
            dm = re.search(r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{4})", ln)
            if dm:
                out["discharge_date"] = norm_date(dm.group(1))
            elif idx_l + 1 < len(lines) and re.match(r"^(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{4})$", lines[idx_l + 1]):
                out["discharge_date"] = norm_date(lines[idx_l + 1])
            elif idx_l > 0 and re.match(r"^(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{4})$", lines[idx_l - 1]):
                out["discharge_date"] = norm_date(lines[idx_l - 1])

    # Diagnosis (strip ICD codes like (A90) or (J18.9); handle reversed OCR column)
    for idx_l, ln in enumerate(lines):
        if re.match(r"^(?:Final\s*|Provisional\s*)?Diagnosis\s*[:\-]?\s*(.*)$", ln, re.I):
            dm = re.match(r"^(?:Final\s*|Provisional\s*)?Diagnosis\s*[:\-]?\s*(.*)$", ln, re.I)
            cand = dm.group(1).strip() if dm else ""
            if not cand:
                if idx_l + 1 < len(lines) and not lines[idx_l + 1].lower().startswith("procedure"):
                    cand = lines[idx_l + 1].strip()
                elif idx_l > 0:
                    cand = lines[idx_l - 1].strip()
            if cand and "medical management" not in cand.lower():
                cand = re.sub(r"\s*\([A-Za-z0-9\.\s]+\)\s*$", "", cand).replace(".", " ").strip()
                cand = re.sub(r"\s+", " ", cand)
                out["diagnosis"] = cand
                break

    # Total billed (handle both "TOTAL\n84,900.00" AND reversed-column "97,250.00\nTOTAL")
    for idx_l, ln in enumerate(lines):
        low = re.sub(r"\s+", "", ln.lower())
        if low in ("total", "total:", "totalbilled", "grandtotal", "totalamount", "netpayable") or low.startswith("grandtotal") or low.startswith("totalbilled"):
            dm = re.search(r"(?:INR|Rs\.?|₹)?\s*([\d,]+\.\d{2}|[\d,]{4,})", ln)
            if dm:
                out["total_billed"] = float(dm.group(1).replace(",", ""))
                break
            if amt_before_part and idx_l > 0:
                pm = re.match(r"^(?:INR|Rs\.?|₹)?\s*([\d,]+\.\d{2}|[\d,]{4,})$", lines[idx_l - 1])
                if pm:
                    out["total_billed"] = float(pm.group(1).replace(",", ""))
                    break
            if idx_l + 1 < len(lines):
                nm = re.match(r"^(?:INR|Rs\.?|₹)?\s*([\d,]+\.\d{2}|[\d,]{4,})$", lines[idx_l + 1])
                if nm:
                    out["total_billed"] = float(nm.group(1).replace(",", ""))
                    break
            if idx_l > 0:
                pm = re.match(r"^(?:INR|Rs\.?|₹)?\s*([\d,]+\.\d{2}|[\d,]{4,})$", lines[idx_l - 1])
                if pm:
                    out["total_billed"] = float(pm.group(1).replace(",", ""))
                    break

    # Line items: handle same-line, (desc then amt), AND reversed-OCR (amt then desc); allow trailing OCR periods
    skip_words = ("total", "grandtotal", "subtotal", "netpayable", "billno", "page", "amount", "particulars", "suminsured", "gstin", "admitted", "discharged")
    amt_re = r"^(?:INR|Rs\.?|₹)?\s*([\d,]+\.\d{2}|[\d,]{3,})$"
    desc_re = r"^[A-Za-z][A-Za-z0-9\s\-\/\(\)&\.]{2,50}$"
    i = 0
    # Only parse line items on bill-like pages
    if "particulars" in re.sub(r"\s+", "", text.lower()) or "finalbill" in re.sub(r"\s+", "", text.lower()):
        while i < len(lines):
            line = lines[i].rstrip(".,:; ")
            lm = re.match(r"^([A-Za-z][A-Za-z0-9\s\-\/\(\)&\.]{2,50}?)\s+(?:INR|Rs\.?|₹)?\s*([\d,]+\.\d{2}|[\d,]{3,})$", line)
            if lm:
                desc, amt = lm.group(1).strip(" .,:;"), float(lm.group(2).replace(",", ""))
                dn = re.sub(r"\s+", "", desc.lower())
                if not any(s in dn for s in skip_words) and amt > 0:
                    out["line_items"].append({"description": desc, "amount": amt, "source_file": source_file})
                i += 1
                continue
            if amt_before_part and i + 1 < len(lines):
                am = re.match(amt_re, lines[i])
                cand_desc = lines[i + 1].rstrip(".,:; ")
                if am and re.match(desc_re, cand_desc):
                    desc, amt = cand_desc, float(am.group(1).replace(",", ""))
                    dn = re.sub(r"\s+", "", desc.lower())
                    if not any(s in dn for s in skip_words) and amt > 0:
                        out["line_items"].append({"description": desc, "amount": amt, "source_file": source_file})
                    i += 2
                    continue
            elif i + 1 < len(lines):
                am = re.match(amt_re, lines[i + 1])
                if am and re.match(desc_re, line):
                    desc, amt = line, float(am.group(1).replace(",", ""))
                    dn = re.sub(r"\s+", "", desc.lower())
                    if not any(s in dn for s in skip_words) and amt > 0:
                        out["line_items"].append({"description": desc, "amount": amt, "source_file": source_file})
                    i += 2
                    continue
            i += 1

    return out


def ingest_claim_files(claim_id: str, file_refs: List[str]) -> Dict[str, Any]:
    """Ingests PDFs/images, classifies pages, computes hashes, and extracts structured fields."""
    pages: List[Dict[str, Any]] = []
    file_hashes: List[Tuple[str, str]] = []
    merged: Dict[str, Any] = {
        "patient_name": None,
        "patient_age": None,
        "admission_date": None,
        "discharge_date": None,
        "diagnosis": None,
        "total_billed": None,
        "line_items": [],
        "names_seen": [],
        "ages_seen": [],
    }

    seen_hashes = set()
    for ref in file_refs:
        local_path = download_if_url(ref, claim_id)
        fname = os.path.basename(local_path)
        if not os.path.exists(local_path):
            continue
        fhash = sha256_file(local_path)
        file_hashes.append((fhash, fname))
        if fhash in seen_hashes:
            pages.append({"file": fname, "page": 1, "type": "duplicate", "text_preview": "(Duplicate page skipped)"})
            continue
        seen_hashes.add(fhash)

        ext = os.path.splitext(local_path)[1].lower()
        if ext == ".pdf":
            doc = fitz.open(local_path)
            for idx, page in enumerate(doc):
                txt = page.get_text() or ""
                if not txt.strip():
                    pix = page.get_pixmap(dpi=150)
                    img_bytes = pix.tobytes("png")
                    if LLM_PROVIDER == "ollama":
                        vlm_out = _call_ollama_vision(
                            img_bytes,
                            "Extract all text verbatim from this medical/insurance document.",
                        )
                        if vlm_out:
                            txt = vlm_out
                    if not txt.strip():
                        txt = _run_local_ocr(img_bytes)
                ptype = classify_page_text(txt, fname)
                ext_data = _extract_structured_from_text(txt, f"{fname}#p{idx+1}")
                pages.append({"file": fname, "page": idx + 1, "type": ptype, "text_preview": txt[:400]})
                _merge_extracted(merged, ext_data)
        else:
            txt = ""
            with open(local_path, "rb") as f:
                img_bytes = f.read()
            if LLM_PROVIDER == "ollama":
                vlm_out = _call_ollama_vision(
                    img_bytes,
                    "Extract all text verbatim from this medical/insurance document.",
                )
                if vlm_out:
                    txt = vlm_out
            if not txt.strip():
                txt = _run_local_ocr(img_bytes)
            ptype = classify_page_text(txt, fname)
            ext_data = _extract_structured_from_text(txt, fname)
            pages.append({"file": fname, "page": 1, "type": ptype, "text_preview": txt[:400]})
            _merge_extracted(merged, ext_data)

    if merged.get("line_items"):
        # Deduplicate identical line items coming from duplicated bill pages within the same claim
        seen_li = set()
        deduped = []
        for li in merged["line_items"]:
            key = (re.sub(r"\s+", "", str(li.get("description", "")).lower()), round(float(li.get("amount", 0)), 2))
            if key not in seen_li:
                seen_li.add(key)
                deduped.append(li)
        merged["line_items"] = deduped

    if merged["total_billed"] is None and merged["line_items"]:
        merged["total_billed"] = sum(i["amount"] for i in merged["line_items"])

    all_text = "\n".join(p.get("text_preview", "") for p in pages)
    merged, val_warnings = validate_and_reconcile_extraction(merged, all_text)
    return {"pages": pages, "fields": merged, "file_hashes": file_hashes, "validation_warnings": val_warnings}


def _merge_extracted(merged: Dict[str, Any], ext: Dict[str, Any]) -> None:
    if ext.get("patient_name"):
        merged["names_seen"].append(ext["patient_name"])
        if not merged["patient_name"]:
            merged["patient_name"] = ext["patient_name"]
    if ext.get("patient_age") is not None:
        merged["ages_seen"].append(ext["patient_age"])
        if merged["patient_age"] is None:
            merged["patient_age"] = ext["patient_age"]
    for k in ("admission_date", "discharge_date", "diagnosis", "total_billed"):
        if ext.get(k) and not merged.get(k):
            merged[k] = ext[k]
    if ext.get("line_items"):
        merged["line_items"].extend(ext["line_items"])
