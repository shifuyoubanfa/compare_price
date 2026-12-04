"""Validate, import and query the small canonical product directory."""

import re
import unicodedata

from django.db import transaction
from django.utils.text import slugify
from django.utils import timezone

from .models import Listing, Mode, Series, Variant

DIMS = ("size", "chip", "memory", "storage")


def normalize(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value))).casefold()


def standard_details(value):
    """Give equivalent CPU/GPU labels the same identity even if their order or notation differs."""
    text = normalize(value).replace("中央处理器", "cpu").replace("图形处理器", "gpu").replace("核心", "核")
    pattern = r"(\d+)核(cpu|gpu)|(cpu|gpu)[:：]?(\d+)核"
    if re.sub(r"[·,/、+；;|]", "", re.sub(pattern, "", text)):
        return value
    counts = {}
    for after, kind_after, kind_before, before in re.findall(pattern, text):
        kind = kind_after or kind_before
        count = after or before
        if kind in counts and counts[kind] != count:
            raise ValueError("硬件细节含同一处理器的多个核数")
        counts[kind] = count
    return " · ".join(
        f"{counts[kind]} 核{name}"
        for kind, name in (("cpu", "中央处理器"), ("gpu", "图形处理器")) if kind in counts
    )


def _text(mapping, key, limit, *, blank=False):
    value = mapping.get(key, "" if blank else None)
    if not isinstance(value, str) or len(value) > limit or (not blank and not value.strip()):
        raise ValueError(f"字段 {key} 必须是长度不超过 {limit} 的文字")
    return value.strip()


def _key(mapping, length):
    key = _text(mapping, "id", length)
    if slugify(key) != key:
        raise ValueError(f"无效标识 {key}")
    return key


def _validate_attrs(attrs):
    if not isinstance(attrs, dict):
        raise ValueError("attrs 必须是配置字段对象")
    result = {dim: _text(attrs, dim, 20) for dim in DIMS}
    patterns = {"size": r"[1-9]\d?(?:\.\d)? 英寸", "chip": r"(?:M[1-9]\d*|A[1-9]\d*)(?: (?:Pro|Max|Ultra))?",
                "memory": r"[1-9]\d*GB", "storage": r"[1-9]\d*(?:GB|TB)"}
    if any(not re.fullmatch(patterns[k], v) for k, v in result.items()):
        raise ValueError(f"尺寸、芯片或容量格式不符合标准目录: {result}")
    return result


@transaction.atomic
def import_directory(data, mode):
    if not isinstance(data, dict) or not isinstance(data.get("series"), list) or not data["series"]:
        raise ValueError("目录需要非空 series 数组")
    seen_series, seen_variants = set(), set()
    for item in data["series"]:
        series_key = _key(item, 50)
        if series_key in seen_series:
            raise ValueError(f"目录中重复系列 {series_key}")
        seen_series.add(series_key)
        series, _ = Series.objects.update_or_create(
            mode=mode, key=series_key,
            defaults={k: _text(item, k, limit, blank=k!="name") for k, limit in
                      (("name", 100), ("color", 40), ("image", 50), ("note", 200))},
        )
        if not isinstance(item.get("variants"), list) or not item["variants"]:
            raise ValueError(f"{series_key} 缺少 variants")
        for machine in item["variants"]:
            key = _key(machine, 100)
            if key in seen_variants:
                raise ValueError(f"目录中重复配置 {key}")
            seen_variants.add(key)
            attrs = _validate_attrs(machine.get("attrs"))
            details = standard_details(_text(machine, "details", 150, blank=True))
            color = _text(machine, "color", 40)
            keywords = machine.get("keywords", [])
            if not isinstance(keywords, list) or any(not isinstance(x, str) or not x.strip() or len(x)>300 for x in keywords):
                raise ValueError(f"{key} 的 keywords 必须是关键词数组")
            identity = {**attrs, "series_id": series.pk, "details": details, "color": color}
            variant = Variant.objects.filter(mode=mode, key=key).first()
            if variant is not None:
                if any(getattr(variant, field) != value for field, value in identity.items()):
                    raise ValueError(f"配置 {key} 与已导入硬件身份冲突")
            else:
                # Discovery tools may propose a new label for an existing physical configuration.
                # Keep the original public identifier and all offer references.
                variant, _ = Variant.objects.get_or_create(mode=mode, **identity, defaults={"key": key})
            new_keywords = [word.strip() for word in keywords]
            variant.keywords = list(dict.fromkeys([*variant.keywords, *new_keywords]))
            variant.save(update_fields=["keywords"])
            if mode == Mode.DEMO:
                for offer in machine.get("offers", []):
                    Listing.objects.update_or_create(
                        mode=mode, platform="jd", listing_id=offer["id"], source_variant="",
                        defaults={"variant": variant, "shop": offer["shop"], "price_fen": offer["price_fen"],
                                  "url": "", "active": True, "observed_at": timezone.now(), "version": 1},
                    )
    return len(seen_variants)


def catalog_keywords():
    words = Variant.objects.filter(mode=Mode.LIVE).order_by("key").values_list("keywords", flat=True)
    return list(dict.fromkeys(word for run in words for word in run))


def matches_query(v, query):
    text = unicodedata.normalize("NFKC", query).casefold().strip()
    if not text:
        return True
    chip = re.search(r"(?:m|a)\d+(?:\s*(?:pro|max|ultra))?", text)
    if chip:
        if normalize(v.chip) != normalize(chip.group()):
            return False
        text = text.replace(chip.group(), "", 1)
    family = re.search(r"air|pro|neo", text)
    if family:
        if family.group() != normalize(v.series.key):
            return False
        text = text.replace(family.group(), "", 1)
    size = re.search(r"(\d+(?:\.\d+)?)\s*(?:英寸|吋|寸)", text)
    if size:
        if size[1] != v.size.split()[0]:
            return False
        text = text.replace(size.group(), "", 1)
    for capacity in re.findall(r"\d+\s*(?:gb|tb)", text):
        if normalize(capacity) not in {normalize(v.memory), normalize(v.storage)}:
            return False
        text = text.replace(capacity, "", 1)
    text = normalize(text).replace(normalize(v.color), "")
    return not re.sub(r"macbooks?|mac|苹果|apple|笔记本电脑|笔记本|电脑|存储|硬盘|内存|芯片|系列|机型|[·+/，,、-]", "", text)
