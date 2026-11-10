"""Worker tests: database queue claiming, retry/backoff, crash recovery
sweep, retention, progress phases, file storage, summaries and the libass
startup probe."""

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.config import get_settings
from app.models import ClipJob, ClipStatus, Platform, PublishJob, PublishTarget, Video
from worker import main as worker_main
from worker.clipper import ClipExtractionError, ExtractionResult


@pytest.fixture()
def worker_db(monkeypatch, session_factory):
    monkeypatch.setattr(worker_main, "SessionLocal", session_factory)
    return session_factory


@pytest.fixture(autouse=True)
def fake_thumbnail(monkeypatch):
    """Stub the poster-frame generator (real ffmpeg would choke on the
    1-byte fake clips). Tests override it to exercise the failure path."""

    def fake(clip_path, output_dir):
        thumb = Path(output_dir) / "thumb.jpg"
        thumb.write_bytes(b"\xff\xd8")
        return thumb

    monkeypatch.setattr(worker_main, "generate_thumbnail", fake)


@pytest.fixture(autouse=True)
def quiet_libass_probe(monkeypatch):
    """Keep run_forever's startup ffmpeg probe out of unit tests; yields the
    real function so the probe's own tests can still call it."""
    original = worker_main.warn_if_ass_filter_missing
    monkeypatch.setattr(worker_main, "warn_if_ass_filter_missing", lambda: None)
    return original


def make_job(
    session_factory,
    *,
    status: ClipStatus = ClipStatus.queued,
    attempts: int = 0,
    available_at: datetime | None = None,
    updated_at: datetime | None = None,
    created_at: datetime | None = None,
    render_spec: dict | None = None,
) -> str:
    with session_factory() as db:
        video = Video(
            platform=Platform.youtube,
            source_url="https://www.youtube.com/watch?v=abc123",
            # Unique per job: (platform, source_id) is a unique constraint.
            source_id=f"abc-{uuid.uuid4().hex[:10]}",
        )
        job = ClipJob(
            video=video,
            start_seconds=5.0,
            end_seconds=15.0,
            status=status,
            attempts=attempts,
            available_at=available_at,
            render_spec=render_spec,
        )
        if created_at is not None:
            job.created_at = created_at
        db.add_all([video, job])
        db.commit()
        if updated_at is not None:
            job.updated_at = updated_at
            db.commit()
        return job.id


def get_job(session_factory, job_id: str) -> ClipJob:
    with session_factory() as db:
        return db.get(ClipJob, job_id)


def patch_extract(monkeypatch, side_effect=None):
    calls: list[tuple] = []

    def fake_extract(source_url, start, end, output_dir, **kwargs):
        calls.append((source_url, start, end))
        if side_effect is not None:
            raise side_effect
        output = Path(output_dir) / "clip.mp4"
        output.write_bytes(b"\x00")
        return ExtractionResult(
            output=output,
            mode="copy",
            download_seconds=1.25,
            process_seconds=0.5,
            output_bytes=1,
        )

    monkeypatch.setattr(worker_main, "extract_clip", fake_extract)
    return calls


def summaries(caplog) -> list[dict]:
    prefix = worker_main.JOB_SUMMARY_PREFIX
    return [
        json.loads(r.getMessage()[len(prefix):])
        for r in caplog.records
        if r.getMessage().startswith(prefix)
    ]


def ago(**kwargs) -> datetime:
    return datetime.now(timezone.utc) - timedelta(**kwargs)


# ---- Claiming ----


class TestClaim:
    def test_empty_queue_claims_nothing(self, worker_db):
        assert worker_main.claim_next_job() is None

    def test_claims_oldest_runnable_job_and_marks_it_processing(self, worker_db):
        newer = make_job(worker_db, created_at=ago(minutes=1))
        older = make_job(worker_db, created_at=ago(minutes=5))
        assert worker_main.claim_next_job() == ("clip", older)
        job = get_job(worker_db, older)
        assert job.status == ClipStatus.processing
        assert job.attempts == 1
        assert job.processing_started_at is not None
        assert get_job(worker_db, newer).status == ClipStatus.queued

    def test_job_in_backoff_is_not_claimed_yet(self, worker_db):
        make_job(worker_db, available_at=datetime.now(timezone.utc) + timedelta(minutes=5))
        assert worker_main.claim_next_job() is None

    def test_job_whose_backoff_elapsed_is_claimed(self, worker_db):
        job_id = make_job(worker_db, available_at=ago(seconds=1))
        assert worker_main.claim_next_job() == ("clip", job_id)

    @pytest.mark.parametrize(
        "status", [ClipStatus.processing, ClipStatus.completed, ClipStatus.failed]
    )
    def test_non_queued_jobs_are_never_claimed(self, worker_db, status):
        make_job(worker_db, status=status)
        assert worker_main.claim_next_job() is None

    def test_publish_jobs_are_claimed_after_clips(self, worker_db):
        clip_id = make_job(worker_db, status=ClipStatus.completed)
        with worker_db() as db:
            pub = PublishJob(clip_id=clip_id, target=PublishTarget.youtube)
            db.add(pub)
            db.commit()
            pub_id = pub.id
        queued_clip = make_job(worker_db)
        assert worker_main.claim_next_job() == ("clip", queued_clip)
        assert worker_main.claim_next_job() == ("publish", pub_id)


