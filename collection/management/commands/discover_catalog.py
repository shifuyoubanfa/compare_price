import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from collection.artifacts import write_json
from collection.discovery import DiscoveryError, discover
from pricing.catalog import import_directory
from pricing.models import Mode


class Command(BaseCommand):
    help = "低频检索 Apple 官方资料，用 GLM 生成可溯源的候选目录与搜索词"

    def add_arguments(self, parser):
        parser.add_argument("--output", type=Path, default=settings.VAR_DIR / "discovery/catalog.json")
        parser.add_argument("--per-search", type=int, default=3, help="两次搜索各取的条数（1–5）")
        parser.add_argument("--max-variants", type=int, default=36)
        parser.add_argument("--apply", action="store_true", help="生成后立即导入 live 目录")

    def handle(self, *args, **o):
        key = os.environ.get("ZHIPU_API_KEY", "").strip()
        if not key:
            raise CommandError("请在本机设置 ZHIPU_API_KEY 以运行联网目录更新")
        if not 1 <= o["per_search"] <= 5 or not 1 <= o["max_variants"] <= 60:
            raise CommandError("--per-search 为 1–5，--max-variants 为 1–60")
        try:
            result = discover(key, o["per_search"], o["max_variants"])
            write_json(o["output"], result)
            if o["apply"] and result["series"]:
                import_directory(result, Mode.LIVE)
        except (DiscoveryError, OSError, ValueError) as e:
            raise CommandError(str(e)) from e
        count = sum(len(s["variants"]) for s in result["series"])
        self.stdout.write(f"已保存 {count} 个候选配置、{len(result['search_keywords'])} 条搜索词：{o['output']}")
