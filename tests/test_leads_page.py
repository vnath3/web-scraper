"""Tests for leadgen/leads_page.py. Never touches the network or the real database."""

import base64
import gzip
import hashlib
import json
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from leadgen import leads_page, storage
from leadgen.messaging import build_call_number

PASSWORD = "correct horse battery"


def decrypt(html: bytes, password: str) -> dict:
    payload = json.loads(re.search(rb'id="payload">(.*?)</script>', html, re.S).group(1))
    raw = {k: base64.b64decode(payload[k]) for k in ("salt", "iv", "data")}
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), raw["salt"], payload["iterations"], 32)
    return json.loads(gzip.decompress(AESGCM(key).decrypt(raw["iv"], raw["data"], None)))


class PageTests(unittest.TestCase):
    def test_leads_are_only_readable_with_the_password(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "leads.db"
            storage.insert_lead({"place_id": "p1", "name": "Glow </script>", "phone": "090000 00001", "category": "bakery"}, db)
            leads = leads_page.collect_leads(db)
        html = leads_page.build_files(json.dumps({"leads": leads}).encode(), PASSWORD, "site")["/index.html"]
        for secret in (b"Glow", b"90000 00001", b"9000000001", b"bakery", PASSWORD.encode()):
            self.assertNotIn(secret, html)
        lead = decrypt(html, PASSWORD)["leads"][0]
        self.assertEqual((lead["tel"], lead["wa"]), ("+919000000001", "919000000001"))
        with self.assertRaises(InvalidTag):
            decrypt(html, "wrong password")

    def test_headers_allow_only_the_page_script(self):
        files = leads_page.build_files(b"{}", PASSWORD, "site")
        script = re.search(rb"<script>(.*?)</script>", files["/index.html"], re.S).group(1)
        digest = base64.b64encode(hashlib.sha256(script).digest())
        self.assertIn(b"script-src 'sha256-" + digest + b"'", files["/_headers"])


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"LEADS_PAGE_SITE_ID": "site", "LEADS_PAGE_PASSWORD": PASSWORD, "NETLIFY_AUTH_TOKEN": "t"}
        self.leads = [{"id": "a"}]
        for patcher in (
            patch.object(leads_page, "LAST_PUBLISHED", Path(tmp.name) / "last.txt"),
            patch.object(leads_page, "load_dotenv"),
            patch.object(leads_page, "collect_leads", side_effect=lambda: list(self.leads)),
            patch.dict(os.environ, self.env),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_uploads_only_when_something_changed(self):
        with patch.object(leads_page, "deploy") as deploy:
            self.assertIn("updated with 1 leads", leads_page.publish())
            self.assertIn("already up to date", leads_page.publish())
            self.leads.append({"id": "b"})
            leads_page.publish()
            os.environ["LEADS_PAGE_PASSWORD"] = "another long password"
            leads_page.publish()
            leads_page.publish(force=True)
        self.assertEqual(deploy.call_count, 4)

    def test_failed_upload_is_retried_and_does_not_break_a_run(self):
        with patch.object(leads_page, "deploy", side_effect=leads_page.LeadsPageError("no internet")):
            self.assertIn("not updated: no internet", list(leads_page.publish_after_run())[0])
        with patch.object(leads_page, "deploy") as deploy:
            leads_page.publish()
        deploy.assert_called_once()

    def test_refuses_missing_or_short_password(self):
        for password in ("", "short"):
            os.environ["LEADS_PAGE_PASSWORD"] = password
            with patch.object(leads_page, "deploy") as deploy, self.assertRaises(leads_page.LeadsPageError):
                leads_page.publish()
            deploy.assert_not_called()


class CallNumberTests(unittest.TestCase):
    def test_formats(self):
        cases = {
            "090000 00001": "+919000000001",
            "+91 90000-00001": "+919000000001",
            "0240 233 1234": "+912402331234",
            "1800 123 4567": "18001234567",
            None: None,
            float("nan"): None,
        }
        for phone, expected in cases.items():
            self.assertEqual(build_call_number({"phone": phone}), expected)


if __name__ == "__main__":
    unittest.main()
