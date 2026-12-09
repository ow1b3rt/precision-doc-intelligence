import argparse
import re
from getpass import getpass

from sqlalchemy import select, update

from apps.api.app.db import LoginSession, Session, User, now
from apps.api.app.security import passwords


def password_hash():
    password = getpass("Password: ")
    confirmation = getpass("Confirm password: ")
    if not 12 <= len(password) <= 256 or password != confirmation:
        raise SystemExit("Use 12 to 256 characters and enter the same password twice.")
    return passwords.hash(password)


def run(action):
    parser = argparse.ArgumentParser(description=f"{action.replace('_', ' ').capitalize()} application users")
    if action != "list_users":
        parser.add_argument("--username", required=True)
    if action == "create_user":
        parser.add_argument("--role", choices=["admin", "consultancy", "translator", "reviewer"], required=True)
        parser.add_argument("--display-name")
        parser.add_argument("--email")
        parser.add_argument("--disabled", action="store_true")
    args = parser.parse_args()
    with Session.begin() as db:
        if action == "list_users":
            for user in db.scalars(select(User).order_by(User.username)):
                print(f"{user.username}\t{user.role}\t{'active' if user.is_active else 'disabled'}")
            return
        username = args.username.strip().lower()
        if not re.fullmatch(r"[a-z0-9_.-]{1,80}", username):
            parser.error("Username must contain only ASCII letters, numbers, periods, underscores or hyphens.")
        user = db.scalar(select(User).where(User.username == username).with_for_update())
        if action == "create_user":
            if user:
                parser.error("Username is already in use.")
            db.add(User(username=username, role=args.role, display_name=args.display_name or username,
                        email=args.email, password_hash=password_hash(), is_active=not args.disabled))
            return
        if user is None:
            parser.error("User does not exist.")
        if action == "disable_user":
            user.is_active = False
        if action == "reset_password":
            user.password_hash = password_hash()
        db.execute(update(LoginSession).where(LoginSession.user_id == user.id,
                                              LoginSession.revoked_at.is_(None)).values(revoked_at=now()))
