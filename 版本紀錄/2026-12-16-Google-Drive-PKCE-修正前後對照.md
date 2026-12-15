# Google Drive PKCE 修正前後對照

## 修改前

```python
def auth_url():
    client, redirect = config()
    flow = Flow.from_client_config(client, scopes=SCOPES, redirect_uri=redirect)
    state = secrets.token_urlsafe(32)
    with LOCK:
        now = time.time()
        for key, created in list(STATES.items()):
            if now - created > 600:
                del STATES[key]
        STATES[state] = now
    url, _ = flow.authorization_url(state=state, access_type="offline", prompt="consent", login_hint=EXPECTED_EMAIL)
    return url


def finish_auth(state, code):
    with LOCK:
        created = STATES.pop(state, None)
    if created is None or time.time() - created > 600:
        raise DriveAuthError("state")
    client, redirect = _auth_step("config", config)
    flow = _auth_step("flow", lambda: Flow.from_client_config(client, scopes=SCOPES, state=state, redirect_uri=redirect))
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
```

## 修改後

```python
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
```
