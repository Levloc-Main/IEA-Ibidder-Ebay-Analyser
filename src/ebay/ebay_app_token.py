"""eBay application-level OAuth2 (client credentials flow)."""

import base64
import logging
import threading
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from .env_config import get_required_env, load_dotenv_if_present
except ImportError:
    from env_config import get_required_env, load_dotenv_if_present

logger = logging.getLogger(__name__)

TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
BROWSE_SCOPE = "https://api.ebay.com/oauth/api_scope"

load_dotenv_if_present()
CLIENT_ID = get_required_env("EBAY_CLIENT_ID")
CLIENT_SECRET = get_required_env("EBAY_CLIENT_SECRET")

_TOKEN_CACHE: dict | None = None
_TOKEN_EXPIRES_AT = 0.0
_TOKEN_LOCK = threading.Lock()


def _build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.0,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["POST"],
        raise_on_status=False,
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


_SESSION = _build_session()


def get_application_token() -> dict:
    global _TOKEN_CACHE, _TOKEN_EXPIRES_AT

    with _TOKEN_LOCK:
        if _TOKEN_CACHE and time.time() < _TOKEN_EXPIRES_AT:
            return _TOKEN_CACHE

        creds = f"{CLIENT_ID}:{CLIENT_SECRET}".encode("utf-8")
        auth = base64.b64encode(creds).decode("utf-8")

        resp = _SESSION.post(
            TOKEN_URL,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": f"Basic {auth}",
            },
            data={"grant_type": "client_credentials", "scope": BROWSE_SCOPE},
            timeout=30,
        )
        resp.raise_for_status()
        token_payload = resp.json()
        expires_in = int(token_payload.get("expires_in", 0))
        _TOKEN_CACHE = token_payload
        _TOKEN_EXPIRES_AT = time.time() + max(expires_in - 60, 0)
        logger.debug("Fetched new application token (expires in %ds)", expires_in)
        return token_payload


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    print(get_application_token())
