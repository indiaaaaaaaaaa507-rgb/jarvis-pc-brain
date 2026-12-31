"""Local value checks. Do not log matches, normalize a command into an action, or send raw observations."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote

TAGS = re.compile(r"[\U000e0000-\U000e007f]")
_SECRET = re.compile(
    r"(?<![\w-])(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|github_pat_[\w]{20,}|AKIA[A-Z0-9]{16}"
    r"|xox[baprs]-[\w-]{12,}|Bearer\s+[\w.~+/=-]{8,}|eyJ[\w-]{8,}\.[\w-]+\.[\w-]+)"
    r"|(?:\b(?:api[_ -]?key|password|access[_ -]?token|client[_ -]?secret)|पासवर्ड)\s*[:=]\s*\S+"
    r"|(?:\b(?:otp|pin|cvv|passcode|verification code)\b|ओटीपी|पिन)\s*(?:is|hai|है|[:=-])?\s*\d{3,8}(?!\d)"
    r"|(?<![\w.])[\w.-]{2,64}@(?:upi|okaxis|okhdfcbank|oksbi|okicici|ybl|ibl|axl|paytm|apl)(?![\w.-])"
    r"|(?<![a-z0-9])(?:\d{2})?[a-z]{3}[pchaftgbjl][a-z]\d{4}[a-z](?:[a-z0-9]z[a-z0-9])?(?![a-z0-9])", re.I)
_NUMBER = re.compile(r"(?<!\d)\d(?:[ -]?\d){11,18}(?!\d)")
RISK_LABEL = re.compile(
    r"\b(?:kharido|bhejo|bhugtan|hatao|mitao|uninstall|grant access|upload|otp|password|passcode)\b"
    r"|भेजो|हटाओ|मिटाओ|खरीदो|अनुमति दें|अपलोड|पिन कोड|ओटीपी", re.I)

# Verhoeff check for 12-digit Indian identity numbers.
_D = ("0123456789", "1234067895", "2340178956", "3401289567", "4012395678",
      "5987604321", "6598710432", "7659821043", "8765932104", "9876543210")
_P = ("0123456789", "1576283094", "5803796142", "8916043527",
      "9453126870", "4286573901", "2793806415", "7046913258")


def _private_number(candidate):
    digits = [int(c) for c in candidate if c.isdecimal()]
    if len(set(digits)) == 1:
        return False
    if len(digits) == 12:
        state = 0
        for i, digit in enumerate(reversed(digits)):
            state = int(_D[state][int(_P[i % 8][digit])])
        return digits[0] >= 2 and state == 0
    # Luhn, from the rightmost check digit.
    return sum(d if i % 2 == 0 else 2*d - 9*(d > 4)
               for i, d in enumerate(reversed(digits))) % 10 == 0


def sensitive(value: str) -> bool:
    if not value:
        return False
    if TAGS.search(value):
        return True
    clean = unicodedata.normalize("NFKC", unquote(value) if "%" in value else value)
    return bool(TAGS.search(clean) or _SECRET.search(clean) or
                any(_private_number(m[0]) for m in _NUMBER.finditer(clean)))


def safe_label(value: str) -> str:
    clean = TAGS.sub("", value)
    return "[private]" if sensitive(clean) else clean


def blocked():
    return {"ok": False, "blocked": True, "code": "PROTECTED_TARGET",
            "detail": "Sensitive value or hidden characters. Review locally."}
