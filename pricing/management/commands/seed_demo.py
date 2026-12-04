import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from pricing.catalog import import_directory
from pricing.models import Mode


class Command(BaseCommand):
    help = "载入本地演示目录和模拟报价"

    def handle(self, *args, **options):
        path = Path(settings.BASE_DIR) / "data" / "demo_catalog.json"
        count = import_directory(json.loads(path.read_text(encoding="utf8")), Mode.DEMO)
        self.stdout.write(self.style.SUCCESS(f"已载入 demo 目录：{count} 个配置"))
