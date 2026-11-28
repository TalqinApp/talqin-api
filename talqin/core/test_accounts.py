"""The readers' progress kept by the server (accounts.py), on a real PostgreSQL: only a valid sign-in of this
project gets in, recitations are kept once each and only for their reader, a document is written only over the
version read (two phones), deleting the account leaves nothing, and an email-and-password account gets in only
confirmed, at a known provider, and alone with its mailbox.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_accounts.py
  (a throwaway database: docker run --rm -e POSTGRES_USER=talqin -e POSTGRES_PASSWORD=test -e POSTGRES_DB=talqin
   -p 127.0.0.1:55432:5432 postgres:17-alpine)
"""
import os
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts, email_rules

URL = os.environ.get("TALQIN_TEST_DATABASE")
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # as Google's signing keys


def token(uid, project=accounts.PROJECT, expires_in=3600, key=KEY, issued=None, **claims):
    now = int(time.time())
    return jwt.encode({"iss": f"https://securetoken.google.com/{project}", "aud": project, "sub": uid,
                       "iat": issued or now, "exp": now + expires_in, "auth_time": now - 86400, **claims}, key,
                      algorithm="RS256", headers={"kid": "test"})


def by_email(uid, email, verified=True):
    """Signed in with an email and a password (Firebase's claims for it)."""
    return as_(uid, email=email, email_verified=verified,
               firebase={"sign_in_provider": "password", "identities": {"email": [email]}})


PHONE = "a1" * 16  # the device the tests' readers are on, unless said (an install's random id)


def as_(uid, device=PHONE, platform="android", **kw):
    """Signed in as [uid], on [device] (an app's headers); device None: no device named (the website)."""
    h = {"Authorization": f"Bearer {token(uid, **kw)}"}
    if device is not None:
        h.update({"X-Talqin-Device": device, "X-Talqin-Platform": platform})
    return h


@pytest.fixture
def client(monkeypatch):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())  # our test key instead of Google's
    monkeypatch.setattr(accounts, "DATABASE", URL)
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone cascade")
    app = FastAPI()
    app.include_router(accounts.router)
    yield TestClient(app)
    accounts.close_db()


def session(sid, day="2026-11-06"):
    return {"id": sid, "day": day, "at": 0, "r": "warsh", "m": "follow", "s": 61.5, "w": [[10, 20]]}


def test_no_database_no_accounts(monkeypatch):
    monkeypatch.setattr(accounts, "pool", None)
    app = FastAPI()
    app.include_router(accounts.router)
    assert TestClient(app).get("/v1/me", headers=as_("a")).status_code == 503


def test_only_a_valid_sign_in_of_this_project(client):
    assert client.get("/v1/me").status_code == 401
    assert client.get("/v1/me", headers={"Authorization": "Bearer not-a-token"}).status_code == 401
    assert client.get("/v1/me", headers=as_("a", project="another-project")).status_code == 401
    assert client.get("/v1/me", headers=as_("a", expires_in=-3600)).status_code == 401
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert client.get("/v1/me", headers=as_("a", key=other)).status_code == 401  # not signed by Google's key
    assert client.get("/v1/me", headers=as_("a")).json() == {"sessions": 0, "docs": []}


def test_recitations_kept_once_and_for_their_reader(client):
    a, b = as_("reader-a"), as_("reader-b")
    assert client.post("/v1/me/sessions", json={"sessions": [session("1"), session("2")]}, headers=a).status_code == 200
    client.post("/v1/me/sessions", json={"sessions": [session("2"), session("3")]}, headers=a)  # "2" sent again
    client.post("/v1/me/sessions", json={"sessions": [session("1")]}, headers=b)
    got = client.get("/v1/me/sessions", headers=a).json()
    assert [s["id"] for s in got["sessions"]] == ["1", "2", "3"]
    assert got["sessions"][0] == session("1") and not got["more"]
    assert client.get(f"/v1/me/sessions?after={got['after']}", headers=a).json()["sessions"] == []
    client.post("/v1/me/sessions", json={"sessions": [session("4")]}, headers=a)  # from another phone, later
    assert [s["id"] for s in client.get(f"/v1/me/sessions?after={got['after']}", headers=a).json()["sessions"]] == ["4"]
    assert client.get("/v1/me", headers=b).json()["sessions"] == 1
    assert client.post("/v1/me/sessions", json={"sessions": [{"day": "x"}]}, headers=a).status_code == 422
    too_many = {"sessions": [session(str(i)) for i in range(accounts.MAX_SESSIONS + 1)]}
    assert client.post("/v1/me/sessions", json=too_many, headers=a).status_code == 413


