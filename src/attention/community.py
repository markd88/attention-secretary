"""Author-managed public community link. No Discord API, accounts or identifiers."""
from urllib.parse import urlsplit
import re

INVITE_URL = "https://discord.gg/FJrfsAcnTR"


def public_config(invite_url=None):
    value = INVITE_URL if invite_url is None else invite_url
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme == "https" and parsed.netloc == "discord.gg"
                 and not parsed.query and not parsed.fragment
                 and re.fullmatch(r"/[A-Za-z0-9_-]{2,100}", parsed.path))
    except (ValueError, TypeError):
        valid = False
    return {"invite_url": value if valid else None, "feedback_url": None,
            "name": "Attention", "expiry": "author_declared_never" if valid else None,
            "verified": False}
