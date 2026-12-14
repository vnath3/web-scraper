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

import yaml

from leadgen.outreach import normalize_indian_mobile, whatsapp_url

DEFAULT_SEGMENT_TAG = "general_outreach"
DEFAULT_NICHE = "business"
LABELS_KEY = "business_labels"


def load_templates(path: str | Path) -> Dict[str, str]:
    """Read config/message_templates.yaml into a {segment_tag: template} dict."""
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {str(key): str(value) for key, value in data.items() if key != LABELS_KEY}


def load_labels(path: str | Path) -> Dict[str, str]:
    """Read the business_labels block: {niche_tag or category, lowercased: label}."""
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {str(k).strip().lower(): str(v) for k, v in (data.get(LABELS_KEY) or {}).items()}


def _is_missing(value: Any) -> bool:
    """True for None, blank strings, and pandas/NaN floats (NaN is truthy in Python)."""
    if value is None:
        return True
    if isinstance(value, float) and value != value:  # NaN != NaN
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _resolve_niche(lead: Dict[str, Any], labels: Dict[str, str]) -> str:
    """Readable business type: niche_tag's label, else category's label, else category.

    niche_tag is an internal key, so it is never shown as-is.
    """
    for field in ("niche_tag", "category"):
        value = lead.get(field)
        if not _is_missing(value):
            label = labels.get(str(value).strip().lower())
            if label:
                return label
    category = lead.get("category")
    return DEFAULT_NICHE if _is_missing(category) else str(category).strip()


def _with_article(noun: str) -> str:
    return f"{'an' if noun[:1].lower() in 'aeiou' else 'a'} {noun}"


def build_message(
    lead: Dict[str, Any], templates: Dict[str, str], labels: Optional[Dict[str, str]] = None
) -> str:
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
    niche = _resolve_niche(lead, labels or {})

    message = template.format(name=name, niche=niche, a_niche=_with_article(niche))
    if not name:
        # Cleans the "Namaste ," artifact left by an empty {name}.
        message = re.sub(r"[ \t]+,", ",", message)
    message = re.sub(r"[ \t]+", " ", message).strip()
    return message


def whatsapp_number(lead: Dict[str, Any]) -> Optional[str]:
    """The lead's mobile as 91XXXXXXXXXX, or None if it only has a landline."""
    return normalize_indian_mobile(str(lead.get("phone") or "")) or normalize_indian_mobile(
        str(lead.get("enrichment_phone") or "")
    )


def build_call_number(lead: Dict[str, Any]) -> Optional[str]:
    """Number for a tel: link, or None. Unlike WhatsApp, landlines are fine."""
    for field in ("phone", "enrichment_phone"):
        if _is_missing(lead.get(field)):
            continue
        listed = re.sub(r"\D", "", str(lead[field]))
        digits = listed.lstrip("0")
        if len(digits) == 10:
            return f"+91{digits}"
        if len(digits) == 12 and digits.startswith("91"):
            return f"+{digits}"
        if digits:  # short or toll-free numbers: dial as listed
            return listed
    return None


def build_whatsapp_url(
    lead: Dict[str, Any], templates: Dict[str, str], labels: Optional[Dict[str, str]] = None
) -> Optional[str]:
    """Return a https://wa.me/{phone}?text={message} URL, or None with no mobile number."""
    phone = whatsapp_number(lead)
    if not phone:
        return None
    return whatsapp_url(phone, build_message(lead, templates, labels))
