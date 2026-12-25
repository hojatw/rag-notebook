"""O2: web and worker logs persist to separate rotating files, one writer each.

The end-to-end tests run the real ``python -m app.worker`` against a temp
database, because what matters is what lands in the files on disk.
"""
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app import logging_setup
from app.logging_setup import LoggingConfigError, configure_logging, web_log_settings, worker_log_settings

ROOT = Path(__file__).resolve().parents[1]
API_KEY = "sk-o2-very-secret-key-0123456789"
SOURCE_TEXT = "機密專案代號藍鯨的預算是四千二百萬元 and the confidential codename is Blue Whale"
LEAK_MARKERS = (API_KEY, "藍鯨", "四千二百萬", "Blue Whale")


@pytest.fixture
def root_logger():
    """The root logger with no handlers, restored afterwards."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    root.handlers[:] = []
    yield root
    for handler in root.handlers:
        handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


def _worker_env(tmp_path, **overrides):
    return {"NOTEBOOKLM_WORKER_LOG_FILE": str(tmp_path / "worker-{worker_id}.log"), **overrides}


# --- settings -------------------------------------------------------------------


def test_defaults_need_no_configuration():
    web, worker = web_log_settings({}), worker_log_settings({})
    assert web.log_file == ROOT / "logs" / "app.log"
    assert worker.log_file == ROOT / "logs" / "worker-worker01.log"
    assert (worker.level, worker.max_bytes, worker.backup_count) == ("INFO", 5 * 1024 * 1024, 5)


def test_blank_values_mean_default():
    """Compose passes ``${VAR:-}`` through as an empty string."""
    names = ("LOG_LEVEL", "LOG_FILE", "LOG_MAX_BYTES", "LOG_BACKUP_COUNT", "WORKER_ID", "WORKER_LOG_FILE")
    blank = {f"NOTEBOOKLM_{name}": "" for name in names}
    assert worker_log_settings(blank) == worker_log_settings({})
    assert web_log_settings(blank) == web_log_settings({})


def test_worker_ignores_the_web_log_file_set_by_the_docker_image():
    assert "NOTEBOOKLM_LOG_FILE=/app/logs/app.log" in (ROOT / "Dockerfile").read_text()
    worker = worker_log_settings({"NOTEBOOKLM_LOG_FILE": "/app/logs/app.log"})
    assert worker.log_file.name == "worker-worker01.log"


@pytest.mark.parametrize("worker_id", ["../app", "a/b", "worker.1", "-x", "工人", "a b", "a\nb", "x" * 33])
def test_unsafe_worker_id_is_rejected(worker_id):
    with pytest.raises(LoggingConfigError, match="NOTEBOOKLM_WORKER_ID"):
        worker_log_settings({"NOTEBOOKLM_WORKER_ID": worker_id})


@pytest.mark.parametrize("template", ["logs/worker.log", "logs/{worker_id}-{pid}.log", "logs/worker.log.{worker_id}"])
def test_template_that_could_share_a_file_is_rejected(template):
    with pytest.raises(LoggingConfigError, match="NOTEBOOKLM_WORKER_LOG_FILE"):
        worker_log_settings({"NOTEBOOKLM_WORKER_LOG_FILE": template, "NOTEBOOKLM_WORKER_ID": "1"})


def test_worker_cannot_be_pointed_at_the_web_log(tmp_path):
    with pytest.raises(LoggingConfigError, match="web app's own log file"):
        worker_log_settings({
            "NOTEBOOKLM_LOG_FILE": str(tmp_path / "app.log"),
            "NOTEBOOKLM_WORKER_LOG_FILE": str(tmp_path / "{worker_id}.log"),
            "NOTEBOOKLM_WORKER_ID": "app",
        })


@pytest.mark.parametrize("name", ["NOTEBOOKLM_LOG_MAX_BYTES", "NOTEBOOKLM_LOG_BACKUP_COUNT"])
@pytest.mark.parametrize("value", ["5MB", "-1", "1.5"])
def test_invalid_sizes_are_rejected(name, value):
    for settings in (web_log_settings, worker_log_settings):
        with pytest.raises(LoggingConfigError, match=name):
            settings({name: value})


def test_unknown_level_falls_back_to_info_and_says_so(tmp_path, root_logger):
    configure_logging(worker_log_settings(_worker_env(tmp_path, NOTEBOOKLM_LOG_LEVEL="verbose")))
    assert root_logger.level == logging.INFO
    assert "log_level_invalid value='verbose' fallback=INFO" in (tmp_path / "worker-worker01.log").read_text()


def test_level_aliases_keep_working():
    assert worker_log_settings({"NOTEBOOKLM_LOG_LEVEL": "warn"}).level == "WARNING"
    assert web_log_settings({"NOTEBOOKLM_LOG_LEVEL": "FATAL"}).level == "CRITICAL"


# --- handlers -------------------------------------------------------------------


def test_import_has_no_side_effects(tmp_path):
    script = (
        "import logging, app.logging_setup, app.worker, pathlib\n"
        "assert logging.getLogger().handlers == []\n"
        f"assert list(pathlib.Path({str(tmp_path)!r}).iterdir()) == []\n"
    )
    env = {**os.environ, **_worker_env(tmp_path), "NOTEBOOKLM_LOG_FILE": str(tmp_path / "app.log")}
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_repeated_setup_does_not_duplicate_lines(tmp_path, root_logger, capsys):
    settings = worker_log_settings(_worker_env(tmp_path))
    configure_logging(settings)
    configure_logging(settings)
    logging.getLogger("notebooklm").info("只寫一次")
    assert (tmp_path / "worker-worker01.log").read_text(encoding="utf-8").count("只寫一次") == 1
    assert capsys.readouterr().err.count("只寫一次") == 1


def test_unwritable_file_leaves_the_worker_on_console_only(tmp_path, root_logger, capsys):
    (tmp_path / "logs").write_text("a file where the directory should be")
    env = {"NOTEBOOKLM_WORKER_LOG_FILE": str(tmp_path / "logs" / "{worker_id}.log")}
    configure_logging(worker_log_settings(env))
    logging.getLogger("notebooklm").info("still visible")
    err = capsys.readouterr().err
    assert "worker_log_file_unavailable worker_id=worker01" in err
    assert "still visible" in err


def test_unwritable_file_still_stops_the_web_app(tmp_path, root_logger):
    (tmp_path / "logs").write_text("a file where the directory should be")
    with pytest.raises(OSError):
        configure_logging(web_log_settings({"NOTEBOOKLM_LOG_FILE": str(tmp_path / "logs" / "app.log")}))


def test_filesystem_without_locking_still_logs(tmp_path, root_logger, monkeypatch):
    def unsupported(*args):
        raise OSError("locking not supported")

    monkeypatch.setattr(logging_setup.fcntl, "flock", unsupported)
    configure_logging(worker_log_settings(_worker_env(tmp_path)))
    assert "worker_log_lock_unavailable" in (tmp_path / "worker-worker01.log").read_text()


def test_debug_level_does_not_log_pdf_text(tmp_path):
    """pdfminer prints every token at DEBUG; the child's stderr is relayed to the worker's file."""
    from test_extract_isolation import _minimal_pdf

    pdf = tmp_path / "secret.pdf"
    pdf.write_bytes(_minimal_pdf("BlueWhaleBudget"))
    result = subprocess.run(
        [sys.executable, "-m", "app.extract_child", str(pdf), str(tmp_path / "result.json"), "60"],
        cwd=ROOT, env={**os.environ, "NOTEBOOKLM_LOG_LEVEL": "DEBUG"}, capture_output=True, text=True, timeout=60,
    )
    assert "BlueWhaleBudget" in (tmp_path / "result.json").read_text()  # it was really parsed
    assert "BlueWhaleBudget" not in result.stderr


def test_invalid_level_does_not_break_extraction(tmp_path):
    source = tmp_path / "a.txt"
    source.write_text("hello world")
    result = subprocess.run(
        [sys.executable, "-m", "app.extract_child", str(source), str(tmp_path / "result.json"), "60"],
        cwd=ROOT, env={**os.environ, "NOTEBOOKLM_LOG_LEVEL": "verbose"}, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads((tmp_path / "result.json").read_text())["ok"] is True


# --- the real worker --------------------------------------------------------------


@pytest.fixture
def echoing_provider():
    """An embedding endpoint that rejects every request by quoting it back, key included."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body = json.dumps({
                "message": "input rejected by test provider",
                "input": sent["input"], "auth": self.headers["Authorization"],
            }).encode()
            self.send_response(400)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()
    server.server_close()


