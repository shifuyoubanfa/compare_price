"""Retail search entry points and allow-listed product links found on result cards."""
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit


@dataclass(frozen=True)
class Marketplace:
    search_url: str
    query_parameter: str
    card_selectors: tuple[str, ...]
    link_selectors: str

    def search(self, keyword: str) -> str:
        # Taobao's search frontend preserves '+' as a literal character in its search box.
        query = urlencode({self.query_parameter: keyword}, quote_via=quote)
        return f"{self.search_url}?{query}"


PLATFORMS = {
    "jd": Marketplace(
        "https://search.jd.com/Search", "keyword",
        ("li.gl-item", '[class*="goodsListItem"]', '[class*="plugin_goodsCard"]', "[data-sku]"),
        'a[href*="item.jd.com/"],a[href*="item.m.jd.com/"]',
    ),
    "taobao": Marketplace(
        "https://s.taobao.com/search", "q",
        ('[class*="doubleCardWrapper"]', '[class*="doubleCard--"]',
         '[class*="DoubleCard--"]', '[class*="Card--doubleCard"]', ".m-itemlist .item"),
        'a[href*="item.taobao.com/"],a[href*="detail.tmall.com/"],'
        'a[href*="h5.m.taobao.com/"],a[href*="detail.m.tmall.com/"]',
    ),
    "pdd": Marketplace(
        "https://mobile.yangkeduo.com/search_result.html", "search_key",
        ('[class*="goodsItem"]', '[class*="GoodsItem"]', '[class*="goods-item"]',
         '[class*="goods_card"]', '[class*="goods-card"]'),
        'a[href*="goods.html?"],a[href*="goods1.html?"],a[href*="goods2.html?"]',
    ),
}


def parse_listing_url(platform: str, url: str) -> tuple[str, str] | None:
    """Recognize concrete destinations, discarding tracking, never following redirects."""
    if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 33 or c == "\\" for c in url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.netloc.lower() != parts.hostname:
            return None
        params = parse_qs(parts.query, keep_blank_values=True, max_num_fields=100)
    except ValueError:
        return None

    def numeric(key):
        values = params.get(key, ())
        return values[0] if len(values) == 1 and re.fullmatch(r"[0-9]{1,32}", values[0]) else None

    host, path = parts.hostname, parts.path
    query = {}
    if platform == "jd":
        match = None
        if host == "item.jd.com":
            match = re.fullmatch(r"/([0-9]{1,32})\.html", path)
        elif host == "item.m.jd.com":
            match = re.fullmatch(r"/product/([0-9]{1,32})\.html", path)
        if not match:
            return None
        product_id = match[1]
    elif platform == "taobao":
        paths = {
            "item.taobao.com": "/item.htm", "detail.tmall.com": "/item.htm",
            "h5.m.taobao.com": "/awp/core/detail.htm", "detail.m.tmall.com": "/item.htm",
        }
        if paths.get(host) != path or not (product_id := numeric("id")):
            return None
        query["id"] = product_id
    elif platform == "pdd":
        if host != "mobile.yangkeduo.com" or not re.fullmatch(r"/goods[12]?\.html", path):
            return None
        if not (product_id := numeric("goods_id")):
            return None
        query["goods_id"] = product_id
    else:
        return None
    for key in ("skuId", "sku_id"):
        if key in params:
            if not (sku := numeric(key)):
                return None
            query[key] = sku
    if "skuId" in query and "sku_id" in query and query["skuId"] != query["sku_id"]:
        return None
    canonical = urlunsplit(("https", host, path, urlencode(query), ""))
    return product_id, canonical
