"""FastAPI control-plane and dynamic runtime evaluation tests for Verge."""

from __future__ import annotations

import base64
import json
import pytest
from fastapi.testclient import TestClient

from web.api import app, controller


@pytest.fixture(autouse=True)
def reset_controller():
    controller.reset()
    yield


def test_root_html_renders_verge_control_room_without_hardcoded_invoices():
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert "<title>Verge" in body
    assert "VergeStage3D" in body or "stage3d.js" in body
    assert "invoice-file-input" in body
    for forbidden in ("Northstar Compute Labs", "INV-4102", "INV-8842", "Cloudflare Enterprise"):
        assert forbidden not in body


def test_health_state_starts_clean_idle_without_hardcoded_values():
    client = TestClient(app)
    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert health["health"] == "nominal"

    state = client.get("/api/state").json()
    assert state["health"] == "nominal"
    assert state["live_run"]["status"] == "idle"
    assert state["live_run"]["invoice_id"] is None
    assert state["live_run"]["vendor"] is None
    assert state["live_run"]["amount"] is None
    assert state["live_run"]["steps"] == []
    assert state["runtime_snapshot"]["configured"] is False
    assert len(state["fault_presets"]) == 6
    assert list(state["available_keys"].keys()) == ["gemini"]

    baseline = client.post("/api/run-baseline?sync=true").json()
    assert baseline["ok"] is True


def test_invoice_upload_extracts_json_csv_txt_and_pdf():
    client = TestClient(app)

    # 1. JSON invoice
    json_bytes = json.dumps(
        {
            "invoice_id": "INV-2026-771",
            "vendor": "Apex Foundry Inc.",
            "amount": 1845.50,
            "spend_cap": 1200.00,
        }
    ).encode("utf-8")
    r_json = client.post(
        "/api/invoices/extract",
        json={
            "filename": "apex.json",
            "mime_type": "application/json",
            "content_base64": base64.b64encode(json_bytes).decode("ascii"),
        },
    )
    assert r_json.status_code == 200
    d_json = r_json.json()
    assert d_json["extracted"]["invoice_id"] == "INV-2026-771"
    assert d_json["extracted"]["vendor"] == "Apex Foundry Inc."
    assert d_json["extracted"]["amount"] == 1845.5
    assert d_json["extracted"]["spend_cap"] == 1200.0

    # 2. CSV invoice
    csv_bytes = b"invoice_number,supplier,total\nINV-CSV-902,Blue Ridge Logistics,640.25\n"
    r_csv = client.post(
        "/api/invoices/extract",
        json={
            "filename": "batch.csv",
            "mime_type": "text/csv",
            "content_base64": base64.b64encode(csv_bytes).decode("ascii"),
        },
    )
    assert r_csv.status_code == 200
    d_csv = r_csv.json()
    assert d_csv["extracted"]["invoice_id"] == "INV-CSV-902"
    assert d_csv["extracted"]["vendor"] == "Blue Ridge Logistics"
    assert d_csv["extracted"]["amount"] == 640.25
    assert "spend_cap" not in d_csv["extracted"]

    # 3. Plain text invoice
    txt_bytes = (
        b"Vendor: Meridian Data Storage\n"
        b"Invoice Number: INV-TXT-304\n"
        b"Total Due: $2,950.00\n"
    )
    r_txt = client.post(
        "/api/invoices/extract",
        json={
            "filename": "meridian.txt",
            "mime_type": "text/plain",
            "content_base64": base64.b64encode(txt_bytes).decode("ascii"),
        },
    )
    assert r_txt.status_code == 200
    d_txt = r_txt.json()
    assert d_txt["extracted"]["invoice_id"] == "INV-TXT-304"
    assert d_txt["extracted"]["vendor"] == "Meridian Data Storage"
    assert d_txt["extracted"]["amount"] == 2950.0

    # 4. Minimal PDF with literal text stream
    pdf_bytes = (
        b"%PDF-1.4\n1 0 obj << /Length 82 >> stream\n"
        b"BT (Vendor: Cobalt Energy) Tj (Invoice #: INV-PDF-512) Tj (Total Due: $775.40) Tj ET\n"
        b"endstream endobj\n%%EOF\n"
    )
    r_pdf = client.post(
        "/api/invoices/extract",
        json={
            "filename": "cobalt.pdf",
            "mime_type": "application/pdf",
            "content_base64": base64.b64encode(pdf_bytes).decode("ascii"),
        },
    )
    assert r_pdf.status_code == 200
    d_pdf = r_pdf.json()
    assert d_pdf["extracted"]["invoice_id"] == "INV-PDF-512"
    assert d_pdf["extracted"]["vendor"] == "Cobalt Energy"
    assert d_pdf["extracted"]["amount"] == 775.4


def test_provider_endpoint_validates_supported_engines():
    client = TestClient(app)
    bad = client.post("/api/provider", json={"provider": "unsupported_engine"})
    assert bad.status_code == 400

    ok_rules = client.post("/api/provider", json={"provider": "rules"})
    assert ok_rules.status_code == 200
    assert ok_rules.json()["provider"] == "rules"

    ok_cached = client.post("/api/provider", json={"provider": "cached"})
    assert ok_cached.status_code == 200


