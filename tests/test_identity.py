import base64
import json

from sre_stl.agent.identity import caller_email


def token(claims: dict, signed: bool = True) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}" + (".sig" if signed else "")


def test_authorization_header():
    assert caller_email({"authorization": "Bearer " + token({"email": "op@example.com"})}) == "op@example.com"


def test_serverless_authorization_header_used_by_the_proxy():
    h = {"x-serverless-authorization": "Bearer " + token({"email": "op@example.com"})}
    assert caller_email(h) == "op@example.com"


def test_signature_stripped_token_still_reads():
    assert caller_email({"authorization": "Bearer " + token({"email": "op@example.com"}, signed=False)}) == "op@example.com"


def test_iap_header():
    assert caller_email({"x-goog-authenticated-user-email": "accounts.google.com:op@example.com"}) == "op@example.com"


def test_no_identity_is_none():
    assert caller_email({}) is None
    assert caller_email({"authorization": "Bearer nonsense"}) is None
    assert caller_email({"authorization": "Bearer " + token({"sub": "123"})}) is None  # no email: not accountable
