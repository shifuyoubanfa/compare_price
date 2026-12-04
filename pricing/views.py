from urllib.parse import urlsplit

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .catalog import DIMS, matches_query, normalize
from .models import Listing, Mode, Series, Variant
from .recognized import matches_variant, recognized_current
from .services import _trusted_target, current_listings, fresh_offers


def _series(value):
    return {"id": value.key, "name": value.name, "color": value.color, "image": value.image, "note": value.note}


def _variant(value):
    return {"id": value.key, "attrs": {k: getattr(value, k) for k in DIMS},
            "color": value.color, "details": value.details}


def _offer(value):
    return {"id": value.pk, "shop": value.shop, "price_fen": value.price_fen,
            "platform": value.platform, "observed_at": value.observed_at.isoformat(), "version": value.version}


def _recognized_target(offer):
    listing = offer.listing
    observation = offer.observation
    record = observation.record
    if (not isinstance(record, dict) or observation.listing_id != listing.pk or listing.mode != Mode.LIVE
            or record.get("platform") != listing.platform or record.get("listing_id") != listing.listing_id):
        return None
    original = _trusted_target(record)
    current = _trusted_target({"platform": listing.platform, "url": listing.url, "listing_id": listing.listing_id})
    if not original or current != original or original[1] != listing.source_variant:
        return None
    return original[0]


def _recognized_rows(mode, series=None):
    if mode != Mode.LIVE:
        return
    rows = recognized_current(mode).exclude(listing_id__in=current_listings(mode).values("pk"))
    if series is not None:
        rows = rows.filter(series=series)
    for row in rows.order_by("price_fen", "listing_id"):
        url = _recognized_target(row)
        if url:
            yield row, url


def _recognized_offer(value, url):
    listing = value.listing
    names = {"jd": "京东", "pdd": "拼多多", "taobao": "淘宝"}
    host = urlsplit(url).hostname
    platform_name = "天猫" if host in {"detail.tmall.com", "detail.m.tmall.com"} else names[listing.platform]
    return {"id": listing.pk, "version": value.observation_id, "series_id": value.series.key,
            "platform": listing.platform, "platform_name": platform_name, "shop": value.shop, "title": value.title,
            "price_fen": value.price_fen, "price_kind": value.price_kind, "price_text": value.price_text,
            "conditions": value.conditions, "observed_at": value.observation.observed_at.isoformat(),
            "attrs": value.attrs, "color": value.color, "ambiguous": value.ambiguous,
            "match_scope": "series", "match_label": "同系列，配置待核对"}


def _query_configurations(q, variants):
    # matches_query already checked the series. Sizes, chips and capacities contain digits;
    # a finish can also constrain the search without any digits.
    text = normalize(q)
    if not variants or any(c.isdigit() for c in text) or any(v.color and normalize(v.color) in text for v in variants):
        return variants
    return None


def _in_query(offer, configurations):
    return configurations is None or any(matches_variant(offer, v) for v in configurations)


def _response(body, status=200):
    data = {"mode": settings.PRICE_DATA_MODE, **body}
    response = JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})
    response["Cache-Control"] = "no-store"
    return response


def _error(status, message):
    return _response({"error": message}, status)


@require_GET
def series_list(request):
    q = request.GET.get("q", "").strip()
    if len(q) > 200:
        return _error(400, "搜索词过长")
    variants = Variant.objects.filter(mode=settings.PRICE_DATA_MODE).select_related("series").order_by("series__key", "key")
    items = {}
    matches = {}
    for v in variants:
        if matches_query(v, q):
            items.setdefault(v.series.key, {**_series(v.series), "recognized_count": 0})
            matches.setdefault(v.series.key, []).append(v)
    if items:
        configurations = {key: _query_configurations(q, options) for key, options in matches.items()}
        for offer, _ in _recognized_rows(settings.PRICE_DATA_MODE):
            if offer.series.key in items and _in_query(offer, configurations[offer.series.key]):
                items[offer.series.key]["recognized_count"] += 1
    return _response({"items": list(items.values())})


