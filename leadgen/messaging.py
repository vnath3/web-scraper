"""wa.me click-to-chat link generation for lead outreach.

No automation and no WhatsApp API involved: this only builds a
`https://wa.me/{phone}?text={message}` URL. Opening it launches WhatsApp
(app or web) with the message pre-filled in the compose box — the user
still has to review and press send themselves. See DECISIONS.md for why
this was chosen over WhatsApp Web automation or the Business API.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

import yaml

DEFAULT_SEGMENT_TAG = "general_outreach"
DEFAULT_NICHE = "business"


def load_templates(path: str | Path) -> Dict[str, str]:
    """Read config/message_templates.yaml into a {segment_tag: template} dict."""
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {str(key): str(value) for key, value in data.items()}


def _normalize_phone_for_whatsapp(phone: Optional[str]) -> Optional[str]:
    """Digits-only, international-format phone for a wa.me URL, or None if unusable."""
    if _is_missing(phone):
        return None
    digits = re.sub(r"\D", "", str(phone))
    if not digits:
        return None
    if digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) == 10:
        digits = "91" + digits
    if len(digits) < 10:
        return None
    return digits


def _is_missing(value: Any) -> bool:
    """True for None, blank strings, and pandas/NaN floats (NaN is truthy in Python)."""
    if value is None:
        return True
    if isinstance(value, float) and value != value:  # NaN != NaN
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _resolve_niche(lead: Dict[str, Any]) -> str:
    niche = lead.get("niche_tag")
    if _is_missing(niche) or str(niche).strip().lower() == "unspecified":
        niche = lead.get("category")
    if _is_missing(niche):
        return DEFAULT_NICHE
    return str(niche).strip()


def build_message(lead: Dict[str, Any], templates: Dict[str, str]) -> str:
    """Merge the segment_tag's template with this lead's name/niche.

    Falls back to the general_outreach template if segment_tag is missing
    or unknown, and drops the name cleanly (no "Namaste None") if the lead
    has no name on file.
    """
    segment_tag = lead.get("segment_tag")
    template = templates.get(segment_tag) if segment_tag else None
    if template is None:
        template = templates.get(DEFAULT_SEGMENT_TAG, "")

    name = lead.get("name")
    name = "" if _is_missing(name) else str(name).strip()
    niche = _resolve_niche(lead)

    message = template.format(name=name, niche=niche)
    if not name:
        # Cleans the "Namaste ," artifact left by an empty {name}.
        message = re.sub(r"[ \t]+,", ",", message)
    message = re.sub(r"[ \t]+", " ", message).strip()
    return message


def build_whatsapp_url(lead: Dict[str, Any], templates: Dict[str, str]) -> Optional[str]:
    """Return a https://wa.me/{phone}?text={message} URL, or None with no usable phone."""
    phone = _normalize_phone_for_whatsapp(lead.get("phone"))
    if not phone:
        return None
    message = build_message(lead, templates)
    return f"https://wa.me/{phone}?text={quote(message, safe='')}"
