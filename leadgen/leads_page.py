"""Publish the leads as one encrypted, phone-friendly web page on Netlify.

There is no server or database behind the page: every lead is inside it,
encrypted with LEADS_PAGE_PASSWORD, and it is rebuilt after each scrape.
Status and notes set on the phone stay on the phone. See DECISIONS.md.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from dotenv import load_dotenv

from leadgen.config_loader import load_config
from leadgen.messaging import (
    build_call_number,
    build_message,
    load_labels,
    load_templates,
    whatsapp_number,
)
from leadgen.storage import DEFAULT_DB_PATH, init_db

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = REPO_ROOT / "config"
TEMPLATES_PATH = CONFIG_DIR / "message_templates.yaml"
PAGE_TEMPLATE = Path(__file__).resolve().parent / "web" / "leads_page.html"
LAST_PUBLISHED = DEFAULT_DB_PATH.parent / "leads_page_published.txt"

NETLIFY_API = "https://api.netlify.com/api/v1"
MIN_PASSWORD_LENGTH = 12
PBKDF2_ITERATIONS = 600_000


class LeadsPageError(RuntimeError):
    """Something the user can fix stopped the page from being published."""


def _zones() -> Dict[tuple, str]:
    """{(category, sub_area): zone} from the per-zone configs."""
    zones: Dict[tuple, str] = {}
    for path in sorted(CONFIG_DIR.glob("sources*.yaml")):
        try:
            config = load_config(path)
        except SystemExit:
            continue
        if config.zone:
            for sub_area in config.sub_areas:
                zones[(config.category, sub_area)] = config.zone
    return zones


def collect_leads(db_path: str | Path = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    """Only the fields the page shows, no-website leads first."""
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT * FROM leads
            ORDER BY COALESCE(website, '') != '', rating_count DESC, place_id
            """
        ).fetchall()
    finally:
        conn.close()

    templates = load_templates(TEMPLATES_PATH) if TEMPLATES_PATH.exists() else {}
    labels = load_labels(TEMPLATES_PATH) if TEMPLATES_PATH.exists() else {}
    zones = _zones()
    leads = []
    for row in map(dict, rows):
        wa = whatsapp_number(row)
        leads.append(
            {
                "id": row["place_id"],
                "name": row["name"] or "Unnamed",
                "phone": row["phone"] or row["enrichment_phone"] or "",
                "tel": build_call_number(row) or "",
                "wa": wa or "",
                "message": build_message(row, templates, labels) if wa else "",
                "category": row["category"] or "other",
                "area": row["sub_area"] or "",
                "zone": zones.get((row["category"], row["sub_area"]), ""),
                "address": row["address"] or "",
                "website": row["website"] or "",
                "rating": row["rating"] or 0,
                "reviews": row["rating_count"] or 0,
                "status": row["status"] or "new",
                "note": row["notes"] or "",
                "follow_up": (row["follow_up_date"] or "")[:10],
            }
        )
    return leads


def encrypt(plaintext: bytes, password: str, site_id: str) -> Dict[str, Any]:
    # The salt is fixed per site so a phone that is already unlocked can open
    # the next version of the page. The IV is new every time.
    salt = hashlib.sha256(f"leads-page:{site_id}".encode()).digest()[:16]
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS, 32)
    iv = os.urandom(12)
    data = AESGCM(key).encrypt(iv, gzip.compress(plaintext, mtime=0), None)
    b64 = lambda raw: base64.b64encode(raw).decode("ascii")  # noqa: E731
    return {"salt": b64(salt), "iterations": PBKDF2_ITERATIONS, "iv": b64(iv), "data": b64(data)}