# ---- Running clip jobs ----


class TestClipJobs:
    def test_success_saves_files_and_completes(self, monkeypatch, worker_db, media_dir):
        job_id = make_job(worker_db)
        patch_extract(monkeypatch)
        assert worker_main.run_once() == ("clip", job_id)

        job = get_job(worker_db, job_id)
        assert job.status == ClipStatus.completed
        assert job.media_key == f"clips/{job_id}.mp4"
        assert job.thumb_key == f"clips/{job_id}.jpg"
        assert job.completed_at is not None
        assert job.phase is None
        assert (media_dir / job.media_key).read_bytes() == b"\x00"
        assert (media_dir / job.thumb_key).is_file()
        # Atomic save leaves no partial files behind.
        assert not list((media_dir / "clips").glob(".*partial"))

    def test_retryable_failure_requeues_with_backoff(self, monkeypatch, worker_db):
        job_id = make_job(worker_db)
        patch_extract(
            monkeypatch,
            side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
        )
        before = datetime.now(timezone.utc)
        worker_main.run_once()

        job = get_job(worker_db, job_id)
        assert job.status == ClipStatus.queued
        assert job.attempts == 1
        assert job.error == "Clip extraction failed, will retry"
        available_at = job.available_at.replace(tzinfo=timezone.utc)
        assert available_at >= before + worker_main.retry_delay(1) - timedelta(seconds=1)
        # Not runnable again until the backoff passes.
        assert worker_main.claim_next_job() is None

    def test_backoff_grows_with_each_attempt(self):
        delays = [worker_main.retry_delay(n) for n in (1, 2, 3)]
        assert delays == sorted(delays) and len(set(delays)) == 3
        assert worker_main.retry_delay(100) == timedelta(seconds=900)

    def test_last_attempt_fails_the_job(self, monkeypatch, worker_db):
        job_id = make_job(worker_db, attempts=worker_main.MAX_ATTEMPTS - 1)
        patch_extract(
            monkeypatch,
            side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
        )
        worker_main.run_once()
        job = get_job(worker_db, job_id)
        assert job.status == ClipStatus.failed
        assert job.attempts == worker_main.MAX_ATTEMPTS
        assert job.completed_at is not None

    def test_permanent_failure_fails_on_first_attempt(self, monkeypatch, worker_db):
        job_id = make_job(worker_db)
        patch_extract(
            monkeypatch, side_effect=ClipExtractionError("Video is private", retryable=False)
        )
        worker_main.run_once()
        job = get_job(worker_db, job_id)
        assert (job.status, job.error, job.attempts) == (ClipStatus.failed, "Video is private", 1)

    def test_unexpected_crash_is_retried_with_a_generic_message(self, monkeypatch, worker_db):
        job_id = make_job(worker_db)
        patch_extract(monkeypatch, side_effect=RuntimeError("disk full: /secret/path"))
        worker_main.run_once()
        job = get_job(worker_db, job_id)
        assert job.status == ClipStatus.queued
        assert job.error == "Clip processing failed"

    def test_thumbnail_failure_never_fails_the_job(self, monkeypatch, worker_db):
        job_id = make_job(worker_db)
        patch_extract(monkeypatch)
        monkeypatch.setattr(worker_main, "generate_thumbnail", lambda *a, **k: None)
        worker_main.run_once()
        job = get_job(worker_db, job_id)
        assert job.status == ClipStatus.completed
        assert job.thumb_key is None


