"""Resolve a factory part only from an unambiguous new-retail listing card."""
import re
import unicodedata

from .catalog import APPLE_PART_NUMBER, normalize
from .models import Mode, Variant


# Include incomplete and foreign-market references so they cannot fall through to a different match.
_REFERENCE = re.compile(
    r"(?<![A-Z0-9])(?:[MNFZP][A-Z0-9]{4}(?:CH(?:/A)?|[A-Z]{1,3}/A)?|A[0-9]{4})(?![A-Z0-9])",
    re.ASCII,
)
_PRESENTATION = (
    "原封未拆", "未拆封", "原封", "全新", "国行", "中国大陆", "全新现货", "现货",
    "笔记本电脑", "笔记本", "整机", "单台", "一台", "标准配置", "标配", "苹果", "apple",
    "店铺", "店名", "商品名称", "商品型号", "产品型号", "型号", "订货号", "料号", "货号",
    "官方标配", "售价", "价格", "商品价", "现价", "人民币", "元", "¥",
)


def _references(text):
    text = unicodedata.normalize("NFKC", text).upper()
    return {token for token in _REFERENCE.findall(text)
            if ("/" in token or re.search(r"[0-9]", token))
            and not re.fullmatch(r"[MA][0-9]{1,2}(?:PRO|MAX|ULTRA)?", token)}


def _capacity_pattern(value):
    return re.escape(normalize(value)[:-1]) + "b?"


def _consistent_card(record, variant, panels):
    # Restricted vocabulary is deliberate. Unrecognized modifiers, options or conditions need review.
    name, part = normalize(variant.series.name), normalize(variant.apple_part_number)
    title, evidence = normalize(record["title"]), normalize(record["evidence_text"])
    shop, label = normalize(record["shop"]), normalize(record["price_text"])
    if re.search(r"非全新|二手|翻新|官换|官翻|样机|展示机|已激活|以旧换新|定金|补贴|券后|会员价|优惠价", title + evidence):
        return False
    evidence = evidence.replace(shop, "").replace(label, "")
    if name not in title or name not in evidence or part not in evidence or record.get("series") not in (None, variant.series.key):
        return False
    if not re.search("全新|原封未拆|未拆封", evidence):
        return False
    chip = re.escape(normalize(variant.chip))
    size = variant.size.split()[0]
    sizes = [size] + [physical for (family, physical), marketed in panels.items()
                      if family == variant.series.key and marketed == size]
    size_pattern = "(?:" + "|".join(map(re.escape, sizes)) + ")(?:英寸|吋|寸)"
    memory, storage = _capacity_pattern(variant.memory), _capacity_pattern(variant.storage)
    patterns = {"size": size_pattern, "chip": chip, "memory": memory, "storage": storage}
    attrs = record.get("attrs")
    if not isinstance(attrs, dict):
        return False
    for field, pattern in patterns.items():
        value = attrs.get(field)
        if value is not None and (not isinstance(value, str) or not re.fullmatch(pattern, normalize(value))
                                  or not re.search(pattern, evidence)):
            return False
    color = record.get("color")
    if color is not None and (color != variant.color or normalize(color) not in evidence):
        return False
    cores = re.fullmatch(r"(\d+) 核中央处理器 · (\d+) 核图形处理器", variant.details)
    hardware = []
    if cores:
        for count, unit in zip(cores.groups(), ("(?:中央处理器|cpu)", "(?:图形处理器|gpu)")):
            hardware.extend((rf"{count}核(?:心)?{unit}", rf"{unit}[:：]?{count}核(?:心)?"))
    reported = record.get("details")
    if reported:
        if not isinstance(reported, str) or not hardware:
            return False
        for detail in re.split(r"[·,/、+]", normalize(reported)):
            if not any(re.fullmatch(p, detail) and re.search(p, evidence) for p in hardware):
                return False
    mem_role = "(?:统一内存|内存|ram)"
    disk_role = "(?:固态硬盘|存储空间|存储|硬盘|ssd)"
    specs = [*hardware, size_pattern, chip + "(?:芯片)?", re.escape(normalize(variant.color)),
             rf"(?:{mem_role}:?{memory}|{memory}{mem_role})",
             rf"(?:{disk_role}:?{storage}|{storage}{disk_role})", memory, storage]
    literals = sorted({name, part, *_PRESENTATION}, key=len, reverse=True)
    token = re.compile("|".join([*(re.escape(v) for v in literals), *specs, r"[：:，,。·+()\[\]【】\-]"]))
    for text in (title, evidence):
        if re.search(rf"{storage}{mem_role}|{memory}{disk_role}", text):
            return False
        # Consume contiguous tokens from left to right. A second SKU, unexplained number or
        # unrecognized color, chip, option, price or condition leaves unmatched text.
        position = 0
        while position < len(text):
            match = token.match(text, position)
            if not match:
                return False
            position = match.end()
    return True


def quote_by_part(record, panels):
    """None means no part reference; a tuple gives the match or reason for review."""
    title = _references(record["title"])
    evidence = _references(record["evidence_text"])
    if not title and not evidence:
        return None
    if title != evidence or len(title) != 1:
        return None, "标题与证据未共同标明同一完整苹果订货号"
    part, = title
    if not APPLE_PART_NUMBER.fullmatch(part):
        return None, "苹果订货号不完整或并非国行零售编号"
    variant = Variant.objects.select_related("series").filter(mode=Mode.LIVE, apple_part_number=part).first()
    if variant is None:
        return None, "目录暂无该苹果订货号的官方配置依据"
    if not _consistent_card(record, variant, panels):
        return None, "订货号卡片不能确认唯一全新整机或存在未核实的规格与条件"
    return variant, ""
