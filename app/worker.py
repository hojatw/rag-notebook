"""Ingest worker (P1-1).

Drains the ``ingest_jobs`` queue by running :func:`app.ingest.process_source`.
The same :func:`run_worker_loop` coroutine powers both deployment modes:

* **Standalone** — ``python -m app.worker`` runs a dedicated process so the
  CPU-heavy PDF extraction/embedding lives off the web process (the real P1-1
  win). Used in production with ``NOTEBOOKLM_INLINE_WORKER=0`` on the app.
* **Inline** — the FastAPI lifespan spins this loop as a background task when
  ``NOTEBOOKLM_INLINE_WORKER`` is enabled (the default), so a single
  ``uvicorn app.main:app`` keeps ingesting like before — just queue-backed and
  restart-durable.

``process_source`` swallows its own ingestion errors (marking the source
``failed``), so the ``except`` here only fires on a true crash/cancel; those
jobs are retried or failed via the queue's visibility timeout.
"""
import asyncio
import logging
import signal

import httpx

from .config import config
from .db import init_db
from .ingest import process_source
from .jobs import claim_next_job, mark_done, requeue_or_fail
from .llm import close_http_client, set_http_client
from .logging_setup import LoggingConfigError, configure_logging, worker_log_settings
from .worker_health import start_health_server

logger = logging.getLogger("notebooklm")

DEFAULT_POLL_INTERVAL_S = config.jobs.poll_interval_s


async def _wait(interval: float, stop_event: "asyncio.Event | None") -> None:
    """Sleep ``interval`` seconds, waking early if ``stop_event`` is set."""
    if stop_event is None:
        await asyncio.sleep(interval)
        return
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=interval)
    except asyncio.TimeoutError:
        pass


async def run_worker_loop(
    *,
    poll_interval: float = DEFAULT_POLL_INTERVAL_S,
    stop_event: "asyncio.Event | None" = None,
) -> None:
    """Poll the queue and process jobs until ``stop_event`` is set or cancelled."""
    logger.info("ingest_worker_started poll_interval=%s", poll_interval)
    while stop_event is None or not stop_event.is_set():
        job = claim_next_job()
        if job is None:
            await _wait(poll_interval, stop_event)
            continue
        logger.info(
            "ingest_job_claimed job_id=%s source_id=%s attempt=%s",
            job["id"], job["source_id"], job["attempts"],
        )
        try:
            await process_source(job["source_id"], job_id=job["id"])
            mark_done(job["id"])
            logger.info("ingest_job_done job_id=%s source_id=%s", job["id"], job["source_id"])
        except asyncio.CancelledError:
            # Shutdown mid-job: leave it 'running' so the visibility timeout
            # re-claims it on the next start.
            raise
        except Exception as exc:  # pragma: no cover - true worker crash path
            logger.exception("ingest_job_crashed job_id=%s source_id=%s", job["id"], job["source_id"])
            requeue_or_fail(job["id"], job["source_id"], job["attempts"], str(exc))
    logger.info("ingest_worker_stopped")


async def _run_standalone() -> None:
    init_db()
    set_http_client(httpx.AsyncClient(timeout=None))
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, ValueError):  # e.g. non-main thread / Windows
            pass
    health_server = None
    try:
        if config.jobs.health_port:
            health_server = await start_health_server(config.jobs.health_port)
        await run_worker_loop(stop_event=stop_event)
    finally:
        if health_server is not None:
            health_server.close()
            await health_server.wait_closed()
        await close_http_client()


def main() -> None:
    try:
        log_settings = worker_log_settings()
        configure_logging(log_settings)
    except LoggingConfigError as exc:
        raise SystemExit(f"worker_logging_config_invalid: {exc}") from None
    logger.info(
        "ingest_worker_logging worker_id=%s log_level=%s log_file=%s max_bytes=%s backup_count=%s",
        log_settings.worker_id, log_settings.level, log_settings.log_file,
        log_settings.max_bytes, log_settings.backup_count,
    )
    try:
        asyncio.run(_run_standalone())
    except Exception:
        # Logged, not just raised: a bare traceback reaches the console only.
        logger.exception("ingest_worker_crashed worker_id=%s", log_settings.worker_id)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
