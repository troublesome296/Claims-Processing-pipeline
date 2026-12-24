import time
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from typing import Any, Dict, Optional
import httpx
from app.config import SOAP_URL, SOAP_USER, SOAP_PASS

NS = "http://starrhealth.example/core/v1"


class SoapFaultError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class StarrSoapClient:
    """SOAP 1.1 client for Starr Health Core v1 with session caching, retries, and idempotency."""

    def __init__(self, url: str = SOAP_URL, username: str = SOAP_USER, password: str = SOAP_PASS):
        self.url = url
        self.username = username
        self.password = password
        self._token: Optional[str] = None
        self._token_expires_at: float = 0.0
        self._call_count: int = 0

    def _envelope(self, body_xml: str) -> str:
        return (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
            f'xmlns:v1="{NS}">'
            f"<soapenv:Body>{body_xml}</soapenv:Body>"
            "</soapenv:Envelope>"
        )

    def _post(self, action: str, body_xml: str) -> ET.Element:
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": action}
        resp = httpx.post(self.url, content=self._envelope(body_xml), headers=headers, timeout=20.0)
        root = ET.fromstring(resp.text)
        fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
        if fault is not None:
            code_el = fault.find("faultcode")
            str_el = fault.find("faultstring")
            code = code_el.text if code_el is not None and code_el.text else "SOAP_FAULT"
            msg = str_el.text if str_el is not None and str_el.text else "Unknown SOAP fault"
            raise SoapFaultError(code, msg)
        return root

    def login(self, force: bool = False) -> str:
        now = time.time()
        if not force and self._token and now < self._token_expires_at and self._call_count < 24:
            return self._token
        body = (
            f"<v1:Login><v1:Username>{self.username}</v1:Username>"
            f"<v1:Password>{self.password}</v1:Password></v1:Login>"
        )
        root = self._post("Login", body)
        token_el = root.find(f".//{{{NS}}}SessionToken")
        exp_el = root.find(f".//{{{NS}}}ExpiresInSeconds")
        if token_el is None or not token_el.text:
            raise SoapFaultError("LOGIN_FAILED", "No SessionToken returned")
        self._token = token_el.text
        ttl = int(exp_el.text) if exp_el is not None and exp_el.text else 300
        self._token_expires_at = now + max(ttl - 15, 30)
        self._call_count = 0
        return self._token

    def _call_with_retry(self, action: str, make_body) -> ET.Element:
        last_err: Optional[Exception] = None
        for attempt in range(4):
            token = self.login(force=(attempt > 0 and isinstance(last_err, SoapFaultError) and "SESSION_EXPIRED" in last_err.code))
            try:
                self._call_count += 1
                return self._post(action, make_body(token))
            except SoapFaultError as e:
                last_err = e
                if "SESSION_EXPIRED" in e.code or "SESSION_EXPIRED" in e.message:
                    self._token = None
                    continue
                if "SYSTEM_BUSY" in e.code or "SYSTEM_BUSY" in e.message:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_err = e
                time.sleep(1.5 * (attempt + 1))
        raise last_err or RuntimeError("SOAP call failed after retries")

    def get_policy(self, policy_number: str) -> Dict[str, Any]:
        safe_pol = xml_escape(str(policy_number))
        root = self._call_with_retry(
            "GetPolicy",
            lambda t: f"<v1:GetPolicy><v1:SessionToken>{xml_escape(t)}</v1:SessionToken><v1:PolicyNumber>{safe_pol}</v1:PolicyNumber></v1:GetPolicy>",
        )
        fields = ["PolicyNumber", "Plan", "MemberName", "Age", "Gender", "DateOfBirth", "SumInsured", "FirstPolicyStartDate"]
        out: Dict[str, Any] = {}
        for f in fields:
            el = root.find(f".//{{{NS}}}{f}")
            out[f] = el.text if el is not None else None
        if out.get("Age"):
            out["Age"] = int(out["Age"])
        if out.get("SumInsured"):
            out["SumInsured"] = float(out["SumInsured"])
        return out

    def submit_claim_decision(
        self,
        claim_id: str,
        decision: str,
        payable_amount: float,
        remarks: str,
        request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        req_id = request_id or f"req-{claim_id}-{uuid.uuid4().hex[:8]}"
        dec_upper = decision.upper()
        root = self._call_with_retry(
            "SubmitClaimDecision",
            lambda t: (
                f"<v1:SubmitClaimDecision>"
                f"<v1:SessionToken>{xml_escape(t)}</v1:SessionToken>"
                f"<v1:ClaimId>{xml_escape(str(claim_id))}</v1:ClaimId>"
                f"<v1:Decision>{xml_escape(dec_upper)}</v1:Decision>"
                f"<v1:PayableAmount>{int(round(payable_amount))}</v1:PayableAmount>"
                f"<v1:Remarks>{xml_escape(str(remarks)[:200])}</v1:Remarks>"
                f"<v1:RequestId>{xml_escape(str(req_id))}</v1:RequestId>"
                f"</v1:SubmitClaimDecision>"
            ),
        )
        ref_el = root.find(f".//{{{NS}}}ReferenceNumber")
        st_el = root.find(f".//{{{NS}}}Status")
        return {
            "ReferenceNumber": ref_el.text if ref_el is not None else None,
            "Status": st_el.text if st_el is not None else None,
            "RequestId": req_id,
        }

    def get_claim_status(self, claim_id: str) -> Dict[str, Any]:
        root = self._call_with_retry(
            "GetClaimStatus",
            lambda t: f"<v1:GetClaimStatus><v1:SessionToken>{t}</v1:SessionToken><v1:ClaimId>{claim_id}</v1:ClaimId></v1:GetClaimStatus>",
        )
        st_el = root.find(f".//{{{NS}}}Status")
        ref_el = root.find(f".//{{{NS}}}ReferenceNumber")
        pay_el = root.find(f".//{{{NS}}}PayableAmount")
        return {
            "Status": st_el.text if st_el is not None else None,
            "ReferenceNumber": ref_el.text if ref_el is not None else None,
            "PayableAmount": float(pay_el.text) if pay_el is not None and pay_el.text else None,
        }


soap_client = StarrSoapClient()
