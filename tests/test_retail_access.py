from unittest import TestCase
from unittest.mock import Mock

from collection.browser import CollectionError, _cards_on_page, _gate_for_url
from collection.platforms import PLATFORMS


class RetailAccessTests(TestCase):
    def test_jd_mobile_search_redirect_requires_normal_login(self):
        self.assertEqual(_gate_for_url("https://plogin.m.jd.com/login/login"), "login_required")
        self.assertIsNone(_gate_for_url("https://so.m.jd.com/ware/search.action?keyword=MacBook"))

    def test_rendered_search_rate_limit_stops_without_waiting_for_login(self):
        page = Mock(url=PLATFORMS["jd"].search("MacBook"))
        page.evaluate.return_value = ("MacBook - 商品搜索 - 京东", "抱歉由于访问频繁导致无法搜索，请稍后再试！", [])
        with self.assertRaises(CollectionError) as caught:
            _cards_on_page(page, "jd", "MacBook", 10, None, interactive=True, require_search=True)
        self.assertEqual(caught.exception.code, "access_denied")
        self.assertIn("访问频繁", caught.exception.message)
        page.goto.assert_not_called()
        page.wait_for_timeout.assert_not_called()
        page.locator.assert_not_called()
