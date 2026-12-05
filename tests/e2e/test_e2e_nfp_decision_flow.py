from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import json

import pytest

from app.ai.agents.nfp_decision_agent import NFPDecisionAnalyzer
from app.ai.jev_schemas import NFPJudgments
from app.config import AppConfig
from app.trading.trade_decision_manager import TradeDecisionManager
from app.nfp_api import BLS_API_URL, api_envelope
from app.nfp_watchdog import NfpReleaseWatchdog

pytestmark = pytest.mark.e2e
RELEASE = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
CONTENT = (Path(__file__).parents[1] / "testdata/nfp/november-2026-synthetic.txt").read_text()
URL = "https://www.bls.gov/news.release/empsit.nr0.htm"


def payload(**changes):
    return dict(dict(type="web-monitor", source="nfp", url=URL, content=CONTENT,
                     ip="127.0.0.1", **{"content-id": "bls-empsit-2026-11"}), **changes)


@pytest.fixture
def nfp_client(test_app_client, mocker, monkeypatch):
    client, mocks = test_app_client
    monkeypatch.setattr(AppConfig, "PROD_EXECUTION", True)
    monkeypatch.setattr(AppConfig, "SLACK_NOTIFICATIONS_ENABLED", False)
    monkeypatch.setattr(AppConfig, "JEV_CONFIDENCE_THRESHOLD", .85)
    monkeypatch.setattr(AppConfig, "CONFIDENCE_THRESHOLD_FED_HIGH", .90)
    monkeypatch.setattr(AppConfig, "CONFIDENCE_THRESHOLD_FED_MED", .85)
    judgments = NFPJudgments(is_fresh_release=True, payrolls="below", unemployment="above",
                            wages_mom="below", growth_scare="no")
    response = SimpleNamespace(output=judgments, response=SimpleNamespace(model_name="test",
        provider_details={"confidence": dict.fromkeys(NFPJudgments.model_fields, .99)}))
    agent = SimpleNamespace(run=AsyncMock(return_value=response))
    mocker.patch.object(NFPDecisionAnalyzer, "_initialize_agent", return_value=agent)
    clock = mocker.patch("app.ai.agents.nfp_decision_agent.datetime")
    clock.now.return_value = RELEASE
    trade_clock = mocker.patch("app.trading.trade_decision_manager.datetime")
    trade_clock.now.side_effect = lambda *a: clock.now.return_value
    analyzer = NFPDecisionAnalyzer()
    trader = Mock()
    client.app.state.nfp_decision_analyzer = analyzer
    client.app.state.trade_decision_manager = TradeDecisionManager(trader, Mock())
    return client, analyzer, agent, trader, clock, mocks


@pytest.mark.parametrize("production", [True, False])
@pytest.mark.parametrize("payrolls,unemployment,wages,scare,confidence,side", [
    ("below", "above", "below", "no", .99, "BUY"),
    ("above", "below", "above", "no", .99, "SHORT"),
    ("below", "in_line", "below", "no", .87, "BUY"),
    ("in_line", "in_line", "in_line", "no", .99, None),
    ("above", "above", "below", "no", .99, None),
    ("below", "above", "below", "yes", .99, None),
    ("below", "above", "unknown", "no", .99, None),
    ("below", "above", "below", "no", .5, None),
])
def test_complete_flow(nfp_client, production, payrolls, unemployment, wages, scare, confidence, side):
    client, analyzer, agent, trader, clock, mocks = nfp_client
    client.app.state.trade_decision_manager.PROD_EXECUTION = production
    agent.run.return_value.output = NFPJudgments(is_fresh_release=True, payrolls=payrolls,
        unemployment=unemployment, wages_mom=wages, growth_scare=scare)
    agent.run.return_value.response.provider_details = {
        "confidence": dict.fromkeys(NFPJudgments.model_fields, confidence)}
    result = client.post("/notify/web-monitor", json=payload())
    assert result.status_code == 200
    agent.run.assert_awaited_once()
    mocks["fed_analyzer"].analyze_content.assert_not_awaited()
    if side and production:
        trader.execute_order.assert_called_once()
        args = trader.execute_order.call_args.kwargs
        tier = "HIGH" if confidence >= .90 else "MED"
        assert args["amount"] == getattr(AppConfig, f"ORDER_AMOUNT_FED_{side}_{tier}_CONF")
        assert args["leverage"] == getattr(AppConfig, f"LEVERAGE_FED_{side}_{tier}_CONF")
        assert args["submit_before"] == RELEASE + timedelta(minutes=5)
    else:
        trader.execute_order.assert_not_called()


def test_same_event_deduplicates_across_urls_and_payload_ids(nfp_client):
    client, analyzer, agent, trader, _, _ = nfp_client
    assert client.post("/notify/web-monitor", json=payload()).status_code == 200
    duplicate = payload(url=URL.replace(".nr0", ""), **{"content-id": "different", "uuid": "other"})
    assert client.post("/notify/web-monitor", json=duplicate).status_code == 409
    agent.run.assert_awaited_once()
    trader.execute_order.assert_called_once()
    assert client.app.state.processed_content_ids == {analyzer.event_key}


