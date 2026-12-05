"""Engine-side deadline alarm, independent of monitor liveness and trade outcome."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.utils.observability import logfire_error, logfire_info

logger = logging.getLogger("aSentrX.nfp_watchdog")


class NfpReleaseWatchdog:
    def __init__(self, report_month, release_at, window_seconds, *, now=None, sleep=asyncio.sleep):
        self.event_id = f"bls-empsit-{report_month}"
        self.release_at = release_at
        self.deadline = release_at + timedelta(seconds=window_seconds)
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.sleep = sleep
        self.received = False
        self.finished = False
        # Deploying an expired baseline must not create a retrospective alarm.
        self.armed = self.now() < self.deadline

    def mark_received(self):
        if self.received or not self.release_at <= self.now() < self.deadline:
            return
        self.received = True
        self._emit("monitor_release_received", error=False)

    def _emit(self, event, *, error):
        fields = dict(event_id=self.event_id, source="nfp", monitor_service="asentrx-web-monitor",
                      scheduled_release_at=self.release_at.isoformat(), deadline=self.deadline.isoformat())
        logger.log(logging.ERROR if error else logging.INFO, "%s %s", event, fields)
        try:
            (logfire_error if error else logfire_info)(event, **fields)
        except Exception:
            logger.warning("Could not export NFP watchdog event to Logfire.")

    async def run(self):
        if self.finished:
            return
        if not self.armed:
            self.finished = True
            self._emit("monitor_watchdog_expired_event_skipped", error=False)
            return
        self._emit("monitor_watchdog_armed", error=False)
        while self.now() < self.deadline:
            await self.sleep(min(60, (self.deadline - self.now()).total_seconds()))
        self.finished = True
        if not self.received:
            self._emit("monitor_release_missing", error=True)
