"""Capture visible search cards. This collector never follows a product link."""
import os
import sys
import time
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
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
    function resultList(el) {
        const parent = el.parentElement;
        const explicit = parent.closest('ul,ol,[role="list"],[role="grid"]');
        if (explicit) return explicit;
        // Some lists use a CSS grid with a wrapper around each card.
        for (let box=parent; box && box!==document.body; box=box.parentElement) {
            const layout = getComputedStyle(box).display;
            if (['grid','inline-grid','flex','inline-flex'].includes(layout)
                    && roots.some(other=>other!==el && box.contains(other))) return box;
            if (box.matches('main,section,aside,nav,header,footer')) break;
        }
        return parent;
    }
    const listIds = new Map();
    return roots.map((el,index) => {
        const list = resultList(el);
        if (!listIds.has(list)) listIds.set(list, listIds.size);
        const listId = listIds.get(list);
        const marker = listId + '-' + index;
        el.setAttribute('data-compare-card-index', marker);
        return {marker, listId, links:links(el,'a[href]').map(a=>a.href), text:el.innerText.slice(0,500)};
    });
}"""


def _gate_for_url(url):
    target = urlsplit(url)
    host = target.hostname or ""
    domains = ("jd.com", "taobao.com", "tmall.com", "yangkeduo.com", "pinduoduo.com")
    if not any(host == site or host.endswith("." + site) for site in domains):
        return None
    if host in {"passport.jd.com", "passport.m.jd.com", "plogin.m.jd.com", "login.taobao.com",
                "login.m.taobao.com", "login.tmall.com"} or target.path.endswith("/login.html"):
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
    if "访问频繁导致无法搜索，请稍后再试" in body:
        return "access_denied"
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
    "access_denied": "平台提示访问频繁导致无法搜索，请稍后再试",
    "login_required": "平台需要正常登录才能读取搜索列表",
    "verification_required": "搜索页出现平台访问验证",
    "no_results": "搜索页报告没有相关商品",
}


def _matches_search(url, spec, keyword):
    target = urlsplit(spec.search_url)
    try:
        current = urlsplit(url)
        query = parse_qs(current.query, keep_blank_values=True, max_num_fields=200)
    except ValueError:
        return False
    return (current.scheme == target.scheme and current.netloc.lower() == target.netloc
            and current.path.rstrip("/") == target.path.rstrip("/")
            and query.get(spec.query_parameter) == [keyword.strip()])


def _open_search(page, url):
    response = page.goto(url, timeout=30000, wait_until="domcontentloaded")
    if response and response.status >= 400:
        code = "access_denied" if response.status in (401, 403, 429) else "http_error"
        raise CollectionError(code, f"搜索入口返回 HTTP {response.status}")


def _document_changed(exc):
    message = str(exc).lower()
    return "execution context was destroyed" in message or "cannot find context with specified id" in message


@dataclass
class ManualWait:
    used: bool = False


def _cards_on_page(page, platform, keyword, limit, folder, *, wait_seconds=12, interactive=False,
                   require_search=False, manual_wait=None):
    from playwright.sync_api import Error

    spec = PLATFORMS[platform]
    deadline = time.monotonic() + wait_seconds
    login_deadline = None
    waiting_signal = None
    if manual_wait is None:
        manual_wait = ManualWait()
    login_wait = int(os.environ.get("PRICE_MANUAL_WAIT_SECONDS", "90")) if interactive else 0
    if interactive and not 1 <= login_wait <= 3600:
        raise ValueError("PRICE_MANUAL_WAIT_SECONDS 应为 1 到 3600 秒")
    seen = set()
    captured = []
    idle_rounds = 0
    restored_search = False
    navigation_retries = 0
    while True:
        try:
            signal = _page_signal(page)
            on_search = not require_search or _matches_search(page.url, spec, keyword)
            nodes = []
            if not signal and on_search:
                nodes = page.evaluate(_MARK_CARDS, {"selectors": spec.card_selectors,
                                                   "linkSelector": spec.link_selectors})
        except Error as exc:
            # PDD may replace the search document with its login page during a DOM read.
            # Recheck the new document and its URL before accepting any cards.
            if not _document_changed(exc) or navigation_retries >= 3:
                raise
            navigation_retries += 1
            page.wait_for_timeout(200)
            continue
        if signal == "access_denied":
            raise CollectionError(signal, _SIGNAL_HINTS[signal])
        if signal in {"login_required", "verification_required"}:
            if interactive and not manual_wait.used:
                manual_wait.used = True
                waiting_signal = signal
                print(f"{_SIGNAL_HINTS[signal]}。本批次仅等待一次，最多 {login_wait} 秒。", file=sys.stderr)
                login_deadline = time.monotonic() + login_wait
            if waiting_signal == signal and time.monotonic() < login_deadline:
                page.wait_for_timeout(750)
                continue
            raise CollectionError(signal, _SIGNAL_HINTS[signal])
        if waiting_signal is not None:
            waiting_signal = None
            deadline = time.monotonic() + wait_seconds
        if not on_search:
            # A completed login sometimes lands on the homepage or a previous search.
            if restored_search or captured:
                raise CollectionError("search_context_mismatch", "当前页面与请求的平台搜索入口或关键词不一致")
            restored_search = True
            _open_search(page, spec.search(keyword.strip()))
            deadline = time.monotonic() + wait_seconds
            continue
        if signal == "no_results":
            if captured:
                break
            raise CollectionError(signal, _SIGNAL_HINTS[signal])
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
            target = f'[data-compare-card-index="{node["marker"]}"]'
            locator = page.locator(target)
            locator.scroll_into_view_if_needed(timeout=4000)
            locator.evaluate("""async el => {
                const imgs = [...el.querySelectorAll('img')].filter(im => im.currentSrc || im.src);
                await Promise.race([Promise.allSettled(imgs.map(im=>im.decode())),
                                    new Promise(done=>setTimeout(done,1100))]);
            }""")
            evidence = folder / f"{rank:02d}.png"
            # Keep the full card box while preventing adjacent list cards from painting inside it.
            peers = f'[data-compare-card-index^="{node["listId"]}-"]:not({target})'
            locator.screenshot(path=str(evidence), type="png", timeout=6000, animations="disabled",
                               scale="css", style=f"{peers} {{ opacity: 0 !important; }}")
            # A lazy/virtualized result may have been reused during the screenshot.
            # Reject the observation if the card is no longer bound to this destination.
            after = locator.evaluate("""el => {
                const visible = a => { const b = a.getBoundingClientRect(); return b.width > 20 &&
                    b.height > 16 && getComputedStyle(a).visibility !== 'hidden' };
                return [...(el.matches('a[href]') ? [el] : []), ...el.querySelectorAll('a[href]')]
                    .filter(visible).map(a=>a.href);
            }""", timeout=4000)
            if require_search and not _matches_search(page.url, spec, keyword):
                evidence.unlink(missing_ok=True)
                gate = _gate_for_url(page.url)
                if gate:
                    raise CollectionError(gate, _SIGNAL_HINTS[gate])
                raise CollectionError("search_context_mismatch", "截图时页面已离开请求的搜索结果")
            if {d for u in after if (d := parse_listing_url(platform, u))} != destinations:
                listing_id, url = "", ""
            captured.append(CapturedCard(platform, keyword, rank, listing_id, url, evidence,
                                         datetime.now(timezone.utc)))
            if len(captured) == limit:
                return captured
        idle_rounds = idle_rounds + 1 if len(captured) == before else 0
        if (captured and idle_rounds >= 3) or time.monotonic() >= deadline:
            break
        try:
            page.evaluate("() => window.scrollBy(0, Math.max(400, window.innerHeight * 0.8))")
        except Error as exc:
            if not _document_changed(exc) or navigation_retries >= 3:
                raise
            navigation_retries += 1
        page.wait_for_timeout(500)
    if not captured:
        raise CollectionError("unrecognized_layout", "未能识别商品卡片；请核对页面结构或平台访问状态")
    return captured


class PlatformSession(ExitStack):
    """Open a browser lazily, then keep its page and manual-wait allowance for this platform."""
    def __init__(self, platform, profile_dir=None, headed=False):
        super().__init__()
        self.platform = platform
        self.profile_dir = profile_dir
        self.headed = headed
        self.manual_wait = ManualWait()
        self.page = None

    def get_page(self):
        if self.page is not None:
            return self.page
        from playwright.sync_api import sync_playwright

        engine = self.enter_context(sync_playwright())
        launch = {"headless": not self.headed}
        executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
        if executable:
            launch["executable_path"] = executable
        if self.platform == "pdd":
            options = {"viewport": {"width": 430, "height": 880}, "is_mobile": True, "has_touch": True}
        else:
            options = {"viewport": {"width": 1400, "height": 950}}
        if self.profile_dir is not None:
            profile = Path(self.profile_dir) / self.platform
            profile.mkdir(parents=True, exist_ok=True)
            context = engine.chromium.launch_persistent_context(str(profile), **launch, **options)
        else:
            browser = engine.chromium.launch(**launch)
            self.callback(browser.close)
            context = browser.new_context(**options)
        self.callback(context.close)
        self.page = context.pages[0] if context.pages else context.new_page()
        return self.page


def capture_search(platform, keyword, *, limit, evidence_dir, profile_dir=None, headed=False, session=None):
    if platform not in PLATFORMS or not isinstance(keyword, str) or not keyword.strip():
        raise ValueError("平台或搜索词无效")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("每个平台的商品卡片数量必须在 1 到 100 之间")
    try:
        from playwright.sync_api import Error, TimeoutError
    except ImportError as exc:
        raise CollectionError("browser_missing", "请安装项目的采集依赖及 Chromium") from exc
    output = Path(evidence_dir) / platform / uuid4().hex
    output.mkdir(parents=True, exist_ok=False)
    try:
        scope = nullcontext(session) if session is not None else PlatformSession(platform, profile_dir, headed)
        with scope as active:
            if active.platform != platform:
                raise ValueError("浏览器会话与采集平台不一致")
            page = active.get_page()
            _open_search(page, PLATFORMS[platform].search(keyword.strip()))
            return _cards_on_page(page, platform, keyword, limit, output, manual_wait=active.manual_wait,
                                  interactive=active.headed and active.profile_dir is not None, require_search=True)
    except TimeoutError as exc:
        raise CollectionError("browser_timeout", "搜索页或卡片渲染超时") from exc
    except Error as exc:
        if "Executable doesn't exist" in str(exc):
            raise CollectionError("browser_missing", "请运行 python -m playwright install chromium") from exc
        raise CollectionError("browser_error", "浏览器未能完成搜索列表采集") from exc
