"""
auth_service.py — MailMind V5.0 Final
Google OAuth + session management, domain verification, role detection
"""
import json, os
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from database import get_or_create_user, create_session, get_session, get_org_by_domain

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
]

CREDS_PATH = os.environ.get("GOOGLE_CREDENTIALS_PATH", "credentials.json")
REDIRECT_URI = os.environ.get("REDIRECT_URI", "http://localhost:8000/auth/callback")
SUPER_ADMIN  = os.environ.get("SUPER_ADMIN_EMAIL", "")

# In-memory OAuth state store
_flow_store: dict = {}


def get_oauth_flow() -> Flow:
    flow = Flow.from_client_secrets_file(CREDS_PATH, scopes=SCOPES)
    flow.redirect_uri = REDIRECT_URI
    return flow


def get_auth_url() -> str:
    flow = get_oauth_flow()
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    _flow_store[state] = flow
    return auth_url


def handle_oauth_callback(code: str, state: str = "") -> tuple:
    """Exchange code → tokens → user info → session. Returns (token, error)."""
    try:
        flow = _flow_store.pop(state, None)
        if flow is None:
            return None, "Invalid or expired OAuth state."
        flow.fetch_token(code=code)
        creds = flow.credentials

        svc       = build("oauth2", "v2", credentials=creds)
        info      = svc.userinfo().get().execute()
        email     = info.get("email", "")
        name      = info.get("name", "")
        avatar    = info.get("picture", "")

        if not email:
            return None, "Could not get email from Google."

        domain = email.split("@")[1] if "@" in email else ""

        # Domain check (skip for super admin)
        if email.lower() != SUPER_ADMIN.lower():
            import sqlite3 as _sq, os as _os
            db = _os.path.abspath("mailmind.db")
            print(f"[auth] domain={domain} db={db} exists={_os.path.exists(db)}")
            if _os.path.exists(db):
                _c = _sq.connect(db)
                orgs = _c.execute("SELECT domain,active FROM organizations").fetchall()
                print(f"[auth] orgs={orgs}")
                _c.close()
            org = get_org_by_domain(domain)
            if not org:
                return None, (f"Your domain (@{domain}) is not registered with MailMind. "
                              "Please contact your administrator or MailMind support.")

        token_json   = creds.to_json()
        user, status = get_or_create_user(email, name, avatar, token_json)

        if user is None:
            org   = get_org_by_domain(domain)
            seats = org["seats_total"] if org else "?"
            msgs  = {
                "domain_not_registered": f"Domain @{domain} is not registered.",
                "seats_full":            f"Seat limit reached ({seats} seats). Contact admin.",
                "subscription_expired":  "Subscription expired. Please renew.",
                "subscription_inactive": "Account inactive. Contact admin.",
            }
            return None, msgs.get(status, f"Access denied: {status}")

        return create_session(user["id"]), None

    except Exception as e:
        print(f"[auth] OAuth error: {e}")
        return None, f"Authentication failed: {str(e)[:150]}"


def get_user_gmail_service(session: dict):
    """Build Gmail API service from user's stored token."""
    try:
        token = session.get("gmail_token", "")
        if not token: return None
        creds = Credentials.from_authorized_user_info(json.loads(token), SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            from database import get_db
            c = get_db()
            c.execute("UPDATE users SET gmail_token=? WHERE id=?", (creds.to_json(), session["user_id"]))
            c.commit(); c.close()
        return build("gmail", "v1", credentials=creds)
    except Exception as e:
        print(f"[auth] Gmail service error: {e}")
        return None


def get_user_gemini_key(session: dict) -> str:
    """Get Gemini API key for this user's org."""
    from database import get_org_by_id
    org = get_org_by_id(session.get("org_id")) if session.get("org_id") else None
    return org["gemini_key"] if org else os.environ.get("GEMINI_API_KEY", "")
