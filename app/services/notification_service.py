import html
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, Optional
from app.config import get_settings
from app.database import db_manager
from app.models import CategoryEnum, EnrichedEnquiry

logger = logging.getLogger(__name__)


DEPARTMENT_META = {
    CategoryEnum.SALES: {
        "department_name": "Sales Department",
        "accent": "#16a34a",
        "bg": "#f0fdf4",
        "border": "#bbf7d0",
        "heading": "New Sales Lead Identified",
        "tag": "[SALES LEAD]",
    },
    CategoryEnum.SUPPORT: {
        "department_name": "Technical Support Department",
        "accent": "#0284c7",
        "bg": "#f0f9ff",
        "border": "#bae6fd",
        "heading": "Support Ticket Created",
        "tag": "[SUPPORT TICKET]",
    },
    CategoryEnum.COMPLAINT: {
        "department_name": "Customer Relations & Management",
        "accent": "#dc2626",
        "bg": "#fef2f2",
        "border": "#f87171",
        "heading": "URGENT: Customer Complaint Escalation",
        "tag": "[URGENT COMPLAINT]",
    },
    CategoryEnum.BILLING: {
        "department_name": "Billing & Finance Department",
        "accent": "#ca8a04",
        "bg": "#fefce8",
        "border": "#fde047",
        "heading": "Billing & Financial Inquiry",
        "tag": "[BILLING & FINANCE]",
    },
    CategoryEnum.OTHER: {
        "department_name": "General Customer Support",
        "accent": "#475569",
        "bg": "#f8fafc",
        "border": "#cbd5e1",
        "heading": "General Inquiry Logged",
        "tag": "[GENERAL INQUIRY]",
    },
}


