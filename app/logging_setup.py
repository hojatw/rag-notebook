"""Console + rotating-file logging shared by the web app and the ingest worker (O2).

Importing this module does nothing: no handler, directory or file is created
until a process calls :func:`configure_logging`. That is what lets the worker
use it without ever opening the web app's ``logs/app.log``.

One rotating file has exactly one writing process. Python's
``RotatingFileHandler`` does not coordinate rotation between processes, so two
workers on one path would lose or overwrite each other's records. Each worker's
file name therefore carries its ``NOTEBOOKLM_WORKER_ID``, and the worker holds
an exclusive lock next to the file for as long as it runs: a second worker
started with the same id stops with an explanation instead of sharing it.

Settings are plain environment variables, documented in ``docs/DEVELOPMENT.md``
→ *Logging*. A blank value means "use the default", so Compose can pass
``${VAR:-}`` through.
"""
import dataclasses
import logging
import os
import re
from collections.abc import Mapping
from logging.handlers import RotatingFileHandler
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Unix
    fcntl = None

LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
DEFAULT_LEVEL = "INFO"
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 5
DEFAULT_WORKER_ID = "worker01"
WORKER_ID_PLACEHOLDER = "{worker_id}"

_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_LEVEL_ALIASES = {"WARN": "WARNING", "FATAL": "CRITICAL"}
# No dots or slashes: an id can neither leave the log directory nor imitate a
# rotated backup's ".1" suffix.
_WORKER_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
# At DEBUG, pdfminer logs every token it reads, which is the document's text.
_CONTENT_LOGGERS = ("pdfminer",)

logger = logging.getLogger(__name__)


class LoggingConfigError(ValueError):
    """A logging setting that must be corrected before the process can start."""


@dataclasses.dataclass(frozen=True)
class LogSettings:
    level: str
    log_file: Path
    max_bytes: int
    backup_count: int
    # Set for a standalone worker only. It also turns on the exclusive file lock
    # and the console-only fallback when the file cannot be opened.
    worker_id: str | None = None
    # The rejected NOTEBOOKLM_LOG_LEVEL, when `level` is the fallback for it.
    invalid_level: str | None = None


def _value(environ: Mapping[str, str], name: str, default: str) -> str:
    return environ.get(name, "").strip() or default


def resolve_level(environ: Mapping[str, str]) -> tuple[str, str | None]:
    """Return ``(level, rejected value or None)``.

    An unknown level falls back to INFO rather than stopping the app: a typo in
    a verbosity setting should not take the service down.
    """
    raw = _value(environ, "NOTEBOOKLM_LOG_LEVEL", DEFAULT_LEVEL)
    level = _LEVEL_ALIASES.get(raw.upper(), raw.upper())
    return (level, None) if level in _LEVELS else (DEFAULT_LEVEL, raw)


def _non_negative_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = _value(environ, name, str(default))
    try:
        number = int(raw)
    except ValueError:
        number = -1
    if number < 0:
        raise LoggingConfigError(f"{name} must be a whole number of 0 or more, got {raw[:80]!r}")
    return number


def _web_log_file(environ: Mapping[str, str]) -> Path:
    return Path(_value(environ, "NOTEBOOKLM_LOG_FILE", str(_LOG_DIR / "app.log")))


def _common(environ: Mapping[str, str]) -> dict:
    level, invalid_level = resolve_level(environ)
    return {
        "level": level,
        "invalid_level": invalid_level,
        "max_bytes": _non_negative_int(environ, "NOTEBOOKLM_LOG_MAX_BYTES", DEFAULT_MAX_BYTES),
        "backup_count": _non_negative_int(environ, "NOTEBOOKLM_LOG_BACKUP_COUNT", DEFAULT_BACKUP_COUNT),
    }


def web_log_settings(environ: Mapping[str, str] = os.environ) -> LogSettings:
    return LogSettings(log_file=_web_log_file(environ), **_common(environ))


