"""Who may use Talqin with an email and a password (Firebase's email accounts; Google's sign-ins are not
concerned): the email confirmed (the link Firebase sends), at a known email provider (no throwaway addresses), and no
other account with the same mailbox written another way (dots in a Gmail address, a +word after the name): one
mailbox, one account (each checks mistakes so many minutes a day). accounts.py applies them to every sign-in.

  GET /v1/email-domains   the providers taken, for the app and the site to say so before an account is made

Settings: EMAIL_DOMAINS (more providers, comma-separated, as example.com).
"""
import os

from fastapi import APIRouter, Response

# The big free providers, and the internet providers' mail common in Algeria's diaspora (France, Europe)
DEFAULT = """
gmail.com googlemail.com
outlook.com outlook.fr outlook.de outlook.es outlook.it outlook.sa hotmail.com hotmail.fr hotmail.co.uk hotmail.de
hotmail.es hotmail.it hotmail.be live.com live.fr live.co.uk live.be live.nl msn.com
yahoo.com yahoo.fr yahoo.co.uk yahoo.de yahoo.es yahoo.it yahoo.ca ymail.com rocketmail.com
icloud.com me.com mac.com
proton.me protonmail.com pm.me
aol.com zoho.com zohomail.com fastmail.com
gmx.com gmx.net gmx.de gmx.fr gmx.at gmx.ch web.de t-online.de freenet.de
orange.fr wanadoo.fr free.fr sfr.fr laposte.net neuf.fr bbox.fr
libero.it virgilio.it
yandex.com yandex.ru ya.ru mail.ru bk.ru inbox.ru list.ru
"""
DOMAINS = frozenset(DEFAULT.split()) | frozenset(
    d.strip().lower() for d in os.environ.get("EMAIL_DOMAINS", "").split(",") if d.strip())
GMAIL = ("gmail.com", "googlemail.com")


def domain_of(email):
    return email.rpartition("@")[2].strip().lower()


def email_key(email):
    """The mailbox an address reaches: one key for all the ways of writing it (lower case, no +word; Gmail: no dots,
    googlemail.com as gmail.com)."""
    name, _, domain = email.strip().lower().rpartition("@")
    name = name.split("+", 1)[0]
    if domain in GMAIL:
        name, domain = name.replace(".", ""), "gmail.com"
    return f"{name}@{domain}"


def with_password(claims):
    """The token is of a sign-in with an email and a password."""
    fb = claims.get("firebase")
    return isinstance(fb, dict) and fb.get("sign_in_provider") == "password"


PROVIDERS = ("google.com", "password")  # the ways to sign in the apps have


def refusal(claims):
    """None for a sign-in Talqin takes; for an email-and-password one that it does not take yet, why:
    "email-provider" (not a known provider's address), "email-verify" (not confirmed yet). A way to sign in that the apps
    do not have (with no name, by phone), were it opened one day by mistake in Firebase, is not taken either."""
    if not with_password(claims):
        fb = claims.get("firebase")
        way = fb.get("sign_in_provider") if isinstance(fb, dict) else None
        return None if way is None or way in PROVIDERS else "email-provider"
    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email or domain_of(email) not in DOMAINS:
        return "email-provider"
    if claims.get("email_verified") is not True:
        return "email-verify"
    return None


router = APIRouter(prefix="/v1")


@router.get("/email-domains")
def email_domains(response: Response):
    response.headers["Cache-Control"] = "public, max-age=3600"
    return {"domains": sorted(DOMAINS)}
