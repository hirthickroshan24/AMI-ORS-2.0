import io
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def test_homepage():
    response = client.get("/")
    assert response.status_code == 200
    assert "Workflow AI Orchestrator" in response.text

def test_api_chat_flow():
    payload = {
        "message": "Hi, I want to upgrade to the enterprise plan and need custom pricing.",
        "session_id": "test-session-api",
        "user_name": "Sarah Connor",
        "user_email": "sarah@cyberdyne.com"
    }
    response = client.post("/api/chat", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert "reply" in data
    assert "enquiry_id" in data
    assert data["category"] == "Sales"
    assert "Sales Department" in data["routed_to"]
    assert len(data["pipeline_trace"]) == 8

def test_get_enquiries():
    response = client.get("/api/enquiries")
    assert response.status_code == 200
    assert isinstance(response.json(), list)

def test_api_ingest():
    file_content = b"Antigravity Enterprise Plan includes unlimited AI workflows and 24/7 dedicated support."
    file = ("faq.txt", io.BytesIO(file_content), "text/plain")
    response = client.post("/api/ingest", files={"file": file})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["chunks_indexed"] >= 1
