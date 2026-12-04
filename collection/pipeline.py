"""List-page discovery jobs and replayable, image-level GLM observations."""
import hashlib
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from django.conf import settings

from pricing.services import ingest_observation

from .artifacts import read_json, write_json
from .browser import CapturedCard, CollectionError, capture_search
from .vision import VisionError, extract_card

MODEL = "glm-4.6v-flash"
SESSION_STOPS = {"access_denied", "verification_required", "login_required", "browser_missing"}


def archive_card(card, directory):
    data = asdict(card)
    data["observed_at"] = card.observed_at.isoformat()
    data["screenshot_path"] = str(Path(card.screenshot_path).resolve().relative_to(directory.resolve()))
    return data


def restore_card(data, directory):
    path = (directory / data["screenshot_path"]).resolve()
    path.relative_to(directory.resolve())
    when = datetime.fromisoformat(data["observed_at"])
    if when.tzinfo is None:
        raise ValueError("采集时间必须包含时区")
    return CapturedCard(**{**data, "screenshot_path": path, "observed_at": when})


def capture_batch(platforms, keywords, limit, *, profile_dir=None, headed=False, progress=print):
    run_id = uuid4().hex
    directory = settings.VAR_DIR / "runs" / run_id
    manifest = {"run_id": run_id, "started_at": datetime.now(timezone.utc).isoformat(), "tasks": []}
    file = directory / "manifest.json"
    write_json(file, manifest)
    for platform in platforms:
        unavailable = None
        for word in keywords:
            task = {"platform": platform, "keyword": word, "cards": []}
            manifest["tasks"].append(task)
            if unavailable:
                task.update(status="skipped", reason=unavailable)
            else:
                progress(f"[{platform}] {word}")
                try:
                    cards = capture_search(platform, word, limit=limit, evidence_dir=directory / "evidence",
                                           profile_dir=profile_dir, headed=headed)
                    task.update(status="ok", cards=[archive_card(c, directory) for c in cards])
                except CollectionError as exc:
                    task.update(status=exc.code, reason=exc.message)
                    if exc.code in SESSION_STOPS:
                        unavailable = exc.code
                progress(f"  {task['status']} · {len(task['cards'])} 张")
            write_json(file, manifest)
    return directory


def process_batch(directory, api_key, *, progress=print):
    directory = directory.resolve()
    directory.relative_to((settings.VAR_DIR / "runs").resolve())
    manifest = read_json(directory / "manifest.json")
    report = {"run_id": manifest["run_id"], "model": MODEL, "counts": {}, "errors": []}
    counts = Counter()
    for task in manifest["tasks"]:
        for row in task["cards"]:
            card = restore_card(row, directory)
            try:
                digest = hashlib.sha256(card.screenshot_path.read_bytes()).hexdigest()
                cache = directory / "extractions" / f"{MODEL}-{digest}.json"
                if cache.is_file():
                    fields = read_json(cache)
                else:
                    fields = extract_card(card, api_key=api_key, model=MODEL)
                    write_json(cache, fields)
                source = {"platform": card.platform, "listing_id": card.listing_id, "url": card.url,
                          "rank": card.rank, "keyword": card.keyword}
                status = ingest_observation(
                    {**fields, **source}, observed_at=card.observed_at,
                    evidence_path=str(card.screenshot_path.relative_to(settings.VAR_DIR)),
                    run_id=manifest["run_id"],
                )
                counts[status] += 1
            except (VisionError, OSError, ValueError) as exc:
                code = exc.code if isinstance(exc, VisionError) else "artifact_error"
                report["errors"].append({"platform": card.platform, "keyword": card.keyword,
                                         "rank": card.rank, "error": code})
                counts["failed"] += 1
                if code in {"authentication", "missing_key"}:
                    report["counts"] = dict(counts)
                    write_json(directory / "report.json", report)
                    raise
        report["counts"] = dict(counts)
        write_json(directory / "report.json", report)
    progress(f"识别与发布结果：{dict(counts)}")
    return report
