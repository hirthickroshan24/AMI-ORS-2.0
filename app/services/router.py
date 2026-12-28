import logging
from typing import Any, Dict, List
from app.models import CategoryEnum, EnrichedEnquiry
from app.services.notification_service import DEPARTMENT_META, notification_service

logger = logging.getLogger(__name__)


class CategoryRouter:
    """Routes enquiries to one or more department teams based on category and secondary intent."""

    def route_and_notify(
        self,
        enquiry: EnrichedEnquiry,
        departments: List[CategoryEnum] = None,
        summary: str = None,
        simulate: bool = False,
    ) -> Dict[str, Any]:
        target_depts = departments or [enquiry.category]
        # Deduplicate preserving order
        unique_depts = list(dict.fromkeys(target_depts))

        routed_names: List[str] = []
        dispatch_results: List[Dict[str, Any]] = []

        for dept in unique_depts:
            if dept == CategoryEnum.OTHER and len(unique_depts) == 1:
                routed_names.append("General Inquiries (Standard Queue)")
                dispatch_results.append(
                    {"sent": False, "simulated": True, "reason": "Category is 'Other'; no department alert required"}
                )
                continue

            if simulate:
                res = notification_service.notify_department(dept, enquiry, custom_summary=summary, simulate=True)
            else:
                res = notification_service.notify_department(dept, enquiry, custom_summary=summary)
            dept_name = DEPARTMENT_META.get(dept, {}).get("department_name", dept.value)
            routed_names.append(dept_name)
            dispatch_results.append(res)

        return {
            "routed_to": ", ".join(routed_names),
            "departments": [d.value for d in unique_depts],
            "dispatches": dispatch_results,
            "result": dispatch_results[0] if dispatch_results else {},
        }


category_router = CategoryRouter()
