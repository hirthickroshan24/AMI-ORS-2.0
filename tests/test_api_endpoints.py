import io
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_homepage_and_health():
    res = client.get("/")
    assert res.status_code == 200
    assert "AMI-ORS 2.0" in res.text
    assert "cdn.tailwindcss.com" not in res.text
    assert "cdnjs.cloudflare.com" not in res.text

    css_res = client.get("/static/css/style.css")
    assert css_res.status_code == 200
    assert ".tab-panel.active" in css_res.text

    js_res = client.get("/static/js/app.js")
    assert js_res.status_code == 200
    assert "switchTab" in js_res.text

    fav_res = client.get("/favicon.ico")
    assert fav_res.status_code == 200

    health = client.get("/api/health")
    assert health.status_code == 200
    data = health.json()
    assert data["status"] == "ok"
    assert data["database"] == "sqlite"
    assert data["email_mode"] == "mock"
    assert "gemini_connected" in data
    assert "gemini_model" in data


def test_chat_escalation_and_trace_endpoints():
    payload = {
        "message": "Our product is broken and I am very unhappy. I want a refund and to speak to a manager!",
        "session_id": "test-session-api",
        "user_name": "Sarah Connor",
        "user_email": "sarah.connor@example.com",
    }
    res = client.post("/api/chat", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["category"] == "Complaint"
    assert data["human_escalation_required"] is True
    assert len(data["agent_steps"]) >= 4
    assert len(data["pipeline_trace"]) == 8
    enquiry_id = data["enquiry_id"]

    # Check stored enquiries list
    enq_res = client.get("/api/enquiries")
    assert enq_res.status_code == 200
    assert any(e["enquiry_id"] == enquiry_id for e in enq_res.json())

    # Check persisted agent trace endpoint
    trace_res = client.get(f"/api/enquiries/{enquiry_id}/traces")
    assert trace_res.status_code == 200
    assert len(trace_res.json()["agent_steps"]) == len(data["agent_steps"])

    # Check escalation queue and resolve it
    esc_res = client.get("/api/escalations")
    assert esc_res.status_code == 200
    assert any(e["enquiry_id"] == enquiry_id for e in esc_res.json())

    patch_res = client.patch(
        f"/api/escalations/{enquiry_id}",
        json={"status": "Resolved", "reviewer_notes": "Handled by supervisor"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["status"] == "Resolved"


def test_api_ingest_and_security_validation():
    # Valid upload (path prefix should be stripped safely)
    file_content = b"AMI-ORS Enterprise Plan includes custom SLA and priority support."
    file_tuple = ("../../safe_faq.txt", io.BytesIO(file_content), "text/plain")
    res = client.post("/api/ingest", files={"file": file_tuple})
    assert res.status_code == 200
    data = res.json()
    assert data["file_name"] == "safe_faq.txt"
    assert data["chunks_indexed"] >= 1

    # Disallowed extension blocked
    bad_file = ("malware.exe", io.BytesIO(b"MZ..."), "application/octet-stream")
    bad_res = client.post("/api/ingest", files={"file": bad_file})
    assert bad_res.status_code == 400


def test_settings_validation():
    res = client.get("/api/settings")
    assert res.status_code == 200
    assert "GEMINI_API_KEY_SET" in res.json()

    bad = client.post("/api/settings", json={"settings": {"MALICIOUS_ENV": "1"}})
    assert bad.status_code == 400
