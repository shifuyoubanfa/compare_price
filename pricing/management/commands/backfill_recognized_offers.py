from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction

from pricing.models import Listing, Mode
from pricing.recognized import sync_recognized_offer


class Command(BaseCommand):
    help = "根据实采商品最近的截图观察重建系列识别报价，可重复运行。"

    def handle(self, **options):
        counts = Counter()
        ids = Listing.objects.filter(mode=Mode.LIVE).order_by("pk").values_list("pk", flat=True)
        for pk in ids.iterator(chunk_size=500):
            with transaction.atomic():
                listing = Listing.objects.select_for_update().filter(pk=pk, mode=Mode.LIVE).first()
                if listing:
                    counts[sync_recognized_offer(listing)] += 1
        self.stdout.write(f"识别报价回填结果：{dict(counts)}")
