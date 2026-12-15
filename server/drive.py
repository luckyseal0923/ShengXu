"""Google Drive storage adapter. OAuth credentials stay on the server, never in Git."""
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "openid",
    "email",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/drive.file",
]
EXPECTED_EMAIL = os.environ.get("SHENGXU_DRIVE_ACCOUNT", "").strip().lower()
DATA = Path(os.environ.get("SHENGXU_DATA", str(Path(__file__).resolve().parent.parent / "data"))).resolve()
TOKEN_PATH = DATA / "drive-token.json"
LOCK = threading.RLock()
STATES = {}
logger = logging.getLogger(__name__)


class DriveAuthError(Exception):
    """An OAuth failure with a safe diagnostic stage."""

    def __init__(self, stage):
        self.stage = stage
        super().__init__(stage)


def _auth_step(stage, operation):
    try:
        return operation()
    except Exception as exc:
        # Do not log exception messages: they can contain tokens or account data.
        logger.warning("Google Drive OAuth failed: stage=%s error_type=%s", stage, type(exc).__name__)
        raise DriveAuthError(stage) from exc


def config():
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
    secret = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    redirect = os.environ.get("GOOGLE_DRIVE_REDIRECT_URI", "")
    if not client_id or not secret or not EXPECTED_EMAIL or not redirect.startswith("https://"):
        raise RuntimeError("尚未設定 Google OAuth 用戶端及 HTTPS 回呼網址")
    return {"web": {"client_id": client_id, "client_secret": secret,
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": [redirect]}}, redirect


def auth_url():
    client, redirect = config()
    flow = Flow.from_client_config(client, scopes=SCOPES, redirect_uri=redirect)
    state = secrets.token_urlsafe(32)
    url, _ = flow.authorization_url(state=state, access_type="offline", prompt="consent", login_hint=EXPECTED_EMAIL)
    with LOCK:
        now = time.time()
        for key, entry in list(STATES.items()):
            if now - entry["created"] > 600:
                del STATES[key]
        STATES[state] = {"created": now, "code_verifier": flow.code_verifier}
    return url


def finish_auth(state, code):
    with LOCK:
        entry = STATES.pop(state, None)
    if entry is None or time.time() - entry["created"] > 600:
        raise DriveAuthError("state")
    client, redirect = _auth_step("config", config)
    flow = _auth_step("flow", lambda: Flow.from_client_config(
        client, scopes=SCOPES, state=state, redirect_uri=redirect,
        code_verifier=entry["code_verifier"],
    ))
    _auth_step("token", lambda: flow.fetch_token(code=code))
    creds = flow.credentials
    info = _auth_step("userinfo", lambda: build("oauth2", "v2", credentials=creds, cache_discovery=False).userinfo().get().execute())
    email = (info.get("email") or "").lower()
    if email != EXPECTED_EMAIL or not info.get("verified_email"):
        raise DriveAuthError("account")
    if not creds.refresh_token:
        raise DriveAuthError("refresh_token")
    def save_token():
        DATA.mkdir(parents=True, exist_ok=True)
        value = json.loads(creds.to_json())
        value["account_email"] = email
        tmp = TOKEN_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(value), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, TOKEN_PATH)
    _auth_step("save", save_token)
    return email


def credentials():
    with LOCK:
        if not TOKEN_PATH.exists():
            raise RuntimeError("尚未連接 Google Drive")
        value = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
        if value.get("account_email", "").lower() != EXPECTED_EMAIL:
            raise RuntimeError("連接的 Google 帳號不符合設定")
        creds = Credentials.from_authorized_user_info(value, SCOPES)
        if not creds.valid:
            creds.refresh(Request())
            value.update(json.loads(creds.to_json()))
            temp = TOKEN_PATH.with_suffix(".tmp")
            temp.write_text(json.dumps(value), encoding="utf-8")
            os.chmod(temp, 0o600)
            os.replace(temp, TOKEN_PATH)
        return creds


def status():
    if not TOKEN_PATH.exists():
        return {"connected": False, "account": None, "configured": bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET") and os.environ.get("GOOGLE_DRIVE_REDIRECT_URI") and EXPECTED_EMAIL)}
    value = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    return {"connected": True, "account": value.get("account_email"), "configured": True}


def _find(service, query):
    return service.files().list(q=query, spaces="drive", fields="files(id,name,webViewLink)", page_size=10).execute().get("files", [])


def upload(meeting_id, path, mime):
    """Retryable upload; appProperties make retries safe if a response is lost."""
    with LOCK:
        service = build("drive", "v3", credentials=credentials(), cache_discovery=False)
        folder = _find(service, "trashed = false and mimeType = 'application/vnd.google-apps.folder' and appProperties has { key='shengxu' and value='recordings' }")
        if not folder:
            folder = [service.files().create(body={"name": "聲緒錄音", "mimeType": "application/vnd.google-apps.folder", "appProperties": {"shengxu": "recordings"}}, fields="id,name,webViewLink").execute()]
        folder_id = folder[0]["id"]
        found = _find(service, "trashed = false and appProperties has { key='shengxuMeeting' and value='%s' }" % meeting_id)
        if found:
            return found[0]
        suffix = ".m4a" if "mp4" in mime else ".webm" if "webm" in mime else ".audio"
        media = MediaFileUpload(str(path), mimetype=mime or "application/octet-stream", resumable=True, chunksize=5 * 1024 * 1024)
        req = service.files().create(body={"name": "聲緒-" + meeting_id + suffix, "parents": [folder_id], "appProperties": {"shengxuMeeting": meeting_id}}, media_body=media, fields="id,name,webViewLink")
        response = None
        while response is None:
            _, response = req.next_chunk(num_retries=3)
        return response
