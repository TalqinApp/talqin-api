"""The accounts API alone (accounts.py) on this computer, with a made-up signing key in place of Google's, for the
app's test/sync_server_test.dart: prints a sign-in token for a test reader, then serves on 127.0.0.1:8765 until
stopped. Only for trying: anyone with the printed token gets in, so never on a server.

Run:  TALQIN_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m talqin.core.accounts_try
"""
import time

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from . import accounts

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def main():
    accounts.signing_key = lambda token: KEY.public_key()
    now = int(time.time())
    token = jwt.encode({"iss": f"https://securetoken.google.com/{accounts.PROJECT}", "aud": accounts.PROJECT,
                        "sub": "try-reader", "iat": now, "exp": now + 3600, "auth_time": now}, KEY, algorithm="RS256",
                       headers={"kid": "try"})
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("delete from readers where uid = 'try-reader'")
    print(f"TOKEN {token}", flush=True)
    app = FastAPI()
    app.include_router(accounts.router)
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")


if __name__ == "__main__":
    main()
