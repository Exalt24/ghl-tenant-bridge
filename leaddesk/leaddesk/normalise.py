"""One spelling for a phone number and an email address, so a duplicate is found whatever the file looked like."""
from __future__ import annotations

import re

_EMAIL = re.compile(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]{2,}")
COUNTRY_CODE = {"PH": "63", "US": "1"}


def normalise_phone(raw: str | None, region: str = "PH") -> str | None:
    """E.164 style +<digits>, or None when the text is not a usable number.

    A leading + or 00 means the country code is already there. Otherwise the region's national forms are
    accepted: Philippines 09XXXXXXXXX or 9XXXXXXXXX, United States 10 digits or 1 plus 10 digits.
    """
    if not raw:
        return None
    text = raw.strip()
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None
    if text.startswith("+"):
        full = digits
    elif digits.startswith("00"):
        full = digits[2:]
    else:
        cc = COUNTRY_CODE[region]
        if region == "PH":
            if len(digits) == 11 and digits.startswith("09"):
                full = cc + digits[1:]
            elif len(digits) == 10 and digits.startswith("9"):
                full = cc + digits
            elif digits.startswith("63") and len(digits) == 12:
                full = digits
            else:
                return None
        else:
            if len(digits) == 10:
                full = cc + digits
            elif len(digits) == 11 and digits.startswith("1"):
                full = digits
            else:
                return None
    if not 8 <= len(full) <= 15 or full.startswith("0"):
        return None
    return "+" + full


def normalise_email(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw.strip().lower()
    return text if _EMAIL.fullmatch(text) else None
