import os
import io
import logging
from typing import Optional, Tuple

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google.auth.exceptions import RefreshError
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

logger = logging.getLogger("nexlab.gdrive")

# ── Configuration ──────────────────────────────────────────────
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
TOKEN_FILE = os.path.join(PROJECT_ROOT, "token.json")

DEFAULT_ROOT_FOLDER_ID = "1rXfQ6qezsvnS0EpwrJ7r3wclYayQD6zC"
_raw_folder_id = os.environ.get("GDRIVE_ROOT_FOLDER_ID", "").strip() or DEFAULT_ROOT_FOLDER_ID
# If user pasted the full URL, extract just the ID part
if "drive.google.com" in _raw_folder_id:
    import re
    # Extract ID from https://drive.google.com/drive/folders/ID or similar
    match = re.search(r'/folders/([a-zA-Z0-9_-]+)', _raw_folder_id)
    if match:
        ROOT_FOLDER_ID = match.group(1)
    else:
        ROOT_FOLDER_ID = _raw_folder_id.split("/")[-1].split("?")[0]
else:
    ROOT_FOLDER_ID = _raw_folder_id

SCOPES = ["https://www.googleapis.com/auth/drive"]

_service = None


def _get_service():
    """Lazily initialize and cache the Google Drive service."""
    global _service
    if _service is not None:
        return _service

    if not os.path.exists(TOKEN_FILE):
        # Support Render Secret Files mounted at /etc/secrets/token.json
        render_secret_token = "/etc/secrets/token.json"
        if os.path.exists(render_secret_token):
            try:
                import shutil
                shutil.copyfile(render_secret_token, TOKEN_FILE)
                logger.info("Copied Google Drive token from Render Secret Files (/etc/secrets/token.json)")
            except Exception as copy_err:
                logger.warning(f"Could not copy /etc/secrets/token.json to writable path: {copy_err}")
        if not os.path.exists(TOKEN_FILE):
            logger.error(f"Google Drive token file not found: {TOKEN_FILE}. Please run scripts/gdrive_auth.py")
            return None

    if not ROOT_FOLDER_ID:
        logger.error("GDRIVE_ROOT_FOLDER_ID not set in environment")
        return None

    try:
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                with open(TOKEN_FILE, "w", encoding="utf-8") as token_file:
                    token_file.write(creds.to_json())
                logger.info("Google Drive token refreshed and updated in token.json successfully")
            except RefreshError as re:
                logger.error(
                    f"Google Drive OAuth token refresh failed: {re}. The token has expired or was revoked. "
                    f"Please re-authenticate by running: python scripts/gdrive_auth.py"
                )
                _service = None
                return None

        if not creds or not creds.valid:
            logger.error(
                "Google Drive credentials are not valid. "
                "Please re-authenticate by running: python scripts/gdrive_auth.py"
            )
            _service = None
            return None

        _service = build("drive", "v3", credentials=creds, cache_discovery=False)
        logger.info("Google Drive service initialized successfully using OAuth token")
        return _service
    except Exception as e:
        logger.error(f"Failed to initialize Google Drive service: {e}")
        _service = None
        return None


def find_patient_folder(patient_id: str) -> Optional[str]:
    """
    Search for an existing patient folder inside the root folder.
    Returns the folder ID if found, None otherwise.
    """
    service = _get_service()
    if not service:
        return None

    try:
        query = (
            f"mimeType='application/vnd.google-apps.folder' "
            f"and name contains '{patient_id}' "
            f"and '{ROOT_FOLDER_ID}' in parents "
            f"and trashed=false"
        )
        results = service.files().list(
            q=query, fields="files(id, name)", spaces="drive"
        ).execute()

        files = results.get("files", [])
        if files:
            return files[0]["id"]
        return None
    except Exception as e:
        if "invalid_grant" in str(e) or "RefreshError" in str(e):
            global _service
            _service = None
            logger.error(f"Google Drive authorization expired/revoked (invalid_grant). Please run: python scripts/gdrive_auth.py")
        else:
            logger.error(f"Error searching for patient folder: {e}")
        return None


