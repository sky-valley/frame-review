"""Google identity for the editor and the MCP OAuth server."""

import os
from urllib.parse import urlsplit

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.dependencies import get_access_token
from starlette.responses import HTMLResponse, RedirectResponse

from .storage import RequestError

ORIGIN = os.environ.get("FRAME_REVIEW_ORIGIN", "").rstrip("/")
CLIENT_ID = os.environ.get("FRAME_REVIEW_GOOGLE_CLIENT_ID")
CLIENT_SECRET = os.environ.get("FRAME_REVIEW_GOOGLE_CLIENT_SECRET")
MCP_CLIENT_ID = os.environ.get("FRAME_REVIEW_MCP_GOOGLE_CLIENT_ID")
MCP_CLIENT_SECRET = os.environ.get("FRAME_REVIEW_MCP_GOOGLE_CLIENT_SECRET")
SESSION_KEY = os.environ.get("FRAME_REVIEW_SESSION_KEY")
WORKSPACE = os.environ.get("FRAME_REVIEW_GOOGLE_DOMAIN", "").strip().lower()
GOOGLE_AUTHORIZE_PARAMS = {"hd": WORKSPACE} if WORKSPACE else {}
BROWSER_CALLBACK = "/sign-in/google/callback"
MCP_CALLBACK = "/auth/callback"

browser_google = None
mcp_provider = None
if ORIGIN:
    parsed = urlsplit(ORIGIN)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query
            or parsed.fragment or parsed.username or parsed.password):
        raise RuntimeError("Set FRAME_REVIEW_ORIGIN to the public HTTPS origin.")
    if not all((CLIENT_ID, CLIENT_SECRET, SESSION_KEY)):
        raise RuntimeError("Hosted Frame Review requires its Google OAuth client and session key.")
    if bool(MCP_CLIENT_ID) != bool(MCP_CLIENT_SECRET):
        raise RuntimeError("Set both the MCP Google OAuth client ID and client secret.")
    oauth = OAuth()
    browser_google = oauth.register(
        "google", client_id=CLIENT_ID, client_secret=CLIENT_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email", "code_challenge_method": "S256"},
    )
    mcp_provider = GoogleProvider(
        client_id=MCP_CLIENT_ID or CLIENT_ID, client_secret=MCP_CLIENT_SECRET or CLIENT_SECRET, base_url=ORIGIN,
        redirect_path=MCP_CALLBACK, required_scopes=["openid", "https://www.googleapis.com/auth/userinfo.email"],
        require_authorization_consent="remember", cache_ttl_seconds=60,
        extra_authorize_params=GOOGLE_AUTHORIZE_PARAMS,
    )


def verified_identity(sub, email, verified, domain):
    if (not isinstance(sub, str) or not sub or not isinstance(email, str) or not email
            or (verified is not True and verified != "true")):
        raise RequestError(403, "Sign in with a verified Google account.")
    if WORKSPACE and (not email.lower().endswith(f"@{WORKSPACE}")
                      or not isinstance(domain, str) or domain.lower() != WORKSPACE):
        raise RequestError(403, f"Sign in with your {WORKSPACE} Google account.")
    return sub


async def mcp_actor():
    if mcp_provider is None:
        return None
    access = get_access_token()
    if access is None:
        raise RequestError(401, "Connect Frame Review with Google.")
    claims = access.claims
    profile = claims.get("google_user_data") or {}
    return verified_identity(claims.get("sub"), claims.get("email"), claims.get("email_verified"), profile.get("hd"))


def browser_actor(request, *, required=False):
    if browser_google is None:
        return None
    actor = request.session.get("subject", "")
    if required and not actor:
        raise RequestError(401, "Sign in with Google to save your changes.")
    return actor


async def browser_sign_in(request):
    if browser_google is None:
        return RedirectResponse("/bits")
    return await browser_google.authorize_redirect(request, ORIGIN + BROWSER_CALLBACK, **GOOGLE_AUTHORIZE_PARAMS)


async def browser_callback(request):
    if browser_google is None:
        raise RequestError(404, "Google sign-in is unavailable.")
    try:
        token = await browser_google.authorize_access_token(request)
        claims = token.get("userinfo") or {}
        actor = verified_identity(claims.get("sub"), claims.get("email"), claims.get("email_verified"), claims.get("hd"))
    except OAuthError:
        return HTMLResponse('<p>Google sign-in could not be completed. <a href="/sign-in">Try again</a></p>', status_code=401)
    request.session.clear()
    request.session["subject"] = actor
    return RedirectResponse("/signed-in", status_code=303)


def browser_signed_in(request):
    browser_actor(request, required=True)
    return HTMLResponse('''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="color-scheme" content="light dark">
<title>Signed in · Frame Review</title><main style="max-width:36rem;margin:4rem auto;padding:1rem;font:16px system-ui">
<h1>You’re signed in</h1><p>Return to your review tab to continue.</p><p><a href="/bits">Open Frame Review</a></p></main></html>''')
