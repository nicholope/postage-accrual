#!/usr/bin/env python3
"""
oauth_setup.py — One-time QBO OAuth 2.0 Setup
Postage Expense Accrual Automation

Launches a local server, opens your browser to Intuit's OAuth page,
captures the authorization code, exchanges it for tokens, and saves
access_token + refresh_token + realm_id to .env automatically.

Run once:
    python3 oauth_setup.py

After success, your .env will have all QBO tokens populated.
"""

import os
import json
import webbrowser
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from dotenv import load_dotenv, set_key
import requests
from requests.auth import HTTPBasicAuth

load_dotenv()

CLIENT_ID = os.environ["QBO_CLIENT_ID"]
CLIENT_SECRET = os.environ["QBO_CLIENT_SECRET"]
REDIRECT_URI = "http://localhost:8080/callback"
SCOPE = "com.intuit.quickbooks.accounting"
AUTH_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
ENV_PATH = ".env"

auth_code = None
realm_id = None


class OAuthCallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        global auth_code, realm_id
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        if "code" in params:
            auth_code = params["code"][0]
            realm_id = params.get("realmId", [None])[0]

            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            self.wfile.write(b"""
                <html><body style='font-family:sans-serif;padding:40px'>
                <h2>&#10003; Authorization successful!</h2>
                <p>You can close this window and return to the terminal.</p>
                </body></html>
            """)
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Authorization failed.")

    def log_message(self, format, *args):
        pass  # Suppress server logs


def build_auth_url() -> str:
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "scope": SCOPE,
        "redirect_uri": REDIRECT_URI,
        "state": "postage-accrual-setup",
    }
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange_code_for_tokens(code: str) -> dict:
    response = requests.post(
        TOKEN_URL,
        auth=HTTPBasicAuth(CLIENT_ID, CLIENT_SECRET),
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
        },
        headers={"Accept": "application/json"},
    )
    response.raise_for_status()
    return response.json()


def save_tokens(tokens: dict, realm: str):
    import time
    expires_at = time.time() + tokens.get("expires_in", 3600)
    set_key(ENV_PATH, "QBO_ACCESS_TOKEN", tokens["access_token"])
    set_key(ENV_PATH, "QBO_REFRESH_TOKEN", tokens["refresh_token"])
    set_key(ENV_PATH, "QBO_REALM_ID", realm)
    set_key(ENV_PATH, "QBO_TOKEN_EXPIRES_AT", str(expires_at))
    print(f"\n✅ Tokens saved to .env")
    print(f"   Realm ID:        {realm}")
    print(f"   Access token:    {tokens['access_token'][:20]}...")
    print(f"   Refresh token:   {tokens['refresh_token'][:20]}...")


def main():
    url = build_auth_url()
    print("=" * 60)
    print("QBO OAuth Setup — postage-accrual")
    print("=" * 60)
    print("\n1. Opening browser for Intuit authorization...")
    print("   If browser doesn't open, go to:\n")
    print(f"   {url}\n")

    webbrowser.open(url)

    print("2. Waiting for authorization callback on localhost:8080...")
    server = HTTPServer(("localhost", 8080), OAuthCallbackHandler)
    server.handle_request()  # Handle one request then stop

    if not auth_code:
        print("❌ No authorization code received.")
        return

    print(f"3. Authorization code received. Exchanging for tokens...")
    tokens = exchange_code_for_tokens(auth_code)
    save_tokens(tokens, realm_id)

    print("\n✅ OAuth setup complete. You can now run the pipeline.")
    print("   Test with: python3 main.py --month 2026-04 --dry-run")


if __name__ == "__main__":
    main()
