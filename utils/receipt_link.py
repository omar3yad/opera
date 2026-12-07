"""Unguessable public links to a subscription receipt (sent to the customer)."""
import base64
import hashlib
import hmac


def _sig(secret: str, subscription_id: int) -> str:
    mac = hmac.new(secret.encode(), f"subscription-receipt:{subscription_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:12]).decode().rstrip("=")


def make_receipt_token(secret: str, subscription_id: int) -> str:
    return f"{subscription_id}.{_sig(secret, subscription_id)}"


def read_receipt_token(secret: str, token: str) -> int | None:
    sid, _, sig = token.partition(".")
    if not sid.isdigit() or not sig:
        return None
    return int(sid) if hmac.compare_digest(sig, _sig(secret, int(sid))) else None