def api_payload():
    raw = json.loads((Path(__file__).parents[1] / "fixtures/bls_api_november_2026.json").read_text())
    return payload(url=BLS_API_URL, content=api_envelope(raw, "2026-11", RELEASE))


def test_api_to_analysis_and_dedup_with_watchdog(nfp_client):
    client, analyzer, agent, trader, clock, _ = nfp_client
    watch = NfpReleaseWatchdog("2026-11", RELEASE, 300, now=lambda: clock.now.return_value)
    client.app.state.nfp_watchdog = watch
    result = client.post("/notify/web-monitor", json=api_payload())
    assert result.status_code == 200
    assert watch.received
    agent.run.assert_awaited_once()
    # The provider receives recomputed facts, not monitor-supplied conclusions.
    prompt = json.loads(agent.run.call_args.args[0])
    assert "-6" in str(prompt) and "0.2" in str(prompt)
    assert client.post("/notify/web-monitor", json=payload()).status_code == 409
    agent.run.assert_awaited_once()


@pytest.mark.parametrize("invalid", ["unauthorized", "stale", "late", "wrong_url"])
def test_invalid_api_notification_cannot_satisfy_watchdog(nfp_client, invalid):
    client, _, agent, trader, clock, _ = nfp_client
    watch = NfpReleaseWatchdog("2026-11", RELEASE, 300, now=lambda: clock.now.return_value)
    client.app.state.nfp_watchdog = watch
    data = api_payload()
    if invalid == "stale":
        data["content"] = data["content"].replace('"M11"', '"M09"')
    elif invalid == "late":
        clock.now.return_value = RELEASE + timedelta(minutes=5)
        data["source"] = "fed"
    elif invalid == "wrong_url":
        data["url"] += "?forward=true"
    headers = {"Authorization": "Bearer wrong"} if invalid == "unauthorized" else {}
    client.post("/notify/web-monitor", json=data, headers=headers)
    assert not watch.received
    agent.run.assert_not_awaited()
    trader.execute_order.assert_not_called()


@pytest.mark.parametrize("seconds", [-1, 300, 86400])
def test_outside_window_does_not_consume_event(nfp_client, seconds):
    client, analyzer, agent, trader, clock, _ = nfp_client
    clock.now.return_value = RELEASE + timedelta(seconds=seconds)
    assert client.post("/notify/web-monitor", json=payload()).json()["status"] == "success_no_action"
    agent.run.assert_not_awaited()
    trader.execute_order.assert_not_called()
    assert not client.app.state.processed_content_ids


@pytest.mark.parametrize("changes", [
    {"url": "https://example.com/news.release/empsit.nr0.htm"},
    {"content": CONTENT.replace("NOVEMBER 2026", "OCTOBER 2026")},
    {"content": CONTENT.replace("December 4, 2026", "November 6, 2026")},
    {"content": "Release pending"},
])
def test_invalid_report_can_be_followed_by_valid_report(nfp_client, changes):
    client, _, agent, trader, _, _ = nfp_client
    assert client.post("/notify/web-monitor", json=payload(**changes)).json()["status"] == "success_no_action"
    assert not client.app.state.processed_content_ids
    agent.run.assert_not_awaited()
    assert client.post("/notify/web-monitor", json=payload()).json()["status"] == "success"
    trader.execute_order.assert_called_once()


def test_source_hint_cannot_bypass_bls_time_gate(nfp_client):
    client, _, agent, trader, clock, mocks = nfp_client
    clock.now.return_value = RELEASE - timedelta(seconds=1)
    result = client.post("/notify/web-monitor", json=payload(source="fed"))
    assert result.json()["status"] == "success_no_action"
    mocks["fed_analyzer"].analyze_content.assert_not_awaited()
    agent.run.assert_not_awaited()
    trader.execute_order.assert_not_called()


def test_analysis_expiring_in_flight_never_trades(nfp_client):
    client, _, agent, trader, clock, _ = nfp_client
    async def finish_late(*args):
        clock.now.return_value = RELEASE + timedelta(minutes=5)
        return agent.run.return_value
    agent.run.side_effect = finish_late
    assert client.post("/notify/web-monitor", json=payload()).json()["status"] == "success_no_action"
    trader.execute_order.assert_not_called()


def test_failed_analysis_never_trades_or_retries(nfp_client):
    client, _, agent, trader, _, _ = nfp_client
    agent.run.side_effect = RuntimeError("unavailable")
    assert client.post("/notify/web-monitor", json=payload()).json()["status"] == "success_analysis_failed"
    assert client.post("/notify/web-monitor", json=payload()).status_code == 409
    agent.run.assert_awaited_once()
    trader.execute_order.assert_not_called()


def test_unavailable_analyzer_does_not_consume_event(nfp_client):
    client, _, agent, trader, _, _ = nfp_client
    client.app.state.nfp_decision_analyzer = None
    assert client.post("/notify/web-monitor", json=payload()).status_code == 503
    assert not client.app.state.processed_content_ids
    agent.run.assert_not_awaited()
    trader.execute_order.assert_not_called()
