"""Only observations tied to one visible exact configuration can become live quotes."""

import hashlib
import json
import re
import unicodedata
from datetime import timedelta, timezone as utc_timezone
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from collection.platforms import parse_listing_url

from .catalog import APPLE_FINISHES, DIMS, catalog_keywords, normalize
from .models import Listing, Mode, Observation, Variant
from .part_numbers import quote_by_part

__all__ = ["catalog_keywords", "ingest_observation", "fresh_offers", "current_listings"]

CONDITIONAL = re.compile(r"起|券|补贴|国补|优惠后|PLUS|会员|以旧换新|到手|拼单|拼团|分期|每期|预估|预售|定金|满减|限新|返现|[~～至]|\d\s*[-–—]\s*[¥￥]?\s*\d", re.I)
OTHER_GOODS = re.compile(r"二手|翻新|租赁|出租|准新|配件|保护壳|保护套|保护膜|键盘膜|贴膜|扩容机")
PRICE_AMOUNT = re.compile(r"(?<![\d.,])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?(?![\d.,])")
PRICE_PREFIX = re.compile(r"(?:展示价|标价|售价|价格|商品价|现价|单价|价格为|人民币|RMB|CNY|[¥￥元：:\s])+",
                          re.IGNORECASE)
# The catalog uses Apple's marketed whole-inch size; cards often print the panel diagonal.
PANEL_SIZES = {("air", "13.6"): "13", ("air", "15.3"): "15",
               ("pro", "14.2"): "14", ("pro", "16.2"): "16"}
# In “16/24G” or “13/15寸” the first number shares the second number's unit.
SHARED_UNIT_OPTIONS = re.compile(
    r"(?<![ma\d.])\d+(?:\.\d+)?\s*[/、或~至–—-]\s*\d+(?:\.\d+)?\s*(?:[gt]b?(?![a-z])|英寸|吋|寸)"
)


def current_listings(mode):
    qs = Listing.objects.filter(mode=mode, active=True, variant__mode=mode).select_related("variant__series")
    if mode == Mode.LIVE:
        cutoff = timezone.now() - timedelta(hours=settings.OFFER_TTL_HOURS)
        qs = qs.filter(observed_at__gte=cutoff)
    return qs


def fresh_offers(variant):
    offers = current_listings(variant.mode).filter(variant=variant).order_by("price_fen", "pk")
    per_shop = {}
    for offer in offers:
        per_shop.setdefault((offer.platform, normalize(offer.shop)), offer)
    return list(per_shop.values())


def _hardware(text):
    text = normalize(text).replace("中央处理器", "cpu").replace("图形处理器", "gpu")
    return text.replace("核心", "核")


def _details_supported(details, evidence):
    if not details:
        return True
    hardware = _hardware(details)
    observed = _hardware(evidence)
    if hardware in observed:
        return True
    # Accept either order, e.g. “10核CPU” and “CPU 10核”, and only these exact binnings.
    parts = re.findall(r"(\d+)核(cpu|gpu)", hardware)
    remainder = re.sub(r"\d+核(?:cpu|gpu)|[·,/、+]", "", hardware)
    return bool(parts) and not remainder and all(
        re.search(rf"(?<!\d){count}核{kind}|{kind}{count}核", observed)
        for count, kind in parts
    )


def _visible_capacities(original):
    units = r"(?<![\d.])(\d+)\s*(gb?|tb?)(?![a-z])"
    values = {n + unit[0] + "b" for n, unit in re.findall(units, original)}
    # Chinese retail cards commonly abbreviate 16GB + 256GB to “16+256G”.
    for memory, storage, unit in re.findall(r"(?<![\d.])(\d+)\s*\+\s*(\d+)\s*(gb?|tb?)(?![a-z])", original):
        values.update((memory + "gb", storage + unit[0] + "b"))
    return values


def _panel_size(series, diagonal):
    return PANEL_SIZES.get((series, diagonal), diagonal) + "英寸"


