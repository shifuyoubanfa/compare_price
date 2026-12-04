from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from pricing.models import Listing, Mode, Series, Variant
from pricing.services import ingest_observation


@override_settings(PRICE_DATA_MODE="live", OFFER_TTL_HOURS=24)
class RecognizedOfferAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for family, sizes in (("air", ("13", "15")), ("pro", ("14",)), ("neo", ("13",))):
            series = Series.objects.create(mode=Mode.LIVE, key=family, name="MacBook " + family.title())
            for size in sizes:
                Variant.objects.create(mode=Mode.LIVE, key=family + size, series=series, size=size + " 英寸",
                                       chip="M5", memory="16GB", storage="512GB", color="银色",
                                       details="10 核中央处理器 · 8 核图形处理器")

    def setUp(self):
        self.when = timezone.now() - timedelta(minutes=2)

    def ingest(self, item="801", *, family="air", size="13", chip="M5", price=729900, source_sku="15", when=None, shop="甲旗舰店"):
        title = f"Apple MacBook {family.title()} {chip} {size} 英寸 笔记本电脑"
        label = f"¥{price//100}"
        record = {"platform": "taobao", "listing_id": item, "url": f"https://detail.tmall.com/item.htm?id={item}&skuId={source_sku}",
                  "shop": shop, "title": title, "series": family, "price_fen": price, "price_text": label,
                  "price_kind": "exact", "available": True, "ambiguous": False, "color": None, "details": None,
                  "attrs": {"chip": chip, "size": size + " 英寸", "storage": None, "memory": None},
                  "evidence_text": f"{title} {shop} {label}", "rank": 1}
        stamp = when or self.when
        ingest_observation(record, observed_at=stamp, evidence_path=f"runs/test/evidence/{item}.png", run_id="test")
        return Listing.objects.get(mode=Mode.LIVE, listing_id=item, source_variant=source_sku)

    def destination(self, item, version=None):
        return self.client.get(f"/api/recognized-offers/{item['id']}/destination",
                               {"version": item["version"] if version is None else version})

    def test_counts_order_compatible_partial_specs_and_external_link(self):
        exp = self.ingest("803", price=810000)
        cheap = self.ingest("804", price=729900, shop="乙旗舰店")
        self.ingest("805", family="pro", size="14")
        items = self.client.get("/api/series", {"q": "MacBook Air"}).json()["items"]
        self.assertEqual([(s["id"], s["recognized_count"]) for s in items], [("air", 2)])
        rows = self.client.get("/api/series/air/variants").json()["recognized_items"]
        self.assertEqual([r["id"] for r in rows], [cheap.pk, exp.pk])
        self.assertEqual(rows[0]["platform_name"], "天猫")
        self.assertEqual(rows[0]["conditions"], [])
        self.assertEqual(rows[0]["price_text"], "¥7299")
        response = self.client.get("/api/variants/air13/offers").json()
        self.assertEqual(response["items"], [])
        self.assertEqual(response["recognized_items"], rows)
        self.assertNotIn("empty_scope", response)
        self.assertEqual(rows[0]["match_scope"], "series")
        self.assertIn("配置待核对", rows[0]["match_label"])
        mismatch = self.client.get("/api/variants/air15/offers").json()
        self.assertEqual(mismatch["recognized_items"], [])
        self.assertEqual(mismatch["empty_scope"], "variant")
        self.assertEqual(self.client.get("/api/series/air/variants", {"q": "15英寸"}).json()["recognized_items"], [])
        dest = self.destination(rows[0]).json()
        self.assertEqual((dest["kind"], dest["series"]["id"], dest["offer"]["version"]),
                         ("external", "air", rows[0]["version"]))
        self.assertEqual(dest["url"], "https://detail.tmall.com/item.htm?id=804&skuId=15")
        self.assertEqual(self.destination(rows[0], 0).status_code, 400)

    def test_reprice_invalid_target_and_expiration(self):
        listing = self.ingest()
        old, = self.client.get("/api/variants/air13/offers").json()["recognized_items"]
        self.ingest(price=719900, when=self.when+timedelta(seconds=5))
        self.assertEqual(self.destination(old).status_code, 409)
        new, = self.client.get("/api/variants/air13/offers").json()["recognized_items"]
        self.assertGreater(new["version"], old["version"])
        self.assertEqual(new["price_fen"], 719900)
        for url in ("https://detail.tmall.com/item.htm?id=801&skuId=99", "https://detail.tmall.com/item.htm?id=999&skuId=15",
                    "https://detail.tmall.com.example.net/item.htm?id=801&skuId=15"):
            with self.subTest(url=url):
                Listing.objects.filter(pk=listing.pk).update(url=url)
                self.assertEqual(self.destination(new).status_code, 410)
                self.assertEqual(self.client.get("/api/variants/air13/offers").json()["empty_scope"], "catalog")
        Listing.objects.filter(pk=listing.pk).update(url="https://detail.tmall.com/item.htm?id=801&skuId=15")
        with override_settings(OFFER_TTL_HOURS=1):
            self.ingest("807", when=self.when - timedelta(hours=2))
            rows = self.client.get("/api/variants/air13/offers").json()["recognized_items"]
            self.assertEqual([r["id"] for r in rows], [listing.pk])
            expired = Listing.objects.get(listing_id="807")
            self.assertEqual(self.destination({"id": expired.pk, "version": 1}).status_code, 410)
        with override_settings(PRICE_DATA_MODE=Mode.DEMO):
            self.assertEqual(self.destination(new).status_code, 404)

    def test_dedup_uses_all_current_strict_listing_ids(self):
        first = self.ingest("810", price=710000)
        second = self.ingest("811", price=720000)
        variant = Variant.objects.get(key="air13")
        for listing, price in ((first, 710000), (second, 720000)):
            Listing.objects.filter(pk=listing.pk).update(active=True, variant=variant, shop="甲旗舰店", price_fen=price)
        body = self.client.get("/api/variants/air13/offers").json()
        self.assertEqual([r["id"] for r in body["items"]], [first.pk])
        self.assertEqual(body["recognized_items"], [])

    def test_empty_variant_suggests_the_other_series_with_most_current_recognized_offers(self):
        self.assertNotIn("suggested_series", self.client.get("/api/variants/neo13/offers").json())
        self.ingest("820")
        self.ingest("821", price=720000, shop="乙旗舰店")
        self.ingest("822", family="pro", size="14")
        body = self.client.get("/api/variants/neo13/offers").json()
        self.assertEqual(body["empty_scope"], "variant")
        self.assertEqual(body["suggested_series"], {"id": "air", "name": "MacBook Air", "recognized_count": 2})

    def test_broad_search_includes_unmapped_chip_and_specific_counts_match_drilldown(self):
        self.ingest("830", chip="M1")
        self.ingest("831", chip="M5")
        for q, expected in (("", 2), ("MacBook", 2), ("苹果 MacBook Air", 2), ("M5", 1), ("15英寸", 0)):
            with self.subTest(q=q):
                items = self.client.get("/api/series", {"q": q}).json()["items"]
                series = next(s for s in items if s["id"] == "air")
                offers = self.client.get("/api/series/air/variants", {"q": q}).json()["recognized_items"]
                self.assertEqual(series["recognized_count"], expected)
                self.assertEqual(len(offers), expected)