def test_a_document_only_over_the_version_read(client):
    a = as_("reader-a")
    assert client.get("/v1/me/docs/plans", headers=a).json() == {"version": 0, "data": None}
    assert client.put("/v1/me/docs/plans", json={"version": 0, "data": {"plans": [1]}}, headers=a).json() == {"version": 1}
    # another phone still had version 0: refused, with the newer one to merge
    r = client.put("/v1/me/docs/plans", json={"version": 0, "data": {"plans": [2]}}, headers=a)
    assert r.status_code == 409 and r.json()["detail"] == {"version": 1, "data": {"plans": [1]}}
    assert client.put("/v1/me/docs/plans", json={"version": 1, "data": {"plans": [1, 2]}}, headers=a).json() == {"version": 2}
    assert client.get("/v1/me/docs/plans", headers=a).json() == {"version": 2, "data": {"plans": [1, 2]}}
    assert client.get("/v1/me/docs/wird", headers=a).json()["version"] == 0  # each kind apart
    assert client.put("/v1/me/docs/bookmarks", json={"version": 0, "data": {"marks": []}}, headers=a).json() == {"version": 1}
    # the reader's choices (share, publish, about them), small; kept for every plan
    me = {"share": True, "off": False, "publish": None, "details": {"sex": "M", "country": "DZ"}, "updated": 1}
    assert client.put("/v1/me/docs/reader", json={"version": 0, "data": me}, headers=a).json() == {"version": 1}
    assert client.get("/v1/me/docs/reader", headers=a).json() == {"version": 1, "data": me}
    big = {**me, "details": {"note": "x" * 5000}}
    assert client.put("/v1/me/docs/reader", json={"version": 1, "data": big}, headers=a).status_code == 413
    assert client.get("/v1/me/docs/notes", headers=a).status_code == 404  # only the kinds the app keeps
    assert client.get("/v1/me/docs/other", headers=a).status_code == 404


def test_deleting_the_account_leaves_nothing(client):
    a = as_("reader-a")
    client.post("/v1/me/sessions", json={"sessions": [session("1")]}, headers=a)
    client.put("/v1/me/docs/wird", json={"version": 0, "data": {"kind": "minutes"}}, headers=a)
    client.post("/v1/me/sessions", json={"sessions": [session("1")]}, headers=as_("reader-b"))
    assert client.delete("/v1/me", headers=a).json() == {"deleted": True}
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from sessions where uid = 'reader-a'").fetchone()[0] == 0
        assert conn.execute("select count(*) from docs where uid = 'reader-a'").fetchone()[0] == 0
        assert conn.execute("select count(*) from sessions").fetchone()[0] == 1  # the other reader's stays


def test_a_token_from_before_the_deletion_no_longer_counts(client):
    # the app's last requests with the deleted account's token (valid up to an hour) made it again, with the
    # bookmarks in it: an account no one could sign in to, and the staff's "give" by email found it
    before = as_("reader-a", issued=int(time.time()) - 60)
    client.put("/v1/me/docs/bookmarks", json={"version": 0, "data": {"marks": []}}, headers=before)
    assert client.delete("/v1/me", headers=before).json() == {"deleted": True}
    assert client.put("/v1/me/docs/bookmarks", json={"version": 0, "data": {"marks": [1]}}, headers=before).status_code == 401
    assert client.get("/v1/me", headers=before).status_code == 401
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from readers where uid = 'reader-a'").fetchone()[0] == 0
        assert conn.execute("select count(*) from docs where uid = 'reader-a'").fetchone()[0] == 0
    # a token made after it (the Google account is still there: a deletion by the staff, or one the phone could not
    # finish): in, from nothing, with no new sign-in needed (the app renews its token within the hour)
    after = as_("reader-a", issued=int(time.time()) + 2)
    assert client.get("/v1/me", headers=after).json() == {"sessions": 0, "docs": []}
    assert client.get("/v1/me", headers=as_("reader-b")).status_code == 200  # the others as before


def test_a_mailbox_written_one_way():
    key = email_rules.email_key
    assert key("A.B+talqin@GMail.com") == key("ab@googlemail.com") == "ab@gmail.com"
    assert key("a.b+x@outlook.com") == "a.b@outlook.com"  # dots count outside Gmail
    assert email_rules.domain_of("Someone@Hotmail.FR") == "hotmail.fr"


def test_the_providers_are_said():
    app = FastAPI()
    app.include_router(email_rules.router)
    domains = TestClient(app).get("/v1/email-domains").json()["domains"]
    assert {"gmail.com", "outlook.com", "yahoo.fr", "icloud.com"} <= set(domains)
    assert "mailinator.com" not in domains and "yopmail.com" not in domains


def test_an_email_account_only_confirmed_and_at_a_known_provider(client):
    assert client.get("/v1/me", headers=by_email("reader-a", "someone@gmail.com", verified=False)).json() == \
        {"detail": "email-verify"}
    for email in ("someone@yopmail.com", "someone@mailinator.com", "someone@gmail.com.example.org", "someone"):
        r = client.get("/v1/me", headers=by_email("reader-b", email))
        assert (r.status_code, r.json()) == (403, {"detail": "email-provider"}), email
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from readers").fetchone()[0] == 0  # none of them kept
    assert client.get("/v1/me", headers=by_email("reader-a", "someone@gmail.com")).json() == {"sessions": 0, "docs": []}
    # Google's sign-ins as before (no email rule: their accounts are their own)
    google = as_("reader-c", email="x@school.example", email_verified=True, firebase={"sign_in_provider": "google.com"})
    assert client.get("/v1/me", headers=google).status_code == 200


