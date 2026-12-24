import pytest
from fastapi.testclient import TestClient

from app.database import db_manager
from app.main import app


@pytest.fixture
def enquiries():
    records = [
        ("ENQ-20261224-692D04", "Zoë Martin", "zoe@example.com", "Invoice shows a 20% discount", "Billing"),
        ("ENQ-20261224-AB1234", "Marcus Chen", "marcus@example.com", "Invoice payment failed", "Support"),
        ("ENQ-20261224-CD5678", "Priya Nair", "priya@example.com", "Enterprise pricing", "Sales"),
    ]
    for ticket, name, email, message, category in records:
        db_manager.upsert_enquiry(
            enquiry_id=ticket, session_id=ticket, user_name=name, user_email=email,
            raw_message=message, category=category, secondary_category=None,
            priority="Normal", sentiment="Neutral", confidence=0.9,
            reasoning="Test record", subject="Test enquiry",
        )
    return TestClient(app)


@pytest.mark.parametrize(("term", "expected"), [
    ("692d0", {"ENQ-20261224-692D04"}),
    ("  ZOË mar  ", {"ENQ-20261224-692D04"}),
    ("MARCUS@EXAMPLE", {"ENQ-20261224-AB1234"}),
    ("PRICING", {"ENQ-20261224-CD5678"}),
    ("INVOICE", {"ENQ-20261224-692D04", "ENQ-20261224-AB1234"}),
    ("20%", {"ENQ-20261224-692D04"}),
    ("_", set()),
    ("INVALID-TICKET-123", set()),
])
def test_partial_search(enquiries, term, expected):
    response = enquiries.get("/api/enquiries", params={"search": term})
    assert response.status_code == 200
    assert {row["enquiry_id"] for row in response.json()} == expected


def test_search_with_category_and_clear(enquiries):
    response = enquiries.get("/api/enquiries", params={"category": "Billing", "search": "invoice"})
    assert [row["enquiry_id"] for row in response.json()] == ["ENQ-20261224-692D04"]
    assert enquiries.get("/api/enquiries", params={"category": "Sales", "search": "invoice"}).json() == []
    assert len(enquiries.get("/api/enquiries", params={"search": "  "}).json()) == 3
    assert len(enquiries.get("/api/enquiries").json()) == 3
    assert len(enquiries.get("/api/enquiries", params={"category": "Billing"}).json()) == 1


def test_paged_results_preserve_search_and_order(enquiries):
    full = enquiries.get("/api/enquiries", params={"search": "invoice"}).json()
    first = enquiries.get("/api/enquiries", params={"search": "invoice", "limit": 1}).json()
    second = enquiries.get("/api/enquiries", params={"search": "invoice", "limit": 1, "offset": 1}).json()
    assert first + second == full
    assert enquiries.get("/api/enquiries", params={"offset": 3}).json() == []
