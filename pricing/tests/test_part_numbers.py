from copy import deepcopy
from urllib.parse import urlencode

from django.test import TestCase, override_settings
from django.utils import timezone

from pricing.catalog import import_directory
from pricing.models import Listing, Mode, Observation, Variant
from pricing.services import _quote_variant, ingest_observation


@override_settings(PRICE_DATA_MODE="live")
class ApplePartNumberTests(TestCase):
    part = "MDH74CH/A"
    url = ("https://www.apple.com.cn/shop/buy-mac/macbook-air/"
           "13-inch-silver-m5-chip-10-core-cpu-8-core-gpu-16gb-memory-512gb-storage")
    machine = {"id": "silver-air", "attrs": {"chip": "M5", "size": "13 英寸", "memory": "16GB", "storage": "512GB"},
               "details": "10 核中央处理器 · 8 核图形处理器", "color": "银色", "apple_part_number": part,
               "source_url": url}

    @classmethod
    def import_machine(cls, variant):
        return import_directory({"series": [{"id": "air", "name": "MacBook Air", "variants": [variant]}]}, Mode.LIVE)

    @classmethod
    def setUpTestData(cls):
        cls.import_machine(cls.machine)

    def card(self, extra="", *, part=None):
        title = f"Apple MacBook Air {self.part if part is None else part} {extra}".strip()
        return {"title": title, "evidence_text": f"甲店 {title} 全新现货 售价 ¥6199", "attrs": {},
                "series": "air", "color": None, "details": None, "shop": "甲店", "price_kind": "exact",
                "price_fen": 619900, "price_text": "售价 ¥6199", "ambiguous": False, "available": True,
                "platform": "jd", "listing_id": "180", "url": "https://item.jd.com/180.html"}

    def test_sparse_visible_card_links_to_official_sku_without_backfilling_observation(self):
        card = self.card()
        result = ingest_observation(card, observed_at=timezone.now(), run_id="parts", evidence_path="1.png")
        self.assertEqual(result, "published")
        self.assertEqual(Observation.objects.get().record, card)
        offer, = self.client.get("/api/variants/silver-air/offers").json()["items"]
        dest = self.client.get(f"/api/offers/{offer['id']}/destination", {"version": offer["version"]}).json()
        self.assertEqual(dest["variant"]["id"], "silver-air")
        self.assertEqual(dest["url"], card["url"])
        self.assertEqual(Listing.objects.get().variant.apple_part_source_url, self.url)

    def test_consistent_optional_specs_still_resolve(self):
        card = self.card("M5 芯片 13.6英寸 16GB内存 512GB固态硬盘 银色 10核CPU · 8核GPU")
        card.update(attrs={"size": "13英寸", "chip": "M5", "memory": "16G", "storage": "512GB"},
                    color="银色", details="10核CPU · 8核GPU")
        self.assertEqual(_quote_variant(card)[0].key, "silver-air")

    def test_reject_missing_ambiguous_or_foreign_references_and_unverified_fields(self):
        base = self.card()
        cases = [self.card(part=token) for token in ("A1234", "MDH74", "MDH74CH", "MDH74LL/A",
                                                    "FDH74CH/A", "MDH76CH/A", "")]
        cases += [self.card(suffix) for suffix in (
            "MDH76CH/A", "MDH76", "A1234", "M6", "MacBook Pro", "午夜色", "银色/午夜色",
            "24GB内存", "1TB存储", "16/24G", "15英寸", "10核CPU · 10核GPU", "8/10核GPU",
            "512GB内存 16GB硬盘", "两种规格", "键盘膜", "样机", "二手", "已激活", "翻新", "非全新",
            "券后", "会员优惠", "补贴", "售价 ¥5999 起", "美式键盘", "纳米纹理显示屏")]
        cases += [dict(base, **patch) for patch in (
            {"title": "Apple MacBook Air"}, {"evidence_text": base["evidence_text"].replace(self.part, "")},
            {"title": "MDH74CH/A"}, {"evidence_text": base["evidence_text"].replace("全新现货", "现货")},
            {"evidence_text": base["evidence_text"] + " 拆封机"}, {"attrs": {"memory": "16GB"}},
            {"attrs": {"chip": "M4"}}, {"color": "银色"}, {"details": "8核GPU"}, {"shop": "乙店"},
            {"price_kind": "conditional"}, {"price_fen": 111}, {"ambiguous": True}, {"available": False})]
        for candidate in cases:
            with self.subTest(candidate=candidate):
                candidate["keyword"] = f"全新 MacBook Air {self.part} 13英寸 M5 16GB 512GB 银色"
                self.assertIsNone(_quote_variant(candidate)[0])

    def test_reimport_preserves_provenance_and_conflicts_roll_back(self):
        old = deepcopy(self.machine)
        old.pop("apple_part_number")
        old.pop("source_url")
        self.import_machine(old)
        self.import_machine(dict(self.machine, id="discovered-alias"))
        v = Variant.objects.get()
        self.assertEqual((v.key, v.apple_part_number, v.apple_part_source_url), ("silver-air", self.part, self.url))
        for changes in [
            {"apple_part_number": "A1234"}, {"apple_part_number": "MDH74"}, {"apple_part_number": "MDH76CH/A"},
            {"source_url": self.url.replace("www.apple.com.cn", "www.apple.com.cn.other.invalid")},
            {"source_url": self.url.replace("silver", "midnight")}, {"source_url": self.url.replace("16gb", "24gb")},
            {"source_url": self.url.replace("macbook-air", "macbook-pro")}, {"source_url": self.url + "?next=other"},
            {"id": "other-air", "color": "午夜色", "source_url": self.url.replace("silver", "midnight")},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.import_machine(dict(self.machine, **changes))
        self.assertEqual(Variant.objects.count(), 1)
        self.assertEqual(Variant.objects.get().apple_part_number, self.part)

    def test_neo_summary_must_belong_to_same_official_part(self):
        part = "MHFA4CH/A"
        page = "https://www.apple.com.cn/shop/buy-mac/macbook-neo/silver-256gb"
        summary = "https://www.apple.com.cn/shop/updateSummary?" + urlencode({
            "fae": "true", "node": "home/shop_mac/family/macbook_neo", "step": "select", "product": part})
        machine = {"id": "silver-neo", "attrs": {"chip": "A18 Pro", "size": "13 英寸", "memory": "8GB", "storage": "256GB"},
                   "details": "6 核中央处理器 · 5 核图形处理器", "color": "银色", "source_url": page,
                   "apple_part_number": part, "part_number_source_url": summary,
                   "evidence": ("13 英寸 MacBook Neo - 银色\n银色 MacBook Neo\n"
                                "A18 Pro 芯片、6 核中央处理器、5 核图形处理器、16 核神经网络引擎\n"
                                "8GB 统一内存\n256GB 固态硬盘\n妙控键盘 (带有锁定键) - 中文 (拼音)\n" + part)}
        data = {"series": [{"id": "neo", "name": "MacBook Neo", "variants": [machine]}]}
        import_directory(data, Mode.LIVE)
        variant = Variant.objects.get(key="silver-neo")
        self.assertEqual(variant.apple_part_summary_url, summary)
        self.assertEqual(variant.apple_part_evidence, machine["evidence"])
        for change in [{"part_number_source_url": summary.replace("MHFA4", "MHFA5")},
                       {"evidence": machine["evidence"].replace("A18 Pro", "A19")},
                       {"part_number_source_url": ""}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                bad = deepcopy(data)
                bad["series"][0]["variants"][0].update(change)
                import_directory(bad, Mode.LIVE)
