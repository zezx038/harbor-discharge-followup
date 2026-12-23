"""Local staff credentials, bounded sessions and anti-forgery tokens."""

import hashlib
import re
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from .storage import audit

HASHER = PasswordHasher()
DUMMY = HASHER.hash(secrets.token_urlsafe(40))
LIFETIME = 8 * 3600


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create(c, name, password):
    if (
        not re.fullmatch(r"[a-zA-Z0-9_.-]{2,40}", name)
        or not 12 <= len(password) <= 256
    ):
        raise ValueError(
            "Choose a short login name and a 12 to 256 character password."
        )
    c.execute(
        "INSERT INTO staff(username,password_hash) VALUES(%s,%s)",
        (name, HASHER.hash(password)),
    )
    audit(c, name, "Account created")


def login(c, name, password):
    user = c.execute(
        "SELECT *, locked_until>now() AS locked FROM staff WHERE username=%s FOR UPDATE",
        (name,),
    ).fetchone()
    try:
        ok = HASHER.verify(user["password_hash"] if user else DUMMY, password[:257])
    except VerificationError:
        ok = False
    if not user or user["locked"] or not ok:
        if user and not user["locked"]:
            c.execute(
                """UPDATE staff SET failed=mod(failed+1,5),
              locked_until=CASE WHEN failed>=4 THEN now()+interval '5 minutes' ELSE NULL END
              WHERE username=%s""",
                (name,),
            )
        audit(c, name if user else "unknown", "Sign-in blocked")
        return None
    token = secrets.token_urlsafe(32)
    c.execute("DELETE FROM sessions WHERE expires<=now()")
    c.execute("UPDATE staff SET failed=0,locked_until=NULL WHERE username=%s", (name,))
    c.execute(
        "INSERT INTO sessions VALUES(%s,%s,%s,now()+%s*interval '1 second')",
        (digest(token), name, secrets.token_urlsafe(32), LIFETIME),
    )
    audit(c, name, "Signed in")
    return token


def session(c, token):
    if not token:
        return None
    return c.execute(
        "SELECT username,csrf FROM sessions WHERE token=%s AND expires>now()",
        (digest(token),),
    ).fetchone()
