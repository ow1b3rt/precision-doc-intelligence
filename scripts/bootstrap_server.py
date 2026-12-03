import argparse
import os
import re

from sqlalchemy import select, text

from apps.api.app.db import Session, User
from apps.api.app.security import passwords

LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
PUBLIC_ORIGIN = rf"https://(?:{LABEL}\.)+[a-z][a-z0-9-]{{1,62}}"


def main():
    parser = argparse.ArgumentParser(description="Provision the first server administrator")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    origin = os.environ.get("APP_ORIGIN", "")
    username = os.environ.get("ADMIN_USERNAME", "admin")
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not re.fullmatch(PUBLIC_ORIGIN, origin) or len(origin) > 261:
        parser.error("APP_ORIGIN must be a lowercase HTTPS hostname with no path, port, or trailing slash.")
    if not re.fullmatch(r"[A-Za-z0-9]{24,}", os.environ.get("POSTGRES_PASSWORD", "")):
        parser.error("POSTGRES_PASSWORD must contain at least 24 alphanumeric characters.")
    if not re.fullmatch(r"[a-z0-9_.-]{1,80}", username):
        parser.error("ADMIN_USERNAME must contain lowercase ASCII letters, digits, periods, underscores or hyphens.")
    if password and not 16 <= len(password) <= 256:
        parser.error("ADMIN_PASSWORD must contain 16 to 256 characters.")

    if args.check:
        print(origin)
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
