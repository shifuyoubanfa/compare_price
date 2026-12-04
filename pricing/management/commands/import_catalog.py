import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from pricing.catalog import import_directory
from pricing.models import Mode


class Command(BaseCommand):
    help = "将经过核对的标准目录 JSON 原子导入实采环境"

    def add_arguments(self, parser):
        parser.add_argument("path", type=Path)

    def handle(self, *args, **options):
        try:
            count = import_directory(json.loads(options["path"].read_text(encoding="utf8")), Mode.LIVE)
        except (OSError, ValueError, AttributeError, TypeError, KeyError, IntegrityError) as exc:
            raise CommandError(f"目录导入失败：{exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"已导入 live 目录：{count} 个配置"))