class EmailNotificationService:
    """Dispatches sanitized HTML department notifications; defaults to safe mock logging."""

    def __init__(self):
        self.settings = get_settings()

    def _get_department_recipient(self, department: CategoryEnum) -> str:
        self.settings = get_settings()
        mapping = {
            CategoryEnum.SALES: self.settings.SALES_EMAIL,
            CategoryEnum.SUPPORT: self.settings.SUPPORT_EMAIL,
            CategoryEnum.COMPLAINT: self.settings.COMPLAINT_EMAIL,
            CategoryEnum.BILLING: self.settings.BILLING_EMAIL,
            CategoryEnum.OTHER: self.settings.ADMIN_EMAIL,
        }
        return mapping.get(department) or self.settings.ADMIN_EMAIL or "support@example.com"

    def send_email(
        self,
        recipient: str,
        subject: str,
        html_body: str,
        enquiry_id: str = "N/A",
        department: str = "General",
        simulate: bool = False,
    ) -> Dict[str, Any]:
        self.settings = get_settings()
        email_mode = (self.settings.EMAIL_MODE or "mock").lower()
        user = self.settings.SMTP_USER
        password = self.settings.SMTP_PASSWORD
        host = self.settings.SMTP_HOST
        port = self.settings.SMTP_PORT

        if not recipient:
            return {"sent": False, "simulated": True, "reason": "No recipient email configured."}

        # Safety guard: mock mode is the default unless EMAIL_MODE=smtp AND credentials exist
        if simulate or email_mode != "smtp" or not user or not password:
            reason = (
                "Local fallback simulation" if simulate else "EMAIL_MODE=mock active (safe default)"
                if email_mode != "smtp"
                else "SMTP credentials not configured"
            )
            logger.info(f"[MOCK EMAIL] Dept: {department} | To: {recipient} | Subject: {subject}")
            db_manager.log_email(
                enquiry_id=enquiry_id,
                recipient=recipient,
                department=department,
                subject=subject,
                mode="mock",
                status="simulated",
            )
            return {
                "sent": True,
                "simulated": True,
                "mode": "mock",
                "recipient": recipient,
                "department": department,
                "subject": subject,
                "note": f"Mock notification logged ({reason}).",
            }

        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = f"{self.settings.SMTP_FROM_NAME} <{user}>"
            msg["To"] = recipient
            msg.attach(MIMEText(html_body, "html"))

            with smtplib.SMTP(host, port, timeout=10) as server:
                server.starttls()
                server.login(user, password)
                server.sendmail(user, recipient, msg.as_string())

            db_manager.log_email(
                enquiry_id=enquiry_id,
                recipient=recipient,
                department=department,
                subject=subject,
                mode="smtp",
                status="sent",
            )
            return {
                "sent": True,
                "simulated": False,
                "mode": "smtp",
                "recipient": recipient,
                "department": department,
                "subject": subject,
            }
        except Exception as e:
            logger.error(f"Failed to send SMTP email to {recipient}: {e}")
            db_manager.log_email(
                enquiry_id=enquiry_id,
                recipient=recipient,
                department=department,
                subject=subject,
                mode="smtp",
                status="failed",
            )
            return {"sent": False, "simulated": False, "error": str(e), "recipient": recipient}

    def _render_html(
        self,
        heading: str,
        accent: str,
        bg: str,
        border: str,
        enquiry: EnrichedEnquiry,
        custom_summary: Optional[str] = None,
    ) -> str:
        safe_id = html.escape(enquiry.enquiry_id)
        safe_name = html.escape(enquiry.user_name)
        safe_email = html.escape(enquiry.user_email)
        safe_cat = html.escape(enquiry.category.value)
        safe_sec = html.escape(enquiry.secondary_category or "None")
        safe_prio = html.escape(enquiry.priority.value)
        safe_sent = html.escape(enquiry.sentiment.value)
        safe_reason = html.escape(custom_summary or enquiry.reasoning)
        safe_msg = html.escape(enquiry.raw_message)
        escalation_text = "REQUIRED" if enquiry.human_escalation_required else "Standard"

        return f"""
        <div style="font-family: Arial, sans-serif; padding: 20px; border: 1px solid {border}; border-radius: 8px;">
            <h2 style="color: {accent};">{html.escape(heading)}</h2>
            <p><strong>Enquiry ID:</strong> {safe_id}</p>
            <p><strong>Customer:</strong> {safe_name} ({safe_email})</p>
            <p><strong>Category:</strong> {safe_cat} | <strong>Secondary:</strong> {safe_sec}</p>
            <p><strong>Priority:</strong> {safe_prio} | <strong>Sentiment:</strong> {safe_sent}</p>
            <p><strong>Human Escalation:</strong> {escalation_text}</p>
            <p><strong>Summary / Analysis:</strong> {safe_reason}</p>
            <div style="background: {bg}; padding: 12px; border-left: 4px solid {accent}; margin-top: 10px;">
                {safe_msg}
            </div>
        </div>
        """

    def notify_department(
        self,
        department: CategoryEnum,
        enquiry: EnrichedEnquiry,
        custom_summary: Optional[str] = None,
        simulate: bool = False,
    ) -> Dict[str, Any]:
        meta = DEPARTMENT_META.get(department, DEPARTMENT_META[CategoryEnum.OTHER])
        recipient = self._get_department_recipient(department)
        subject = f"{meta['tag']} {enquiry.subject}"
        body = self._render_html(
            heading=meta["heading"],
            accent=meta["accent"],
            bg=meta["bg"],
            border=meta["border"],
            enquiry=enquiry,
            custom_summary=custom_summary,
        )
        res = self.send_email(
            recipient=recipient,
            subject=subject,
            html_body=body,
            enquiry_id=enquiry.enquiry_id,
            department=meta["department_name"],
            simulate=simulate,
        )
        res["department_name"] = meta["department_name"]
        return res

    def send_general_notification(self, enquiry: EnrichedEnquiry, simulate: bool = False) -> Dict[str, Any]:
        self.settings = get_settings()
        recipient = self.settings.ADMIN_EMAIL or self.settings.SMTP_USER or "admin@example.com"
        subject = f"[New Enquiry Received] {enquiry.subject}"
        body = self._render_html(
            heading="New Customer Enquiry Received",
            accent="#2563eb",
            bg="#f8fafc",
            border="#3b82f6",
            enquiry=enquiry,
        )
        return self.send_email(
            recipient=recipient,
            subject=subject,
            html_body=body,
            enquiry_id=enquiry.enquiry_id,
            department="General Admin",
            simulate=simulate,
        )

    def notify_sales(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        return self.notify_department(CategoryEnum.SALES, enquiry)

    def notify_support(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        return self.notify_department(CategoryEnum.SUPPORT, enquiry)

    def notify_complaint(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        return self.notify_department(CategoryEnum.COMPLAINT, enquiry)

    def notify_billing(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        return self.notify_department(CategoryEnum.BILLING, enquiry)

    def test_smtp_connection(self) -> Dict[str, Any]:
        self.settings = get_settings()
        email_mode = (self.settings.EMAIL_MODE or "mock").lower()
        if email_mode != "smtp":
            return {
                "connected": True,
                "message": "Email service running in safe MOCK mode (EMAIL_MODE=mock). Real SMTP disabled.",
            }

        user = self.settings.SMTP_USER
        password = self.settings.SMTP_PASSWORD
        host = self.settings.SMTP_HOST
        port = self.settings.SMTP_PORT
        if not user or not password:
            return {"connected": False, "message": "SMTP_USER and SMTP_PASSWORD are not configured."}

        try:
            with smtplib.SMTP(host, port, timeout=10) as server:
                server.starttls()
                server.login(user, password)
            return {"connected": True, "message": f"SMTP authentication to {host}:{port} succeeded."}
        except Exception as e:
            return {"connected": False, "message": f"SMTP authentication failed: {str(e)}"}


notification_service = EmailNotificationService()
