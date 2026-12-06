"""Real invoice file parser and optional Gemini multimodal extractor for Verge."""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import zlib
from typing import Any, Optional


def _parse_amount(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return round(float(val), 2) if float(val) > 0 else None
    text = str(val).strip()
    cleaned = re.sub(r"[^0-9.,]", "", text)
    if not cleaned:
        return None
    # Handle comma thousands separator vs European decimal comma
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(",", "")
    elif cleaned.count(",") == 1 and len(cleaned.split(",")[1]) == 2:
        cleaned = cleaned.replace(",", ".")
    else:
        cleaned = cleaned.replace(",", "")
    try:
        num = float(cleaned)
        return round(num, 2) if num > 0 else None
    except ValueError:
        return None


def _extract_from_json_bytes(raw: bytes) -> dict[str, Any]:
    data = json.loads(raw.decode("utf-8", errors="replace"))
    if isinstance(data, list) and data and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        return {}

    lower_map = {str(k).lower().strip(): v for k, v in data.items()}

    def _pick(*keys: str) -> Any:
        for k in keys:
            if k in lower_map and lower_map[k] not in (None, ""):
                return lower_map[k]
        return None

    invoice_id = _pick("invoice_id", "invoiceid", "invoice_number", "invoice_no", "inv_no", "number", "id")
    vendor = _pick("vendor", "vendor_name", "supplier", "merchant", "company", "issuer", "from", "billed_by")
    amount = _parse_amount(_pick("amount", "total", "total_amount", "amount_due", "balance_due", "grand_total", "subtotal"))
    spend_cap = _parse_amount(_pick("spend_cap", "budget_cap", "cap", "limit"))
    currency = _pick("currency", "currency_code")

    out: dict[str, Any] = {}
    if invoice_id is not None:
        out["invoice_id"] = str(invoice_id).strip()
    if vendor is not None:
        out["vendor"] = str(vendor).strip()
    if amount is not None:
        out["amount"] = amount
    if spend_cap is not None:
        out["spend_cap"] = spend_cap
    if currency is not None:
        out["currency"] = str(currency).strip().upper()[:6]
    return out


def _extract_from_csv_bytes(raw: bytes) -> dict[str, Any]:
    text = raw.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        if not row:
            continue
        cleaned = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
        if cleaned:
            return _extract_from_json_bytes(json.dumps(cleaned).encode("utf-8"))
    return _extract_from_text(text)


def _extract_from_text(text: str) -> dict[str, Any]:
    """Extract invoice_id, vendor, amount, and optional spend_cap from plain invoice text."""
    out: dict[str, Any] = {}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # Invoice ID
    inv_patterns = [
        r"(?:invoice\s*(?:id|no\.?|number|#)|inv\s*#|bill\s*#)\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-_/]{2,40})",
        r"\b(INV[-_][A-Za-z0-9\-_]{2,32})\b",
    ]
    for pat in inv_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            out["invoice_id"] = m.group(1).strip().rstrip(".,;")
            break

    # Vendor / Issuer
    vendor_patterns = [
        r"(?:vendor|supplier|merchant|from|billed\s*by|issuer|company|payable\s*to)\s*[:\-]\s*([^\n\r|;]{2,80})",
    ]
    for pat in vendor_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            candidate = m.group(1).strip().strip("\"'")
            if candidate:
                out["vendor"] = candidate
                break

    if "vendor" not in out and lines:
        # Use first non-header line if it looks like a company name
        for ln in lines[:4]:
            if not re.search(r"^(invoice|receipt|bill|date|total|amount|tax|page)\b", ln, flags=re.IGNORECASE):
                if 2 <= len(ln) <= 70 and not re.match(r"^[\d$€£.,/\-\s]+$", ln):
                    out["vendor"] = ln
                    break

    # Amount / Total Due
    amt_patterns = [
        r"(?:grand\s*total|total\s*due|amount\s*due|balance\s*due|net\s*payable|total\s*amount|total|amount)\s*[:\-]?\s*(?:USD|EUR|GBP|INR|\$|€|£|₹)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        r"(?:\$|USD\s*)([0-9][0-9,]*(?:\.[0-9]{2}))",
    ]
    for pat in amt_patterns:
        matches = list(re.finditer(pat, text, flags=re.IGNORECASE))
        if matches:
            parsed = _parse_amount(matches[-1].group(1))
            if parsed is not None:
                out["amount"] = parsed
                break

    # Optional Spend Cap / Budget Limit
    cap_match = re.search(
        r"(?:spend\s*cap|budget\s*cap|spending\s*limit|budget\s*limit)\s*[:\-]?\s*(?:USD|\$|€|£)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        text,
        flags=re.IGNORECASE,
    )
    if cap_match:
        cap_val = _parse_amount(cap_match.group(1))
        if cap_val is not None:
            out["spend_cap"] = cap_val

    return out


def _extract_pdf_text_pure_python(raw: bytes) -> str:
    """Extract embedded text from uncompressed and FlateDecode PDF streams without external dependencies."""
    chunks: list[str] = []

    def _collect_text_ops(stream_bytes: bytes) -> None:
        s = stream_bytes.decode("latin-1", errors="ignore")
        # Collect literal strings in PDF Tj / TJ text operators: (Hello World)
        for m in re.finditer(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)", s):
            piece = m.group(1)
            piece = (
                piece.replace(r"\(", "(")
                .replace(r"\)", ")")
                .replace(r"\\", "\\")
                .replace(r"\n", "\n")
                .replace(r"\r", "\n")
                .replace(r"\t", " ")
            )
            if any(ch.isalnum() for ch in piece):
                chunks.append(piece)

    # First try decompressing Flate streams
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.DOTALL):
        body = m.group(1)
        try:
            inflated = zlib.decompress(body)
            _collect_text_ops(inflated)
        except Exception:
            _collect_text_ops(body)

    if not chunks:
        _collect_text_ops(raw)

    return "\n".join(chunks)