def build_files(plaintext: bytes, password: str, site_id: str) -> Dict[str, bytes]:
    """{served path: content} for the whole site."""
    template = PAGE_TEMPLATE.read_text(encoding="utf-8")
    script = re.search(r"<script>(.*?)</script>", template, flags=re.S).group(1)
    script_hash = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
    html = template.replace("__PAYLOAD__", json.dumps(encrypt(plaintext, password, site_id)))
    headers = (
        "/*\n"
        f"  Content-Security-Policy: default-src 'none'; script-src 'sha256-{script_hash}'; "
        "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\n"
        "  X-Robots-Tag: noindex, nofollow\n"
        "  Referrer-Policy: no-referrer\n"
        "  X-Content-Type-Options: nosniff\n"
        "  Cache-Control: no-cache\n"
    )
    return {"/index.html": html.encode("utf-8"), "/_headers": headers.encode("utf-8")}


def _netlify(method: str, path: str, token: str, **kwargs: Any) -> Dict[str, Any]:
    try:
        response = requests.request(
            method,
            f"{NETLIFY_API}{path}",
            headers={"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})},
            timeout=60,
            **kwargs,
        )
    except requests.RequestException as exc:
        raise LeadsPageError(f"could not reach Netlify ({type(exc).__name__})") from exc
    if response.status_code == 401:
        raise LeadsPageError("Netlify did not accept NETLIFY_AUTH_TOKEN")
    if not response.ok:
        raise LeadsPageError(f"Netlify returned {response.status_code}")
    return response.json()


def deploy(files: Dict[str, bytes], site_id: str, token: str) -> None:
    digests = {path: hashlib.sha1(body).hexdigest() for path, body in files.items()}
    result = _netlify("POST", f"/sites/{site_id}/deploys", token, json={"files": digests})
    for path, body in files.items():
        if digests[path] in result.get("required", []):
            _netlify(
                "PUT",
                f"/deploys/{result['id']}/files{path}",
                token,
                data=body,
                headers={"Content-Type": "application/octet-stream"},
            )
    for _ in range(30):
        state = _netlify("GET", f"/deploys/{result['id']}", token)
        if state.get("state") == "ready":
            return
        if state.get("state") == "error":
            raise LeadsPageError(f"Netlify could not publish it: {state.get('error_message')}")
        time.sleep(2)
    raise LeadsPageError("Netlify is taking too long; check the site in a few minutes")


def publish(force: bool = False) -> str:
    """Build and upload the page if the leads changed. Returns a message to print."""
    load_dotenv(REPO_ROOT / ".env")
    names = ("LEADS_PAGE_SITE_ID", "LEADS_PAGE_PASSWORD", "NETLIFY_AUTH_TOKEN")
    site_id, password, token = (os.environ.get(name, "").strip() for name in names)
    missing = [name for name, value in zip(names, (site_id, password, token)) if not value]
    if missing:
        raise LeadsPageError(f"add {' and '.join(missing)} to .env")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise LeadsPageError(f"LEADS_PAGE_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters")

    leads = collect_leads()
    plaintext = json.dumps({"leads": leads}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # Keyed with the password so the saved fingerprint also notices a password change.
    fingerprint = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), hashlib.sha256(
            plaintext + PAGE_TEMPLATE.read_bytes() + site_id.encode()
        ).digest(), PBKDF2_ITERATIONS
    ).hex()
    url = os.environ.get("LEADS_PAGE_URL", "")
    if not force and LAST_PUBLISHED.exists() and LAST_PUBLISHED.read_text().strip() == fingerprint:
        return f"Leads page is already up to date: {url}"
    deploy(build_files(plaintext, password, site_id), site_id, token)
    LAST_PUBLISHED.write_text(fingerprint)
    return f"Leads page updated with {len(leads)} leads: {url}"


def publish_after_run() -> Iterator[str]:
    """For the end of a scrape: never lets a publishing problem fail the run."""
    try:
        yield publish()
    except Exception as exc:  # noqa: BLE001 - the leads are already saved locally
        reason = str(exc) if isinstance(exc, LeadsPageError) else type(exc).__name__
        yield f"Leads page not updated: {reason}. Leads are saved; run `python main.py publish` to retry."
