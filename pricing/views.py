from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .catalog import DIMS, matches_query
from .models import Listing, Mode, Series, Variant
from .services import _trusted_target, current_listings, fresh_offers


def _series(value):
    return {"id": value.key, "name": value.name, "color": value.color, "image": value.image, "note": value.note}


def _variant(value):
    return {"id": value.key, "attrs": {k: getattr(value, k) for k in DIMS},
            "color": value.color, "details": value.details}


def _offer(value):
    return {"id": value.pk, "shop": value.shop, "price_fen": value.price_fen,
            "platform": value.platform, "observed_at": value.observed_at.isoformat(), "version": value.version}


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
    for v in variants:
        if matches_query(v, q):
            items.setdefault(v.series.key, _series(v.series))
    return _response({"items": list(items.values())})


@require_GET
def series_variants(request, series_id):
    series = Series.objects.filter(mode=settings.PRICE_DATA_MODE, key=series_id).first()
    if not series:
        return _error(404, "系列不存在")
    q = request.GET.get("q", "").strip()
    if len(q) > 200:
        return _error(400, "搜索词过长")
    options = series.variants.select_related("series").order_by("key")
    return _response({"series": _series(series), "items": [_variant(v) for v in options if matches_query(v, q)]})


@require_GET
def variant_offers(request, variant_id):
    variant = Variant.objects.filter(mode=settings.PRICE_DATA_MODE, key=variant_id).first()
    if not variant:
        return _error(404, "配置不存在")
    body = {"variant": _variant(variant), "items": [_offer(v) for v in fresh_offers(variant)]}
    if not body["items"]:
        other_offers = current_listings(variant.mode).exclude(variant=variant).exists()
        body["empty_scope"] = "variant" if other_offers else "catalog"
    return _response(body)


@require_GET
def destination(request, offer_id):
    try:
        version = int(request.GET.get("version", ""))
        if version < 1:
            raise ValueError
    except ValueError:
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
