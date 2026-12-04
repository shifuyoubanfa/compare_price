"""Exercise the CLI, VLM HTTP boundary, archived runs, DB and public read APIs together."""
import base64
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.error import HTTPError
import zlib

from django.conf import settings
from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from collection.browser import CapturedCard, CollectionError
from pricing.models import Listing, Mode, Observation


def png(value):
    """A real, uniquely identifiable image for each mocked captured card."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes((0, value, 48, 89)))) + chunk(b"IEND", b""))


@override_settings(PRICE_DATA_MODE="live", OFFER_TTL_HOURS=24)
class CollectionPipelineTests(TestCase):
    variant_url = "/api/variants/air13-m4-16-256/offers"

    @classmethod
    def setUpTestData(cls):
        call_command("import_catalog", str(Path(settings.BASE_DIR) / "data/starter_catalog.json"),
                     stdout=StringIO())

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.var = Path(directory.name).resolve()
        overrides = override_settings(VAR_DIR=self.var)
        overrides.enable()
        self.addCleanup(overrides.disable)
        key = mock.patch.dict(os.environ, {"ZHIPU_API_KEY":"offline-test-only"})
        key.start()
        self.addCleanup(key.stop)
        self.price = 629900
        self.outputs = {}
        self.bodies = []
        self.blocked = set()
        self.unauthorized_image = None
        capture = mock.patch("collection.pipeline.capture_search", side_effect=self.capture)
        self.capture_mock = capture.start()
        self.addCleanup(capture.stop)
        http = mock.patch("collection.vision.urlopen", side_effect=self.send_image)
        self.http = http.start()
        self.addCleanup(http.stop)

    def capture(self, platform, keyword, *, limit, evidence_dir, **unused):
        if platform in self.blocked:
            raise CollectionError("login_required", "test login boundary")
        evidence_dir.mkdir(exist_ok=True, parents=True)
        cards = []
        shops = ["甲店", "乙店", "含糊店"]
        for rank, shop in enumerate(shops[:limit], 1):
            image = png(len(self.outputs) + 1)
            path = evidence_dir / f"{platform}-{len(self.outputs) + 1}.png"
            path.write_bytes(image)
            listing_id = str(500 + rank)
            url = (f"https://item.jd.com/{listing_id}.html" if platform == "jd"
                   else f"https://item.taobao.com/item.htm?id={listing_id}")
            cards.append(CapturedCard(platform, keyword, rank, listing_id, url, path, timezone.now()))
            amount = self.price + (rank - 1) * 10000
            label = f"¥{amount // 100:,}" + (" 起" if rank == 3 else "")
            title = "MacBook Air M4 13 英寸 16GB 256GB 天蓝色"
            details = "10 核中央处理器 · 8 核图形处理器"
            self.outputs[image] = {
                "title": title, "shop": shop, "series": "air",
                "attrs":{"size":"13 英寸","chip":"M4","memory":"16GB","storage":"256GB"},
                "color":"天蓝色","details":details, "price_fen":amount, "price_text":label,
                # Incorrect model label for the third card is caught by price-text validation.
                "price_kind":"exact", "ambiguous":False, "available":None,
                "evidence_text":f"{shop} {title} {details} {label}",
            }
        return cards

    def send_image(self, request, *, timeout):
        body = json.loads(request.data)
        self.assertEqual(body["model"], "glm-4.6v-flash")
        item = body["messages"][0]["content"][0]
        image = base64.b64decode(item["image_url"]["url"].split(",", 1)[1])
        self.bodies.append(image)
        if self.unauthorized_image == image:
            raise HTTPError(request.full_url, 401, "mock unauthorized", {}, None)
        result = {"choices":[{"finish_reason":"stop","message":{"content":json.dumps(self.outputs[image])}}]}
        return BytesIO(json.dumps(result).encode())

    def collect(self, *args):
        call_command("collect_prices", *args, stdout=StringIO(), stderr=StringIO())

    def only_run(self):
        run, = (self.var / "runs").iterdir()
        return run

    def offers(self):
        response = self.client.get(self.variant_url)
        self.assertEqual(response.status_code, 200)
        return response.json()["items"]

    def destination(self, offer):
        return self.client.get(f"/api/offers/{offer['id']}/destination", {"version":offer["version"]})

    def test_capture_vision_ingest_sorted_api_and_changed_destination_version(self):
        args = ("--platform", "jd", "--keyword", "MacBook test keyword", "--limit", "3")
        self.collect(*args)
        self.assertEqual(self.http.call_count, 3)
        self.assertEqual(self.client.get("/api/series?q=MacBook").json()["mode"],"live")
        variants = self.client.get("/api/series/air/variants?q=M4%20256GB").json()["items"]
        self.assertIn("air13-m4-16-256", [variant["id"] for variant in variants])
        first, second = self.offers()
        self.assertEqual([(o["shop"],o["price_fen"]) for o in [first,second]], [("甲店",629900),("乙店",639900)])
        self.assertEqual(self.destination(first).json()["url"],"https://item.jd.com/501.html")
        reports = json.loads((self.only_run() / "report.json").read_text())
        self.assertEqual(reports["counts"], {"published":2, "review":1})
        self.assertEqual(Observation.objects.filter(status="review").count(),1)
        self.assertEqual(Listing.objects.filter(mode=Mode.DEMO).count(),0)
        self.price = 659900
        self.collect(*args)
        self.assertEqual(self.destination(first).status_code,409)
        updated = self.offers()[0]
        self.assertEqual(updated["price_fen"],659900)
        self.assertEqual(self.destination(updated).json()["variant"]["id"],"air13-m4-16-256")

    def test_capture_only_without_key_then_resume_after_auth_failure_and_cached_replay(self):
        with mock.patch.dict(os.environ, {"ZHIPU_API_KEY":""}):
            with self.assertRaises(CommandError):
                self.collect("--platform","jd","--keyword","sample")
            self.capture_mock.assert_not_called()
            self.collect("--platform","jd","--keyword","sample","--limit","2","--capture-only")
        run = self.only_run()
        self.assertEqual(len(list((run / "evidence").rglob("*.png"))),2)
        self.http.assert_not_called()
        self.assertEqual(self.offers(),[])
        self.unauthorized_image = png(2)
        with self.assertRaises(CommandError):
            self.collect("--from-run",str(run))
        self.assertEqual(len(self.offers()),1)
        self.assertEqual(json.loads((run / "report.json").read_text())["errors"][0]["error"],"authentication")
        self.unauthorized_image = None
        self.collect("--from-run",str(run))
        self.assertEqual(self.bodies,[png(1),png(2),png(2)])
        self.assertEqual(self.capture_mock.call_count,1)
        self.assertEqual(len(self.offers()),2)
        self.collect("--from-run",str(run))
        self.assertEqual(self.http.call_count,3)
        self.assertEqual(Observation.objects.count(),2)
        self.assertEqual(json.loads((run / "report.json").read_text())["counts"],{"duplicate":2})

    def test_platform_failure_isolated_and_demo_stays_separate(self):
        self.blocked.add("jd")
        call_command("seed_demo", stdout=StringIO())
        with self.assertRaises(CommandError):
            self.collect("--platform","jd","--platform","taobao","--keyword","kw-1",
                         "--keyword","kw-2","--limit","1")
        tasks = json.loads((self.only_run() / "manifest.json").read_text())["tasks"]
        self.assertEqual([t["status"] for t in tasks],["login_required","skipped","ok","ok"])
        self.assertEqual(self.capture_mock.call_count,3)
        self.assertEqual([(o["platform"],o["shop"]) for o in self.offers()],[("taobao","甲店")])
        with override_settings(PRICE_DATA_MODE="demo"):
            demo = self.offers()
            self.assertEqual(len(demo),3)
            self.assertTrue(all("甲店" != o["shop"] for o in demo))
            self.assertEqual(self.destination(demo[0]).json()["kind"], "demo")