def _extract_with_gemini(raw: bytes, mime_type: str, filename: str) -> Optional[dict[str, Any]]:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
        prompt = (
            "Extract invoice fields from this uploaded document. "
            "Respond ONLY with a single JSON object containing only fields actually present in the document: "
            '{"invoice_id": string or null, "vendor": string or null, "amount": number or null, '
            '"spend_cap": number or null, "currency": string or null}. '
            "Never invent or guess values that are not in the document."
        )
        resp = client.models.generate_content(
            model=model,
            contents=[
                types.Part.from_bytes(data=raw, mime_type=mime_type),
                prompt,
            ],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        parsed = json.loads((resp.text or "{}").strip())
        if not isinstance(parsed, dict):
            return None
        out: dict[str, Any] = {}
        if parsed.get("invoice_id"):
            out["invoice_id"] = str(parsed["invoice_id"]).strip()
        if parsed.get("vendor"):
            out["vendor"] = str(parsed["vendor"]).strip()
        amt = _parse_amount(parsed.get("amount"))
        if amt is not None:
            out["amount"] = amt
        cap = _parse_amount(parsed.get("spend_cap"))
        if cap is not None:
            out["spend_cap"] = cap
        if parsed.get("currency"):
            out["currency"] = str(parsed["currency"]).strip().upper()[:6]
        return out
    except Exception:
        return None


def extract_invoice_document(
    *,
    filename: str,
    mime_type: str,
    content_base64: str,
) -> dict[str, Any]:
    """Parse an uploaded invoice file and return only genuinely extracted fields."""
    if not content_base64:
        raise ValueError("Uploaded file is empty.")

    # Strip optional data URL prefix
    b64 = content_base64.split(",", 1)[1] if "," in content_base64 else content_base64
    try:
        raw = base64.b64decode(b64, validate=False)
    except Exception as exc:
        raise ValueError(f"Could not decode uploaded file: {exc}") from exc

    if len(raw) == 0:
        raise ValueError("Uploaded file has 0 bytes.")
    if len(raw) > 10 * 1024 * 1024:
        raise ValueError("Uploaded file exceeds the 10 MB limit.")

    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    mime = (mime_type or "").lower().strip()
    extracted: dict[str, Any] = {}
    method = "local_parser"

    if ext == "json" or "json" in mime:
        extracted = _extract_from_json_bytes(raw)
        method = "json_parser"
    elif ext == "csv" or "csv" in mime:
        extracted = _extract_from_csv_bytes(raw)
        method = "csv_parser"
    elif ext in ("txt", "md", "log") or mime.startswith("text/"):
        extracted = _extract_from_text(raw.decode("utf-8", errors="replace"))
        method = "text_parser"
    elif ext == "pdf" or "pdf" in mime:
        gem = _extract_with_gemini(raw, "application/pdf", filename)
        if gem:
            extracted = gem
            method = "gemini_vision"
        else:
            pdf_text = _extract_pdf_text_pure_python(raw)
            extracted = _extract_from_text(pdf_text)
            method = "pdf_stream_parser"
    elif ext in ("png", "jpg", "jpeg", "webp") or mime.startswith("image/"):
        resolved_mime = mime if mime.startswith("image/") else f"image/{'jpeg' if ext == 'jpg' else ext}"
        gem = _extract_with_gemini(raw, resolved_mime, filename)
        if gem:
            extracted = gem
            method = "gemini_vision"
        else:
            return {
                "ok": True,
                "filename": filename,
                "method": "manual_required",
                "extracted": {},
                "fields_found": [],
                "message": (
                    "Image received. Configure GEMINI_API_KEY for automatic OCR extraction on image invoices, "
                    "or upload a PDF/JSON/CSV/TXT invoice, or type the invoice fields directly below."
                ),
            }
    else:
        # Attempt plain-text fallback
        extracted = _extract_from_text(raw.decode("utf-8", errors="replace"))
        method = "text_fallback"

    fields_found = [k for k, v in extracted.items() if v not in (None, "")]
    if fields_found:
        msg = f"Extracted {', '.join(fields_found)} from {filename}."
    else:
        msg = (
            f"Uploaded {filename}, but no structured invoice fields were detected. "
            "Review and enter the invoice values below."
        )

    return {
        "ok": True,
        "filename": filename,
        "method": method,
        "extracted": extracted,
        "fields_found": fields_found,
        "message": msg,
    }
