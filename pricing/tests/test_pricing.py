from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import json

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from pricing.catalog import import_directory
from pricing.models import Listing, Mode, Observation, Series, Variant
from pricing.services import catalog_keywords, ingest_observation


@override_settings(PRICE_DATA_MODE="live", OFFER_TTL_HOURS=24)
class PricingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.data = json.loads((Path(settings.BASE_DIR) / "data/starter_catalog.json").read_text())
        import_directory(cls.data, Mode.LIVE)

    def setUp(self):
        self.t = timezone.now() - timedelta(minutes=1)
        self.card = {
            "platform": "jd", "listing_id": "12345678", "url": "https://item.jd.com/12345678.html",
            "shop": "甲店", "title": "Apple MacBook Air 13 英寸 M4",
            "series": "air", "color": "天蓝色",
            "attrs": {"size": "13 英寸", "chip": "M4", "memory": "16GB", "storage": "256GB"},
            "details": "10 核中央处理器 · 8 核图形处理器", "price_kind": "exact", "ambiguous": False,
            "available": None, "price_text": "¥6,299", "price_fen": 629900,
            "evidence_text": "甲店 MacBook Air M4 13 英寸 16GB 256GB 天蓝色 10 核中央处理器 · 8 核图形处理器 ¥6,299",
            "keyword": "MacBook", "rank": 1,
        }

    def ingest(self, card=None, *, stamp=None, path="1.png"):
        return ingest_observation(card if card is not None else self.card, observed_at=stamp or self.t,
                                  evidence_path=path, run_id="test-run")

    def offers(self):
        return self.client.get("/api/variants/air13-m4-16-256/offers").json()["items"]

    def destination(self, offer):
        return self.client.get(f"/api/offers/{offer['id']}/destination", {"version": offer["version"]})

    @staticmethod
    def price_card(card, fen):
        changed = deepcopy(card)
        label = f"¥{fen/100:,.2f}"
        changed.update(price_text=label, price_fen=fen,
                       evidence_text=card["evidence_text"].replace(card["price_text"], label))
        return changed

    def test_real_query_flow_and_valid_purchase(self):
        self.assertEqual([x["id"] for x in self.client.get("/api/series?q=macbook").json()["items"]], ["air", "pro"])
        self.assertEqual([x["id"] for x in self.client.get("/api/series?q=MacBook%20M5%20Pro").json()["items"]], ["pro"])
        variants = self.client.get("/api/series/air/variants", {"q": "M4 13英寸 16GB 256GB"}).json()["items"]
        self.assertEqual([v["id"] for v in variants], ["air13-m4-16-256"])
        self.assertEqual(self.ingest(), "published")
        offer, = self.offers()
        dest = self.destination(offer).json()
        self.assertEqual(dest["kind"], "external")
        self.assertEqual(dest["url"], self.card["url"])
        self.assertEqual(dest["variant"]["id"], "air13-m4-16-256")
        self.assertEqual(dest["offer"]["price_fen"], 629900)
        self.assertEqual(self.client.get("/api/series", {"q":"不存在"}).json()["items"], [])

    def test_idempotency_aging_reprice_and_older_arrivals(self):
        self.assertEqual(self.ingest(), "published")
        self.assertEqual(self.ingest(), "duplicate")
        self.assertEqual(Observation.objects.count(), 1)
        old, = self.offers()
        changed = self.price_card(self.card, 599900)
        self.assertEqual(self.ingest(changed, stamp=self.t+timedelta(seconds=2)), "published")
        self.assertEqual(self.destination(old).status_code, 409)
        self.assertEqual(self.ingest(stamp=self.t+timedelta(seconds=1)), "superseded")
        current, = self.offers()
        self.assertEqual(current["price_fen"], 599900)
        # A later equivalent reading refreshes TTL without forcing a second confirmation.
        self.ingest(changed, stamp=self.t+timedelta(seconds=3))
        self.assertEqual(self.destination(current).status_code, 200)
        Listing.objects.update(observed_at=self.t-timedelta(days=2))
        self.assertEqual(self.offers(), [])
        self.assertEqual(self.destination(current).status_code, 410)

    def test_empty_scope_counts_only_current_offers_in_the_same_mode(self):
        empty = "/api/variants/air13-m4-16-512/offers"
        self.assertEqual(self.client.get(empty).json()["empty_scope"], "catalog")
        call_command("seed_demo", verbosity=0)
        self.assertEqual(self.client.get(empty).json()["empty_scope"], "catalog")
        self.assertEqual(self.ingest(), "published")
        self.assertEqual(self.client.get(empty).json()["empty_scope"], "variant")
        filled = self.client.get("/api/variants/air13-m4-16-256/offers").json()
        self.assertEqual(len(filled["items"]), 1)
        self.assertNotIn("empty_scope", filled)
        Listing.objects.filter(mode=Mode.LIVE).update(observed_at=self.t - timedelta(days=2))
        self.assertEqual(self.client.get(empty).json()["empty_scope"], "catalog")

    def test_ambiguous_new_observation_withdraws_an_old_offer(self):
        self.ingest()
        old, = self.offers()
        self.assertEqual(self.ingest(dict(self.card, ambiguous=True), stamp=self.t+timedelta(seconds=3)), "review")
        self.assertEqual(self.offers(), [])
        self.assertEqual(self.destination(old).status_code, 410)

    def test_weak_or_unsafe_evidence_cannot_publish(self):
        examples = [
            {"evidence_text": self.card["evidence_text"] + " 或桃粉色"},
            {"shop": "Apple 授权经销商", "evidence_text": self.card["evidence_text"].replace("甲店", "Apple 授权经销商")},
            {"evidence_text": self.card["evidence_text"] + " 国补后"},
            {"price_kind":"from"}, {"price_text":"¥6,299起"}, {"price_text":"券后¥6,299"},
            {"price_fen":629901}, {"price_fen":True}, {"shop":""}, {"available":False},
            {"evidence_text":self.card["evidence_text"].replace("8 核图形处理器","")},
            {"evidence_text":self.card["evidence_text"].replace("256GB","256GB / 512GB")},
            {"evidence_text":self.card["evidence_text"].replace("256GB","256GB / 512G")},
            {"evidence_text":self.card["evidence_text"].replace("天蓝色","天蓝色 / 午夜色")},
            {"details":"10 核中央处理器 · 10 核图形处理器"},
            {"evidence_text":self.card["evidence_text"].replace("天蓝色","")},
            {"evidence_text":self.card["evidence_text"].replace("¥6,299","¥6,299起")},
            {"evidence_text":self.card["evidence_text"].replace("256GB",""),"keyword":"256GB"},
            {"shop":"乙店"}, {"title":"MacBook Air 保护壳"},
            {"url":"https://item.jd.com.evil.example/12345678.html"},
            {"url":"https://user@item.jd.com/12345678.html"},
            {"url":"https://item.jd.com/999.html"}, {"url":"javascript:alert(1)"},
        ]
        for i, patch in enumerate(examples):
            with self.subTest(patch=patch):
                self.assertEqual(self.ingest(dict(self.card, **patch), path=f"{i}.png"), "review")
        self.assertEqual(self.offers(), [])

    def test_dedup_per_listing_and_store(self):
        self.ingest()
        other_keyword = dict(self.card, keyword="M4 机器")
        self.ingest(other_keyword, path="other.png", stamp=self.t+timedelta(seconds=1))
        other_item = dict(self.price_card(self.card, 609900), listing_id="12345679",
                          url="https://item.jd.com/12345679.html")
        self.ingest(other_item, path="second-item.png")
        third = dict(self.card, platform="taobao", listing_id="233", url="https://item.taobao.com/item.htm?id=233")
        self.ingest(third, path="third.png")
        self.assertEqual(Listing.objects.count(), 3)
        self.assertEqual([v["price_fen"] for v in self.offers()], [609900,629900])

    def test_demo_realms_and_immutable_catalog(self):
        call_command("seed_demo", verbosity=0)
        call_command("seed_demo", verbosity=0)
        self.assertEqual(Listing.objects.filter(mode=Mode.DEMO).count(), 48)
        self.assertEqual(self.offers(), [])
        with override_settings(PRICE_DATA_MODE="demo"):
            offer = self.offers()[0]
            self.assertEqual(self.destination(offer).json()["kind"], "demo")
            self.assertEqual(self.destination(offer).json()["url"], None)
            self.assertEqual(self.ingest(), "published")
        self.assertEqual(self.destination(offer).status_code, 404)
        self.assertEqual(len(self.offers()), 1)
        modified = deepcopy(self.data)
        modified["series"][0]["variants"][0]["attrs"]["storage"] = "4TB"
        with self.assertRaises(ValueError):
            import_directory(modified, Mode.LIVE)
        self.assertEqual(Variant.objects.filter(mode=Mode.LIVE).count(),16)
        self.assertEqual(len(catalog_keywords()),16)
        self.assertEqual(Series.objects.count(),4)

    def test_same_instant_conflicts_fail_closed(self):
        self.ingest()
        self.assertEqual(self.ingest(self.price_card(self.card, 619900),path="b.png"),"review")
        self.assertEqual(self.offers(), [])

    def test_preserve_two_explicit_sku_destinations(self):
        card = dict(self.card, platform="taobao", listing_id="233", url="https://item.taobao.com/item.htm?id=233&skuId=1")
        self.assertEqual(self.ingest(card), "published")
        v = dict(card, url="https://item.taobao.com/item.htm?id=233&skuId=2",
                 attrs=dict(card["attrs"],storage="512GB"),
                 details="10 核中央处理器 · 10 核图形处理器",
                 evidence_text=card["evidence_text"].replace("256GB","512GB").replace("8 核图形","10 核图形"))
        self.assertEqual(self.ingest(v,path="b.png"), "published")
        self.assertEqual(Listing.objects.count(),2)
        self.assertIn("skuId=1",self.destination(self.offers()[0]).json()["url"])
        offer, = self.client.get("/api/variants/air13-m4-16-512/offers").json()["items"]
        self.assertIn("skuId=2", self.destination(offer).json()["url"])

    def test_explicit_retail_unit_abbreviations_and_panel_diagonal(self):
        visible = self.card["evidence_text"].replace("16GB 256GB", "16+256G").replace("13 英寸", "13.6英寸")
        self.assertEqual(self.ingest(dict(self.card, evidence_text=visible)), "published")

    def test_extracted_retail_spelling_maps_to_catalog_with_independent_evidence(self):
        cases = [
            ("13寸", "16G", "512G", "13.6英寸 16GB 512GB", "8", "air13-m5-16-512"),
            ("13.6英寸", "24G", "1T", "13英寸 24G+1TB", "10", "air13-m5-24-1t"),
        ]
        for index, (size, memory, storage, visible, gpu, variant) in enumerate(cases):
            with self.subTest(visible=visible):
                title = "MacBook Air M5 " + visible
                details = f"10 核中央处理器 · {gpu} 核图形处理器"
                attrs = dict(size=size, chip="M5", memory=memory, storage=storage)
                evidence = f"甲店 {title} 天蓝色 {details} ¥6,299"
                card = dict(self.card, title=title, attrs=attrs, details=details, evidence_text=evidence)
                when = self.t + timedelta(seconds=index)
                self.assertEqual(self.ingest(card, stamp=when), "published")
                self.assertEqual(Listing.objects.get().variant.key, variant)
                self.assertEqual(Observation.objects.get(observed_at=when).record["attrs"], attrs)

    def test_abbreviated_extraction_cannot_complete_or_override_the_visible_card(self):
        attrs = dict(size="13寸", chip="M4", memory="16G", storage="256G")
        original = self.card["evidence_text"]
        examples = [
            (attrs, original.replace("16GB 256GB", "16G")),
            (attrs, original.replace("256GB", "512G")),
            (attrs, original.replace("16GB", "16G / 24G")),
            (attrs, original.replace("16GB", "24/16G")),
            (attrs, original.replace("13 英寸", "15/13寸")),
            (attrs, original.replace("13 英寸", "13.8寸")),
            (dict(attrs, storage="256"), original),
            (dict(attrs, storage="256G/512G"), original),
            (dict(attrs, size="13/15寸"), original),
        ]
        for index, (reported, visible) in enumerate(examples):
            with self.subTest(attrs=reported, evidence=visible):
                card = dict(self.card, attrs=reported, evidence_text=visible, keyword="MacBook Air M4 13寸 16G 256G")
                self.assertEqual(self.ingest(card, path=f"unsupported-{index}.png"), "review")
        self.assertEqual(self.offers(), [])

    def test_same_hardware_from_discovery_keeps_original_id_and_offers(self):
        self.ingest()
        original, = self.offers()
        proposed = deepcopy(self.data["series"][0])
        fresh = deepcopy(proposed["variants"][0])
        fresh.update(id="agent-proposed-alias", details="GPU 8 核 / CPU 10 核", keywords=["别名检索词"])
        proposed["variants"] = [fresh]
        import_directory({"series": [proposed]}, Mode.LIVE)
        self.assertFalse(Variant.objects.filter(mode=Mode.LIVE, key=fresh["id"]).exists())
        self.assertEqual(Variant.objects.filter(mode=Mode.LIVE).count(), 16)
        self.assertIn("别名检索词", catalog_keywords())
        self.assertIn("MacBook Air 13英寸 M4 16GB 256GB 天蓝色", catalog_keywords())
        self.assertEqual(self.destination(original).json()["offer"]["id"], original["id"])

    def test_administration_cannot_mutate_audited_values(self):
        from django.contrib import admin
        from django.contrib.auth import get_user_model
        from django.test import RequestFactory

        request = RequestFactory().get("/admin/")
        request.user = get_user_model()(username="operations", is_active=True, is_staff=True, is_superuser=True)
        for model in (Observation, Listing, Variant, Series):
            model_admin = admin.site._registry[model]
            self.assertTrue(model_admin.has_view_permission(request))
            self.assertFalse(model_admin.has_change_permission(request))
            self.assertFalse(model_admin.has_add_permission(request))
            self.assertFalse(model_admin.has_delete_permission(request))

    def test_conflicting_external_sku_hints_and_untrusted_updates(self):
        self.ingest()
        published, = self.offers()
        bad = dict(self.card, platform="taobao", listing_id="33",
                   url="https://item.taobao.com/item.htm?id=33&skuId=7&sku_id=9")
        self.assertEqual(self.ingest(bad, path="unsafe.png"), "review")
        wrong_id = dict(self.card, url="https://item.jd.com/99999999.html", ambiguous=True)
        self.assertEqual(self.ingest(wrong_id, path="untrusted.png", stamp=timezone.now()), "review")
        self.assertEqual(self.destination(published).status_code, 200)