def worker_log_settings(environ: Mapping[str, str] = os.environ) -> LogSettings:
    """Settings for ``python -m app.worker``.

    ``NOTEBOOKLM_LOG_FILE`` is deliberately not used as the worker's path: the
    Docker image sets it to ``app.log`` for every container.
    """
    worker_id = _value(environ, "NOTEBOOKLM_WORKER_ID", DEFAULT_WORKER_ID)
    if not _WORKER_ID_RE.fullmatch(worker_id):
        raise LoggingConfigError(
            "NOTEBOOKLM_WORKER_ID must be 1-32 ASCII letters, digits, '-' or '_', starting with a "
            f"letter or digit, got {worker_id[:80]!r}"
        )
    template = _value(
        environ, "NOTEBOOKLM_WORKER_LOG_FILE", str(_LOG_DIR / f"worker-{WORKER_ID_PLACEHOLDER}.log")
    )
    if WORKER_ID_PLACEHOLDER not in template or re.search(r"[{}]", template.replace(WORKER_ID_PLACEHOLDER, "")):
        raise LoggingConfigError(
            f"NOTEBOOKLM_WORKER_LOG_FILE must contain {WORKER_ID_PLACEHOLDER} and no other braces, so that "
            f"every worker writes its own file, got {template[:200]!r}"
        )
    log_file = Path(template.replace(WORKER_ID_PLACEHOLDER, worker_id))
    if re.search(r"\.\d+$", log_file.name):
        raise LoggingConfigError(
            f"NOTEBOOKLM_WORKER_LOG_FILE gives {log_file.name!r}, which looks like a rotated backup; "
            "end the file name with a suffix such as .log"
        )
    if log_file.resolve() == _web_log_file(environ).resolve():
        raise LoggingConfigError(f"the worker log file is the web app's own log file: {log_file}")
    return LogSettings(log_file=log_file, worker_id=worker_id, **_common(environ))


class _ExclusiveRotatingFileHandler(RotatingFileHandler):
    """A rotating file held by one process, via a lock on ``<file>.lock``.

    The lock is on a separate file because rotation renames the log itself. The
    kernel drops it when the process ends, however it ends, so a crash or a
    SIGKILL never blocks the restart.
    """

    def __init__(self, filename: Path, **kwargs) -> None:
        self._lock_file = open(f"{filename}.lock", "a", encoding="utf-8")
        try:
            self.lock_error = self._acquire()
            super().__init__(filename, **kwargs)
        except BaseException:
            self._lock_file.close()
            raise

    def _acquire(self) -> str | None:
        """Take the lock; return why not when this filesystem has no locking."""
        if fcntl is None:  # pragma: no cover - non-Unix
            return "file locking is not available on this platform"
        try:
            fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LoggingConfigError(
                f"{self._lock_file.name} is held by another running worker; "
                "give each worker its own NOTEBOOKLM_WORKER_ID"
            ) from None
        except OSError as exc:
            return str(exc)
        return None

    def close(self) -> None:
        super().close()
        self._lock_file.close()


def limit_content_loggers() -> None:
    """Keep parser loggers that print document text above DEBUG."""
    for name in _CONTENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)


def configure_logging(settings: LogSettings) -> None:
    """Attach the console and rotating-file handlers to the root logger.

    Safe to call again: a handler already in place is not added twice. The
    console comes first, so everything that goes wrong with the file is still
    reported there. When the file cannot be opened a worker carries on with the
    console only; the web app fails to start, as it always has.
    """
    formatter = logging.Formatter(LOG_FORMAT)
    root_logger = logging.getLogger()
    root_logger.setLevel(settings.level)
    limit_content_loggers()

    if not any(getattr(handler, "_notebooklm_console", False) for handler in root_logger.handlers):
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler.setLevel(settings.level)
        console_handler._notebooklm_console = True
        root_logger.addHandler(console_handler)

    _add_file_handler(root_logger, formatter, settings)
    # Last, so that it reaches the file as well as the console.
    if settings.invalid_level is not None:
        logger.warning("log_level_invalid value=%r fallback=%s", settings.invalid_level[:80], settings.level)


def _add_file_handler(root_logger: logging.Logger, formatter: logging.Formatter, settings: LogSettings) -> None:
    log_file = settings.log_file.resolve()
    if any(getattr(handler, "_notebooklm_log_file", None) == log_file for handler in root_logger.handlers):
        return
    handler_class = RotatingFileHandler if settings.worker_id is None else _ExclusiveRotatingFileHandler
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = handler_class(
            log_file,
            maxBytes=settings.max_bytes,
            backupCount=settings.backup_count,
            encoding="utf-8",
        )
    except OSError as exc:
        if settings.worker_id is None:
            raise
        logger.error(
            "worker_log_file_unavailable worker_id=%s path=%s error=%s detail=logging to the console only",
            settings.worker_id, log_file, exc,
        )
        return
    file_handler.setFormatter(formatter)
    file_handler.setLevel(settings.level)
    file_handler._notebooklm_log_file = log_file
    root_logger.addHandler(file_handler)
    if getattr(file_handler, "lock_error", None):
        logger.warning(
            "worker_log_lock_unavailable worker_id=%s path=%s error=%s detail=duplicate worker ids are not detected",
            settings.worker_id, log_file, file_handler.lock_error,
        )
