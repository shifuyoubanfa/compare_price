"""Capture visible search cards. This collector never follows a product link."""
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from .platforms import PLATFORMS, parse_listing_url


class CollectionError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CapturedCard:
    platform: str
    keyword: str
    rank: int
    listing_id: str
    url: str
    screenshot_path: Path
    observed_at: datetime


# Operate only on rendered elements. Some commerce pages use opaque CSS class
# names: in that case a visible product anchor is a second card-boundary signal.
_MARK_CARDS = """({selectors, linkSelector}) => {
    const visible = element => {
        const box = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        return box.width > 20 && box.height > 16 && style.visibility !== 'hidden' && style.display !== 'none';
    };
    function links(el, selector) {
        const matches = [...el.querySelectorAll(selector)];
        if (el.matches(selector)) matches.unshift(el);
        return matches.filter(visible);
    }
    function key(link) {
        const u = new URL(link.href);
        return u.host + u.pathname + '|' + (u.searchParams.get('id') || u.searchParams.get('goods_id') || '');
    }
    function hasContent(el) {
        const h = el.getBoundingClientRect().height;
        return h > 35 && h < 1500 && visible(el) && el.innerText.trim().length > 1;
    }
    const roots = [];
    const add = el => {
        if (!roots.some(current => current.contains(el) || el.contains(current))) roots.push(el);
    };
    for (const s of selectors) {
        for (const el of document.querySelectorAll(s)) {
            if (hasContent(el)) add(el);
        }
    }
    for (const a of document.querySelectorAll(linkSelector)) {
        if (!visible(a) || roots.some(r => r.contains(a))) continue;
        let el = a;
        for (let level = 0; level < 6 && el && el !== document.body; level++, el=el.parentElement) {
            const ids = new Set(links(el, linkSelector).map(key));
            if (ids.size > 1) break;
            if (hasContent(el) && el.querySelector('img') && /[0-9]/.test(el.innerText)) {
                add(el); break;
            }
        }
    }
    roots.sort((a,b) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
    document.querySelectorAll('[data-compare-card-index]').forEach(el=>el.removeAttribute('data-compare-card-index'));
    return roots.map((el,index) => {
        el.setAttribute('data-compare-card-index',String(index));
        return {index, links:links(el,'a[href]').map(a=>a.href), text:el.innerText.slice(0,500)};
    });
}"""


def _gate_for_url(url):
    target = urlsplit(url)
    host = target.hostname or ""
    domains = ("jd.com", "taobao.com", "tmall.com", "yangkeduo.com", "pinduoduo.com")
    if not any(host == site or host.endswith("." + site) for site in domains):
        return None
    if host in {"passport.jd.com", "passport.m.jd.com", "login.taobao.com", "login.m.taobao.com",
                "login.tmall.com"} or target.path.endswith("/login.html"):
        return "login_required"
    if host == "cfe.m.jd.com" or "/punish" in target.path or "/captcha" in target.path:
        return "verification_required"
    return None


def _page_signal(page):
    signal = _gate_for_url(page.url)
    if signal:
        return signal
    # Taobao can keep the search URL and put login in a cross-origin overlay.
    # Preloaded/hidden login and analytics frames must not suppress real cards.
    title, body, frame_urls = page.evaluate("""() => {
        const shown = [...document.querySelectorAll('iframe[src]')].filter(el => {
            const r=el.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
            return r.width>150 && r.height>100 && document.elementFromPoint(x,y)===el;
        }).map(el=>el.src);
        return [document.title, (document.body?.innerText || '').slice(0,2000), shown];
    }""")
    for url in frame_urls:
        frame_signal = _gate_for_url(url)
        if frame_signal:
            return frame_signal
    if any(x in title + body for x in ("拖动滑块", "请完成安全验证", "请完成下方验证", "访问被限制",
                                      "验证码拦截", "请完成验证后继续", "人机验证")):
        return "verification_required"
    if any(x in title for x in ("用户登录", "用户登陆", "淘宝网 - 登录", "登录 - 拼多多")) or any(
        x in body for x in ("登录后查看搜索结果", "登录后才能搜索", "登录后查看更多商品")
    ):
        return "login_required"
    if any(x in body for x in ("没有找到相关商品","未找到相关商品","未搜索到相关商品","没有搜索到相关商品",
                               "暂时没有搜索结果","没有相关搜索结果")):
        return "no_results"
    return None


_SIGNAL_HINTS = {
    "login_required": "平台需要正常登录才能读取搜索列表",
    "verification_required": "搜索页出现平台访问验证",
    "no_results": "搜索页报告没有相关商品",
}


