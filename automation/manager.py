"""Owns the active ApplyRuns (max two browsers at once; the rest queue)."""
from __future__ import annotations

import asyncio

from app import db
from workday.urls import JobRef, parse_job_url

from .apply import TERMINAL, ApplyRun


class RunConflict(Exception):
    def __init__(self, message: str, app_id: int | None = None):
        super().__init__(message)
        self.app_id = app_id


class RunManager:
    def __init__(self, max_concurrent: int = 2) -> None:
        self.runs: dict[int, ApplyRun] = {}
        self.sem = asyncio.Semaphore(max_concurrent)

    @staticmethod
    def canonical(ref: JobRef) -> str:
        loc = f"{ref.locale}/" if ref.locale else ""
        return f"https://{ref.host}/{loc}{ref.site}/job/{ref.job_path}"

    def start(self, user_id: int, url: str, dry_run: bool) -> int:
        ref = parse_job_url(url)            # raises UnsupportedUrl with a user-facing message
        canon = self.canonical(ref)
        for row in db.rows("SELECT id, status FROM applications WHERE user_id = ? AND url = ?", user_id, canon):
            if row["status"] == "submitted":
                raise RunConflict("You have already submitted an application to this job.", row["id"])
            if row["status"] not in TERMINAL:
                raise RunConflict("An application to this job is already in progress.", row["id"])
        app_id = db.execute(
            "INSERT INTO applications(user_id, url, tenant, status, dry_run, started_at) VALUES (?,?,?,?,?,?)",
            user_id, canon, ref.tenant, "queued", int(dry_run), db.now())
        run = ApplyRun(app_id, user_id, ref, dry_run, self.sem)
        self.runs[app_id] = run
        run.task = asyncio.create_task(run.run())
        run.task.add_done_callback(lambda _t, i=app_id: self._cleanup(i))
        return app_id

    def _cleanup(self, app_id: int) -> None:
        # keep the object a little while so late viewers still get the final events from the hub
        asyncio.get_running_loop().call_later(300, self.runs.pop, app_id, None)

    def get(self, app_id: int) -> ApplyRun | None:
        return self.runs.get(app_id)

    def cancel(self, app_id: int) -> bool:
        run = self.runs.get(app_id)
        if run and run.task and not run.task.done():
            run.task.cancel()
            return True
        return False

    def mark_orphans_failed(self) -> None:
        """After a server restart no browser survives; don't leave runs looking alive."""
        db.execute("UPDATE applications SET status = 'failed', error = 'The server restarted while this was running.', "
                   "finished_at = ? WHERE status NOT IN ('submitted','not_submitted','failed','cancelled')", db.now())
