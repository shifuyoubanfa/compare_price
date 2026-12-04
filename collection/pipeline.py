"""List-page discovery jobs and replayable, image-level model observations."""
import hashlib
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from django.conf import settings

from pricing.services import ingest_observation

from .artifacts import read_json, write_json
from .browser import CapturedCard, CollectionError, PlatformSession, capture_search
from .providers import ZHIPU_MODEL, load_provider
from .vision import VisionError, extract_card, read_card_png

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
    for platform in dict.fromkeys(platforms):
        unavailable = None
        with PlatformSession(platform, profile_dir, headed) as session:
            for word in keywords:
                task = {"platform": platform, "keyword": word, "cards": []}
                manifest["tasks"].append(task)
                if unavailable:
                    task.update(status="skipped", reason=unavailable)
                else:
                    progress(f"[{platform}] {word}")
                    try:
                        cards = capture_search(platform, word, limit=limit, evidence_dir=directory / "evidence",
                                               profile_dir=profile_dir, headed=headed, session=session)
                        task.update(status="ok", cards=[archive_card(c, directory) for c in cards])
                    except CollectionError as exc:
                        task.update(status=exc.code, reason=exc.message)
                        if exc.code in SESSION_STOPS:
                            unavailable = exc.code
                    progress(f"  {task['status']} · {len(task['cards'])} 张")
                write_json(file, manifest)
    return directory


def process_batch(directory, api_key=None, *, provider=None, max_new_images=None, progress=print):
    if max_new_images is not None and (type(max_new_images) is not int or max_new_images < 0):
        raise ValueError("--max-new-images 应为非负整数")
    if provider is None:
        provider = load_provider(api_key=api_key, require_key=max_new_images != 0)
    directory = directory.resolve()
    directory.relative_to((settings.VAR_DIR / "runs").resolve())
    manifest = read_json(directory / "manifest.json")
    usage = {"max_new_images": max_new_images, "sent_images": 0, "cache_hits": 0, "deferred_images": 0}
    report = {"run_id": manifest["run_id"], "provider": provider.name, "model": provider.vision_model,
              "counts": {}, "errors": [], "vision_usage": usage}
    model_digest = hashlib.sha256(provider.vision_model.encode()).hexdigest()
    cache_dir = directory / "extractions" / provider.name / model_digest
    counts = Counter()
    sent_images = set()
    deferred_images = set()
    for task in manifest["tasks"]:
        for row in task["cards"]:
            card = restore_card(row, directory)
            try:
                digest = hashlib.sha256(read_card_png(card.screenshot_path)).hexdigest()
                cache = cache_dir / f"{digest}.json"
                if provider.name == "zhipu" and provider.vision_model == ZHIPU_MODEL:
                    cache = directory / "extractions" / f"{ZHIPU_MODEL}-{digest}.json"
                if cache.is_file():
                    fields = read_json(cache)
                    usage["cache_hits"] += 1
                else:
                    if max_new_images is not None:
                        if digest in sent_images:
                            # A successful previous extraction would already have a cache file.
                            raise VisionError("previous_extraction_failed", "本轮同一截图已识别失败")
                        if len(sent_images) >= max_new_images:
                            deferred_images.add(digest)
                            usage["deferred_images"] = len(deferred_images)
                            counts["deferred"] += 1
                            continue
                    sent_images.add(digest)
                    usage["sent_images"] = len(sent_images)
                    fields = extract_card(card, provider=provider)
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
                error = {"platform": card.platform, "keyword": card.keyword, "rank": card.rank, "error": code}
                if isinstance(exc, VisionError) and exc.http_status is not None:
                    error["http_status"] = exc.http_status
                    if exc.provider_code:
                        error["provider_code"] = exc.provider_code
                report["errors"].append(error)
                counts["failed"] += 1
                if code in {"authentication", "missing_key", "model_unavailable", "permission_denied", "quota_exhausted"}:
                    report["counts"] = dict(counts)
                    write_json(directory / "report.json", report)
                    raise
        report["counts"] = dict(counts)
        write_json(directory / "report.json", report)
    progress(f"本轮新图识别 {usage['sent_images']} 张，缓存命中 {usage['cache_hits']} 次，"
             f"推迟新图 {usage['deferred_images']} 张。识别与发布结果：{dict(counts)}")
    return report