class TestPhases:
    def _capture_phase(self, monkeypatch, worker_db, job_id):
        seen: list[str | None] = []

        def fake_extract(source_url, start, end, output_dir, **kwargs):
            seen.append(get_job(worker_db, job_id).phase)
            output = Path(output_dir) / "clip.mp4"
            output.write_bytes(b"\x00")
            return ExtractionResult(
                output=output, mode="copy", download_seconds=0, process_seconds=0, output_bytes=1
            )

        monkeypatch.setattr(worker_main, "extract_clip", fake_extract)
        return seen

    def test_passthrough_job_reports_downloading(self, monkeypatch, worker_db):
        job_id = make_job(worker_db)
        seen = self._capture_phase(monkeypatch, worker_db, job_id)
        worker_main.run_once()
        assert seen == ["downloading"]
        assert get_job(worker_db, job_id).phase is None

    def test_vertical_job_reports_rendering(self, monkeypatch, worker_db):
        spec = {
            "layout": "crop",
            "regions": {"screen": {"x": 0.2, "y": 0, "w": 0.3, "h": 1}},
            "captions": {"enabled": False, "preset": "bold_center"},
        }
        job_id = make_job(worker_db, render_spec=spec)
        seen = self._capture_phase(monkeypatch, worker_db, job_id)
        worker_main.run_once()
        assert seen == ["rendering"]

    def test_phase_cleared_on_retry(self, monkeypatch, worker_db):
        job_id = make_job(worker_db)
        patch_extract(monkeypatch, side_effect=ClipExtractionError("x", retryable=True))
        worker_main.run_once()
        assert get_job(worker_db, job_id).phase is None


class TestSummary:
    def test_summary_logged_on_success(self, monkeypatch, worker_db, caplog):
        make_job(worker_db)
        patch_extract(monkeypatch)
        with caplog.at_level(logging.INFO, logger="worker"):
            worker_main.run_once()
        (payload,) = summaries(caplog)
        assert payload["outcome"] == "completed"
        assert payload["attempt"] == 1
        assert payload["download_seconds"] == 1.25
        assert payload["total_seconds"] >= 0

    @pytest.mark.parametrize(("retryable", "outcome"), [(True, "retry"), (False, "failed")])
    def test_summary_logged_on_failure(self, monkeypatch, worker_db, caplog, retryable, outcome):
        make_job(worker_db)
        patch_extract(monkeypatch, side_effect=ClipExtractionError("x", retryable=retryable))
        with caplog.at_level(logging.INFO, logger="worker"):
            worker_main.run_once()
        (payload,) = summaries(caplog)
        assert payload["outcome"] == outcome
        assert payload["error_class"] == "ClipExtractionError"


# ---- Sweep ----


class TestSweep:
    def test_stale_processing_job_is_requeued(self, worker_db):
        job_id = make_job(
            worker_db,
            status=ClipStatus.processing,
            attempts=1,
            updated_at=ago(seconds=worker_main.STALE_PROCESSING_SECONDS + 60),
        )
        worker_main.run_sweep()
        job = get_job(worker_db, job_id)
        assert job.status == ClipStatus.queued
        assert job.error == "Processing was interrupted"

    def test_stale_processing_job_out_of_attempts_fails(self, worker_db):
        job_id = make_job(
            worker_db,
            status=ClipStatus.processing,
            attempts=worker_main.MAX_ATTEMPTS,
            updated_at=ago(seconds=worker_main.STALE_PROCESSING_SECONDS + 60),
        )
        worker_main.run_sweep()
        assert get_job(worker_db, job_id).status == ClipStatus.failed

    def test_running_job_with_fresh_heartbeat_is_left_alone(self, worker_db):
        job_id = make_job(worker_db, status=ClipStatus.processing, attempts=1)
        worker_main.run_sweep()
        assert get_job(worker_db, job_id).status == ClipStatus.processing

    def test_stale_publish_job_is_requeued(self, worker_db):
        clip_id = make_job(worker_db, status=ClipStatus.completed)
        with worker_db() as db:
            pub = PublishJob(
                clip_id=clip_id, target=PublishTarget.x, status=ClipStatus.processing, attempts=1
            )
            db.add(pub)
            db.commit()
            pub.updated_at = ago(seconds=worker_main.STALE_PROCESSING_SECONDS + 60)
            db.commit()
            pub_id = pub.id
        worker_main.run_sweep()
        with worker_db() as db:
            assert db.get(PublishJob, pub_id).status == ClipStatus.queued

    def test_retention_deletes_old_clip_files(self, monkeypatch, worker_db, media_dir):
        monkeypatch.setattr(get_settings(), "clip_retention_days", 7)
        old_id = make_job(worker_db, status=ClipStatus.completed)
        new_id = make_job(worker_db, status=ClipStatus.completed)
        (media_dir / "clips").mkdir(parents=True)
        with worker_db() as db:
            for job_id, age in ((old_id, 8), (new_id, 1)):
                job = db.get(ClipJob, job_id)
                job.media_key = f"clips/{job_id}.mp4"
                job.thumb_key = f"clips/{job_id}.jpg"
                job.completed_at = ago(days=age)
                (media_dir / job.media_key).write_bytes(b"\x00")
                (media_dir / job.thumb_key).write_bytes(b"\x00")
            db.commit()

        worker_main.run_sweep()

        assert not (media_dir / f"clips/{old_id}.mp4").exists()
        assert not (media_dir / f"clips/{old_id}.jpg").exists()
        assert get_job(worker_db, old_id).media_key is None
        assert (media_dir / f"clips/{new_id}.mp4").exists()

    def test_retention_zero_keeps_everything(self, worker_db, media_dir):
        job_id = make_job(worker_db, status=ClipStatus.completed)
        (media_dir / "clips").mkdir(parents=True)
        with worker_db() as db:
            job = db.get(ClipJob, job_id)
            job.media_key = f"clips/{job_id}.mp4"
            job.completed_at = ago(days=3650)
            (media_dir / job.media_key).write_bytes(b"\x00")
            db.commit()
        worker_main.run_sweep()
        assert (media_dir / f"clips/{job_id}.mp4").exists()


