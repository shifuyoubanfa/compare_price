import json
from copy import deepcopy
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase

from collection.discovery import (
    APPLE_COMPARE, APPLE_STORE, AppleStoreIndex, discover_bailian, exact_store_configuration, store_index,
)
from collection.providers import load_provider


class ApplePartTests(TestCase):
    number = "MHFA4CH/A"
    page = APPLE_STORE + "neo/silver-256gb"

    def summary(self):
        return {
            "partNumber": self.number, "productTitle": "13 英寸 MacBook Neo - 银色",
            "productDescription": {
                "productTitle": "银色 MacBook Neo", "subTitle": "A18 Pro 芯片、6 核中央处理器、5 核图形处理器",
                "summaryProductDescSections": [{"descriptionSections": [
                    {"optionGroupType": "memory", "value": "8GB 统一内存"},
                    {"optionGroupType": "storage", "value": "256GB 固态硬盘"},
                    {"optionGroupType": "keyboard", "value": "妙控键盘 (带有锁定键) - 中文 (拼音)"},
                ]}],
            },
        }

    def index(self, numbers):
        products = [{"type": "PRECONFIGURED_BTR", "dimensions": {}, "btrOrFdPartNumber": n} for n in numbers]
        products += [{"type": "CONFIGURABLE", "dimensions": {}, "btrOrFdPartNumber": "MHFB4CH/A"},
                     {"type": "PRECONFIGURED_BTR", "dimensions": {"display-dimensionFinish": "nano_texture"},
                      "btrOrFdPartNumber": "MHFC4CH/A"}]
        html = "<script>window.PRODUCT_SELECTION_BOOTSTRAP = {productSelectionData: " + json.dumps({"products": products}) + "}</script>"
        return store_index(APPLE_STORE + "neo", html, "MacBook Neo, Silver, 256GB", [self.page, "https://example.invalid/"])

    def discover(self, index, summary):
        pages = {APPLE_COMPARE: "MacBook Neo (A18 Pro)", APPLE_STORE + "neo": index}
        with patch("collection.discovery.webpage", side_effect=lambda url: pages.get(url, "")), \
                patch("collection.discovery.read_store_summary", side_effect=summary), \
                patch("collection.discovery.bailian_search", return_value=[]):
            return discover_bailian(load_provider("bailian", api_key="test"))

    def test_china_retail_parts_only_and_complete_neo_configuration(self):
        index = self.index([self.number, self.number, "FHFA4CH/A", "MHFA4LL/A", "Z1234CH/A"])
        self.assertIsInstance(index, AppleStoreIndex)
        self.assertEqual(index.part_numbers, [self.number])
        self.assertEqual(index.links, {self.page})
        result = self.discover(index, lambda url: self.summary())
        variant = result["series"][0]["variants"][0]
        self.assertEqual(variant["attrs"], {"size": "13 英寸", "chip": "A18 Pro", "memory": "8GB", "storage": "256GB"})
        self.assertEqual(variant["apple_part_number"], self.number)
        self.assertEqual(variant["source_url"], self.page)
        self.assertIn("中文 (拼音)", variant["evidence"])
        self.assertIn(self.number, variant["evidence"])
        self.assertEqual(parse_qs(urlsplit(variant["part_number_source_url"]).query)["product"], [self.number])
        self.assertEqual(result["part_number_keywords"], [
            {"keyword": "MacBook Neo " + self.number, "apple_part_number": self.number, "source_url": self.page},
        ])
        self.assertNotIn("MacBook Neo " + self.number, result["search_keywords"])
        self.assertIn("MacBook Neo 13 英寸 A18 Pro 8GB 256GB 银色", result["search_keywords"])

    def test_mismatched_part_keyboard_display_missing_options_or_unlisted_page(self):
        for change in ("part", "keyboard", "display", "memory", "cpu", "link"):
            with self.subTest(change=change):
                summary = self.summary()
                options = summary["productDescription"]["summaryProductDescSections"][0]["descriptionSections"]
                links = {self.page}
                if change == "part":
                    summary["partNumber"] = "MHFB4CH/A"
                elif change == "keyboard":
                    options[-1]["value"] = "妙控键盘 - 美式英语"
                elif change == "display":
                    options.append({"optionGroupType": "display", "value": "纳米纹理显示屏"})
                elif change == "memory":
                    options.pop(0)
                elif change == "cpu":
                    summary["productDescription"]["subTitle"] = "A18 Pro 芯片"
                else:
                    links = set()
                with patch("collection.discovery.read_store_summary", return_value=summary):
                    self.assertIsNone(exact_store_configuration("Neo", self.number, links))

    def test_multiple_parts_for_one_configuration_and_outage_leave_keyword_fallback(self):
        def conflicting(url):
            summary = deepcopy(self.summary())
            summary["partNumber"] = parse_qs(urlsplit(url).query)["product"][0]
            return summary
        def unavailable(url):
            raise HTTPError(url, 503, "Unavailable", {}, BytesIO())
        for lookup in (conflicting, unavailable):
            with self.subTest(lookup=lookup):
                result = self.discover(self.index([self.number, "MHFB4CH/A"]), lookup)
                self.assertEqual(result["part_number_keywords"], [])
                self.assertEqual(result["series"], [])
                self.assertIn("MacBook Neo A18 Pro", result["search_keywords"])