class _Deployment:
    """A temp database plus real worker processes writing under ``logs/``."""

    def __init__(self, tmp_path, db, provider_url):
        self.tmp_path, self.db, self.logs = tmp_path, db, tmp_path / "logs"
        self.children = []
        with db.connect() as conn:
            conn.execute(
                "UPDATE llm_settings SET embedding_base_url = ?, embedding_model = 'e', embedding_api_key = ? WHERE id = 1",
                (provider_url, db.encrypt_for_storage(API_KEY)),
            )

    def queue_sources(self, count):
        import app.jobs as jobs

        with self.db.connect() as conn:
            user_id = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()["id"]
            ids = []
            for _ in range(count):
                path = self.tmp_path / f"source-{time.monotonic_ns()}.txt"
                path.write_text(SOURCE_TEXT, encoding="utf-8")
                ids.append(conn.execute(
                    "INSERT INTO sources (user_id, filename, stored_path, status) VALUES (?, ?, ?, 'uploaded')",
                    (user_id, path.name, str(path)),
                ).lastrowid)
        for source_id in ids:
            jobs.enqueue_source(source_id)
        return ids

    def start(self, worker_id, **env):
        console = open(self.tmp_path / f"console-{worker_id}-{len(self.children)}.txt", "w+", encoding="utf-8")
        child = subprocess.Popen(
            [sys.executable, "-m", "app.worker"], cwd=ROOT, stdout=console, stderr=subprocess.STDOUT,
            env={
                **os.environ,
                "PYTHONIOENCODING": "utf-8",
                "NOTEBOOKLM_DATA_DIR": str(self.tmp_path / "data"),
                "NOTEBOOKLM_WORKER_ID": worker_id,
                "NOTEBOOKLM_LOG_FILE": str(self.logs / "app.log"),
                "NOTEBOOKLM_WORKER_LOG_FILE": str(self.logs / "worker-{worker_id}.log"),
                "NOTEBOOKLM_JOBS_POLL_INTERVAL_S": "0.05",
                **env,
            },
        )
        child.console = console
        self.children.append(child)
        return child

    @staticmethod
    def output(child):
        return Path(child.console.name).read_text(encoding="utf-8")

    def wait_for(self, child, text):
        deadline = time.time() + 60
        while text not in self.output(child):
            assert child.poll() is None and time.time() < deadline, self.output(child)
            time.sleep(0.05)

    def wait_until_drained(self):
        deadline = time.time() + 60
        while True:
            with self.db.connect() as conn:
                left = conn.execute("SELECT COUNT(*) AS n FROM ingest_jobs WHERE status != 'done'").fetchone()["n"]
            if not left:
                return
            assert time.time() < deadline, [self.output(child) for child in self.children]
            time.sleep(0.05)

    def stop(self, child):
        child.send_signal(signal.SIGTERM)
        assert child.wait(timeout=30) == 0, self.output(child)
        return self.output(child)

    def persisted(self, worker_id):
        """The worker's records across all rotated files, oldest first."""
        base = self.logs / f"worker-{worker_id}.log"
        backups = sorted(self.logs.glob(f"{base.name}.[0-9]*"), key=lambda p: -int(p.suffix[1:]))
        return "".join(p.read_text(encoding="utf-8") for p in [*backups, base])

    def close(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
                child.wait()
            child.console.close()


@pytest.fixture
def deployment(tmp_path, fresh_modules, echoing_provider):
    deployment = _Deployment(tmp_path, fresh_modules.db, echoing_provider)
    yield deployment
    deployment.close()


def _claimed(text):
    return re.findall(r"ingest_job_claimed job_id=\d+ source_id=(\d+)", text)


def test_two_workers_keep_separate_complete_files_across_rotation_and_restart(deployment):
    """Each file, with its backups, holds exactly what its own worker printed: nothing
    lost to rotation or restart, nothing written twice, nothing from the other worker."""
    rotation = {"NOTEBOOKLM_LOG_MAX_BYTES": "2000", "NOTEBOOKLM_LOG_BACKUP_COUNT": "200"}
    expected = {"worker01": "", "worker02": ""}
    source_ids = []
    for _ in range(2):  # the second round restarts both workers with the same ids
        children = {worker_id: deployment.start(worker_id, **rotation) for worker_id in expected}
        for child in children.values():
            deployment.wait_for(child, "ingest_worker_started")
        source_ids += deployment.queue_sources(6)
        deployment.wait_until_drained()
        for worker_id, child in children.items():
            expected[worker_id] += deployment.stop(child)

    for worker_id, console in expected.items():
        assert deployment.persisted(worker_id) == console
        assert console.count("ingest_worker_started") == 2
        assert _claimed(console), "both workers must have done some of the work"
        assert (deployment.logs / f"worker-{worker_id}.log.1").exists(), "rotation never happened"
    assert sorted(int(i) for text in expected.values() for i in _claimed(text)) == sorted(source_ids)
    assert not (deployment.logs / "app.log").exists()


def test_failed_ingest_is_diagnosable_from_the_file_without_leaking_content(deployment):
    source_id, = deployment.queue_sources(1)
    child = deployment.start("worker01", NOTEBOOKLM_LOG_LEVEL="DEBUG")
    deployment.wait_until_drained()
    deployment.stop(child)

    text = deployment.persisted("worker01")
    job_id = re.search(r"ingest_job_claimed job_id=(\d+)", text).group(1)
    failure = text[text.index(f"ingest_failed source_id={source_id} job_id={job_id} failed_stage=embed"):]
    assert "Traceback (most recent call last):" in failure
    assert "in process_source" in failure
    assert "httpx.HTTPStatusError: HTTP 400" in failure
    assert "input rejected by test provider" in failure  # the provider's own words stay

    with deployment.db.connect() as conn:
        stored_error = conn.execute("SELECT error FROM sources WHERE id = ?", (source_id,)).fetchone()["error"]
    for marker in LEAK_MARKERS:
        assert marker not in text
        assert marker not in stored_error


def test_second_worker_with_the_same_id_refuses_to_start(deployment):
    first = deployment.start("worker01")
    deployment.wait_for(first, "ingest_worker_started")
    second = deployment.start("worker01")
    assert second.wait(timeout=60) == 1
    assert "worker_logging_config_invalid" in deployment.output(second)
    assert "NOTEBOOKLM_WORKER_ID" in deployment.output(second)

    first.kill()  # not a clean exit: the lock must not outlive the process
    first.wait()
    third = deployment.start("worker01")
    deployment.wait_for(third, "ingest_worker_started")
    deployment.stop(third)


def test_worker_crash_is_written_to_its_file(deployment):
    child = deployment.start("worker01", NOTEBOOKLM_DATA_DIR="/dev/null/nowhere")
    assert child.wait(timeout=60) == 1
    text = deployment.persisted("worker01")
    assert "ingest_worker_crashed worker_id=worker01" in text
    assert "Traceback (most recent call last):" in text
