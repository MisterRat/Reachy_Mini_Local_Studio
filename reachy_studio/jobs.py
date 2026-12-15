"""Long-running robot operations (daemon swap, token change) run one at a
time in a background thread; the UI polls their log and result."""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Job:
    id: str
    title: str
    state: str = "running"  # running | done | failed
    lines: list[str] = field(default_factory=list)
    result: Any = None
    error: str | None = None
    started: float = field(default_factory=time.time)
    robot: str | None = None  # the robot it works on, so any screen can show it
    action: str | None = None

    def to_json(self, since: int = 0) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "state": self.state,
                "robot": self.robot, "action": self.action, "started": self.started,
                "lines": self.lines[since:], "next": len(self.lines),
                "result": self.result, "error": self.error}


class Jobs:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._current: Job | None = None

    @property
    def busy(self) -> bool:
        return self._current is not None and self._current.state == "running"

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def current(self) -> Job | None:
        """The job that is running now, if any (whoever started it)."""
        job = self._current
        return job if job is not None and job.state == "running" else None

    def start(self, title: str, fn: Callable[[Callable[[str], None]], Any], *,
              robot: str | None = None, action: str | None = None) -> Job:
        """Run fn(log) in the background. Raises RuntimeError if another job runs."""
        with self._lock:
            if self.busy:
                raise RuntimeError(f"Busy: {self._current.title}")  # type: ignore[union-attr]
            job = Job(uuid.uuid4().hex[:10], title, robot=robot, action=action)
            self._jobs[job.id] = job
            self._current = job
            # Keep the last few jobs only.
            for old in list(self._jobs)[:-10]:
                del self._jobs[old]

        def run() -> None:
            try:
                job.result = fn(job.lines.append)
                job.state = "done"
            except Exception as e:  # noqa: BLE001 - reported to the UI
                job.error = str(e)
                job.lines.append(f"ERROR: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
                job.state = "failed"

        threading.Thread(target=run, name=f"job-{job.id}", daemon=True).start()
        return job
