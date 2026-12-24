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


def test_enquiries_search_and_category_filter():
    home = client.get("/")
    assert 'id="enquiry-search-input"' in home.text
    js = client.get("/static/js/app.js")
    assert "No matching enquiries found." in js.text

    # Create two distinct enquiries in isolated test DB
    r1 = client.post(
        "/api/chat",
        json={
            "message": "I need Enterprise pricing for Nimbus widgets.",
            "session_id": "search-s1",
            "user_name": "Priya Nair",
            "user_email": "priya.nair@example.com",
        },
    )
    r2 = client.post(
        "/api/chat",
        json={
            "message": "I forgot my password for the dashboard.",
            "session_id": "search-s2",
            "user_name": "Marcus Chen",
            "user_email": "marcus.chen@example.com",
        },
    )
    assert r1.status_code == 200 and r2.status_code == 200
    id1 = r1.json()["enquiry_id"]

    # Search by ticket ID
    by_id = client.get(f"/api/enquiries?search={id1}").json()
    assert len(by_id) == 1 and by_id[0]["enquiry_id"] == id1

    # Search by customer name
    by_name = client.get("/api/enquiries?search=Priya").json()
    assert len(by_name) == 1 and by_name[0]["user_email"] == "priya.nair@example.com"

    # Search by customer email
    by_email = client.get("/api/enquiries?search=marcus.chen@example.com").json()
    assert len(by_email) == 1 and by_email[0]["user_name"] == "Marcus Chen"

    # Search by message content
    by_msg = client.get("/api/enquiries?search=password").json()
    assert len(by_msg) == 1 and by_msg[0]["user_name"] == "Marcus Chen"

    # Combined search + category filter (matching vs non-matching)
    combo_hit = client.get("/api/enquiries?category=Support&search=password").json()
    assert len(combo_hit) == 1
    combo_miss = client.get("/api/enquiries?category=Billing&search=password").json()
    assert combo_miss == []

    # Unmatched search returns empty list
    no_match = client.get("/api/enquiries?search=nonexistent_xyz_999").json()
    assert no_match == []
