"""Google Drive storage adapter. OAuth credentials stay on the server, never in Git."""
import json
import logging
import re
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
from server.uploads import MIME

EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = ["openid", EMAIL_SCOPE, DRIVE_SCOPE]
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
    flow = Flow.from_client_config(client, scopes=SCOPES, redirect_uri=redirect,
                                   autogenerate_code_verifier=True)
    state = secrets.token_urlsafe(32)
    url, _ = flow.authorization_url(state=state, access_type="offline", prompt="consent", login_hint=EXPECTED_EMAIL)
    with LOCK:
        now = time.time()
        for key, entry in list(STATES.items()):
            if now - entry["created"] > 600:
                del STATES[key]
        STATES[state] = {"created": now, "code_verifier": flow.code_verifier}
    return url


def _exchange_code(flow, code):
    # Compare the scopes returned by Google's token endpoint, not the browser.
    # Google can return email, userinfo.email, or both for the same grant.
    token = _auth_step("token", lambda: flow.fetch_token(code=code, timeout=20))
    granted = token.get("scope") or []
    if isinstance(granted, str):
        granted = granted.split()
    canonical = {EMAIL_SCOPE if s == "email" else s for s in granted}
    if canonical != set(SCOPES):
        logger.warning("Google Drive grant mismatch: openid=%s email=%s drive_file=%s extra=%s",
                       "openid" in canonical, EMAIL_SCOPE in canonical,
                       DRIVE_SCOPE in canonical, bool(canonical - set(SCOPES)))
        raise DriveAuthError("scope")
    flow.oauth2session.scope = SCOPES
    return _auth_step("credentials", lambda: flow.credentials)


def finish_auth(state, code):
    with LOCK:
        entry = STATES.pop(state, None)
    if not entry or not entry["code_verifier"] or time.time() - entry["created"] > 600:
        raise DriveAuthError("state")
    client, redirect = _auth_step("config", config)
    # Defer oauthlib's literal set comparison to _exchange_code's explicit check.
    flow = _auth_step("flow", lambda: Flow.from_client_config(
        client, scopes=None, state=state, redirect_uri=redirect,
        code_verifier=entry["code_verifier"],
    ))
    creds = _exchange_code(flow, code)
    info = _auth_step("userinfo", lambda: build("oauth2", "v2", credentials=creds, cache_discovery=False).userinfo().get().execute())
    email = (info.get("email") or "").lower()
    if email != EXPECTED_EMAIL or info.get("verified_email") is not True:
        raise DriveAuthError("account")
    if not creds.refresh_token:
        raise DriveAuthError("refresh_token")
    _auth_step("save", lambda: _save_credentials(creds, email))
    return email


def _save_credentials(creds, email):
    with LOCK:
        DATA.mkdir(parents=True, exist_ok=True)
        value = json.loads(creds.to_json())
        value["account_email"] = email
        tmp = TOKEN_PATH.with_suffix(".tmp")
        with os.fdopen(os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600),
                       "w", encoding="utf-8") as out:
            json.dump(value, out)
        os.replace(tmp, TOKEN_PATH)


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
            _save_credentials(creds, EXPECTED_EMAIL)
        return creds


def status():
    if not TOKEN_PATH.exists():
        return {"connected": False, "account": None, "configured": bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET") and os.environ.get("GOOGLE_DRIVE_REDIRECT_URI") and EXPECTED_EMAIL)}
    value = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    return {"connected": True, "account": value.get("account_email"), "configured": True}


def _find(service, query):
    return service.files().list(q=query, spaces="drive", fields="files(id,name,webViewLink,ownedByMe,shared)", pageSize=10).execute().get("files", [])


def private_folder(service, key, value, name, parent=None):
    kind = "application/vnd.google-apps.folder"
    query = ("trashed = false and mimeType = '%s' and "
             "appProperties has { key='%s' and value='%s' }" % (kind, key, value))
    if parent:
        query += " and '%s' in parents" % parent
    folders = _find(service, query)
    if len(folders) > 1:
        raise RuntimeError("備份資料夾不唯一")
    if folders:
        item = folders[0]
    else:
        body = {"name": name, "mimeType": kind, "appProperties": {key: value}}
        if parent:
            body["parents"] = [parent]
        item = service.files().create(body=body, fields="id,ownedByMe,shared").execute()
    # No public links, shared folders, shared drives or unknown permissions.
    if item.get("ownedByMe") is not True or item.get("shared") is not False:
        raise PermissionError("請確認備份資料夾為私人且由指定帳號擁有")
    return item["id"]


def upload(meeting_id, path, mime, *, owner, username):
    """Scope retry identifiers to the account, including client-chosen import IDs."""
    if not re.fullmatch("[a-f0-9]{32}", meeting_id) or not re.fullmatch("shengxu|[a-f0-9]{32}", owner):
        raise ValueError("無效的備份識別碼")
    with LOCK:
        service = build("drive", "v3", credentials=credentials(), cache_discovery=False)
        root = private_folder(service, "shengxu", "recordings", "聲緒ShengXu")
        folder_id = private_folder(service, "shengxuOwner", owner, username, root)
        found = _find(service, "trashed = false and '%s' in parents and "
                      "appProperties has { key='shengxuOwner' and value='%s' } and "
                      "appProperties has { key='shengxuMeeting' and value='%s' }"
                      % (folder_id, owner, meeting_id))
        if found:
            return found[0]
        suffix = next((ext for ext, kind in MIME.items() if kind == mime), None)
        if not suffix:
            suffix = ".m4a" if "mp4" in mime else ".webm" if "webm" in mime else ".audio"
        media = MediaFileUpload(str(path), mimetype=mime or "application/octet-stream", resumable=True, chunksize=5 * 1024 * 1024)
        req = service.files().create(body={"name": "聲緒-" + meeting_id + suffix, "parents": [folder_id], "appProperties": {"shengxuMeeting": meeting_id, "shengxuOwner": owner}}, media_body=media, fields="id,name,webViewLink")
        response = None
        while response is None:
            _, response = req.next_chunk(num_retries=3)
        return response
