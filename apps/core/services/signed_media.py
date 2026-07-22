"""Signed URL helpers for media access."""

from __future__ import annotations

from django.core.signing import BadSignature, SignatureExpired, TimestampSigner

SALT = "expense-tracker.media"
DEFAULT_MAX_AGE = 300


def issue_download_token(
    resource_type: str, resource_id: int, user_id: int, *, max_age: int = DEFAULT_MAX_AGE
) -> str:
    signer = TimestampSigner(salt=SALT)
    return signer.sign(f"{resource_type}:{resource_id}:{user_id}:{max_age}")


def verify_download_token(
    token: str,
    resource_type: str,
    resource_id: int,
    user_id: int,
    *,
    max_age: int | None = None,
) -> None:
    signer = TimestampSigner(salt=SALT)
    try:
        payload = signer.unsign(token, max_age=max_age or DEFAULT_MAX_AGE)
    except SignatureExpired as exc:
        raise PermissionError("Download link has expired.") from exc
    except BadSignature as exc:
        raise PermissionError("Invalid download signature.") from exc
    expected = f"{resource_type}:{resource_id}:{user_id}:"
    if not payload.startswith(expected):
        raise PermissionError("Download signature does not match this resource.")
