"""Exercise competing captures against a real separate SQLite file and connections."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent

from django.conf import settings
from django.test import SimpleTestCase


class SQLiteIngestionConcurrencyTest(SimpleTestCase):
    def test_duplicate_jobs_and_out_of_order_updates(self):
        program = dedent("""
            import os
            from concurrent.futures import ThreadPoolExecutor
            from datetime import timedelta
            from threading import Barrier

            import django
            django.setup()
            from django.core.management import call_command
            from django.db import connections
            from django.utils import timezone
            from pricing.models import Listing, Observation
            from pricing.services import ingest_observation

            call_command("migrate", verbosity=0)
            call_command("import_catalog", "data/starter_catalog.json", verbosity=0)
            initial = timezone.now() - timedelta(minutes=5)
            gate = Barrier(5)
            def ingest(offset):
                timestamp = initial + timedelta(seconds=offset)
                amount = 6299-offset
                label = f"¥{amount}"
                evidence = f"甲店 MacBook Air 13 英寸 M4 16GB 256GB 天蓝色 10核CPU 8核GPU {label}"
                record = {"platform":"jd","listing_id":"123","url":"https://item.jd.com/123.html",
                          "shop":"甲店","title":"MacBook Air","series":"air","color":"天蓝色",
                          "attrs":{"size":"13 英寸","chip":"M4","memory":"16GB","storage":"256GB"},
                          "evidence_text":evidence, "price_fen":amount*100, "price_text":label,
                          "price_kind":"exact","ambiguous":False,"available":True}
                try:
                    gate.wait(timeout=10)
                    return ingest_observation(record, observed_at=timestamp, evidence_path=f"{offset}.png", run_id="one")
                finally:
                    connections.close_all()
            with ThreadPoolExecutor(max_workers=5) as executor:
                statuses = list(executor.map(ingest, [0, 1, 3, 2, 3]))
            import json
            print(json.dumps([statuses.count("duplicate"), Listing.objects.count(), Observation.objects.count(),
                              Listing.objects.get().price_fen, Listing.objects.get().active]))
        """)
        with TemporaryDirectory() as root:
            env = dict(os.environ, PRICE_VAR_DIR=root, DATABASE_URL="", DJANGO_SETTINGS_MODULE="config.settings")
            proc = subprocess.run([sys.executable, "-c", program], cwd=Path(settings.BASE_DIR), env=env,
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout.splitlines()[-1]), [1, 1, 4, 629600, True])
