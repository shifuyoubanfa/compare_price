"""Exercise the CLI, VLM HTTP boundary, archived runs, DB and public read APIs together."""
import base64
from importlib.util import find_spec
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest import mock, skipUnless
from urllib.error import HTTPError
import zlib

from django.conf import settings
from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from collection.browser import CapturedCard, CollectionError
from collection.pipeline import capture_batch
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

    def test_part_number_plan_submits_verified_keywords_only(self):
        plan = self.var / "catalog.json"
        word = "MacBook Air MDH74CH/A"
        plan.write_text(json.dumps({"search_keywords": ["MacBook"], "part_number_keywords": [
            {"keyword": word, "apple_part_number": "MDH74CH/A",
             "source_url": "https://www.apple.com.cn/shop/buy-mac/macbook-air"}
        ]}))
        self.collect("--platform", "jd", "--part-number-plan", str(plan), "--limit", "1", "--capture-only")
        self.assertEqual(self.capture_mock.call_args.args, ("jd", word))
        plan.write_text('{"search_keywords": ["MacBook"]}')
        with self.assertRaisesRegex(CommandError, "part_number_keywords"):
            self.collect("--platform", "jd", "--part-number-plan", str(plan), "--capture-only")
        self.assertEqual(self.capture_mock.call_count, 1)
        self.http.assert_not_called()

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

    def test_capped_run_processes_later_cache_hits_and_replays_only_deferred_images(self):
        def capture_with_duplicate(*args, **kwargs):
            cards = self.capture(*args, **kwargs)
            cards[2].screenshot_path.write_bytes(cards[0].screenshot_path.read_bytes())
            return cards

        self.capture_mock.side_effect = capture_with_duplicate
        self.collect("--platform", "jd", "--keyword", "limited", "--limit", "3", "--max-new-images", "1")
        run = self.only_run()
        manifest = (run / "manifest.json").read_bytes()

        def usage():
            return json.loads((run / "report.json").read_text())["vision_usage"]

        self.assertEqual(self.bodies, [png(1)])
        self.assertEqual(usage(), {"max_new_images": 1, "sent_images": 1, "cache_hits": 1, "deferred_images": 1})
        self.assertEqual(Observation.objects.count(), 2)
        self.assertFalse(Listing.objects.filter(listing_id="502").exists())
        self.assertEqual(json.loads((run / "report.json").read_text())["counts"]["deferred"], 1)

        with mock.patch.dict(os.environ, {"PRICE_AI_PROVIDER": "zhipu", "ZHIPU_API_KEY": ""}):
            self.collect("--from-run", str(run), "--max-new-images", "0")
        self.assertEqual(usage(), {"max_new_images": 0, "sent_images": 0, "cache_hits": 2, "deferred_images": 1})
        self.assertEqual(self.bodies, [png(1)])
        self.collect("--from-run", str(run), "--max-new-images", "1")
        self.assertEqual(usage(), {"max_new_images": 1, "sent_images": 1, "cache_hits": 2, "deferred_images": 0})
        self.assertEqual(self.bodies, [png(1), png(2)])
        self.assertEqual(Observation.objects.count(), 3)
        self.assertEqual((run / "manifest.json").read_bytes(), manifest)
        self.capture_mock.assert_called_once()

    def test_capped_run_counts_unique_images_separately_from_http_retries_and_deferred_cards(self):
        self.collect("--platform", "jd", "--keyword", "retry", "--limit", "3", "--capture-only")
        run = self.only_run()
        cards = json.loads((run / "manifest.json").read_text())["tasks"][0]["cards"]
        (run / cards[2]["screenshot_path"]).write_bytes(png(2))

        def limited_once(request, *, timeout):
            if self.http.call_count == 1:
                raise HTTPError(request.full_url, 429, "limited", {}, None)
            return self.send_image(request, timeout=timeout)

        self.http.side_effect = limited_once
        with mock.patch("collection.vision.time.sleep"):
            self.collect("--from-run", str(run), "--max-new-images", "1")
        result = json.loads((run / "report.json").read_text())
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(result["vision_usage"], {
            "max_new_images": 1, "sent_images": 1, "cache_hits": 0, "deferred_images": 1,
        })
        self.assertEqual(result["counts"], {"published": 1, "deferred": 2})
        self.assertEqual(Observation.objects.count(), 1)
        self.assertEqual(Listing.objects.count(), 1)

    def test_negative_image_cap_rejected_before_capture(self):
        with self.assertRaisesRegex(CommandError, "--max-new-images"):
            self.collect("--platform", "jd", "--keyword", "invalid", "--max-new-images", "-1")
        self.capture_mock.assert_not_called()
        self.http.assert_not_called()


@skipUnless(find_spec("playwright"), "optional collector dependency unavailable")
class BrowserSessionTests(SimpleTestCase):
    def capture_with_gates(self, *, headed, platforms, signals):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        contexts = []
        pages = []
        for platform in platforms:
            page = mock.Mock()
            def navigate(url, *, timeout, wait_until, page=page):
                page.url = url
            page.goto.side_effect = navigate
            link = "https://item.jd.com/1.html" if platform == "jd" else "https://item.taobao.com/item.htm?id=1"
            page.evaluate.return_value = [{"marker": "0-0", "listId": 0, "links": [link], "text": "fixture"}]
            page.locator.return_value.evaluate.return_value = [link]
            def screenshot(*, path, **unused):
                Path(path).write_bytes(png(1))
            page.locator.return_value.screenshot.side_effect = screenshot
            contexts.append(mock.Mock(pages=[page]))
            pages.append(page)
        with override_settings(VAR_DIR=root), mock.patch("playwright.sync_api.sync_playwright") as start, \
                mock.patch("collection.browser._page_signal", side_effect=signals), \
                mock.patch("builtins.print") as notice:
            chromium = start.return_value.__enter__.return_value.chromium
            launch = chromium.launch_persistent_context
            launch.side_effect = contexts
            run = capture_batch(platforms, ["first", "second", "third"], 1, headed=headed,
                                profile_dir=root / "profiles", progress=lambda message: None)
            tasks = json.loads((run / "manifest.json").read_text())["tasks"]
            self.assertEqual(start.call_count, len(platforms))
            self.assertEqual(launch.call_count, len(platforms))
            for context, platform, call in zip(contexts, platforms, launch.call_args_list):
                self.assertEqual(call.args, (str(root / "profiles" / platform),))
                self.assertEqual(call.kwargs["headless"], not headed)
                context.close.assert_called_once()
            for task in tasks:
                for card in task["cards"]:
                    self.assertTrue((run / card["screenshot_path"]).is_file())
            return tasks, pages, notice.call_count

    def test_one_manual_wait_and_one_context_per_platform_across_keywords(self):
        signals = ["login_required", None, "verification_required"] * 2
        tasks, pages, notices = self.capture_with_gates(headed=True, platforms=["jd", "taobao"], signals=signals)
        self.assertEqual([t["status"] for t in tasks], ["ok", "verification_required", "skipped"] * 2)
        self.assertEqual(notices, 2)
        for page in pages:
            self.assertEqual(page.goto.call_count, 2)
            page.wait_for_timeout.assert_called_once_with(750)

    def test_headless_gate_skips_remaining_keywords_without_manual_wait(self):
        tasks, pages, notices = self.capture_with_gates(headed=False, platforms=["jd"], signals=["login_required"])
        self.assertEqual([t["status"] for t in tasks], ["login_required", "skipped", "skipped"])
        self.assertEqual(notices, 0)
        pages[0].goto.assert_called_once()
        pages[0].wait_for_timeout.assert_not_called()
