import base64
import json
import os
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, SkipTest, mock
from urllib.error import HTTPError

from collection.browser import CollectionError, _cards_on_page, _matches_search, _page_signal
from collection.platforms import PLATFORMS, parse_listing_url
from collection.vision import VisionError, extract_card, parse_output


def model_fields(**overrides):
    return dict({
        "title":"MacBook Air 13 英寸 M4 16GB 512GB 天蓝色", "shop":"示例店", "series":"air",
        "attrs":{"size":"13 英寸","chip":"M4","memory":"16GB","storage":"512GB"},
        "price_fen":709900,"price_text":"¥7,099.00","price_kind":"exact","color":"天蓝色",
        "details":None,"available":None,"ambiguous":False,
        "evidence_text":"示例店 MacBook Air 13 英寸 M4 16GB 512GB 天蓝色 ¥7,099.00"
    }, **overrides)


class DestinationTests(TestCase):
    def test_pdd_document_redirect_during_card_lookup_rechecks_login_without_opening_a_window(self):
        try:
            from playwright.sync_api import Error
        except ImportError:
            self.skipTest("optional collector dependency unavailable")
        page = mock.Mock(url=PLATFORMS["pdd"].search("MacBook Air"))
        page.evaluate.side_effect = Error("Execution context was destroyed, most likely because of a navigation.")
        with mock.patch("collection.browser._page_signal", side_effect=[None, "login_required"]), \
                self.assertRaises(CollectionError) as caught:
            _cards_on_page(page, "pdd", "MacBook Air", 10, Path("."), require_search=True)
        self.assertEqual(caught.exception.code, "login_required")
        page.goto.assert_not_called()
        page.locator.assert_not_called()

    def test_taobao_search_encodes_spaces_for_the_visible_search_box(self):
        spec = PLATFORMS["taobao"]
        keyword = "MacBook Air M5 + 16GB"
        url = spec.search(keyword)
        self.assertEqual(url, "https://s.taobao.com/search?q=MacBook%20Air%20M5%20%2B%2016GB")
        self.assertTrue(_matches_search(url, spec, keyword))
        self.assertFalse(_matches_search(url.replace("%20", "%2B"), spec, keyword))

    def test_search_requires_one_matching_keyword_on_the_platform_search_path(self):
        for platform in ("jd", "taobao", "pdd"):
            spec = PLATFORMS[platform]
            query = "MacBook 天蓝色 +"
            original = spec.search(query)
            with self.subTest(platform=platform):
                self.assertTrue(_matches_search(original + "&tracking=1", spec, query))
                self.assertFalse(_matches_search(spec.search("iPhone"), spec, query))
                self.assertFalse(_matches_search(original + "&" + spec.query_parameter + "=other", spec, query))
                self.assertFalse(_matches_search(original.replace("https://", "https://unrelated."), spec, query))
                self.assertFalse(_matches_search(original.replace(spec.search_url, spec.search_url + "/home"), spec, query))

    def test_direct_hosts_only_with_product_numbers(self):
        samples = [
            ("jd", "https://item.jd.com/102.html?tracking=x", ("102","https://item.jd.com/102.html")),
            ("jd", "https://item.m.jd.com/product/103.html", ("103","https://item.m.jd.com/product/103.html")),
            ("taobao", "https://detail.tmall.com/item.htm?id=88&skuId=92&spm=x",
             ("88","https://detail.tmall.com/item.htm?id=88&skuId=92")),
            ("pdd", "https://mobile.yangkeduo.com/goods.html?goods_id=12",
             ("12","https://mobile.yangkeduo.com/goods.html?goods_id=12")),
        ]
        for platform,url,expected in samples:
            with self.subTest(url=url):
                self.assertEqual(parse_listing_url(platform,url),expected)
        for url in ["http://item.jd.com/123.html","https://item.jd.com.evil.invalid/123.html",
                    "https://user@item.jd.com/123.html","https://item.jd.com:443/123.html",
                    "https://item.jd.com/123.html\\@example.invalid","https://item.jd.com/search/123.html"]:
            with self.subTest(url=url):
                self.assertIsNone(parse_listing_url("jd",url))
        self.assertIsNone(parse_listing_url("jd","https://item.taobao.com/item.htm?id=123"))
        self.assertIsNone(parse_listing_url("taobao","https://item.taobao.com/item.htm?id=123&id=128"))
        self.assertIsNone(parse_listing_url("taobao","https://item.taobao.com/item.htm?id=123&skuId=abc"))
        self.assertIsNone(parse_listing_url("taobao","https://item.taobao.com/item.htm?id=123&skuId=1&sku_id=2"))


