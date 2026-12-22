"""Background jobs: one action per subprocess, run one at a time."""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import actions

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
ACTIVE = (QUEUED, RUNNING)

# yt-dlp progress lines, as the library's download logger prints them.
PROGRESS = re.compile(r"^\[download\]\s+(\d+(?:\.\d+)?)%(.*)$")
DESTINATION = re.compile(r"^\[download\] Destination:\s*(.+)$")
# The video ID in a file name the library's template produces: "Title [ID].ext".
VIDEO_ID = re.compile(r"\[([A-Za-z0-9_-]{11})\]")

MAX_LOG_LINES = 2000
MAX_JOBS = 50


@dataclass
class Job:
    """One action, its log, its progress and its result."""

    id: str
    action: str
    title: str
    params: dict
    total: int | None = None
    status: str = QUEUED
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    revision: int = 0
    log: list[str] = field(default_factory=list)
    dropped: int = 0
    progress: float | None = None
    detail: str = ""
    step: int = 0
    started_ids: set = field(default_factory=set)
    result: Any = None
    error: str | None = None
    process: subprocess.Popen | None = field(default=None, repr=False)
    stopping: bool = False

    @property
    def percent(self):
        """Progress from 0 to 100, or None while it is unknown."""
        if self.total:
            if not self.step:
                return 0.0
            return min(100.0, ((self.step - 1) * 100 + (self.progress or 0)) / self.total)
        return self.progress

    def summary(self):
        return {
            "id": self.id, "action": self.action, "title": self.title, "status": self.status,
            "created": self.created, "started": self.started, "finished": self.finished,
            "revision": self.revision, "lines": len(self.log), "dropped": self.dropped,
            "percent": self.percent, "detail": self.detail, "step": self.step, "total": self.total,
            "error": self.error,
        }


class JobRunner:
    """Starts jobs, keeps their logs and results, and runs them one by one."""

    def __init__(self, python=None, worker=True):
        self._python = python or sys.executable
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._running: Job | None = None
        self._closed = False
        self._queue: queue.Queue = queue.Queue()
        if worker:
            threading.Thread(target=self._work, name="youtube3-ui-jobs", daemon=True).start()

    def start(self, action, params) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], action=action, title=actions.describe(action, params), params=params,
                  total=actions.progress_total(action, params))
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
            for old in self._order[:-MAX_JOBS]:
                if self._jobs[old].status not in ACTIVE:
                    del self._jobs[old]
            self._order = [job_id for job_id in self._order if job_id in self._jobs]
        self._queue.put(job)
        return job

    def get(self, job_id) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        with self._lock:
            return [self._jobs[job_id] for job_id in reversed(self._order)]

    def cancel(self, job_id) -> Job | None:
        job = self.get(job_id)
        if job is None:
            return None
        if job.status == QUEUED:
            self._finish(job, CANCELLED)
        elif job.status == RUNNING:
            job.stopping = True
            if job.process is not None:
                job.process.terminate()
        return job

    def shutdown(self):
        self._closed = True
        with self._lock:
            running = self._running
        if running is not None:
            running.stopping = True
            if running.process is not None:
                running.process.terminate()
        self._queue.put(None)

    def _finish(self, job, status, **changes):
        with self._lock:
            job.status = status
            job.finished = time.time()
            job.revision += 1
            for name, value in changes.items():
                setattr(job, name, value)

    def _work(self):
        while True:
            job = self._queue.get()
            if job is None or self._closed:
                return
            if job.status == QUEUED:
                self._run(job)

    def _run(self, job):
        with self._lock:
            job.status = RUNNING
            job.started = time.time()
            job.revision += 1
            self._running = job
        descriptor, result_path = tempfile.mkstemp(prefix="youtube3-ui-", suffix=".json")
        os.close(descriptor)
        try:
            self._supervise(job, result_path)
        finally:
            with self._lock:
                self._running = None
            Path(result_path).unlink(missing_ok=True)

    def _supervise(self, job, result_path):
        spec = {"action": job.action, "params": job.params, "result_path": result_path}
        # The worker imports this package by name, wherever the UI was started from.
        package = str(Path(__file__).resolve().parent.parent)
        environment = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
                           PYTHONPATH=os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")])))
        try:
            process = subprocess.Popen(
                [self._python, "-u", "-m", "youtube3_ui.worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=environment)
        except OSError as error:
            self._finish(job, FAILED, error=f"Could not start the worker: {error}")
            return
        job.process = process
        if job.stopping:
            process.terminate()
        try:
            try:
                process.stdin.write(json.dumps(spec))
                process.stdin.close()
            except BrokenPipeError:
                pass  # the worker died before reading its job; its output says why
            for line in process.stdout:
                record_line(job, line.rstrip("\r\n"))
            code = process.wait()
        finally:
            if process.poll() is None:
                process.kill()
            process.stdout.close()
        if job.stopping:
            self._finish(job, CANCELLED)
            return
        try:
            outcome = json.loads(Path(result_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            outcome = None
        if outcome and outcome.get("ok"):
            self._finish(job, DONE, result=outcome.get("result"))
        elif outcome:
            self._finish(job, FAILED, error=outcome.get("error"))
        else:
            reason = f": {job.log[-1]}" if job.log else ""
            self._finish(job, FAILED, error=f"The worker stopped without a result (exit code {code}){reason}")


def record_line(job, line):
    """Take one line of a worker's output into the job's progress and log."""
    progress = PROGRESS.match(line)
    if progress:
        job.progress = float(progress.group(1))
        job.detail = progress.group(2).strip()
        job.revision += 1
        if job.progress < 100:
            return  # progress lines only move the bar; the finished line is kept
    destination = DESTINATION.match(line)
    if destination and job.total:
        # A video's streams share its ID, so a merged video counts once.
        video_id = VIDEO_ID.search(destination.group(1))
        if video_id and video_id.group(1) not in job.started_ids:
            job.started_ids.add(video_id.group(1))
            job.step = len(job.started_ids)
        job.detail = Path(destination.group(1)).name
        job.revision += 1
    job.log.append(line)
    job.revision += 1
    if len(job.log) > MAX_LOG_LINES:
        removed = len(job.log) - MAX_LOG_LINES
        del job.log[:removed]
        job.dropped += removed
