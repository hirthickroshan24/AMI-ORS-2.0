import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import logging
from typing import Dict, Any, Optional
from app.config import get_settings
from app.models import EnrichedEnquiry

logger = logging.getLogger(__name__)

class EmailNotificationService:
    def __init__(self):
        self.settings = get_settings()

    def send_email(self, recipient: str, subject: str, html_body: str) -> Dict[str, Any]:
        self.settings = get_settings()
        user = self.settings.SMTP_USER
        password = self.settings.SMTP_PASSWORD
        host = self.settings.SMTP_HOST
        port = self.settings.SMTP_PORT

        if not recipient:
            return {"sent": False, "reason": "No recipient email configured."}

        if not user or not password:
            logger.info(f"[SIMULATED EMAIL] To: {recipient} | Subject: {subject}")
            return {
                "sent": True,
                "simulated": True,
                "recipient": recipient,
                "subject": subject,
                "note": "SMTP credentials not provided in .env yet. Email logged to console/simulator."
            }

        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = f"{self.settings.SMTP_FROM_NAME} <{user}>"
            msg["To"] = recipient

            part = MIMEText(html_body, "html")
            msg.attach(part)

            with smtplib.SMTP(host, port) as server:
                server.starttls()
                server.login(user, password)
                server.sendmail(user, recipient, msg.as_string())

            logger.info(f"Email sent successfully to {recipient} via {host}:{port}")
            return {"sent": True, "simulated": False, "recipient": recipient, "subject": subject}
        except Exception as e:
            logger.error(f"Failed to send email to {recipient}: {e}")
            return {"sent": False, "error": str(e), "recipient": recipient}

    def send_general_notification(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        """Node: Email Notification (General Alert)"""
        self.settings = get_settings()
        recipient = self.settings.ADMIN_EMAIL or self.settings.SMTP_USER or "admin@company.com"
        subject = f"[New Enquiry Received] {enquiry.subject}"
        html = f"""
        <div style="font-family: Arial, sans-serif; padding: 20px; border: 1px solid #e2e8f0; border-radius: 8px;">
            <h2 style="color: #2563eb;">New Customer Enquiry Received</h2>
            <p><strong>Enquiry ID:</strong> {enquiry.enquiry_id}</p>
            <p><strong>Customer:</strong> {enquiry.user_name} ({enquiry.user_email})</p>
            <p><strong>Category:</strong> <span style="background: #e0f2fe; padding: 4px 8px; border-radius: 4px; font-weight: bold;">{enquiry.category.value}</span></p>
            <p><strong>Priority:</strong> {enquiry.priority.value} | <strong>Sentiment:</strong> {enquiry.sentiment.value}</p>
            <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 15px 0;">
            <p><strong>Message:</strong></p>
            <blockquote style="background: #f8fafc; padding: 12px; border-left: 4px solid #3b82f6; margin: 0;">
                {enquiry.raw_message}
            </blockquote>
        </div>
        """
        return self.send_email(recipient, subject, html)

    def notify_sales(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        """Node: Notify Sales (Gmail send message)"""
        self.settings = get_settings()
        recipient = self.settings.SALES_EMAIL or self.settings.ADMIN_EMAIL or "sales@company.com"
        subject = f"[SALES LEAD] {enquiry.subject} (High Interest)"
        html = f"""
        <div style="font-family: Arial, sans-serif; padding: 20px; border: 1px solid #bbf7d0; border-radius: 8px;">
            <h2 style="color: #16a34a;">New Sales Lead Identified</h2>
            <p><strong>Enquiry ID:</strong> {enquiry.enquiry_id}</p>
            <p><strong>Lead Contact:</strong> {enquiry.user_name} ({enquiry.user_email})</p>
            <p><strong>Priority:</strong> {enquiry.priority.value}</p>
            <p><strong>Analysis:</strong> {enquiry.reasoning}</p>
            <div style="background: #f0fdf4; padding: 12px; border-left: 4px solid #22c55e; margin-top: 10px;">
                {enquiry.raw_message}
            </div>
        </div>
        """
        return self.send_email(recipient, subject, html)

    def notify_support(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        """Node: Notify Support (Gmail send message)"""
        self.settings = get_settings()
        recipient = self.settings.SUPPORT_EMAIL or self.settings.ADMIN_EMAIL or "support@company.com"
        subject = f"[SUPPORT TICKET] {enquiry.subject}"
        html = f"""
        <div style="font-family: Arial, sans-serif; padding: 20px; border: 1px solid #bae6fd; border-radius: 8px;">
            <h2 style="color: #0284c7;">Support Ticket Created</h2>
            <p><strong>Ticket ID:</strong> {enquiry.enquiry_id}</p>
            <p><strong>Customer:</strong> {enquiry.user_name} ({enquiry.user_email})</p>
            <p><strong>Priority:</strong> {enquiry.priority.value}</p>
            <p><strong>Issue Diagnosis:</strong> {enquiry.reasoning}</p>
            <div style="background: #f0f9ff; padding: 12px; border-left: 4px solid #0ea5e9; margin-top: 10px;">
                {enquiry.raw_message}
            </div>
        </div>
        """
        return self.send_email(recipient, subject, html)

    def notify_complaint(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        """Node: Notify Complaint (Gmail send message)"""
        self.settings = get_settings()
        recipient = self.settings.COMPLAINT_EMAIL or self.settings.ADMIN_EMAIL or "complaints@company.com"
        subject = f"[URGENT COMPLAINT ESCALATION] {enquiry.subject}"
        html = f"""
        <div style="font-family: Arial, sans-serif; padding: 20px; border: 2px solid #f87171; border-radius: 8px;">
            <h2 style="color: #dc2626;">URGENT: Customer Complaint Escalation</h2>
            <p><strong>Case ID:</strong> {enquiry.enquiry_id}</p>
            <p><strong>Customer:</strong> {enquiry.user_name} ({enquiry.user_email})</p>
            <p><strong>Severity:</strong> {enquiry.priority.value} | <strong>Sentiment:</strong> {enquiry.sentiment.value}</p>
            <p><strong>Incident Analysis:</strong> {enquiry.reasoning}</p>
            <div style="background: #fef2f2; padding: 12px; border-left: 4px solid #ef4444; margin-top: 10px;">
                {enquiry.raw_message}
            </div>
        </div>
        """
        return self.send_email(recipient, subject, html)

    def notify_billing(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        """Node: Notify Billing (Gmail send message)"""
        self.settings = get_settings()
        recipient = self.settings.BILLING_EMAIL or self.settings.ADMIN_EMAIL or "billing@company.com"
        subject = f"[BILLING & FINANCE] {enquiry.subject}"
        html = f"""
        <div style="font-family: Arial, sans-serif; padding: 20px; border: 1px solid #fde047; border-radius: 8px;">
            <h2 style="color: #ca8a04;">Billing & Financial Inquiry</h2>
            <p><strong>Transaction/Case ID:</strong> {enquiry.enquiry_id}</p>
            <p><strong>Customer:</strong> {enquiry.user_name} ({enquiry.user_email})</p>
            <p><strong>Priority:</strong> {enquiry.priority.value}</p>
            <p><strong>Secondary Category:</strong> {enquiry.secondary_category or 'None'}</p>
            <p><strong>Human Escalation:</strong> {'REQUIRED' if enquiry.human_escalation_required else 'Standard'}</p>
            <p><strong>Analysis:</strong> {enquiry.reasoning}</p>
            <div style="background: #fefce8; padding: 12px; border-left: 4px solid #eab308; margin-top: 10px;">
                {enquiry.raw_message}
            </div>
        </div>
        """
        return self.send_email(recipient, subject, html)

    def test_smtp_connection(self) -> Dict[str, Any]:
        self.settings = get_settings()
        user = self.settings.SMTP_USER
        password = self.settings.SMTP_PASSWORD
        host = self.settings.SMTP_HOST
        port = self.settings.SMTP_PORT

        if not user or not password:
            return {"connected": False, "message": "SMTP_USER and SMTP_PASSWORD are not configured in .env"}

        try:
            with smtplib.SMTP(host, port, timeout=10) as server:
                server.starttls()
                server.login(user, password)
            return {"connected": True, "message": f"SMTP Authentication to {host}:{port} succeeded."}
        except Exception as e:
            return {"connected": False, "message": f"SMTP Authentication failed: {str(e)}"}

notification_service = EmailNotificationService()