def _cards_on_page(page, platform, keyword, limit, folder, *, wait_seconds=12, interactive=False):
    spec = PLATFORMS[platform]
    deadline = time.monotonic() + wait_seconds
    login_deadline = None
    seen = set()
    captured = []
    idle_rounds = 0
    while True:
        signal = _page_signal(page)
        if signal:
            if signal == "no_results" and captured:
                break
            if interactive and signal in {"login_required", "verification_required"}:
                if login_deadline is None:
                    print(f"{_SIGNAL_HINTS[signal]}。可在当前浏览器手动完成，最多等待 90 秒。", file=sys.stderr)
                    login_deadline = time.monotonic() + 90
                if time.monotonic() < login_deadline:
                    page.wait_for_timeout(750)
                    continue
            raise CollectionError(signal, _SIGNAL_HINTS[signal])
        if login_deadline is not None:
            deadline = time.monotonic() + wait_seconds
            login_deadline = None
        nodes = page.evaluate(_MARK_CARDS, {"selectors": spec.card_selectors,
                                             "linkSelector": spec.link_selectors})
        before = len(captured)
        occurrences = {}
        for node in nodes:
            # A card with multiple different targets has no trusted purchase destination.
            destinations = {d for u in node["links"] if (d := parse_listing_url(platform, u))}
            listing_id, url = next(iter(destinations)) if len(destinations) == 1 else ("", "")
            identity = url or node["text"]
            ordinal = occurrences.get(identity, 0)
            occurrences[identity] = ordinal + 1
            if (identity, ordinal) in seen:
                continue
            seen.add((identity, ordinal))
            rank = len(captured) + 1
            locator = page.locator(f'[data-compare-card-index="{node["index"]}"]')
            locator.scroll_into_view_if_needed(timeout=4000)
            locator.evaluate("""async el => {
                const imgs = [...el.querySelectorAll('img')].filter(im => im.currentSrc || im.src);
                await Promise.race([Promise.allSettled(imgs.map(im=>im.decode())),
                                    new Promise(done=>setTimeout(done,1100))]);
            }""")
            evidence = folder / f"{rank:02d}.png"
            locator.screenshot(path=str(evidence), type="png", timeout=6000, animations="disabled",
                               scale="css")
            # A lazy/virtualized result may have been reused during the screenshot.
            # Reject the observation if the card is no longer bound to this destination.
            after = locator.evaluate("""el => {
                const visible = a => { const b = a.getBoundingClientRect(); return b.width > 20 &&
                    b.height > 16 && getComputedStyle(a).visibility !== 'hidden' };
                return [...(el.matches('a[href]') ? [el] : []), ...el.querySelectorAll('a[href]')]
                    .filter(visible).map(a=>a.href);
            }""", timeout=4000)
            if {d for u in after if (d := parse_listing_url(platform, u))} != destinations:
                listing_id, url = "", ""
            captured.append(CapturedCard(platform, keyword, rank, listing_id, url, evidence,
                                         datetime.now(timezone.utc)))
            if len(captured) == limit:
                return captured
        idle_rounds = idle_rounds + 1 if len(captured) == before else 0
        if (captured and idle_rounds >= 3) or time.monotonic() >= deadline:
            break
        page.evaluate("() => window.scrollBy(0, Math.max(400, window.innerHeight * 0.8))")
        page.wait_for_timeout(500)
    if not captured:
        raise CollectionError("unrecognized_layout", "未能识别商品卡片；请核对页面结构或平台访问状态")
    return captured


def capture_search(platform, keyword, *, limit, evidence_dir, profile_dir=None, headed=False):
    if platform not in PLATFORMS or not isinstance(keyword, str) or not keyword.strip():
        raise ValueError("平台或搜索词无效")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("每个平台的商品卡片数量必须在 1 到 100 之间")
    try:
        from playwright.sync_api import Error, TimeoutError, sync_playwright
    except ImportError as exc:
        raise CollectionError("browser_missing", "请安装项目的采集依赖及 Chromium") from exc
    output = Path(evidence_dir) / platform / uuid4().hex
    output.mkdir(parents=True, exist_ok=False)
    launch = {"headless": not headed}
    executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if executable:
        launch["executable_path"] = executable
    if platform == "pdd":
        options = {"viewport": {"width": 430, "height": 880}, "is_mobile": True, "has_touch": True}
    else:
        options = {"viewport": {"width": 1400, "height": 950}}
    try:
        with sync_playwright() as p:
            if profile_dir is not None:
                profile = Path(profile_dir) / platform
                profile.mkdir(parents=True, exist_ok=True)
                context = p.chromium.launch_persistent_context(str(profile), **launch, **options)
            else:
                browser = p.chromium.launch(**launch)
                context = browser.new_context(**options)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                response = page.goto(PLATFORMS[platform].search(keyword.strip()), timeout=30000,
                                     wait_until="domcontentloaded")
                if response and response.status >= 400:
                    code = "access_denied" if response.status in (401,403,429) else "http_error"
                    raise CollectionError(code, f"搜索入口返回 HTTP {response.status}")
                return _cards_on_page(page, platform, keyword, limit, output,
                                      interactive=headed and profile_dir is not None)
            finally:
                context.close()
    except TimeoutError as exc:
        raise CollectionError("browser_timeout", "搜索页或卡片渲染超时") from exc
    except Error as exc:
        if "Executable doesn't exist" in str(exc):
            raise CollectionError("browser_missing", "请运行 python -m playwright install chromium") from exc
        raise CollectionError("browser_error", "浏览器未能完成搜索列表采集") from exc