# ---- Heartbeat and loop ----


def test_heartbeat_refreshes_updated_at_while_running(worker_db):
    job_id = make_job(
        worker_db, status=ClipStatus.processing, attempts=1, updated_at=ago(minutes=10)
    )
    with worker_main.Heartbeat(ClipJob, job_id, interval_seconds=0.01):
        import time

        time.sleep(0.1)
    updated = get_job(worker_db, job_id).updated_at.replace(tzinfo=timezone.utc)
    assert updated > ago(minutes=1)


class LoopExit(BaseException):
    """BaseException so run_forever's `except Exception` guard doesn't
    swallow it."""


def test_run_forever_backs_off_on_database_errors(monkeypatch, worker_db):
    sleeps: list[float] = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 4:
            raise LoopExit

    def broken():
        raise RuntimeError("database is down")

    monkeypatch.setattr(worker_main, "run_once", broken)
    monkeypatch.setattr(worker_main, "run_sweep", lambda: None)
    monkeypatch.setattr(worker_main.time, "sleep", sleep)
    with pytest.raises(LoopExit):
        worker_main.run_forever()
    assert sleeps == [1.0, 2.0, 4.0, 8.0]


def test_run_forever_probes_libass_at_startup(monkeypatch, worker_db):
    calls: list[int] = []
    monkeypatch.setattr(worker_main, "warn_if_ass_filter_missing", lambda: calls.append(1))
    monkeypatch.setattr(worker_main, "run_once", lambda: None)
    monkeypatch.setattr(worker_main.time, "sleep", lambda s: (_ for _ in ()).throw(LoopExit()))
    with pytest.raises(LoopExit):
        worker_main.run_forever()
    assert calls == [1]


# ---- libass probe ----

FILTERS_WITH_ASS = (
    " T.. scale             V->V       Scale the input video size.\n"
    " T.. ass               V->V       Render ASS subtitles onto input video.\n"
)
FILTERS_WITHOUT_ASS = (
    " T.. scale             V->V       Scale the input video size.\n"
    " T.. subtitles         V->V       Render text subtitles onto input video.\n"
)


def test_libass_probe_warns_when_ass_filter_missing(monkeypatch, caplog, quiet_libass_probe):
    monkeypatch.setattr(
        worker_main.clipper, "_run_process", lambda cmd, timeout, **kw: (0, FILTERS_WITHOUT_ASS, "")
    )
    with caplog.at_level(logging.WARNING, logger="worker"):
        quiet_libass_probe()
    assert any("'ass' filter" in r.getMessage() for r in caplog.records)


def test_libass_probe_quiet_when_ass_filter_present(monkeypatch, caplog, quiet_libass_probe):
    monkeypatch.setattr(
        worker_main.clipper, "_run_process", lambda cmd, timeout, **kw: (0, FILTERS_WITH_ASS, "")
    )
    with caplog.at_level(logging.WARNING, logger="worker"):
        quiet_libass_probe()
    assert caplog.records == []


def test_libass_probe_never_crashes_the_worker(monkeypatch, caplog, quiet_libass_probe):
    def boom(cmd, timeout, **kw):
        raise OSError("no ffmpeg on PATH")

    monkeypatch.setattr(worker_main.clipper, "_run_process", boom)
    with caplog.at_level(logging.WARNING, logger="worker"):
        quiet_libass_probe()
    assert any("probe" in r.getMessage().lower() for r in caplog.records)
