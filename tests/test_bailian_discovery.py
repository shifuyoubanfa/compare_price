import json
from dataclasses import replace
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from django.core.management import call_command
from django.test import TestCase

from collection.discovery import APPLE_COMPARE, DiscoveryError, bailian_search, discover_bailian
from collection.providers import load_provider
from pricing.models import Mode, Variant


class BailianDiscoveryTests(TestCase):
    comparison = (
        "MacBook Neo (A18 Pro) MacBook Air 13 英寸 (M5) MacBook Air 15 英寸 (M5) "
        "MacBook Pro 14 英寸 (M6) MacBook Pro 16 英寸 (M5 Pro 或 M5 Max)"
    )
    air_row = "MacBook Air, 13-inch, M5 Chip, 10-core CPU, 8-core GPU, Sky Blue, 16GB memory, 512GB storage"
    pro_row = ("MacBook Pro, 16-inch, M5\xa0Pro Chip, 18-core CPU, 20-core GPU, Space Black, "
               "Standard display, 24GB memory, 1TB storage")
    support = "https://support.apple.com/zh-cn/108052"
    air_shop = "https://www.apple.com.cn/shop/buy-mac/macbook-air"
    pro_shop = "https://www.apple.com.cn/shop/buy-mac/macbook-pro"

    def setUp(self):
        self.provider = load_provider("bailian", api_key="test")

    def apple(self, url):
        return {
            APPLE_COMPARE: self.comparison,
            self.air_shop: self.air_row + " " + self.air_row,
            self.pro_shop: self.pro_row + " " + self.pro_row.replace("Standard display", "Nano-texture display"),
            self.support: "识别 MacBook Pro 机型 MacBook Pro（14 英寸，M5 Pro 或 M5 Max）",
        }.get(url, "")

    def test_native_search_uses_official_source_results(self):
        row = {"title": "Apple 支持", "url": self.support}
        response = {"output": {"search_info": {"search_results": [row]}, "text": "不要使用正文中的链接"}}
        for model, service in (("qwen3.8-flash", "multimodal-generation"), ("qwen-flash", "text-generation")):
            with self.subTest(model=model), \
                    patch("collection.providers.urlopen", return_value=BytesIO(json.dumps(response).encode())) as post:
                self.assertEqual(bailian_search(replace(self.provider, text_model=model)), [row])
            req = post.call_args.args[0]
            self.assertEqual(req.full_url, self.provider.native_base_url + f"/services/aigc/{service}/generation")
            payload = json.loads(req.data)
            self.assertTrue(payload["parameters"]["enable_search"])
            options = payload["parameters"]["search_options"]
            self.assertTrue(options["forced_search"])
            self.assertTrue(options["enable_source"])
            self.assertEqual(options["search_strategy"], "turbo")

    def test_quota_diagnosis_omits_upstream_detail(self):
        raw = json.dumps({"code": "insufficient_quota", "message": "upstream private data"}).encode()
        exc = HTTPError("https://dashscope.aliyuncs.com", 403, "Forbidden", {}, BytesIO(raw))
        with patch("collection.providers.urlopen", side_effect=exc), self.assertRaises(DiscoveryError) as error:
            bailian_search(self.provider)
        self.assertIn("insufficient_quota", str(error.exception))
        self.assertNotIn("upstream private data", str(error.exception))

    def test_cites_fetched_pages_and_spreads_limited_plan_across_families(self):
        fake_url = "https://support.apple.com.example/test"
        hits = [{"url": fake_url}, {"url": self.support}, {"url": self.support}]
        with patch("collection.discovery.bailian_search", return_value=hits), \
                patch("collection.discovery.webpage", side_effect=self.apple) as fetch:
            result = discover_bailian(self.provider, per_search=2, max_variants=6)
        fetched = [call.args[0] for call in fetch.call_args_list]
        self.assertNotIn(fake_url, fetched)
        self.assertEqual(fetched.count(self.support), 1)
        self.assertCountEqual(result["discovery"]["source_methods"], ["apple_direct", "bailian_search"])
        self.assertEqual(result["discovery"]["search_error"], "")
        self.assertEqual(result["discovered_series"], ["Neo", "Air", "Pro"])
        self.assertEqual(len(result["search_keywords"]), 6)
        self.assertEqual(result["search_keywords"][:3],
                         ["MacBook Air 13 英寸 M5 16GB 512GB 天蓝色",
                          "MacBook Pro 16 英寸 M5 Pro 24GB 1TB 深空黑色", "MacBook Neo A18 Pro"])
        self.assertEqual(set(result["keyword_sources"]), set(result["search_keywords"]))
        variants = [v for series in result["series"] for v in series["variants"]]
        self.assertEqual({v["evidence"] for v in variants}, {self.air_row, self.pro_row})
        self.assertEqual(len(variants), 2)
        self.assertEqual(variants[0]["color"], "天蓝色")
        self.assertEqual(variants[1]["attrs"]["chip"], "M5 Pro")
        self.assertIn(variants[0]["keywords"][0], result["search_keywords"])

    def test_full_plan_uses_35_complete_configurations_and_one_uncovered_family(self):
        def shop_rows(url):
            if url not in {self.air_shop, self.pro_shop}:
                return self.apple(url)
            template = self.air_row if url == self.air_shop else self.pro_row
            original_color = "Sky Blue" if url == self.air_shop else "Space Black"
            original_memory = "16GB memory" if url == self.air_shop else "24GB memory"
            original_storage = "512GB storage" if url == self.air_shop else "1TB storage"
            return " ".join(template.replace(original_color, color).replace(original_memory, memory + " memory")
                            .replace(original_storage, storage + " storage")
                            for color in (original_color, "Silver") for memory in ("16GB", "24GB", "32GB", "64GB")
                            for storage in ("512GB", "1TB", "2TB"))
        with patch("collection.discovery.bailian_search", return_value=[]), \
                patch("collection.discovery.webpage", side_effect=shop_rows):
            result = discover_bailian(self.provider, max_variants=36)
        words = result["search_keywords"]
        complete = {v["keywords"][0]: v["source_url"] for s in result["series"] for v in s["variants"]}
        self.assertEqual(len(complete), 36)
        self.assertEqual(len(words), 36)
        self.assertEqual([w for w in words if w not in complete], ["MacBook Neo A18 Pro"])
        self.assertEqual([w.split()[1] for w in words if w in complete], ["Air", "Pro"] * 17 + ["Air"])
        self.assertEqual(result["keyword_sources"], {w: complete.get(w, APPLE_COMPARE) for w in words})

    def test_unreadable_hits_fall_back_and_explicitly_report_apple_direct(self):
        hits = [{"url": "https://www.apple.com/legal/", "title": "MacBook Neo 128GB 8TB"}]
        with patch("collection.discovery.bailian_search", return_value=hits), \
                patch("collection.discovery.webpage", side_effect=self.apple):
            result = discover_bailian(self.provider, per_search=1, max_variants=1)
        self.assertEqual(result["discovery"]["source_methods"], ["apple_direct"])
        self.assertTrue(result["discovery"]["search_error"])
        self.assertEqual(result["search_keywords"], ["MacBook Air 13 英寸 M5 16GB 512GB 天蓝色"])

    def test_command_applies_exact_rows_and_discloses_disabled_search(self):
        with TemporaryDirectory() as temp, \
                patch.dict("os.environ", {"PRICE_AI_PROVIDER": "bailian", "DASHSCOPE_API_KEY": "test"}), \
                patch("collection.discovery.bailian_search", side_effect=DiscoveryError("百炼联网搜索 HTTP 403")), \
                patch("collection.discovery.webpage", side_effect=self.apple):
            output = Path(temp) / "catalog.json"
            errors = StringIO()
            call_command("discover_catalog", "--apply", "--output", str(output), stdout=StringIO(), stderr=errors)
            self.assertIn("403", errors.getvalue())
            result = json.loads(output.read_text())
            self.assertEqual(result["discovery"]["source_methods"], ["apple_direct"])
            self.assertEqual(Variant.objects.filter(mode=Mode.LIVE).count(), 2)

    def test_no_readable_official_evidence_fails_closed(self):
        with patch("collection.discovery.bailian_search", return_value=[]), \
                patch("collection.discovery.webpage", return_value="Apple Store MacBook"), \
                self.assertRaises(DiscoveryError):
            discover_bailian(self.provider)
