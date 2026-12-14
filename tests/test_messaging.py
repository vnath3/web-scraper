"""Tests for leadgen/messaging.py. Uses made-up categories on purpose."""

import unittest
from pathlib import Path

from leadgen.messaging import build_message, build_whatsapp_url, load_labels, load_templates

CONFIG = Path(__file__).resolve().parent.parent / "config" / "message_templates.yaml"
TEMPLATES = {"general_outreach": "Hi {name}, your {niche}. Sample for {a_niche}."}
LABELS = {"bread_shop": "artisan bakery", "bakery": "cake shop"}


def lead(**kw):
    return {"name": "Glow", "phone": "094052 06776", "category": "Bakery", "segment_tag": "general_outreach", **kw}


class MessageTests(unittest.TestCase):
    def test_niche_label_and_article(self):
        self.assertEqual(
            build_message(lead(niche_tag="bread_shop"), TEMPLATES, LABELS),
            "Hi Glow, your artisan bakery. Sample for an artisan bakery.",
        )

    def test_unlabelled_niche_uses_category(self):
        for niche in ("pie_maker", "unspecified", None, float("nan")):
            self.assertIn("your cake shop.", build_message(lead(niche_tag=niche), TEMPLATES, LABELS))
        self.assertIn("your Bakery.", build_message(lead(niche_tag="pie_maker"), TEMPLATES, {}))

    def test_shipped_templates_render(self):
        templates, labels = load_templates(CONFIG), load_labels(CONFIG)
        self.assertNotIn("business_labels", templates)
        for tag in templates:
            for niche in labels:
                text = build_message(lead(segment_tag=tag, niche_tag=niche), templates, labels)
                self.assertNotRegex(text, r"[{}_]")


class LinkTests(unittest.TestCase):
    def test_mobile_only(self):
        self.assertTrue(build_whatsapp_url(lead(), TEMPLATES).startswith("https://wa.me/919405206776?text="))
        for phone in ("0240 233 1234", "", None, float("nan")):
            self.assertIsNone(build_whatsapp_url(lead(phone=phone), TEMPLATES))

    def test_landline_falls_back_to_enriched_mobile(self):
        url = build_whatsapp_url(lead(phone="0240 233 1234", enrichment_phone="9405206776"), TEMPLATES)
        self.assertTrue(url.startswith("https://wa.me/919405206776?"))


if __name__ == "__main__":
    unittest.main()
