from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from unittest.mock import AsyncMock

import pytest
from logfire.testing import capfire


@pytest.mark.asyncio
async def test_missing_report_emits_error_without_any_monitor_requests(monkeypatch):
    from app import nfp_watchdog
    release = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
    now = [release]
    async def sleep(seconds):
        now[0] += timedelta(seconds=seconds)
    emit = Mock()
    monkeypatch.setattr(nfp_watchdog, "logfire_error", emit)
    watch = nfp_watchdog.NfpReleaseWatchdog("2026-11", release, 300, now=lambda: now[0], sleep=sleep)
    await watch.run()
    await watch.run()
    emit.assert_called_once()
    assert emit.call_args.args == ("monitor_release_missing",)
    assert emit.call_args.kwargs["event_id"] == "bls-empsit-2026-11"


@pytest.mark.asyncio
@pytest.mark.parametrize("receive_offset,alert", [(-1, True), (0, False), (299, False), (300, True)])
async def test_only_in_window_receipt_suppresses_alarm(monkeypatch, receive_offset, alert):
    from app import nfp_watchdog
    release = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
    now = [release - timedelta(minutes=3)]
    emit = Mock()
    monkeypatch.setattr(nfp_watchdog, "logfire_error", emit)
    async def sleep(seconds):
        now[0] += timedelta(seconds=seconds)
    watch = nfp_watchdog.NfpReleaseWatchdog("2026-11", release, 300, now=lambda: now[0], sleep=sleep)
    now[0] = release + timedelta(seconds=receive_offset)
    watch.mark_received()
    await watch.run()
    assert emit.called is alert


@pytest.mark.asyncio
async def test_late_deploy_does_not_raise_retrospective_alarm(monkeypatch):
    from app import nfp_watchdog
    release = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
    emit = Mock()
    monkeypatch.setattr(nfp_watchdog, "logfire_error", emit)
    watch = nfp_watchdog.NfpReleaseWatchdog("2026-11", release, 300, now=lambda: release + timedelta(minutes=5))
    await watch.run()
    emit.assert_not_called()


@pytest.mark.asyncio
async def test_watchdog_is_cancelled_cleanly():
    import asyncio
    from app.nfp_watchdog import NfpReleaseWatchdog
    watch = NfpReleaseWatchdog("2026-11", datetime.now(timezone.utc) + timedelta(days=1), 300)
    task = asyncio.create_task(watch.run())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_missing_report_reaches_real_logfire_exporter(capfire, monkeypatch):
    from app.nfp_watchdog import NfpReleaseWatchdog
    from app.config import AppConfig
    monkeypatch.setattr(AppConfig, "LOGFIRE_TOKEN", "fake-test-token")
    release = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
    now = [release]
    async def sleep(seconds):
        now[0] += timedelta(seconds=seconds)
    watch = NfpReleaseWatchdog("2026-11", release, 300, now=lambda: now[0], sleep=sleep)
    await watch.run()
    missing = next(s for s in capfire.exporter.exported_spans_as_dict()
                   if s["attributes"]["logfire.msg"] == "monitor_release_missing")
    assert missing["attributes"]["logfire.level_num"] == 17
    assert missing["attributes"]["event_id"] == "bls-empsit-2026-11"


@pytest.mark.asyncio
async def test_real_lifespan_arms_and_cancels_watchdog(monkeypatch, tmp_path):
    import asyncio
    import json
    from fastapi import FastAPI
    from app import main
    from pathlib import Path
    baseline = json.loads(Path(main.NFP_EXPECTATIONS_FILE_PATH).read_text())
    baseline["release_at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    path = tmp_path / "nfp.json"
    path.write_text(json.dumps(baseline))
    monkeypatch.setattr(main, "NFP_EXPECTATIONS_FILE_PATH", str(path))
    monkeypatch.setattr(main, "SlackNotifier", Mock(return_value=Mock()))
    monkeypatch.setattr(main, "BitfinexTrader", Mock(return_value=Mock(bfx_client=None)))
    for name in ("FEDDecisionAnalyzer", "NFPDecisionAnalyzer", "CPIDecisionAnalyzer", "PCEDecisionAnalyzer", "SocialMediaPostAnalyzer"):
        monkeypatch.setattr(main, name, Mock(return_value=Mock(aclose=AsyncMock())))
    app = FastAPI()
    async with main.lifespan(app):
        await asyncio.sleep(0)
        assert app.state.nfp_watchdog.armed
        tasks = [t for t in asyncio.all_tasks() if t.get_name() == "nfp-release-watchdog"]
        assert len(tasks) == 1
    assert tasks[0].cancelled()
