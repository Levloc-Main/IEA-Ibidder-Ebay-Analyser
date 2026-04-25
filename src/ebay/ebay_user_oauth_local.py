import base64
import json
from pathlib import Path
import secrets
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from .env_config import get_required_env, load_dotenv_if_present
except ImportError:
    from env_config import get_required_env, load_dotenv_if_present

ROOT = Path(__file__).resolve().parents[2]
SECRETS_DIR = ROOT / "secrets"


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

# =========================
# CONFIGURE THESE
# =========================
load_dotenv_if_present()
CLIENT_ID = get_required_env("EBAY_CLIENT_ID")
CLIENT_SECRET = get_required_env("EBAY_CLIENT_SECRET")
RUNAME = get_required_env("EBAY_RUNAME")   # exact RuName from eBay portal
PORT = 8765
REDIRECT_URL = f"http://localhost:{PORT}/callback"

# For your analyser's seller-truth path:
SCOPES = [
    "https://api.ebay.com/oauth/api_scope/sell.finances",
]

AUTH_URL = "https://auth.ebay.com/oauth2/authorize"
TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"

# =========================
# INTERNAL STATE
# =========================
oauth_result = {
    "code": None,
    "state": None,
    "error": None,
    "expires_in": None,
    "callback_count": 0,
    "last_callback_path": None,
}


def capture_auth_response_from_url(url: str):
    parsed = urllib.parse.urlparse(url.strip())
    params = urllib.parse.parse_qs(parsed.query)
    oauth_result["last_callback_path"] = parsed.path
    oauth_result["code"] = params.get("code", [None])[0]
    oauth_result["state"] = params.get("state", [None])[0]
    oauth_result["error"] = params.get("error", [None])[0]
    oauth_result["expires_in"] = params.get("expires_in", [None])[0]

def basic_auth_header(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}:{client_secret}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("utf-8")

class OAuthCallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not found")
            return

        oauth_result["callback_count"] += 1
        capture_auth_response_from_url(self.path)

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        if oauth_result["code"] or oauth_result["error"]:
            self.wfile.write(
                b"<html><body><h2>eBay sign-in received.</h2>"
                b"<p>You can close this window and return to Python.</p></body></html>"
            )
        else:
            self.wfile.write(
                b"<html><body><h2>Callback reached, but no authorization code was included.</h2>"
                b"<p>Return to Python for more details, then retry sign-in if needed.</p></body></html>"
            )

    def log_message(self, format, *args):
        return  # quiet

def run_server():
    server = HTTPServer(("localhost", PORT), OAuthCallbackHandler)
    server.timeout = 1
    while oauth_result["code"] is None and oauth_result["error"] is None:
        server.handle_request()


def reset_oauth_result():
    oauth_result["code"] = None
    oauth_result["state"] = None
    oauth_result["error"] = None
    oauth_result["expires_in"] = None
    oauth_result["callback_count"] = 0
    oauth_result["last_callback_path"] = None

def build_consent_url(state: str) -> str:
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        # eBay docs require the RuName here, not your localhost callback URL.
        "redirect_uri": RUNAME,
        "scope": " ".join(SCOPES),
        "state": state,
        # This tells eBay where to actually send the browser after consent.
        # Keep this aligned with your local callback listener.
        "prompt": "login",
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)

def exchange_code_for_tokens(auth_code: str) -> dict:
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": basic_auth_header(CLIENT_ID, CLIENT_SECRET),
    }
    data = {
        "grant_type": "authorization_code",
        "code": auth_code,
        "redirect_uri": RUNAME,
    }
    resp = _SESSION.post(TOKEN_URL, headers=headers, data=data, timeout=30)
    resp.raise_for_status()
    return resp.json()

def refresh_user_token(refresh_token: str) -> dict:
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": basic_auth_header(CLIENT_ID, CLIENT_SECRET),
    }
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "scope": " ".join(SCOPES),
    }
    resp = _SESSION.post(TOKEN_URL, headers=headers, data=data, timeout=30)
    resp.raise_for_status()
    return resp.json()

def main():
    reset_oauth_result()
    account_label = input("Label for this eBay account (e.g. private_1): ").strip()
    if not account_label:
        raise SystemExit("Account label required.")

    state = secrets.token_urlsafe(24)

    print(f"Starting local callback server on {REDIRECT_URL}")
    t = threading.Thread(target=run_server, daemon=True)
    t.start()

    consent_url = build_consent_url(state)
    print("\nOpen this URL if the browser does not open automatically:\n")
    print(consent_url)
    print("\nWaiting for eBay sign-in...")

    webbrowser.open(consent_url)

    timeout = time.time() + 300
    warned_missing_code = False
    while time.time() < timeout:
        if oauth_result["error"]:
            raise SystemExit(f"OAuth error returned by eBay: {oauth_result['error']}")
        if oauth_result["code"]:
            break
        if oauth_result["callback_count"] and not warned_missing_code:
            warned_missing_code = True
            print("\nCallback reached, but eBay did not include an authorization code yet.")
            print(f"Last callback path: {oauth_result['last_callback_path']}")
            print("If you were not prompted to sign in, retry in an incognito/private window.")
        time.sleep(0.5)

    if not oauth_result["code"]:
        print("\nTimed out waiting for eBay redirect.")
        callback_url = input(
            "Paste the final browser URL from eBay if it did not redirect to localhost: "
        ).strip()
        if callback_url:
            capture_auth_response_from_url(callback_url)

    if oauth_result["error"]:
        raise SystemExit(f"OAuth error returned by eBay: {oauth_result['error']}")

    if oauth_result["state"] != state:
        raise SystemExit("State mismatch. Aborting.")

    if not oauth_result["code"]:
        raise SystemExit("No authorization code received.")

    token_data = exchange_code_for_tokens(oauth_result["code"])

    output = {
        "account_label": account_label,
        "scopes": SCOPES,
        "token_data": token_data,
    }

    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    token_path = SECRETS_DIR / f"ebay_user_token_{account_label}.json"
    token_path.write_text(json.dumps(output, indent=2), encoding="utf-8")

    print(f"\nSaved token set to {token_path}")
    print("Store this securely. The refresh token is the important long-lived secret.")

if __name__ == "__main__":
    main()