def _normalized_card_attrs(attrs, series):
    # Match each complete extracted field. A bare number or a list of options is inconclusive.
    values = {"chip": normalize(attrs["chip"])}
    size = re.fullmatch(r"([1-9]\d?(?:\.\d+)?)\s*(?:英寸|吋|寸)",
                        unicodedata.normalize("NFKC", attrs["size"]).strip())
    if not size:
        return None
    values["size"] = _panel_size(series, size[1])
    for key in ("memory", "storage"):
        capacity = re.fullmatch(r"([1-9]\d*)\s*([gt])b?",
                                unicodedata.normalize("NFKC", attrs[key]).strip().casefold())
        if not capacity:
            return None
        values[key] = capacity[1] + capacity[2] + "b"
    return values


def _quote_variant(record):
    attrs = record.get("attrs")
    title = record.get("title")
    evidence = record.get("evidence_text")
    shop = record.get("shop")
    if not all(isinstance(x, str) and x.strip() for x in (title, evidence, shop)) or len(shop) > 200:
        return None, "缺少店名、标题或可见原文"
    if record.get("ambiguous") is not False or record.get("available") is False:
        return None, "配置不唯一或明确无货"
    color, series = record.get("color"), record.get("series")
    visible = normalize(evidence)
    shop_name = normalize(shop)
    badges = {"apple授权经销商", "苹果授权经销商", "授权经销商", "官方授权", "品牌授权", "自营", "京东物流"}
    if shop_name in badges | {"未知", "未知店铺", "unknown", "null"} or shop_name not in visible or OTHER_GOODS.search(title):
        return None, "可见内容不能确认店铺或整机"
    if record.get("price_kind") != "exact":
        return None, "价格有条件或未知"
    price, label = record.get("price_fen"), record.get("price_text")
    if type(price) is not int or not 0 < price < 10**12 or not isinstance(label, str):
        return None, "金额或价格标签无效"
    if CONDITIONAL.search(label):
        return None, "价格含条件或区间"
    amounts = PRICE_AMOUNT.findall(label)
    if len(amounts) != 1 or Decimal(amounts[0].replace(",", "")) * 100 != price:
        return None, "标价与整数分不一致"
    amount_token = re.escape(normalize(amounts[0]))
    terms = r"(?:券后|会员价|plus(?:价|专享)?|国补后?|补贴后|优惠后|到手价|拼单价|定金|每期)"
    qualified_amount = re.search(rf"{terms}[¥￥:]?{amount_token}|{amount_token}(?:元)?(?:起|{terms})", visible)
    if qualified_amount or PRICE_PREFIX.sub("", label.replace(amounts[0], "", 1)) or normalize(label) not in visible:
        return None, "原文未明确显示该单价"
    by_part = quote_by_part(record, PANEL_SIZES)
    if by_part is not None:
        return by_part
    if not isinstance(attrs, dict) or any(not isinstance(attrs.get(k), str) or not attrs[k] for k in DIMS):
        return None, "四项基础配置不完整"
    if not isinstance(color, str) or not color.strip() or not isinstance(series, str):
        return None, "颜色或系列未知"
    original = unicodedata.normalize("NFKC", evidence).casefold()
    if normalize(color) not in visible:
        return None, "可见原文未标明颜色"
    if any(other != color and other in visible for other in APPLE_FINISHES):
        return None, "卡片存在多个颜色"
    reported_details = record.get("details")
    if reported_details and (not isinstance(reported_details, str) or not _details_supported(reported_details, evidence)):
        return None, "提取的硬件细节与可见原文有冲突"
    # Card evidence is deliberately independent of the scheduler's keyword.
    values = _normalized_card_attrs(attrs, series)
    if values is None:
        return None, "提取的尺寸或容量未标明唯一数值和单位"
    if SHARED_UNIT_OPTIONS.search(original):
        return None, "可见原文列出多个尺寸或容量"
    capacities = _visible_capacities(original)
    if capacities != {values["memory"], values["storage"]}:
        return None, "可见容量缺失或有多种组合"
    sizes = {
        _panel_size(series, n)
        for n in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:英寸|吋|寸)", original)
    }
    if sizes != {values["size"]}:
        return None, "原文未显示相应尺寸"
    chips = {normalize(match) for match in re.findall(r"(?:m|a)\d+(?:\s*(?:pro|max|ultra))?", original)}
    if chips != {values["chip"]}:
        return None, "可见芯片缺失或有多种选项"
    candidates = Variant.objects.select_related("series").filter(mode=Mode.LIVE, series__key=series)
    matches = [v for v in candidates if all(normalize(getattr(v, k)) == value for k, value in values.items())
               and normalize(v.color) == normalize(color) and normalize(v.series.name) in normalize(title)
               and normalize(v.series.name) in visible and _details_supported(v.details, evidence)]
    if len(matches) != 1:
        return None, "证据无法对应唯一标准配置（含硬件细节）"
    return matches[0], ""