def create_patient_folder(patient_id: str, patient_name: str) -> Optional[str]:
    """
    Create a new folder for the patient inside the root folder.
    Returns the new folder ID.
    """
    service = _get_service()
    if not service:
        return None

    try:
        folder_metadata = {
            "name": f"{patient_id} - {patient_name}",
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [ROOT_FOLDER_ID],
        }
        folder = service.files().create(
            body=folder_metadata, fields="id"
        ).execute()

        folder_id = folder.get("id")

        # Make the folder publicly viewable (anyone with the link can view)
        service.permissions().create(
            fileId=folder_id,
            body={"type": "anyone", "role": "reader"},
            fields="id",
        ).execute()

        logger.info(f"Created Google Drive folder for patient {patient_id}: {folder_id}")
        return folder_id
    except Exception as e:
        if "invalid_grant" in str(e) or "RefreshError" in str(e):
            global _service
            _service = None
            logger.error(f"Google Drive authorization expired/revoked (invalid_grant). Please run: python scripts/gdrive_auth.py")
        else:
            logger.error(f"Error creating patient folder: {e}")
        return None


def get_or_create_patient_folder(patient_id: str, patient_name: str) -> Optional[str]:
    """Get existing or create new patient folder. Returns folder ID."""
    folder_id = find_patient_folder(patient_id)
    if folder_id:
        return folder_id
    return create_patient_folder(patient_id, patient_name)


def upload_pdf(
    folder_id: str,
    file_name: str,
    pdf_bytes: bytes
) -> Optional[str]:
    """
    Upload a PDF file to the given Drive folder.
    Returns the file ID on success, None on failure.
    """
    service = _get_service()
    if not service:
        return None

    try:
        file_metadata = {
            "name": file_name,
            "parents": [folder_id],
        }
        media = MediaIoBaseUpload(
            io.BytesIO(pdf_bytes),
            mimetype="application/pdf",
            resumable=True,
        )
        uploaded = service.files().create(
            body=file_metadata,
            media_body=media,
            fields="id",
        ).execute()

        file_id = uploaded.get("id")

        # Make the file publicly viewable
        service.permissions().create(
            fileId=file_id,
            body={"type": "anyone", "role": "reader"},
            fields="id",
        ).execute()

        logger.info(f"Uploaded PDF '{file_name}' to folder {folder_id}: {file_id}")
        return file_id
    except Exception as e:
        if "invalid_grant" in str(e) or "RefreshError" in str(e):
            global _service
            _service = None
            logger.error(f"Google Drive authorization expired/revoked (invalid_grant). Please run: python scripts/gdrive_auth.py")
        else:
            logger.error(f"Error uploading PDF to Drive: {e}")
        return None


def get_folder_url(folder_id: str) -> str:
    """Get the public URL for a Google Drive folder."""
    return f"https://drive.google.com/drive/folders/{folder_id}"


def get_file_url(file_id: str) -> str:
    """Get the public URL for a Google Drive file."""
    return f"https://drive.google.com/file/d/{file_id}/view"


def upload_patient_visit_pdf(
    patient_id: str,
    patient_name: str,
    visit_id: str,
    visit_date: str,
    pdf_bytes: bytes,
) -> Tuple[Optional[str], Optional[str]]:
    """
    High-level function: creates patient folder if needed,
    uploads the visit PDF, returns (folder_id, file_id).
    """
    folder_id = get_or_create_patient_folder(patient_id, patient_name)
    if not folder_id:
        return None, None

    file_name = f"{visit_id}_{visit_date}.pdf"
    file_id = upload_pdf(folder_id, file_name, pdf_bytes)

    return folder_id, file_id


def is_configured() -> bool:
    """Check if Google Drive integration is properly configured."""
    return (
        os.path.exists(TOKEN_FILE)
        and bool(ROOT_FOLDER_ID)
    )
