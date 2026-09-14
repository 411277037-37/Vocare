"""Operational telemetry only: bounded labels, no care or identity payloads."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import fcntl
from functools import wraps
import json
import logging
import os
from pathlib import Path
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest, multiprocess
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from app.config import settings

current_operation = ContextVar("operation_id", default=None)

registry = CollectorRegistry()
http_requests = Counter("vocare_http_requests_total", "HTTP requests", ["method", "route", "status_code"], registry=registry)
http_latency = Histogram("vocare_http_request_duration_seconds", "HTTP latency", ["method", "route"], registry=registry)
http_inflight = Gauge("vocare_http_requests_in_progress", "Active HTTP requests", multiprocess_mode="livesum", registry=registry)
jobs = Counter("vocare_jobs_total", "Background operations", ["operation", "result"], registry=registry)
logger = logging.getLogger("vocare.operations")
OPERATIONS = {"reminder_scan", "email", "backup", "cleanup", "backup_retention", "restore"}


def report_error(operation, operation_id):
    """Optional JSON error webhook; deliberately never accepts an exception/request."""
    if settings.sentry_dsn:
        try:
            from app.production import sentry_endpoint
            endpoint, key = sentry_endpoint(settings.sentry_dsn)
            httpx.post(endpoint, headers={"X-Sentry-Auth": "Sentry sentry_version=7, sentry_key=" + key},
                json={"event_id": uuid4().hex, "timestamp": datetime.now(timezone.utc).isoformat(),
                      "platform": "python", "level": "error", "message": "operation_failed",
                      "tags": {"operation": operation if operation in OPERATIONS else "http", "operation_id": operation_id}},
                timeout=2, follow_redirects=False)
        except Exception:
            pass
    dsn = settings.error_tracking_dsn
    if not dsn: return
    try:
        parsed = urlsplit(dsn)
        if parsed.scheme != "https" or not parsed.netloc: return
        httpx.post(dsn, json={"event": "operation_failed", "operation": operation if operation in OPERATIONS else "http", "operation_id": operation_id, "timestamp": datetime.now(timezone.utc).isoformat()}, timeout=2, follow_redirects=False)
    except Exception:
        # Failure to report an error must not break the application.
        pass


def record_backup_result(success):
    from app.operations_backup import safe_directory
    directory = safe_directory(settings.backup_directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / "vocare-backup-metrics.json"
    lock = directory / ".vocare-backup-metrics.lock"
    if path.is_symlink() or lock.is_symlink(): return
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        values = {"success": 0, "failure": 0, "last_success": 0}
        if path.exists():
            try: values.update(json.loads(path.read_text()))
            except (OSError, ValueError): pass
        key = "success" if success else "failure"
        values[key] = int(values[key]) + 1
        if success: values["last_success"] = time.time()
        temporary = directory / f".vocare-backup-metrics-{uuid4().hex}.partial"
        try:
            temporary.write_text(json.dumps(values)); temporary.chmod(0o600)
            os.replace(temporary, path)
        finally: temporary.unlink(missing_ok=True)


class BackupCollector:
    def collect(self):
        path = Path(settings.backup_directory) / "vocare-backup-metrics.json"
        values = {"success": 0, "failure": 0, "last_success": 0}
        try:
            if not path.is_symlink(): values.update(json.loads(path.read_text()))
        except (OSError, ValueError): pass
        total = CounterMetricFamily("vocare_backups", "Persisted backup attempts", labels=["result"])
        for result in ("success", "failure"): total.add_metric([result], float(values[result]))
        yield total
        yield GaugeMetricFamily("vocare_backup_last_success_timestamp_seconds", "Most recent successful backup", value=float(values["last_success"]))


def metrics_bytes():
    if os.getenv("PROMETHEUS_MULTIPROC_DIR"):
        output = CollectorRegistry(); multiprocess.MultiProcessCollector(output)
    else:
        output = registry
    # Separate registry avoids registering the custom collector repeatedly.
    custom = CollectorRegistry(); custom.register(BackupCollector())
    return generate_latest(output) + generate_latest(custom)


@contextmanager
def operation(name):
    if name not in OPERATIONS: raise ValueError("Unsupported operation")
    identifier = str(uuid4())
    context_token = current_operation.set(identifier)
    started = time.perf_counter()
    success = False
    try:
        yield identifier
        success = True
    except Exception:
        report_error(name, identifier)
        raise
    finally:
        jobs.labels(name, "success" if success else "failure").inc()
        logger.info("operation_completed", extra={"operation_id": identifier, "operation": name, "result": "success" if success else "failure", "duration_ms": round((time.perf_counter() - started) * 1000, 2)})
        if name == "backup":
            try: record_backup_result(success)
            except Exception: logger.error("backup_metrics_unavailable", extra={"operation_id": identifier})
        current_operation.reset(context_token)


def instrument(name):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with operation(name): return function(*args, **kwargs)
        return wrapped
    return decorate


def mark_worker_stopped():
    if os.getenv("PROMETHEUS_MULTIPROC_DIR"):
        multiprocess.mark_process_dead(os.getpid())
