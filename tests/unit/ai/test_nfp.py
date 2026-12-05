from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from app.ai.agents.nfp_decision_agent import NFPDecisionAnalyzer
from app.ai.jev_schemas import NFPJudgments
from app.config import AppConfig
from app.models import AnalysisAbstention, FailedNFPAnalysis, NFPExpectation, NFPReportImpact
from app.nfp_release import NFP_SOURCE_URLS, validate_nfp_release
from app.trading.trade_decision_manager import TradeDecisionManager

pytestmark = pytest.mark.unit
RELEASE = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
CONTENT = (Path(__file__).parents[2] / "testdata/nfp/november-2026-synthetic.txt").read_text()


@pytest.fixture
def analyzer(mocker):
    answers = NFPJudgments(is_fresh_release=True, payrolls="below", unemployment="above",
                          wages_mom="below", growth_scare="no")
    agent = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(
        output=answers, response=SimpleNamespace(model_name="test", provider_details={
            "confidence": dict.fromkeys(NFPJudgments.model_fields, .99)}))))
    mocker.patch.object(NFPDecisionAnalyzer, "_initialize_agent", return_value=agent)
    clock = mocker.patch("app.ai.agents.nfp_decision_agent.datetime")
    clock.now.return_value = RELEASE
    return NFPDecisionAnalyzer()


@pytest.mark.parametrize("seconds,expected", [(-.001, False), (0, True), (299.999, True), (300, False), (86400, False)])
def test_window_boundaries(analyzer, mocker, seconds, expected):
    clock = mocker.patch("app.ai.agents.nfp_decision_agent.datetime")
    clock.now.return_value = RELEASE + timedelta(seconds=seconds)
    assert analyzer.in_release_window() is expected


@pytest.mark.asyncio
async def test_single_request_carries_baseline_and_deadline(analyzer):
    result = await analyzer.analyze_content(CONTENT)
    assert isinstance(result, NFPReportImpact)
    assert result.impact_on_bitcoin == "positive"
    assert result.expires_at == RELEASE + timedelta(minutes=5)
    analyzer.agent.run.assert_awaited_once()
    state = analyzer.agent.run.call_args.args[0]
    assert '"report_month": "2026-11"' in state
    assert '"expected_nonfarm_payrolls_k": 90' in state


@pytest.mark.asyncio
async def test_expiry_during_analysis_never_produces_signal(analyzer, mocker):
    mocker.patch.object(analyzer, "in_release_window", side_effect=[True, False])
    assert isinstance(await analyzer.analyze_content(CONTENT), AnalysisAbstention)
    analyzer.agent.run.assert_awaited_once()


@pytest.mark.asyncio
async def test_early_or_late_never_calls_provider(analyzer, mocker):
    mocker.patch.object(analyzer, "in_release_window", return_value=False)
    assert isinstance(await analyzer.analyze_content(CONTENT), AnalysisAbstention)
    analyzer.agent.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_error_is_not_retried(analyzer):
    analyzer.agent.run.side_effect = RuntimeError("unavailable")
    assert isinstance(await analyzer.analyze_content(CONTENT), FailedNFPAnalysis)
    analyzer.agent.run.assert_awaited_once()


@pytest.mark.parametrize("old,new", [
    ("NOVEMBER 2026", "OCTOBER 2026"),
    ("December 4, 2026", "November 6, 2026"),
    ("8:30 a.m.", "9:30 a.m."),
    ("Friday,", "Thursday,"),
    ("December 4, 2026", "December 99, 2026"),
    ("Total nonfarm payroll employment", "Payroll release pending"),
    ("rose by 50,000", "changed"),
    ("unemployment rate", "unemployment figures pending"),
    ("In November, average hourly earnings", "In October, average hourly earnings"),
    ("0.2 percent", "unavailable"),
])
@pytest.mark.asyncio
async def test_stale_or_incomplete_report_never_calls_provider(analyzer, old, new):
    assert isinstance(await analyzer.analyze_content(CONTENT.replace(old, new)), AnalysisAbstention)
    analyzer.agent.run.assert_not_awaited()


def test_next_release_notice_cannot_supply_identity():
    stale = CONTENT.replace("NOVEMBER 2026", "OCTOBER 2026").replace("December 4, 2026", "November 6, 2026")
    stale += " THE EMPLOYMENT SITUATION - NOVEMBER 2026 8:30 a.m. (ET) Friday, December 4, 2026"
    assert validate_nfp_release(stale, "2026-11", RELEASE) is None


def test_validated_monitor_text_is_accepted_again_by_engine():
    validated = validate_nfp_release(CONTENT, "2026-11", RELEASE)
    assert validated is not None
    assert "scheduled to be published" not in validated
    assert validate_nfp_release(validated, "2026-11", RELEASE) == validated


@pytest.mark.parametrize("url", [NFP_SOURCE_URLS[0] + "?preview=1", NFP_SOURCE_URLS[0] + "#fragment",
    NFP_SOURCE_URLS[0].replace("https:", "http:"), "https://example.com/news.release/empsit.htm",
    "https://www.bls.gov/news.release/cpi.htm"])
def test_only_official_source_urls(analyzer, url):
    assert analyzer.rejection_reason(CONTENT, url)


@pytest.mark.parametrize("key,value", [("release_at", "2026-12-04T13:30:00"), ("report_month", "2026-13"),
    ("window_seconds", 0), ("window_seconds", 301), ("expected_unemployment_rate", float("nan")),
    ("expected_average_hourly_earnings_mom", float("inf"))])
def test_invalid_baseline_rejected(analyzer, key, value):
    data = analyzer.expectations.model_dump()
    data[key] = value
    with pytest.raises(ValidationError):
        NFPExpectation.model_validate(data)


def test_missing_event_fields_rejected(analyzer):
    data = analyzer.expectations.model_dump(exclude={"release_at", "report_month"})
    with pytest.raises(ValidationError):
        NFPExpectation.model_validate(data)


@pytest.mark.parametrize("expired", [True, False])
def test_manager_enforces_and_forwards_order_deadline(monkeypatch, expired):
    monkeypatch.setattr(AppConfig, "PROD_EXECUTION", True)
    trader = Mock()
    manager = TradeDecisionManager(trader, Mock())
    expiry = datetime.now(timezone.utc) + timedelta(minutes=-1 if expired else 5)
    result = NFPReportImpact(expires_at=expiry, impact_on_bitcoin="positive", confidence=.99,
                             reasoning="Test", actual_report_summary="Synthetic")
    manager.execute_trade_from_analysis(result, "nfp-deadline")
    if expired:
        trader.execute_order.assert_not_called()
    else:
        trader.execute_order.assert_called_once()
        assert trader.execute_order.call_args.kwargs["submit_before"] == expiry
