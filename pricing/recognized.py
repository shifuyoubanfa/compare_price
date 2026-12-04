"""Current list-card prices that have not necessarily been verified as an exact SKU."""
import re
import unicodedata
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import F, Q
from django.utils import timezone

from .catalog import APPLE_FINISHES, normalize
from .models import Mode, Observation, RecognizedOffer, Series
from .services import OTHER_GOODS, PANEL_SIZES, PRICE_AMOUNT, _trusted_target, _visible_capacities


_FAMILY = re.compile(r"macbook(air|pro|neo)", re.I)
_CHIP = re.compile(r"(m[1-9]\d?|a[1-9]\d?)\s*(pro|max|ultra)?(?!\d)", re.I)
_SIZE = re.compile(r"(?<![\d.])(?:(\d+(?:\.\d+)?)\s*[/、或~至–—-]\s*)?(\d+(?:\.\d+)?)\s*(?:英寸|吋|寸)")
_CONDITION = re.compile(r"国(?:家)?补贴|国补|平台补贴|百亿补贴|补贴后?|教育优惠|教育特惠|教育价|"
                        r"消费券|优惠券|券后(?:价)?|用券|领券|券|(?:PLUS)?会员(?:专享价|价)?|88VIP|"
                        r"优惠后|到手价|立减|满减|返现|拼单价|拼团价|以旧换新", re.I)
_NON_UNIT = re.compile(r"官翻|官换机|非全新|[七八九7-9]成新|[7-9]\d新|拆封机|样品机|展示机|拆机件|回收价|买断价|月供|月付|首付|每期|每月[付还]|"
                       r"分期|定金|订金|预付款|租金|套装|搭售|换屏|维修|电脑包|扩展坞|"
                       r"充电器|电源适配器|键盘套|内胆包|主板|屏幕总成")
_BAD_SHOPS = {"未知", "未知店铺", "unknown", "null", "apple授权经销商", "苹果授权经销商",
              "授权经销商", "官方授权", "品牌授权", "自营", "京东物流"}


def recognized_current(mode):
    qs = RecognizedOffer.objects.select_related("listing", "observation", "series", "variant")
    if mode != Mode.LIVE:
        return qs.none()
    cutoff = timezone.now() - timedelta(hours=settings.OFFER_TTL_HOURS)
    return qs.filter(Q(observation__status="review") | Q(observation__status="published", listing__active=True),
                     series__mode=mode, listing__mode=mode, observation__listing_id=F("listing_id"),
                     observation__observed_at=F("listing__observed_at"), observation__observed_at__gte=cutoff)


def _sizes(text, family):
    values = {value for group in _SIZE.findall(text) for value in group if value}
    return {f"{PANEL_SIZES.get((family, value), value)} 英寸" for value in values}


def _chips(text):
    return {base.upper() + (" " + tier.title() if tier else "") for base, tier in _CHIP.findall(text)}


def _capacities(text):
    text = text.lower()
    values = _visible_capacities(text)
    for left, right, unit in re.findall(r"(\d+)\s*[/、或~至–—-]\s*(\d+)\s*([gt])b?(?![a-z])", text):
        values.update((left + unit + "b", right + unit + "b"))
    return values


def _attrs(record, title, evidence, family):
    reported = record.get("attrs")
    if not isinstance(reported, dict):
        return {}
    attrs = {}
    for key, matcher in (("chip", _chips), ("size", lambda t: _sizes(t, family))):
        seen = matcher(title) | matcher(evidence)
        if len(seen) == 1 and matcher(str(reported.get(key) or "")) == seen and matcher(title) == matcher(evidence) == seen:
            attrs[key] = seen.pop()
    capacities = _capacities(evidence) | _capacities(title)
    values = {}
    for dim in ("memory", "storage"):
        m = re.fullmatch(r"([1-9]\d*)\s*([gt])b?", str(reported.get(dim) or "").strip(), re.I)
        if m:
            values[dim] = m[1] + m[2].lower() + "b"
    # A visible RAM + SSD pair can use the common “16+256G” shorthand. A single capacity
    # needs a role label, so a bestseller badge mentioning 16GB does not become a card spec.
    if (len(values) == 2 and len(capacities) == 2 and set(values.values()) == capacities
            and _capacities(title) == _capacities(evidence) == capacities and not re.search(
                rf"{values['storage'][:-1]}b?\s*(?:统一内存|内存|ram)|{values['memory'][:-1]}b?\s*(?:硬盘|存储|ssd)",
                evidence, re.I)):
        for dim, value in values.items():
            attrs[dim] = value.upper()
    elif len(capacities) == 1 and _capacities(title) == _capacities(evidence):
        for dim, role in (("memory", "统一内存|内存|RAM"), ("storage", "固态硬盘|存储|SSD")):
            if values.get(dim) not in capacities:
                continue
            unit = re.escape(values[dim][:-1]) + "b?"
            if re.search(rf"(?<![\d.]){unit}\s*(?:{role})|(?:{role})\s*[:：]?\s*{unit}(?![a-z\d])", title, re.I):
                attrs[dim] = values[dim].upper()
    return attrs