class VisionTests(TestCase):
    def test_parse_complete_evidence_and_ignore_untrusted_url(self):
        result = parse_output('```json\n'+json.dumps(model_fields(url="https://invalid.test"))+'\n```')
        self.assertEqual(result["price_kind"],"exact")
        self.assertEqual(result["price_fen"],709900)
        self.assertNotIn("url",result)

    def test_qualifiers_and_disagreement_override_model_price_label(self):
        for text,kind in [("¥6,299 起","from"),("6299~7099","from"),("会员专享 ¥7,099","conditional"),
                          ("券后 7099 元","conditional"),("月供599元","conditional"),
                          ("¥6,299","unknown"),("全网优惠","unknown")]:
            with self.subTest(text=text):
                self.assertEqual(parse_output(json.dumps(model_fields(price_text=text)))["price_kind"],kind)

    def test_unknown_or_conflicting_configuration_never_filled_from_search(self):
        blank_price = model_fields(price_text=None, price_kind=None, price_fen=None)
        self.assertEqual(parse_output(json.dumps(blank_price))["price_kind"], "unknown")
        plus_price = model_fields(price_text="PLUS专享 ¥7099")
        self.assertEqual(parse_output(json.dumps(plus_price))["price_kind"], "conditional")
        fields = model_fields(attrs={"size":None,"chip":None,"memory":None,"storage":None},ambiguous=True,
                              price_text="6299起",price_kind="from")
        output = parse_output(json.dumps(fields))
        self.assertIsNone(output["attrs"]["storage"])
        self.assertTrue(output["ambiguous"])
        for malformed in ['{}','<html>','[]',json.dumps(model_fields(price_fen=True)),
                          json.dumps(model_fields(ambiguous="false"))]:
            with self.assertRaises(VisionError):
                parse_output(malformed)

    def test_provider_call_is_image_only_and_retries_rate_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"card.png"
            path.write_bytes(b'\x89PNG\r\n\x1a\nfixture')
            card=SimpleNamespace(screenshot_path=path,keyword="NEVER_SEND_QUERY",url="https://never-send.invalid")
            response=mock.MagicMock()
            response.__enter__.return_value.read.return_value=json.dumps({
                "choices":[{"finish_reason":"stop","message":{"content":json.dumps(model_fields())}}]
            }).encode()
            limited=HTTPError("https://example.invalid",429,"limited",{},None)
            with mock.patch("collection.vision.urlopen", side_effect=[limited,response]) as http, \
                 mock.patch("collection.vision.time.sleep") as sleep:
                self.assertEqual(extract_card(card,api_key="test")["shop"],"示例店")
            self.assertEqual(http.call_count,2)
            sleep.assert_called_once()
            request=http.call_args[0][0]
            payload=json.loads(request.data)
            self.assertEqual(payload["model"],"glm-4.6v-flash")
            self.assertNotIn(card.keyword, str(payload))
            self.assertNotIn(card.url, str(payload))
            self.assertIn("data:image/png;base64,",str(payload))

    def test_missing_key(self):
        with self.assertRaisesRegex(VisionError,"ZHIPU_API_KEY"):
            extract_card(None,api_key="")


