import argparse
import os
import re
from ipaddress import IPv4Address
from urllib.parse import urlsplit

from sqlalchemy import select, text

from apps.api.app.db import Session, User
from apps.api.app.security import passwords

LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
PUBLIC_ORIGIN = rf"https://(?:{LABEL}\.)+[a-z][a-z0-9-]{{1,62}}"


def public_test_origin(origin, port):
    try:
        host = str(IPv4Address(urlsplit(origin).hostname))
    except ValueError:
        return False
    return origin == f"http://{host}:{port}"


def main():
    parser = argparse.ArgumentParser(description="Provision the first server administrator")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    origin = os.environ.get("APP_ORIGIN", "")
    username = os.environ.get("ADMIN_USERNAME", "admin")
    password = os.environ.get("ADMIN_PASSWORD", "")
    port = os.environ.get("WEB_PORT", "3000")
    bind = os.environ.get("WEB_BIND", "127.0.0.1")
    mode = os.environ.get("DEPLOY_PROXY", "bundled")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or not 1024 <= int(port) <= 65535:
        parser.error("WEB_PORT must be between 1024 and 65535.")
    if mode not in {"bundled", "external", "local", "public-test"}:
        parser.error("DEPLOY_PROXY must be bundled, external, local, or public-test.")
    if mode == "public-test":
        if bind != "0.0.0.0" or not public_test_origin(origin, port):
            parser.error("Public test mode requires WEB_BIND=0.0.0.0 and APP_ORIGIN=http://SERVER_IPV4:WEB_PORT.")
    elif bind != "127.0.0.1":
        parser.error("WEB_BIND must be 127.0.0.1 outside public test mode.")
    elif mode == "local":
        if origin != f"http://localhost:{port}":
            parser.error("Local mode requires APP_ORIGIN=http://localhost:WEB_PORT with the chosen port.")
    elif not re.fullmatch(PUBLIC_ORIGIN, origin) or len(origin) > 261:
        parser.error("APP_ORIGIN must be a lowercase HTTPS hostname with no path, port, or trailing slash.")
    if not re.fullmatch(r"[A-Za-z0-9]{24,}", os.environ.get("POSTGRES_PASSWORD", "")):
        parser.error("POSTGRES_PASSWORD must contain at least 24 alphanumeric characters.")
    if not re.fullmatch(r"[a-z0-9_.-]{1,80}", username):
        parser.error("ADMIN_USERNAME must contain lowercase ASCII letters, digits, periods, underscores or hyphens.")
    if password and not 16 <= len(password) <= 256:
        parser.error("ADMIN_PASSWORD must contain 16 to 256 characters.")

    if args.check:
        print(origin, port, mode)
        return

    with Session.begin() as db:
        db.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
        user = db.scalar(select(User).where(User.username == username))
        if user:
            if user.role != "admin" or not user.is_active:
                parser.error("ADMIN_USERNAME belongs to an inactive or non-admin user.")
            print("Administrator already exists.")
            return

        if not password:
            parser.error("Set ADMIN_PASSWORD in .env for first-time administrator provisioning.")

        db.add(User(username=username, display_name=username, role="admin", password_hash=passwords.hash(password)))
    print("Administrator created.")


if __name__ == "__main__":
    main()
