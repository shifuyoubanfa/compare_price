from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from pricing.models import Listing, Mode, Observation, RecognizedOffer, Series, Variant
from pricing.recognized import matches_variant, recognized_current
from pricing.services import ingest_observation


@override_settings(PRICE_DATA_MODE="live", OFFER_TTL_HOURS=24)
class RecognizedOfferTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.air = Series.objects.create(mode=Mode.LIVE, key="air", name="MacBook Air")
        cls.v16, cls.v24 = [Variant.objects.create(
            mode=Mode.LIVE, series=cls.air, key=f"air-{n}", size="13 英寸", chip="M5",
            memory=f"{n}GB", storage="512GB", color="银色", details="10 核中央处理器 · 8 核图形处理器")
            for n in (16, 24)]

    def setUp(self):
        self.now = timezone.now() - timedelta(minutes=1)
        self.card = {"platform": "jd", "listing_id": "886", "url": "https://item.jd.com/886.html",
                     "rank": 1, "keyword": "MacBook Neo 512GB 示例店", "series": "air",
                     "title": "苹果 MacBook Air 13英寸 M5", "shop": "Apple 授权经销商",
                     "attrs": {"size": "13 英寸", "chip": "M5", "storage": "512GB"}, "color": None,
                     "price_fen": 1199900, "price_text": "¥11999", "price_kind": "exact",
                     "evidence_text": "Apple 授权经销商 国补 教育优惠 苹果 MacBook Air 13英寸 M5 ¥11999 600+人付款",
                     "available": None, "ambiguous": True}

    def ingest(self, changes=None, *, seconds=0, path="card.png"):
        return ingest_observation({**self.card, **(changes or {})}, observed_at=self.now + timedelta(seconds=seconds),
                                  evidence_path=path, run_id="recognition")

    def test_condition_and_partial_dimensions_from_evidence(self):
        self.assertEqual(self.ingest(), "review")
        offer = recognized_current(Mode.LIVE).get()
        self.assertEqual(offer.price_kind, "conditional")
        self.assertEqual(offer.conditions, ["国补", "教育优惠"])
        self.assertEqual((offer.shop, offer.series.key, offer.variant_id), ("", "air", None))
        self.assertEqual(offer.attrs, {"size": "13 英寸", "chip": "M5"})
        self.assertTrue(matches_variant(offer, self.v16))
        self.assertEqual(offer.observation.evidence_path, "card.png")
        self.assertFalse(recognized_current(Mode.DEMO).exists())
        self.assertFalse(Listing.objects.get().active)

    def test_multichoice_ram_is_never_matched_to_an_unlisted_choice(self):
        title = "2026款Apple/苹果MacBook Air 13寸 15寸 M5芯片 24g 32g苹果电脑"
        self.ingest({"title": title, "price_text": "¥7650", "price_fen": 765000,
                     "attrs": {"memory": "24g 32g", "size": "13寸 15寸", "chip": "M5芯片"},
                     "evidence_text": f"{title} ¥7650 83人付款"})
        offer = recognized_current(Mode.LIVE).get()
        self.assertEqual(offer.attrs, {"chip": "M5"})
        self.assertFalse(matches_variant(offer, self.v16))
        self.assertTrue(matches_variant(offer, self.v24))

    def test_member_price_keeps_primary_amount_and_floor_price_keeps_conditions(self):
        self.ingest({"price_fen": 482500, "price_text": "4825元", "price_kind": "conditional",
                     "evidence_text": self.card["title"] + " PLUS会员专享价 4825元 原价4999 立减150"})
        offer = recognized_current(Mode.LIVE).get()
        self.assertEqual((offer.price_fen, offer.price_kind), (482500, "conditional"))
        self.assertIn("PLUS会员专享价", offer.conditions)
        self.ingest({"price_text": "7309 起", "price_fen": 730900, "price_kind": "from",
                     "evidence_text": self.card["title"] + " ￥7309 起 教育优惠"}, seconds=1, path="new.png")
        offer.refresh_from_db()
        self.assertEqual((offer.price_kind, offer.conditions), ("from", ["教育优惠"]))

    def test_unanchored_price_series_or_non_unit_price_does_not_create_offer(self):
        for i, changes in enumerate([
            {"price_fen": 1}, {"price_text": None}, {"available": False},
            {"title": "MacBook A...", "evidence_text": "MacBook A... ¥11999"},
            {"title": "MacBook Pro", "series": "pro"},
            {"evidence_text": "MacBook Air 近7天11999人付款", "price_text": "11999"},
            {"evidence_text": "MacBook Air PLUS会员价4825元 原价 ¥11999"},
            {"evidence_text": self.card["evidence_text"] + " 分期月供"},
            {"title": "二手 MacBook Air"}, {"title": "MacBook Air 保护壳"},
            {"url": "https://unrelated.invalid/886.html"}, {"price_text": "定金¥11999"},
        ]):
            with self.subTest(changes=changes):
                self.ingest(changes, seconds=i, path=f"{i}.png")
                self.assertFalse(RecognizedOffer.objects.exists())

    def test_rebuild_and_out_of_order_updates_preserve_latest_or_withdraw(self):
        self.ingest()
        first = RecognizedOffer.objects.get().observation_id
        self.assertEqual(self.ingest(), "duplicate")
        self.ingest(seconds=-5, path="older.png")
        self.assertEqual(RecognizedOffer.objects.get().observation_id, first)
        RecognizedOffer.objects.all().delete()
        for _ in range(2):
            call_command("backfill_recognized_offers", stdout=StringIO())
            self.assertEqual(RecognizedOffer.objects.get().observation_id, first)
        self.ingest({"price_text": None, "price_fen": None}, seconds=10, path="withdraw.png")
        self.assertFalse(RecognizedOffer.objects.exists())
        call_command("backfill_recognized_offers", stdout=StringIO())
        self.assertFalse(RecognizedOffer.objects.exists())
        self.assertEqual(Observation.objects.count(), 3)

    def test_conflict_stays_withdrawn_until_newer_observation_and_ttl_applies(self):
        self.ingest()
        self.ingest({"price_text": "¥10999", "price_fen": 1099900,
                     "evidence_text": self.card["evidence_text"].replace("11999", "10999")}, path="conflict.png")
        self.ingest(path="again.png")
        call_command("backfill_recognized_offers", stdout=StringIO())
        self.assertFalse(RecognizedOffer.objects.exists())
        self.ingest(seconds=60, path="fresh.png")
        with self.settings(OFFER_TTL_HOURS=0):
            self.assertFalse(recognized_current(Mode.LIVE).exists())
        self.assertTrue(recognized_current(Mode.LIVE).exists())