def _trusted_target(record):
    platform = record.get("platform")
    url = record.get("url")
    external_id = record.get("listing_id")
    if not isinstance(url, str) or not isinstance(external_id, str) or platform not in ("jd", "taobao", "pdd"):
        return None
    parsed = parse_listing_url(platform, url)
    if not parsed or parsed[0] != external_id or len(parsed[1]) > 2048:
        return None
    args = parse_qs(urlsplit(parsed[1]).query)
    source_sku = (args.get("skuId") or args.get("sku_id") or [""])[0]
    if len(external_id) > 140 or len(source_sku) > 140:
        return None
    return parsed[1], source_sku


@transaction.atomic
def ingest_observation(record, *, observed_at, evidence_path, run_id):
    """Persist one screenshot interpretation and update its live listing atomically."""
    if not isinstance(record, dict) or timezone.is_naive(observed_at) or not str(run_id):
        raise ValueError("需要观察对象、带时区时间和批次标识")
    stamp = observed_at.astimezone(utc_timezone.utc).isoformat()
    path = str(evidence_path) if evidence_path else ""
    identity = [str(run_id), stamp, path, record.get("platform"), record.get("listing_id")]
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    observation, created = Observation.objects.get_or_create(
        digest=digest, defaults={"run_id": str(run_id), "observed_at": observed_at,
                                 "evidence_path": path, "record": record, "status": "review"},
    )
    if not created:
        return "duplicate"
    target = _trusted_target(record)
    if not target or not path or observed_at > timezone.now() + timedelta(minutes=5):
        observation.reason = "商品入口、截图证据或观察时间无效"
        observation.save(update_fields=["reason"])
        return "review"

    platform, external_id = record["platform"], record["listing_id"]
    url, source_sku = target
    listing, _ = Listing.objects.select_for_update().get_or_create(
        mode=Mode.LIVE, platform=platform, listing_id=external_id, source_variant=source_sku,
    )
    observation.listing = listing
    if listing.observed_at and observed_at < listing.observed_at:
        observation.status = "superseded"
        observation.reason = "已有更新的观察"
    else:
        variant, reason = _quote_variant(record)
        fields = {
            "active": variant is not None, "variant_id": variant.pk if variant else None,
            "shop": record["shop"].strip() if variant else "",
            "price_fen": record["price_fen"] if variant else None, "url": url,
        }
        if listing.observed_at == observed_at:
            # The same instant cannot establish an order between conflicting observations.
            if any(getattr(listing, k) != v for k, v in fields.items()):
                fields.update(active=False, variant_id=None, shop="", price_fen=None)
                reason = "同一时刻来源记录相互冲突"
        if any(getattr(listing, key) != value for key, value in fields.items()):
            listing.version += 1
        for key, value in fields.items():
            setattr(listing, key, value)
        listing.observed_at = observed_at
        listing.save()
        observation.status = "published" if fields["active"] else "review"
        observation.reason = reason
    observation.save(update_fields=["listing", "status", "reason"])
    if observation.status != "superseded":
        from .recognized import sync_recognized_offer
        sync_recognized_offer(listing)
    return observation.status