def test_one_account_per_mailbox(client):
    assert client.get("/v1/me", headers=by_email("reader-a", "a.b+one@gmail.com")).status_code == 200
    # the same mailbox written another way: another account for the same person (a second trial, a second free plan)
    for email in ("ab@gmail.com", "A.B@googlemail.com", "ab+two@gmail.com"):
        r = client.get("/v1/me", headers=by_email("reader-b", email))
        assert (r.status_code, r.json()) == (403, {"detail": "email-taken"}), email
    assert client.get("/v1/me", headers=by_email("reader-a", "a.b+one@gmail.com")).status_code == 200  # the first stays
    assert client.get("/v1/me", headers=by_email("reader-d", "ab@outlook.com")).status_code == 200  # another provider
    # its Google account first: the same mailbox with a password is another account, not taken
    google = as_("reader-e", email="someone.else@gmail.com", firebase={"sign_in_provider": "google.com"})
    assert client.get("/v1/me", headers=google).status_code == 200
    r = client.get("/v1/me", headers=by_email("reader-f", "someoneelse@gmail.com"))
    assert (r.status_code, r.json()) == (403, {"detail": "email-taken"})
    # deleted, the mailbox is free again
    assert client.delete("/v1/me", headers=by_email("reader-a", "a.b+one@gmail.com")).json() == {"deleted": True}
    assert client.get("/v1/me", headers=by_email("reader-g", "ab@gmail.com")).status_code == 200


def test_readers_kept_before_get_their_mailbox(client):
    with accounts.pool.connection() as conn:
        conn.execute("insert into readers (uid, email) values ('old-reader', 'Old.One@gmail.com')")
    accounts.close_db()
    accounts.open_db()  # the next start fills it in
    r = client.get("/v1/me", headers=by_email("reader-b", "oldone@gmail.com"))
    assert (r.status_code, r.json()) == (403, {"detail": "email-taken"})


def test_one_phone_and_one_browser_at_a_time(client):
    a, b, c, d = ("a" * 32, "b" * 32, "c" * 32, "d" * 32)
    docs = "/v1/me/docs/bookmarks"
    # no device holds the place yet: the first to come takes it
    assert client.get("/v1/me/device", headers=as_("r", a)).json() == {"slot": "phone", "mine": False, "other": False}
    assert client.get(docs, headers=as_("r", a)).status_code == 200
    assert client.get("/v1/me/device", headers=as_("r", a)).json()["mine"] is True
    # another phone: asked first (other), refused until it takes the place, and then the first one is
    assert client.get("/v1/me/device", headers=as_("r", b)).json() == {"slot": "phone", "mine": False, "other": True}
    r = client.get(docs, headers=as_("r", b))
    assert (r.status_code, r.json()["detail"]) == (401, "device-replaced")
    assert client.post("/v1/me/device", headers=as_("r", b)).json()["mine"] is True
    assert client.get(docs, headers=as_("r", b)).status_code == 200
    assert client.get(docs, headers=as_("r", a)).json()["detail"] == "device-replaced"
    assert client.get(docs, headers=as_("r", a, platform="ios")).json()["detail"] == "device-replaced"  # a phone too
    # a browser beside the phone; a second browser takes the first one's place, the phone stays
    assert client.get(docs, headers=as_("r", c, platform="web")).status_code == 200
    assert client.post("/v1/me/device", headers=as_("r", d, platform="web")).status_code == 200
    assert client.get(docs, headers=as_("r", c, platform="web")).json()["detail"] == "device-replaced"
    assert client.get(docs, headers=as_("r", b)).status_code == 200
    # another reader's places are their own
    assert client.get(docs, headers=as_("s", a)).status_code == 200
    # no device named: no progress (what the account is, its plan: the website's, as before)
    assert client.get(docs, headers=as_("r", None)).json()["detail"] == "device-unknown"
    assert client.get(docs, headers=as_("r", "not-an-id")).json()["detail"] == "device-unknown"
    assert client.get(docs, headers=as_("r", a, platform="windows")).json()["detail"] == "device-unknown"
    assert client.get("/v1/me", headers=as_("r", None)).status_code == 200
    # signing out leaves the place (only the device holding it can): the next phone is not asked
    client.delete("/v1/me/device", headers=as_("r", a))
    assert client.get("/v1/me/device", headers=as_("r", a)).json()["other"] is True  # b's still
    client.delete("/v1/me/device", headers=as_("r", b))
    assert client.get("/v1/me/device", headers=as_("r", a)).json() == {"slot": "phone", "mine": False, "other": False}
    # the account deleted: its places too
    client.delete("/v1/me", headers=as_("r", a))
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from reader_devices where uid = 'r'").fetchone()[0] == 0
