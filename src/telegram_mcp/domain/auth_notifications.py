"""Conservative, local recognition of authentication notices, never their secrets."""

import re
import unicodedata
from collections.abc import Iterable

_CODE_CONTEXT = re.compile(
    r"(?:"
    r"\b(?:verification|authentication|authorization|confirmation|login|sign[ -]?in|"
    r"one[ -]?time|security|2fa|mfa|totp)"
    r"(?:\s+\w+){0,3}\s+(?:code|password|passcode|pin)\b|"
    r"\b(?:otp|passcode|2fa|mfa|totp)\b(?=\s*[:=\-—–]|\s+(?:is\b|code\b|password\b))|"  # noqa: RUF001 - intentional Unicode input
    r"\b(?:your|the|my|this)\s+(?:otp|passcode|pin)\b|"
    r"\b(?:code|password|passcode|pin)\s+(?:to|for)\s+(?:log|sign|verify|auth|confirm)|"
    r"\b(?:код|пароль)\w*\s+(?:(?:для|на|вашего|из)\s+)?"
    r"(?:вход|авторизац|аутентификац|подтвержден|верификац|доступ|безопасност|смс|sms)|"
    r"\b(?:вход|авторизац|подтвержден)\w*[^\n]{0,32}\bкод|"  # noqa: RUF001 - intentional Unicode input
    r"\b(?:одноразов|проверочн|секретн)\w*\s+(?:код|пароль)|"
    r"\b(?:смс|sms)[ -]?код\w*\b"
    r")",
    re.IGNORECASE,
)
_LINK_CONTEXT = re.compile(
    r"(?:"
    r"\b(?:verification|authentication|authorization|confirmation|login|sign[ -]?in|"
    r"one[ -]?time|security)(?:\s+\w+){0,3}\s+link\b|"
    r"\blink\s+(?:to|for)\s+(?:log|sign|verify|auth|confirm)|"
    r"\bссылк\w*\s+(?:(?:для|на|вашего)\s+)?"  # noqa: RUF001 - intentional Unicode input
    r"(?:вход|авторизац|аутентификац|подтвержден|верификац)|"
    r"\b(?:log[ -]?in|sign[ -]?in|authenticat|вход|войти|авторизац)"
    r")",
    re.IGNORECASE,
)
_CODE = re.compile(r"(?<!\w)\d(?:[ -]?\d){3,9}(?!\w)")
_TOKEN_URL = re.compile(
    r"(?:https?://|tg://)[^\s<>]*(?:[?&#/](?:token|code|auth|otp|key|login_token)=)"
    r"[^\s&#<>]{4,}",
    re.IGNORECASE,
)
_YEAR_PREFIX = re.compile(
    r"(?:\b(?:in|since|from|until|before|after|year|copyright|в|за|с|до|от|на|к)\s+|©\s*)\Z",  # noqa: RUF001 - intentional Unicode input
    re.IGNORECASE,
)
_YEAR_SUFFIX = re.compile(r"\A\s*(?:год\w*|г\.|years?\b)", re.IGNORECASE)  # noqa: RUF001 - intentional Unicode input
_TECH_PREFIX = re.compile(
    r"\b(?:port|порт\w*|rfc|cve|http|status|error|issue|pr|ticket)[\s:#-]{1,3}\Z",
    re.IGNORECASE,
)

_MAX_AFTER_CONTEXT = 96
_MAX_BEFORE_CONTEXT = 48


def _is_non_otp_number(text: str, match: re.Match[str]) -> bool:
    before = text[max(0, match.start() - 24) : match.start()]
    if _TECH_PREFIX.search(before):
        return True
    raw = match.group(0)
    if len(raw) == 4 and raw.isdigit() and 1900 <= int(raw) <= 2099:
        after = text[match.end() : match.end() + 16]
        if _YEAR_PREFIX.search(before) or _YEAR_SUFFIX.search(after):
            return True
    return False


def _has_nearby_code(text: str, contexts: list[re.Match[str]]) -> bool:
    for code in _CODE.finditer(text):
        if _is_non_otp_number(text, code):
            continue
        for ctx in contexts:
            if 0 <= code.start() - ctx.end() <= _MAX_AFTER_CONTEXT:
                return True
            if 0 <= ctx.start() - code.end() <= _MAX_BEFORE_CONTEXT:
                return True
    return False


def authentication_notice(text: str) -> bool:
    """Require authentication context plus a nearby credential-shaped value."""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = "".join(c for c in normalized if unicodedata.category(c) != "Cf")
    contexts = list(_CODE_CONTEXT.finditer(normalized))
    if contexts and _has_nearby_code(normalized, contexts):
        return True
    return bool(_TOKEN_URL.search(normalized) and (contexts or _LINK_CONTEXT.search(normalized)))


def authentication_notice_in(fragments: Iterable[str | None]) -> bool:
    """Check only extracted user-visible text and URL fragments, never repr metadata."""
    parts = [part for part in fragments if part]
    return bool(parts) and authentication_notice("\n".join(parts))
