"""Sign in with the chapter's Clerk instance (OpenID Connect, PKCE).

Clerk says who someone is; ChapterOS still decides what they may do with its
own groups. Configured with IDP_CLIENT_ID and IDP_CLIENT_SECRET (optionally
IDP_DISCOVERY_URL and IDP_SIGNUP_URL). Without the client credentials sign in
is unavailable.
"""

import os

from authlib.integrations.django_client import OAuth

DEFAULT_DISCOVERY_URL = "https://clerk.auth.ioit.acm.org/.well-known/openid-configuration"
DEFAULT_SIGNUP_URL = "https://accounts.auth.ioit.acm.org/sign-up"

oauth = OAuth()


def client():
    """The Clerk client, or None when it is not configured."""
    existing = oauth.create_client("clerk")
    if existing is not None:
        return existing
    client_id = os.getenv("IDP_CLIENT_ID")
    client_secret = os.getenv("IDP_CLIENT_SECRET")
    if not (client_id and client_secret):
        return None
    oauth.register(
        "clerk",
        client_id=client_id,
        client_secret=client_secret,
        server_metadata_url=os.getenv("IDP_DISCOVERY_URL") or DEFAULT_DISCOVERY_URL,
        # Clerk requires PKCE for its OAuth applications.
        client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
    )
    return oauth.create_client("clerk")


def signup_url():
    return os.getenv("IDP_SIGNUP_URL") or DEFAULT_SIGNUP_URL