class CardCaptureTests(TestCase):
    """Run the actual Chromium renderer when the optional collector is installed."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        try:
            from playwright.sync_api import sync_playwright, Error
        except ImportError as exc:
            raise SkipTest("optional collector dependency unavailable") from exc
        cls.engine=sync_playwright().start()
        options={"headless":True}
        if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
            options["executable_path"]=os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
        try:
            cls.browser=cls.engine.chromium.launch(**options)
        except Error as exc:
            cls.engine.stop()
            if "Executable doesn't exist" in str(exc):
                raise SkipTest("install Chromium to run capture tests") from exc
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.engine.stop()
        super().tearDownClass()

    def setUp(self):
        self.page=self.browser.new_page()
        self.addCleanup(self.page.close)
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder=Path(self.tmp.name)

    def test_three_rendered_marketplace_lists_rank_own_links_without_navigation(self):
        samples=[
            ("jd","gl-item","https://item.jd.com/{}.html"),
            ("taobao","doubleCardWrapper--abc","https://item.taobao.com/item.htm?id={}"),
            ("pdd","goodsItem","https://mobile.yangkeduo.com/goods.html?goods_id={}"),
        ]
        for platform,cls,pattern in samples:
            with self.subTest(platform=platform):
                fragment="".join(f'<li class="{cls}"><a href="{pattern.format(i)}">MacBook Air {i} 元</a></li>' for i in range(11,15))
                self.page.set_content('<style>li {height:120px;background:#ccc} a{display:block;width:100%;height:60px}</style>'+fragment)
                cards=_cards_on_page(self.page,platform,"target",2,self.folder,wait_seconds=1)
                self.assertEqual([(x.rank,x.listing_id) for x in cards],[(1,"11"),(2,"12")])
                for card in cards:
                    self.assertEqual(card.url,pattern.format(card.listing_id))
                    self.assertEqual(card.screenshot_path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
                    self.assertIsNotNone(card.observed_at.tzinfo)
                self.assertEqual(self.page.url,"about:blank")

    def test_card_without_unique_link_remains_reviewable(self):
        self.page.set_content('<li class="gl-item" style="height:90px">混合商品 '
                              '<a href="https://item.jd.com/1.html">买商品一</a>'
                              '<a href="https://item.jd.com/2.html">买商品二</a></li>')
        card=_cards_on_page(self.page,"jd","kw",1,self.folder)[0]
        self.assertEqual((card.listing_id,card.url),("",""))

    def test_overlapping_cards_keep_their_own_pixels_and_unrelated_ui(self):
        self.page.context.set_offline(True)
        self.page.set_content("""
            <style>
                body { margin: 0 }
                .results { display: grid }
                .results article { position: absolute; width: 220px; height: 120px; }
                a { display: block; height: 24px }
                .first { background: #0000ff; }
                .first footer { position: absolute; bottom: 0; width: 100%; height: 24px; background: #00ff00 }
                .second { top: 100px; background: #ff0000 }
                #notice { position: fixed; left: 145px; top: 103px; width: 12px; height: 12px;
                          z-index: 3; background: #ffff00 }
                aside article { position: fixed; left: 175px; top: 103px; width: 50px; height: 48px;
                                box-sizing: border-box; padding-top: 22px; z-index: 4; background: #ff00ff }
            </style>
            <main class="results">
                <div><article class="first" data-sku="11"><a href="https://item.jd.com/11.html">商品一</a>
                    <footer>甲店</footer></article></div>
                <div><article class="second" data-sku="12"><a href="https://item.jd.com/12.html">商品二</a>乙店</article></div>
            </main>
            <div id="notice" aria-label="页面提示"></div>
            <aside role="list"><article data-sku="13">其他列表</article></aside>
        """)
        cards = _cards_on_page(self.page, "jd", "sample", 2, self.folder, wait_seconds=1)
        self.assertEqual([card.listing_id for card in cards], ["11", "12"])
        images = [base64.b64encode(card.screenshot_path.read_bytes()).decode("ascii") for card in cards]
        pixels = self.page.evaluate("""async images => Promise.all(images.map(async (png, index) => {
            const img = new Image();
            img.src = 'data:image/png;base64,' + png;
            await img.decode();
            const canvas = document.createElement('canvas');
            canvas.width = img.width;
            canvas.height = img.height;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(img, 0, 0);
            const y = index === 0 ? 110 : 10;
            return [120, 150, 200].map(x => [...ctx.getImageData(x, y, 1, 1).data].slice(0, 3));
        }))""", images)
        self.assertEqual(pixels, [
            [[0, 255, 0], [255, 255, 0], [255, 0, 255]],
            [[255, 0, 0], [255, 255, 0], [255, 0, 255]],
        ])
        self.assertEqual(self.page.locator("article").evaluate_all(
            "cards => cards.map(el => getComputedStyle(el).opacity)"), ["1", "1", "1"])

    def test_empty_login_and_verification_have_different_outcomes(self):
        for text,code in [("未找到相关商品","no_results"),("登录后查看搜索结果","login_required"),
                          ("请完成安全验证","verification_required"),("加载失败","unrecognized_layout")]:
            with self.subTest(code=code):
                self.page.set_content('<p>'+text+'</p>')
                with self.assertRaises(CollectionError) as caught:
                    _cards_on_page(self.page,"taobao","q",1,self.folder,wait_seconds=0)
                self.assertEqual(caught.exception.code,code)


    def test_login_iframe_obscures_list_but_hidden_frame_is_not_a_gate(self):
        self.page.route("https://login.taobao.com/**", lambda route: route.fulfill(
            status=200, content_type="text/html", body="<p>扫码登录</p>"))
        self.page.set_content('<p>淘宝，亲请登录</p><iframe src="https://login.taobao.com/member/login.jhtml" '
                              'style="position:fixed;top:130px;left:100px;width:420px;height:350px"></iframe>')
        self.assertEqual(_page_signal(self.page), "login_required")
        self.page.locator("iframe").evaluate('el=>el.style.visibility="hidden"')
        self.assertIsNone(_page_signal(self.page))

    def test_interactive_session_can_wait_for_operator_to_clear_gate(self):
        self.page.set_content('<li class="gl-item" style="height:80px"><a '
                              'href="https://item.jd.com/20.html">MacBook Air 6999 元</a></li>')
        with mock.patch("collection.browser._page_signal", side_effect=["verification_required", None]), \
             mock.patch("collection.browser.sys.stderr"):
            card = _cards_on_page(self.page, "jd", "sample", 1, self.folder, interactive=True)[0]
        self.assertEqual(card.listing_id, "20")

    def _return_from_login(self, *, correct_keyword):
        spec = replace(PLATFORMS["jd"], search_url="https://search.market.test/Search")
        override = mock.patch.dict(PLATFORMS, {"jd": spec})
        override.start()
        self.addCleanup(override.stop)
        self.page.context.set_offline(True)
        target = spec.search("MacBook Air")
        restored_url = target if correct_keyword else spec.search("iPhone")
        home = "https://www.market.test/"
        recommendation = '<li class="gl-item" style="height:90px"><a href="https://item.jd.com/99.html">推荐商品 99 元</a></li>'
        submitted = []
        def route_request(route):
            url = route.request.url
            if url == target:
                submitted.append(url)
                if len(submitted) == 1:
                    html = f'<p>登录后才能搜索</p><script>setTimeout(()=>location.replace("{home}"), 200)</script>'
                elif restored_url == target:
                    html = '<li class="gl-item" style="height:90px"><a href="https://item.jd.com/20.html">MacBook Air 6999 元</a></li>'
                else:
                    html = f'<script>history.replaceState(null, "", "{restored_url}")</script>' + recommendation
            elif url == home:
                html = recommendation
            else:
                route.abort()
                return
            route.fulfill(status=200, content_type="text/html", body=html)
        self.page.route("**/*", route_request)
        self.page.goto(target)
        return target, submitted

    def test_login_homepage_restores_search_and_captures_only_its_cards(self):
        target, submitted = self._return_from_login(correct_keyword=True)
        with mock.patch("collection.browser.sys.stderr"):
            cards = _cards_on_page(self.page, "jd", "MacBook Air", 1, self.folder,
                                   require_search=True, interactive=True, wait_seconds=1)
        self.assertEqual([card.listing_id for card in cards], ["20"])
        self.assertEqual(submitted, [target, target])

    def test_return_to_another_keyword_after_restore_is_an_error(self):
        target, submitted = self._return_from_login(correct_keyword=False)
        with mock.patch("collection.browser.sys.stderr"), self.assertRaises(CollectionError) as caught:
            _cards_on_page(self.page, "jd", "MacBook Air", 1, self.folder,
                           require_search=True, interactive=True, wait_seconds=1)
        self.assertEqual(caught.exception.code, "search_context_mismatch")
        self.assertEqual(submitted, [target, target])
        self.assertFalse(list(self.folder.glob("*.png")))
