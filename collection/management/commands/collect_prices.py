from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from collection.artifacts import read_json
from collection.pipeline import capture_batch, process_batch
from collection.platforms import PLATFORMS
from collection.providers import ProviderError, load_provider
from collection.vision import VisionError
from pricing.services import catalog_keywords


class Command(BaseCommand):
    help = "按站内搜索前 N 张列表卡截图，视觉提取并保存实采观测。"

    def add_arguments(self, parser):
        parser.add_argument("--platform", choices=list(PLATFORMS), action="append", help="可重复，默认三个平台")
        parser.add_argument("--keyword", action="append", help="可重复，默认来自 live 标准目录")
        plans = parser.add_mutually_exclusive_group()
        plans.add_argument("--keyword-plan", type=Path, help="读取 discover_catalog 生成文件中的 search_keywords")
        plans.add_argument("--part-number-plan", type=Path, help="从同一个目录文件中读取经 Apple 资料核实的订货号搜索词")
        parser.add_argument("--limit", type=int, default=10)
        parser.add_argument("--max-new-images", type=int,
                            help="本轮最多识别多少张不同的新截图。默认不限，0 仅复用缓存，推迟的截图可下次重放")
        parser.add_argument("--headed", action="store_true", help="可视浏览器")
        parser.add_argument("--profile-dir", type=Path, help="各平台独立的本机浏览器会话根目录")
        parser.add_argument("--capture-only", action="store_true", help="仅取证，无需模型密钥")
        parser.add_argument("--from-run", type=Path, help="复用已有任务目录的截图与成功提取，无须重新访问店铺")

    def handle(self, *args, **o):
        max_new_images = o["max_new_images"]
        if max_new_images is not None and max_new_images < 0:
            raise CommandError("--max-new-images 应为非负整数")
        provider = None
        if not o["capture_only"]:
            try:
                provider = load_provider(require_key=max_new_images != 0)
            except ProviderError as exc:
                raise CommandError(f"{exc}。仅采集截图可加 --capture-only") from None
        if not 1 <= o["limit"] <= 100:
            raise CommandError("--limit 应为 1 到 100")
        run = o["from_run"]
        plan = o["keyword_plan"] or o["part_number_plan"]
        if run and (plan or o["keyword"] or o["platform"] or o["capture_only"] or o["headed"] or o["profile_dir"]):
            raise CommandError("--from-run 读取已采集任务，不与搜索或截图选项一起使用")
        if not run:
            if plan:
                if o["keyword"]:
                    raise CommandError("关键词计划与 --keyword 请选择一种")
                try:
                    data = read_json(plan)
                    if o["part_number_plan"]:
                        rows = data["part_number_keywords"]
                        if not isinstance(rows, list) or not rows:
                            raise ValueError
                        words = [row["keyword"] for row in rows]
                    else:
                        words = data["search_keywords"]
                    if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
                        raise ValueError
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    field = "part_number_keywords" if o["part_number_plan"] else "search_keywords"
                    raise CommandError(f"关键词计划缺少有效的 {field} 数组") from exc
            else:
                words = o["keyword"] if o["keyword"] is not None else catalog_keywords()
            words = list(dict.fromkeys(w.strip() for w in words if w.strip()))
            if not words or any(len(w) > 300 for w in words):
                raise CommandError("请先导入 live 标准目录，或用 --keyword 提供 1–300 字的关键词")
            platforms = list(dict.fromkeys(o["platform"] or PLATFORMS.keys()))
            run = capture_batch(platforms, words, o["limit"], profile_dir=o["profile_dir"],
                                headed=o["headed"], progress=self.stdout.write)
        self.stdout.write(f"任务目录：{run}")
        try:
            tasks = read_json(run / "manifest.json")["tasks"]
            report = {} if o["capture_only"] else process_batch(
                run, provider=provider, max_new_images=max_new_images, progress=self.stdout.write)
        except (VisionError, OSError, ValueError, KeyError) as exc:
            raise CommandError(f"处理任务失败：{exc}") from exc
        failed = sum(t["status"] not in {"ok", "no_results"} for t in tasks)
        if failed or report.get("errors"):
            raise CommandError(f"部分任务未成功（搜索 {failed}，识别 {len(report.get('errors', []))}），已完成的结果已保留。")
