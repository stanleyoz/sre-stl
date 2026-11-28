"""Who is calling: the email in the Google ID token Cloud Run has already verified (premise P8).

Cloud Run IAM checks the token before the request reaches us. Clients may send it
as `Authorization` or as `X-Serverless-Authorization` (which `gcloud run services
proxy` uses), and Cloud Run may pass it on with the signature removed, so we only
read the payload. IAP's header is accepted too, for when IAP fronts the page.
"""

import base64
import json


def _claims(token: str) -> dict | None:
    parts = token.split(".")
    if len(parts) < 2:
        return None
    body = parts[1]
    try:
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except Exception:
        return None


def caller_email(headers) -> str | None:
    for name in ("x-serverless-authorization", "authorization"):
        value = headers.get(name, "")
        if value.lower().startswith("bearer "):
            claims = _claims(value.split(None, 1)[1].strip())
            email = (claims or {}).get("email")
            if email and "@" in email:
                return email
    iap = headers.get("x-goog-authenticated-user-email", "")
    if iap:
        email = iap.split(":", 1)[-1]
        if "@" in email:
            return email
    return None
