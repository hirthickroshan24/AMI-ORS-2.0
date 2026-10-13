import pytest
from app.models import ChatRequest, CategoryEnum, PriorityEnum
from app.services import (
    classifier_service, fields_transformer,
    sheets_service, category_router, rag_service, ingestion_service
)

def test_classifier_categories():
    # 1. Test Sales message
    sales_req = "How much does the enterprise license cost for 50 users? We want to buy."
    sales_res = classifier_service.classify(sales_req)
    assert sales_res.category == CategoryEnum.SALES

    # 2. Test Support message
    support_req = "How do I fix the database timeout error on port 5432?"
    support_res = classifier_service.classify(support_req)
    assert support_res.category == CategoryEnum.SUPPORT

    # 3. Test Complaint message
    complaint_req = "This service is completely unacceptable, cancel my subscription and refund me immediately!"
    complaint_res = classifier_service.classify(complaint_req)
    assert complaint_res.category == CategoryEnum.COMPLAINT

def test_fields_transformer():
    req = ChatRequest(
        message="I want to buy enterprise plan",
        session_id="test-session-123",
        user_name="John Doe",
        user_email="john@example.com"
    )
    classification = classifier_service.classify(req.message)
    enriched = fields_transformer.transform(req, classification)

    assert enriched.enquiry_id.startswith("ENQ-")
    assert enriched.user_name == "John Doe"
    assert enriched.user_email == "john@example.com"
    assert enriched.category == CategoryEnum.SALES

def test_sheets_service_local_storage():
    req = ChatRequest(message="Need support with login", user_name="Alice", user_email="alice@test.com")
    classification = classifier_service.classify(req.message)
    enriched = fields_transformer.transform(req, classification)

    res = sheets_service.append_enquiry(enriched)
    assert res["stored_locally"] is True

    enquiries = sheets_service.list_all_enquiries()
    assert len(enquiries) > 0
    assert any(e["enquiry_id"] == enriched.enquiry_id for e in enquiries)

def test_router_by_category():
    req_sales = ChatRequest(message="Pricing query")
    c_sales = classifier_service.classify(req_sales.message)
    e_sales = fields_transformer.transform(req_sales, c_sales)
    r_sales = category_router.route_and_notify(e_sales)
    assert "Sales" in r_sales["routed_to"]

    req_complaint = ChatRequest(message="Terrible service, I want a refund")
    c_complaint = classifier_service.classify(req_complaint.message)
    e_complaint = fields_transformer.transform(req_complaint, c_complaint)
    r_complaint = category_router.route_and_notify(e_complaint)
    assert "Complaint" in r_complaint["routed_to"] or "Relations" in r_complaint["routed_to"]

def test_kb_document_chunking():
    sample_text = "This is a test document. " * 50
    chunks = ingestion_service.chunk_text(sample_text, "test.txt", chunk_size=20, overlap=5)
    assert len(chunks) > 1
    assert chunks[0].source_name == "test.txt"
    assert chunks[0].chunk_index == 0
