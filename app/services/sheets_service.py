import logging
from typing import Any, Dict, List, Optional
from app.config import get_settings
from app.database import db_manager
from app.models import EnrichedEnquiry
from app.timing import timed_stage

logger = logging.getLogger(__name__)


class GoogleSheetsService:
    """Persists enquiries to SQLite (primary local store) and optionally syncs to Google Sheets v4."""

    def __init__(self):
        self.settings = get_settings()

    def append_enquiry(
        self,
        enquiry: EnrichedEnquiry,
        status: str = "Open",
        routed_to: str = "Pending",
        escalation_reason: Optional[str] = None,
        execution_mode: str = "gemini_agent",
        local_only: bool = False,
    ) -> Dict[str, Any]:
        self.settings = get_settings()

        # 1. Always persist to SQLite
        with timed_stage("sqlite.persist"):
            self._persist_enquiry(enquiry, status, routed_to, escalation_reason, execution_mode)

        if local_only:
            return {"stored_locally": True, "stored_in_google_sheets": False, "storage_backend": "sqlite"}

        # 2. Optionally append to Google Sheets
        creds_path = self.settings.resolve_path(self.settings.GOOGLE_SERVICE_ACCOUNT_FILE)
        sheet_id = self.settings.GOOGLE_SHEET_ID

        if creds_path.exists() and sheet_id:
            try:
                from google.oauth2 import service_account
                from googleapiclient.discovery import build
                from google_auth_httplib2 import AuthorizedHttp
                import httplib2

                scopes = ["https://www.googleapis.com/auth/spreadsheets"]
                creds = service_account.Credentials.from_service_account_file(str(creds_path), scopes=scopes)
                transport = AuthorizedHttp(creds, http=httplib2.Http(timeout=10))
                service = build("sheets", "v4", http=transport, cache_discovery=False)

                row_values = [
                    enquiry.enquiry_id, enquiry.created_at, enquiry.user_name, enquiry.user_email,
                    enquiry.category.value, enquiry.secondary_category or "None", enquiry.priority.value,
                    enquiry.sentiment.value, "YES" if enquiry.human_escalation_required else "NO",
                    f"{enquiry.confidence:.2f}", enquiry.raw_message, enquiry.reasoning,
                ]
                with timed_stage("sheets.append"):
                    result = service.spreadsheets().values().append(
                        spreadsheetId=sheet_id, range="Sheet1!A:L", valueInputOption="USER_ENTERED",
                        body={"values": [row_values]},
                    ).execute(num_retries=0)
                return {
                    "stored_in_google_sheets": True, "sheet_id": sheet_id,
                    "updated_cells": result.get("updates", {}).get("updatedCells", 0),
                    "stored_locally": True, "storage_backend": "sqlite",
                }
            except Exception:
                logger.warning("Google Sheets append failed; enquiry remains stored locally")
                return {
                    "stored_in_google_sheets": False, "error": "Google Sheets append failed.",
                    "stored_locally": True, "storage_backend": "sqlite",
                }

        return {
            "stored_in_google_sheets": False,
            "reason": "Google Service Account credentials or Sheet ID not configured. Saved to SQLite database.",
            "stored_locally": True, "storage_backend": "sqlite",
        }

    @staticmethod
    def _persist_enquiry(enquiry, status, routed_to, escalation_reason, execution_mode):
        db_manager.upsert_enquiry(
            enquiry_id=enquiry.enquiry_id,
            session_id=enquiry.session_id,
            user_name=enquiry.user_name,
            user_email=enquiry.user_email,
            raw_message=enquiry.raw_message,
            category=enquiry.category.value,
            secondary_category=enquiry.secondary_category,
            priority=enquiry.priority.value,
            sentiment=enquiry.sentiment.value,
            confidence=enquiry.confidence,
            reasoning=enquiry.reasoning,
            subject=enquiry.subject,
            status=status,
            routed_to=routed_to,
            human_escalation_required=enquiry.human_escalation_required,
            escalation_reason=escalation_reason,
            execution_mode=execution_mode,
            created_at=enquiry.created_at,
            create_only=True,
        )

    def list_all_enquiries(
        self,
        limit: int = 100,
        category: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        return db_manager.list_enquiries(limit=limit, category=category, status=status, search=search, offset=offset)

    def test_connection(self) -> Dict[str, Any]:
        self.settings = get_settings()
        creds_path = self.settings.resolve_path(self.settings.GOOGLE_SERVICE_ACCOUNT_FILE)
        sheet_id = self.settings.GOOGLE_SHEET_ID

        if not creds_path.exists():
            return {"connected": False, "message": f"Service account file not found: {self.settings.GOOGLE_SERVICE_ACCOUNT_FILE}"}
        if not sheet_id:
            return {"connected": False, "message": "GOOGLE_SHEET_ID is not configured in .env"}

        try:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build

            scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
            creds = service_account.Credentials.from_service_account_file(str(creds_path), scopes=scopes)
            service = build("sheets", "v4", credentials=creds)
            sheet = service.spreadsheets().get(spreadsheetId=sheet_id).execute()
            title = sheet.get("properties", {}).get("title", "Unknown")
            return {"connected": True, "message": f"Connected to spreadsheet '{title}' successfully."}
        except Exception as e:
            return {"connected": False, "message": f"Connection failed: {str(e)}"}


sheets_service = GoogleSheetsService()
