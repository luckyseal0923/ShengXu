"""One-time local provisioning for the existing owner. No remote bootstrap endpoint."""
from getpass import getpass
import os
from pathlib import Path
import sys

from server.sessions import PasswordChangeRequired, Sessions


def main():
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SystemExit("請使用互動式終端機。")
    data = Path(os.environ["SHENGXU_DATA"]).resolve()
    if not (data / ".sessions.sqlite3").is_file():
        raise SystemExit("找不到現有聲緒資料庫。")
    sessions = Sessions(data, os.environ["SHENGXU_TOKEN"])
    if sessions.admin_email():
        raise SystemExit("ADMIN_EXISTS")
    email = getpass("ADMIN_EMAIL> ")
    password = getpass("TEMP_PASSWORD> ")
    if password != getpass("REPEAT_PASSWORD> "):
        raise SystemExit("密碼不一致，未變更。")
    try:
        sessions.provision_admin(email, password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    try:
        sessions.authenticate(email, password)
    except PasswordChangeRequired:
        print("ADMIN_PROVISIONED")
        return
    raise SystemExit("管理者已寫入，但登入驗證異常，請檢查狀態。")


if __name__ == "__main__":
    main()
