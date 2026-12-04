import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from collection.discovery import DiscoveryError, catalog_from_candidates, official_url
from pricing.catalog import catalog_keywords
from pricing.models import Mode, Variant


class DiscoveryTests(TestCase):
    url = "https://support.apple.com/zh-cn/example"
    quote = "MacBook Air 13 英寸，M4 芯片，10 核中央处理器，8 核图形处理器，16GB 内存，256GB 存储，天蓝色。"

    def row(self):
        return {"family": "Air", "size": "13 英寸", "chip": "M4", "memory": "16GB", "storage": "256GB",
                "color": "天蓝色", "details": "10 核中央处理器 · 8 核图形处理器",
                "source_url": self.url, "evidence": self.quote}

    def test_low_frequency_search_model_and_apply(self):
        seen = []
        def vendor(path, payload, key):
            seen.append((path, payload))
            if path == "/web_search":
                return {"search_result": [
                    {"link": self.url, "title": "MacBook 技术规格", "content": self.quote},
                    {"link": "https://apple.com.invalid/product", "content": self.quote},
                ]}
            data = json.dumps({"variants": [self.row(), self.row()]}, ensure_ascii=False)
            return {"choices": [{"finish_reason": "stop", "message": {"content": data}}]}
        with TemporaryDirectory() as temp, patch.dict("os.environ", {"ZHIPU_API_KEY": "unit-test"}), \
                patch("collection.discovery.vendor_post", side_effect=vendor), \
                patch("collection.discovery.webpage", return_value=self.quote) as page:
            output = Path(temp) / "out.json"
            call_command("discover_catalog", "--output", str(output), "--apply", stdout=StringIO())
            original = json.loads(output.read_text())
            call_command("import_catalog", str(output), stdout=StringIO())
            self.assertEqual(len(original["sources"]), 1)
            self.assertEqual(Variant.objects.filter(mode=Mode.LIVE).count(), 1)
            self.assertIn("256GB", catalog_keywords()[0])
            self.assertEqual(page.call_count, 1)
            self.assertEqual([p for p, _ in seen], ["/web_search", "/web_search", "/chat/completions"])
            self.assertEqual(seen[0][1]["search_engine"], "search_std")

    def test_invented_configuration_and_quotes_are_rejected(self):
        sources = [{"title": "规格", "url": self.url, "text": self.quote}]
        for overrides in ({"evidence": "编造了不存在的网页原文"}, {"storage": "1TB"}, {"chip": "M5 Pro"},
                          {"family": "Pro"}, {"color": "银色"}, {"details": "10 核中央处理器 · 10 核图形处理器"}):
            with self.subTest(overrides=overrides), self.assertRaises(DiscoveryError):
                catalog_from_candidates([{**self.row(), **overrides}], sources)

    def test_official_search_terms_remain_usable_without_inventing_skus(self):
        sources = [{"title": "MacBook Air", "url": self.url, "text": self.quote}]
        sample = {"source_url": self.url, "terms": ["MacBook Air", "M4", "16GB"]}
        plan = catalog_from_candidates([], sources, [sample, {**sample, "terms": ["MacBook Air", "8TB"]}])
        self.assertEqual(plan["series"], [])
        self.assertEqual(plan["search_keywords"], ["MacBook Air M4 16GB"])

    def test_sources_and_missing_key(self):
        self.assertTrue(official_url("https://www.apple.com.cn/macbook-air/"))
        for url in ("http://apple.com/", "https://apple.com.attacker.org", "https://apple.com@other.org", None):
            self.assertFalse(official_url(url))
        with patch.dict("os.environ", {"ZHIPU_API_KEY": ""}), self.assertRaises(CommandError):
            call_command("discover_catalog", stdout=StringIO())