@require_GET
def series_variants(request, series_id):
    series = Series.objects.filter(mode=settings.PRICE_DATA_MODE, key=series_id).first()
    if not series:
        return _error(404, "系列不存在")
    q = request.GET.get("q", "").strip()
    if len(q) > 200:
        return _error(400, "搜索词过长")
    options = [v for v in series.variants.select_related("series").order_by("key") if matches_query(v, q)]
    configurations = _query_configurations(q, options)
    recognized = [_recognized_offer(row, url) for row, url in _recognized_rows(series.mode, series)
                  if _in_query(row, configurations)]
    return _response({"series": _series(series), "items": [_variant(v) for v in options],
                      "recognized_items": recognized})


@require_GET
def variant_offers(request, variant_id):
    variant = Variant.objects.select_related("series").filter(mode=settings.PRICE_DATA_MODE, key=variant_id).first()
    if not variant:
        return _error(404, "配置不存在")
    body = {"variant": _variant(variant), "items": [_offer(v) for v in fresh_offers(variant)],
            "recognized_items": [_recognized_offer(row, url) for row, url in _recognized_rows(variant.mode, variant.series)
                                 if matches_variant(row, variant)]}
    if not body["items"] and not body["recognized_items"]:
        recognized_counts = {}
        for row, _ in _recognized_rows(variant.mode):
            group = recognized_counts.setdefault(row.series.key, {"id": row.series.key, "name": row.series.name,
                                                                    "recognized_count": 0})
            group["recognized_count"] += 1
        other_offers = bool(recognized_counts) or current_listings(variant.mode).exclude(variant=variant).exists()
        body["empty_scope"] = "variant" if other_offers else "catalog"
        recognized_counts.pop(variant.series.key, None)
        if recognized_counts:
            body["suggested_series"] = min(recognized_counts.values(), key=lambda s: (-s["recognized_count"], s["id"]))
    return _response(body)


def _requested_version(request):
    try:
        version = int(request.GET.get("version", ""))
        return version if version > 0 else None
    except ValueError:
        return None


@require_GET
def recognized_destination(request, offer_id):
    version = _requested_version(request)
    if version is None:
        return _error(400, "需要正整数版本号")
    mode = settings.PRICE_DATA_MODE
    if mode != Mode.LIVE:
        return _error(404, "识别报价不存在")
    offer = recognized_current(mode).filter(listing_id=offer_id).first()
    if not offer:
        if Listing.objects.filter(mode=mode, pk=offer_id).exists():
            return _error(410, "识别报价已失效，请刷新")
        return _error(404, "识别报价不存在")
    if offer.observation_id != version:
        return _error(409, "识别报价已更新，请重新确认")
    url = _recognized_target(offer)
    if not url:
        return _error(410, "商品入口失效，请刷新报价")
    return _response({"kind": "external", "url": url, "offer": _recognized_offer(offer, url),
                      "series": _series(offer.series)})


@require_GET
def destination(request, offer_id):
    version = _requested_version(request)
    if version is None:
        return _error(400, "需要正整数版本号")
    mode = settings.PRICE_DATA_MODE
    offer = current_listings(mode).filter(pk=offer_id).first()
    if not offer:
        if Listing.objects.filter(mode=mode, pk=offer_id).exists():
            return _error(410, "报价已失效，请刷新该配置的报价")
        return _error(404, "报价不存在")
    if offer.version != version:
        return _error(409, "报价已变化，请重新确认")
    url = None
    if mode == Mode.LIVE:
        target = _trusted_target({"platform": offer.platform, "url": offer.url, "listing_id": offer.listing_id})
        if not target or target[1] != offer.source_variant:
            return _error(410, "商品入口失效，请刷新报价")
        url = target[0]
    return _response({"kind": "demo" if mode == Mode.DEMO else "external", "url": url,
                      "offer": _offer(offer), "variant": _variant(offer.variant), "series": _series(offer.variant.series)})