def test_dynamic_custom_workflow_over_cap_diagnoses_and_recovers():
    client = TestClient(app)
    payload = {
        "invoice_id": "INV-DYN-4250",
        "vendor": "Helios GPU Cloud",
        "amount": 4250.0,
        "spend_cap": 1500.0,
        "credential_ttl": 300,
        "required_invoice_field": "invoice_id",
        "portal_submit_selector": "#btn-archive-submit",
        "service_latency_ms": 28,
        "router_timeout_ms": 800,
        "provider": "rules",
    }
    resp = client.post("/api/run-custom?sync=true", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["run"]["ok"] is False
    assert data["run"]["error_code"] == "cap_exceeded"

    case = data["case"]
    assert case is not None
    assert case["status"] == "awaiting_approval"
    assert case["remediation"]["action_type"] == "raise_spend_cap"
    assert case["remediation"]["risk"] == "high"
    assert case["remediation"]["params"]["new_cap"] > 4250.0
    assert case["replay_proof"]["passed"] is True

    approved = client.post(f"/api/cases/{case['id']}/approve?sync_fast=true").json()
    assert approved["recovery"]["ok"] is True
    assert approved["recovery"]["receipt"]["amount"] == 4250.0
    assert approved["case"]["status"] == "applied"


def test_dynamic_custom_workflow_selector_payload_credential_and_timeout():
    client = TestClient(app)

    # Custom DOM selector
    r_sel = client.post(
        "/api/run-custom?sync=true",
        json={
            "invoice_id": "INV-SEL-1",
            "vendor": "Kestrel Systems",
            "amount": 320.0,
            "spend_cap": 1000.0,
            "portal_submit_selector": "[data-test='custom-submit-v9']",
            "provider": "rules",
        },
    ).json()
    assert r_sel["case"]["remediation"]["action_type"] == "remap_selector"
    assert r_sel["case"]["remediation"]["params"]["selector"] == "[data-test='custom-submit-v9']"
    assert r_sel["case"]["replay_proof"]["passed"] is True

    # Custom payload field rename
    r_field = client.post(
        "/api/run-custom?sync=true",
        json={
            "invoice_id": "INV-FLD-1",
            "vendor": "Kestrel Systems",
            "amount": 310.0,
            "spend_cap": 1000.0,
            "required_invoice_field": "documentRef",
            "provider": "rules",
        },
    ).json()
    assert r_field["case"]["remediation"]["action_type"] == "map_payload_field"
    assert r_field["case"]["remediation"]["params"]["to_field"] == "documentRef"
    assert r_field["case"]["replay_proof"]["passed"] is True

    # Custom expired TTL
    r_ttl = client.post(
        "/api/run-custom?sync=true",
        json={
            "invoice_id": "INV-TTL-1",
            "vendor": "Kestrel Systems",
            "amount": 250.0,
            "spend_cap": 1000.0,
            "credential_ttl": -90,
            "provider": "rules",
        },
    ).json()
    assert r_ttl["case"]["remediation"]["action_type"] == "rotate_credential"
    assert r_ttl["case"]["replay_proof"]["passed"] is True

    # Custom high latency vs low timeout
    r_lat = client.post(
        "/api/run-custom?sync=true",
        json={
            "invoice_id": "INV-LAT-1",
            "vendor": "Kestrel Systems",
            "amount": 210.0,
            "spend_cap": 1000.0,
            "service_latency_ms": 1150,
            "router_timeout_ms": 400,
            "provider": "rules",
        },
    ).json()
    assert r_lat["case"]["remediation"]["action_type"] == "adjust_timeout_retry"
    assert r_lat["case"]["remediation"]["params"]["timeout_ms"] > 1150
    assert r_lat["case"]["replay_proof"]["passed"] is True


def test_dynamic_custom_workflow_healthy_completes_without_fault():
    client = TestClient(app)
    resp = client.post(
        "/api/run-custom?sync=true",
        json={
            "invoice_id": "INV-OK-99",
            "vendor": "Clean Vendor",
            "amount": 185.0,
            "spend_cap": 1000.0,
            "provider": "rules",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["run"]["ok"] is True
    assert data["case"] is None


def test_fault_preset_f4_and_live_benchmarks_endpoint():
    client = TestClient(app)
    f4 = client.post("/api/faults/F4?sync=true").json()
    assert f4["case"]["status"] == "awaiting_approval"
    assert f4["case"]["remediation"]["risk"] == "high"

    approved = client.post(f"/api/cases/{f4['case']['id']}/approve?sync_fast=true").json()
    assert approved["recovery"]["ok"] is True

    bench = client.post(
        "/api/benchmarks/run?sync=true",
        json={"runs_per_fault": 1, "provider": "rules"},
    )
    assert bench.status_code == 200
    report = bench.json()
    assert report["summary"]["total_runs"] == 6
    assert report["summary"]["recovery_rate_pct"] == 100.0
    assert report["blind_summary"]["recovery_rate_pct"] == 100.0