def _price(record, evidence):
    price = record.get("price_fen")
    label = record.get("price_text")
    if type(price) is not int or not 0 < price <= 100_000_000 or not isinstance(label, str) or not 0 < len(label) <= 500:
        return None
    text = normalize(label)
    visible = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", evidence).casefold())
    if text not in normalize(visible) or _NON_UNIT.search(text) or re.search("分期|立减金额|优惠券面额|可省|直降金额", text):
        return None
    amounts = PRICE_AMOUNT.findall(text)
    if not amounts or Decimal(amounts[0].replace(",", "")) * 100 != price:
        return None
    interval = re.fullmatch(r"[¥]?([\d.,]+)元?[-~～—–至][¥]?([\d.,]+)元?", text)
    if len(amounts) != 1 and not (len(amounts) == 2 and interval and
                                  Decimal(amounts[1].replace(",", "")) >= Decimal(amounts[0].replace(",", ""))):
        return None
    number = rf"(?<![\d.,]){re.escape(amounts[0])}(?![\d.,])"
    if not re.search(rf"(?:[¥]|价(?:格)?[:：]?)\s*{number}|{number}\s*(?:元|起|[-~～—–至]\s*[¥]?\d)", visible):
        return None
    if re.search(rf"(?:原价|划线价|参考价|建议零售价|市场价|立减|可省|省下|券面额|定金|月供)\s*[:：]?\s*[¥]?\s*{number}", visible):
        return None
    conditions = list(dict.fromkeys(m.group() for m in _CONDITION.finditer(evidence)))
    original = record.get("price_kind")
    if interval or re.search(rf"{number}\s*(?:元\s*)?起", visible):
        kind = "from"
    elif original == "conditional" or conditions:
        kind = "conditional"
    else:
        kind = "exact" if original == "exact" else "unknown"
    return {"price_fen": price, "price_kind": kind, "price_text": label, "conditions": conditions}


def _fields(observation, listing):
    record = observation.record
    if (not isinstance(record, dict) or not observation.evidence_path or record.get("available") is False
            or record.get("platform") != listing.platform or record.get("listing_id") != listing.listing_id
            or _trusted_target(record) != (listing.url, listing.source_variant)):
        return None
    title, evidence = record.get("title"), record.get("evidence_text")
    if not isinstance(title, str) or not title.strip() or len(title) > 500 or not isinstance(evidence, str) or not evidence.strip():
        return None
    text = unicodedata.normalize("NFKC", title + "\n" + evidence)
    if OTHER_GOODS.search(text) or _NON_UNIT.search(text):
        return None
    family = record.get("series")
    in_title = set(_FAMILY.findall(normalize(title)))
    in_evidence = set(_FAMILY.findall(normalize(evidence)))
    if len(in_evidence) != 1 or (in_title and in_title != in_evidence):
        return None
    visible_family = in_evidence.pop()
    if family not in (None, "", visible_family) or (not in_title and family != visible_family):
        return None
    price = _price(record, evidence)
    if price is None:
        return None
    series_id = Series.objects.filter(mode=Mode.LIVE, key=visible_family).values_list("pk", flat=True).first()
    if not series_id:
        return None
    title = unicodedata.normalize("NFKC", title).strip()
    evidence = unicodedata.normalize("NFKC", evidence)
    shop = record.get("shop") if isinstance(record.get("shop"), str) else ""
    shop = re.sub(r"^回头客\s*[\d.]+\s*万?\s*", "", shop.strip())
    if len(shop) > 200 or normalize(shop) in _BAD_SHOPS or normalize(shop) not in normalize(evidence):
        shop = ""
    color = record.get("color")
    seen_colors = {v for v in APPLE_FINISHES if v in text}
    if not isinstance(color, str) or color not in APPLE_FINISHES or color not in evidence or seen_colors != {color}:
        color = ""
    strict = observation.status == "published" and listing.active and listing.variant_id
    return {**price, "series_id": series_id, "variant_id": listing.variant_id if strict else None,
            "title": title, "shop": shop, "color": color, "attrs": _attrs(record, title, evidence, visible_family),
            "ambiguous": record.get("ambiguous") is not False}


def matches_variant(offer, variant):
    if offer.series_id != variant.series_id:
        return False
    if offer.variant_id is not None:
        return offer.variant_id == variant.pk
    if offer.color and offer.color != variant.color:
        return False
    if any(normalize(getattr(variant, dim)) != normalize(value) for dim, value in offer.attrs.items()):
        return False
    # Retain explicit exclusions when a title lists several options for the same dimension.
    sizes, chips = _sizes(offer.title, offer.series.key), _chips(offer.title)
    if (sizes and variant.size not in sizes) or (chips and variant.chip not in chips):
        return False
    record = offer.observation.record
    reported = record.get("attrs") or {}
    has_spec = bool(offer.attrs or offer.color)
    for dim in ("memory", "storage"):
        options = _capacities(str(reported.get(dim) or "")) if isinstance(reported, dict) else set()
        if len(options) > 1 and options <= _capacities(offer.title) and options <= _capacities(record["evidence_text"]):
            has_spec = True
            if normalize(getattr(variant, dim)) not in options:
                return False
    return has_spec


def sync_recognized_offer(listing):
    """Called inside a transaction holding the Listing lock. Never resurrect an older price."""
    existing = RecognizedOffer.objects.filter(listing=listing)
    current = Observation.objects.filter(listing=listing, observed_at=listing.observed_at).order_by("pk")
    fields = None
    latest = None
    for obs in current:
        candidate = _fields(obs, listing) if obs.status in {"published", "review"} else None
        if candidate is None or (fields is not None and fields != candidate) or obs.reason == "同一时刻来源记录相互冲突":
            fields = None
            break
        fields, latest = candidate, obs
    if not fields:
        deleted, _ = existing.delete()
        return "withdrawn" if deleted else "skipped"
    fields["observation_id"] = latest.pk
    old = existing.values(*fields).first()
    if old == fields:
        return "unchanged"
    RecognizedOffer.objects.update_or_create(listing=listing, defaults=fields)
    return "updated" if old else "created"
