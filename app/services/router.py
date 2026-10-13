import logging
from typing import Dict, Any
from app.models import EnrichedEnquiry, CategoryEnum
from app.services.notification_service import notification_service

logger = logging.getLogger(__name__)

class CategoryRouter:
    def route_and_notify(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        """Node: Route by Category (model: Rules)"""
        cat = enquiry.category
        if cat == CategoryEnum.SALES:
            res = notification_service.notify_sales(enquiry)
            return {"routed_to": "Sales Department", "result": res}
        elif cat == CategoryEnum.SUPPORT:
            res = notification_service.notify_support(enquiry)
            return {"routed_to": "Technical Support Department", "result": res}
        elif cat == CategoryEnum.COMPLAINT:
            res = notification_service.notify_complaint(enquiry)
            return {"routed_to": "Customer Relations & Management", "result": res}
        elif cat == CategoryEnum.BILLING:
            res = notification_service.notify_billing(enquiry)
            return {"routed_to": "Billing & Finance Department", "result": res}
        else:
            return {
                "routed_to": "General Inquiries (No department routing required)",
                "result": {"sent": False, "reason": "Category is 'Other'"}
            }

category_router = CategoryRouter()
