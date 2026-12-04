import json
from email.message import Message
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
from urllib.error import HTTPError
from urllib.request import Request
from urllib.response import addinfourl

from django.core.management import CommandError, call_command
from django.test import override_settings

from collection.artifacts import read_json, write_json
from collection.providers import ProviderError, ZHIPU_MODEL, load_provider, urlopen
from collection.vision import VisionError, extract_card
from tests.test_collection import model_fields


class ProviderTests(TestCase):
    def archive_run(self, temp):
        run = Path(temp) / "runs" / "replay"
        run.mkdir(parents=True)
        image = b"\x89PNG\r\n\x1a\narchived-fixture"
        (run / "card.png").write_bytes(image)
        row = {"platform": "jd", "keyword": "MacBook", "rank": 1, "listing_id": "12",
               "url": "https://item.jd.com/12.html", "screenshot_path": "card.png",
               "observed_at": "2026-11-30T12:00:00+08:00"}
        cards = [row, {**row, "rank": 2}]
        write_json(run / "manifest.json", {"run_id": "replay", "tasks": [{"status": "ok", "cards": cards}]})
        return run, image

    def test_explicit_provider_isolates_keys_and_automatic_selection_preserves_zhipu(self):
        with mock.patch.dict("os.environ", {"DASHSCOPE_API_KEY": "ali-test-only"}, clear=True):
            self.assertEqual(load_provider().name, "bailian")
            with mock.patch.dict("os.environ", {"PRICE_AI_PROVIDER": "zhipu"}):
                with self.assertRaisesRegex(ProviderError, "ZHIPU_API_KEY"):
                    load_provider()
            with mock.patch.dict("os.environ", {"ZHIPU_API_KEY": "glm-test-only"}):
                self.assertEqual(load_provider().api_key, "glm-test-only")
                with mock.patch.dict("os.environ", {"PRICE_AI_PROVIDER": "bailian"}):
                    config = load_provider()
                    self.assertEqual(config.api_key, "ali-test-only")
                    self.assertNotIn(config.api_key, repr(config))

    def test_only_official_endpoints_are_constructed(self):
        env = {"DASHSCOPE_API_KEY": "test-only", "OPENAI_BASE_URL": "https://unrelated.invalid"}
        with mock.patch.dict("os.environ", env, clear=True):
            self.assertEqual(load_provider().base_url, "https://dashscope.aliyuncs.com/compatible-mode/v1")
            with mock.patch.dict("os.environ", {"DASHSCOPE_REGION": "ap-southeast-1"}):
                self.assertEqual(load_provider().native_base_url, "https://dashscope-intl.aliyuncs.com/api/v1")
            with mock.patch.dict("os.environ", {"DASHSCOPE_REGION": "ap-northeast-1"}):
                with self.assertRaisesRegex(ProviderError, "WORKSPACE"):
                    load_provider()
                with mock.patch.dict("os.environ", {"DASHSCOPE_WORKSPACE_ID": "llm-demo"}):
                    self.assertEqual(load_provider().base_url,
                                     "https://llm-demo.ap-northeast-1.maas.aliyuncs.com/compatible-mode/v1")
            for variable in ("DASHSCOPE_REGION", "DASHSCOPE_WORKSPACE_ID"):
                with self.subTest(variable=variable), mock.patch.dict("os.environ", {variable: "other.invalid/"}):
                    with self.assertRaises(ProviderError):
                        load_provider()

    def test_redirect_cannot_forward_credentials(self):
        headers = Message()
        headers["Location"] = "https://unrelated.invalid/receive"
        req = Request("https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
                      data=b"{}", headers={"Authorization": "Bearer offline-test-only"})
        redirect = addinfourl(BytesIO(), headers, req.full_url, 302)
        redirect.msg = "Found"
        with mock.patch("urllib.request.HTTPSHandler.https_open", return_value=redirect) as send:
            with self.assertRaises(HTTPError) as caught:
                urlopen(req, timeout=5)
            self.assertEqual(caught.exception.code, 302)
            caught.exception.close()
            send.assert_called_once()

    def test_bailian_vision_payload_and_failed_auth_are_bounded(self):
        env = {"DASHSCOPE_API_KEY": "offline-test-only", "DASHSCOPE_TEXT_MODEL": "different-text-model"}
        with TemporaryDirectory() as temp, mock.patch.dict("os.environ", env, clear=True):
            card = SimpleNamespace(screenshot_path=Path(temp) / "card.png", keyword="PRIVATE_QUERY")
            card.screenshot_path.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
            reply = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(model_fields())}}]}
            with mock.patch("collection.vision.urlopen", return_value=BytesIO(json.dumps(reply).encode())) as send:
                self.assertEqual(extract_card(card)["shop"], "示例店")
                req = send.call_args.args[0]
                self.assertEqual(req.full_url, "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions")
                self.assertEqual(req.get_header("Authorization"), "Bearer offline-test-only")
                body = json.loads(req.data)
                self.assertEqual(body["model"], "qwen3.8-flash")
                self.assertIs(body["enable_thinking"], False)
                self.assertNotIn("thinking", body)
                self.assertNotIn(card.keyword, str(body))
                self.assertTrue(body["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,"))
            failure = HTTPError(req.full_url, 401, "offline-test-only", {}, BytesIO(b"offline-test-only"))
            with mock.patch("collection.vision.urlopen", side_effect=failure) as send:
                with self.assertRaises(VisionError) as caught:
                    extract_card(card)
                self.assertEqual(caught.exception.code, "authentication")
                self.assertNotIn("offline-test-only", str(caught.exception))
                send.assert_called_once()

    def test_same_archive_reuses_only_matching_provider_and_vision_model(self):
        with TemporaryDirectory() as temp, override_settings(VAR_DIR=Path(temp).resolve()):
            run, image = self.archive_run(temp)
            legacy = run / "extractions" / f"{ZHIPU_MODEL}-{sha256(image).hexdigest()}.json"
            write_json(legacy, model_fields())
            env = {"ZHIPU_API_KEY": "glm-test-only", "DASHSCOPE_API_KEY": "ali-test-only"}
            with mock.patch.dict("os.environ", env, clear=True), \
                    mock.patch("collection.pipeline.ingest_observation", return_value="duplicate"), \
                    mock.patch("collection.pipeline.extract_card", return_value=model_fields()) as extract:
                def replay():
                    call_command("collect_prices", "--from-run", str(run), stdout=StringIO())
                    return read_json(run / "report.json")

                self.assertEqual(replay()["provider"], "zhipu")
                extract.assert_not_called()
                with mock.patch.dict("os.environ", {"PRICE_AI_PROVIDER": "bailian"}):
                    self.assertEqual(replay()["provider"], "bailian")
                    replay()
                    extract.assert_called_once()
                    with mock.patch.dict("os.environ", {"DASHSCOPE_VISION_MODEL": ZHIPU_MODEL}):
                        self.assertEqual(replay()["model"], ZHIPU_MODEL)
                        self.assertEqual(extract.call_count, 2)
                    replay()
                    self.assertEqual(extract.call_count, 2)

    def test_permanent_bailian_failures_stop_batch_with_safe_diagnostics(self):
        cases = [
            (403, "insufficient_quota", "quota_exhausted"), (429, "insufficient_quota", "quota_exhausted"),
            (401, "invalid_api_key", "authentication"), (403, "access_denied", "permission_denied"),
            (404, "model_not_found", "model_unavailable"), (403, "test-secret", "permission_denied"),
        ]
        env = {"PRICE_AI_PROVIDER": "bailian", "DASHSCOPE_API_KEY": "test-secret"}
        with TemporaryDirectory() as temp, override_settings(VAR_DIR=Path(temp).resolve()), \
                mock.patch.dict("os.environ", env, clear=True):
            run, _ = self.archive_run(temp)
            for status, vendor_code, category in cases:
                data = {"error": {"code": vendor_code, "message": "secret echoed here: test-secret"}}
                error = HTTPError("https://mock.invalid", status, "test-secret", {}, BytesIO(json.dumps(data).encode()))
                with self.subTest(status=status, vendor_code=vendor_code), \
                        mock.patch("collection.vision.urlopen", side_effect=error) as http:
                    with self.assertRaises(CommandError) as caught:
                        call_command("collect_prices", "--from-run", str(run), stdout=StringIO())
                    http.assert_called_once()
                    report = read_json(run / "report.json")
                    self.assertEqual(report["counts"], {"failed": 1})
                    first, = report["errors"]
                    self.assertEqual(first["error"], category)
                    self.assertEqual(first["http_status"], status)
                    if vendor_code != "test-secret":
                        self.assertEqual(first["provider_code"], vendor_code)
                    self.assertNotIn("test-secret", str(caught.exception))
                    self.assertNotIn("test-secret", str(report))
