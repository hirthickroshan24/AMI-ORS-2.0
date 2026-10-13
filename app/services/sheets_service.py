import os
import json
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional
from app.config import get_settings
from app.models import EnrichedEnquiry

logger = logging.getLogger(__name__)

STORAGE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "storage"
STORAGE_DIR.mkdir(parents=True, exist_ok=True)
LOCAL_STORE_PATH = STORAGE_DIR / "enquiries.json"

class GoogleSheetsService:
    def __init__(self):
        self.settings = get_settings()

    def append_enquiry(self, enquiry: EnrichedEnquiry) -> Dict[str, Any]:
        self.settings = get_settings()
        
        # 1. Always append to local persistent storage
        self._append_local(enquiry)

        # 2. Append to Google Sheets if credentials and Sheet ID are provided
        creds_file = self.settings.GOOGLE_SERVICE_ACCOUNT_FILE
        sheet_id = self.settings.GOOGLE_SHEET_ID

        if creds_file and os.path.exists(creds_file) and sheet_id:
            try:
                from google.oauth2 import service_account
                from googleapiclient.discovery import build

                scopes = ["https://www.googleapis.com/auth/spreadsheets"]
                creds = service_account.Credentials.from_service_account_file(creds_file, scopes=scopes)
                service = build("sheets", "v4", credentials=creds)

                row_values = [
                    enquiry.enquiry_id,
                    enquiry.created_at,
                    enquiry.user_name,
                    enquiry.user_email,
                    enquiry.category.value,
                    enquiry.secondary_category or "None",
                    enquiry.priority.value,
                    enquiry.sentiment.value,
                    "YES" if enquiry.human_escalation_required else "NO",
                    f"{enquiry.confidence:.2f}",
                    enquiry.raw_message,
                    enquiry.reasoning
                ]

                body = {
                    "values": [row_values]
                }
                result = service.spreadsheets().values().append(
                    spreadsheetId=sheet_id,
                    range="Sheet1!A:L",
                    valueInputOption="USER_ENTERED",
                    body=body
                ).execute()

                logger.info(f"Google Sheet row appended successfully: {result}")
                return {
                    "stored_in_google_sheets": True,
                    "sheet_id": sheet_id,
                    "updated_cells": result.get("updates", {}).get("updatedCells", 0),
                    "stored_locally": True
                }
            except Exception as e:
                logger.error(f"Failed to append to Google Sheets: {e}")
                return {
                    "stored_in_google_sheets": False,
                    "error": str(e),
                    "stored_locally": True
                }

        return {
            "stored_in_google_sheets": False,
            "reason": "Google Service Account credentials or Sheet ID not configured yet. Saved in local persistent storage.",
            "stored_locally": True
        }

    def _append_local(self, enquiry: EnrichedEnquiry):
        try:
            records = []
            if LOCAL_STORE_PATH.exists():
                with open(LOCAL_STORE_PATH, "r", encoding="utf-8") as f:
                    records = json.load(f)
            records.append(enquiry.model_dump())
            with open(LOCAL_STORE_PATH, "w", encoding="utf-8") as f:
                json.dump(records, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving enquiry locally: {e}")

    def list_all_enquiries(self) -> List[Dict[str, Any]]:
        if LOCAL_STORE_PATH.exists():
            try:
                with open(LOCAL_STORE_PATH, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    def test_connection(self) -> Dict[str, Any]:
        self.settings = get_settings()
        creds_file = self.settings.GOOGLE_SERVICE_ACCOUNT_FILE
        sheet_id = self.settings.GOOGLE_SHEET_ID

        if not creds_file or not os.path.exists(creds_file):
            return {"connected": False, "message": f"Service account file not found: {creds_file}"}
        if not sheet_id:
            return {"connected": False, "message": "GOOGLE_SHEET_ID is not configured in .env"}

        try:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build
            scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
            creds = service_account.Credentials.from_service_account_file(creds_file, scopes=scopes)
            service = build("sheets", "v4", credentials=creds)
            sheet = service.spreadsheets().get(spreadsheetId=sheet_id).execute()
            title = sheet.get("properties", {}).get("title", "Unknown")
            return {"connected": True, "message": f"Connected to spreadsheet '{title}' successfully."}
        except Exception as e:
            return {"connected": False, "message": f"Connection failed: {str(e)}"}

sheets_service = GoogleSheetsService()
