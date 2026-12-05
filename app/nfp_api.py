"""Strict BLS API evidence contract, copied unchanged into the trade engine.

All three seasonally adjusted series must have the expected month as their
latest observation in ONE response. Derived figures are recomputed by each
service; the monitor never supplies a fabricated news release or embargo.
"""

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

BLS_API_URL = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
BLS_NFP_SERIES = ("CES0000000001", "LNS14000000", "CES0500000003")


def api_request(report_month):
    year = int(report_month[:4])
    return {"seriesid": list(BLS_NFP_SERIES), "startyear": str(year - 1), "endyear": str(year)}


def api_envelope(response, report_month, release_at):
    return json.dumps({"format": "bls-api-nfp-v1", "report_month": report_month,
                       "release_at": release_at.isoformat(), "response": response})


def parse_nfp_api(content, report_month, release_at):
    """Return normalized facts, or None for stale/partial/ambiguous evidence."""
    try:
        if len(content) > 1_000_000 or release_at.tzinfo is None:
            return None
        envelope = json.loads(content)
        if (envelope["format"] != "bls-api-nfp-v1" or envelope["report_month"] != report_month
                or datetime.fromisoformat(envelope["release_at"]) != release_at):
            return None
        response = envelope["response"]
        if response["status"] != "REQUEST_SUCCEEDED" or response.get("message"):
            return None
        series = response["Results"]["series"]
        if len(series) != len(BLS_NFP_SERIES) or {s["seriesID"] for s in series} != set(BLS_NFP_SERIES):
            return None
        previous = (datetime.strptime(report_month, "%Y-%m") - timedelta(days=1)).strftime("%Y-%m")
        months = {}
        for s in series:
            observations = {}
            for row in s["data"]:
                if not re.fullmatch(r"M(0[1-9]|1[0-2])", row["period"]):
                    return None
                key = f'{row["year"]}-{row["period"][1:]}'
                datetime.strptime(key, "%Y-%m")
                # Unrelated historical gaps (e.g. October 2025 CPS) do not
                # invalidate the current release. Both required months do.
                if key < previous:
                    continue
                if key in observations or not isinstance(row["value"], str):
                    return None
                if not re.fullmatch(r"\d{1,10}(?:\.\d{1,4})?", row["value"]):
                    return None
                value = Decimal(row["value"])
                if not value.is_finite() or value < 0:
                    return None
                observations[key] = value
            if not observations or max(observations) != report_month:
                return None
            months[s["seriesID"]] = observations
            maximum = {"CES0000000001": 1_000_000_000, "LNS14000000": 100, "CES0500000003": 10_000}[s["seriesID"]]
            if any(value > maximum for value in observations.values()):
                return None
        payroll, unemployment, wages = (months[s] for s in BLS_NFP_SERIES)
        if any(payroll[m] != payroll[m].to_integral_value() or payroll[m] <= 0
               for m in (report_month, previous)):
            return None
        if not 0 <= unemployment[report_month] <= 100 or wages[previous] <= 0 or wages[report_month] <= 0:
            return None
        change = ((wages[report_month] / wages[previous] - 1) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        return {
            "source": "BLS Public Data API; seasonally adjusted Employment Situation series",
            "report_month": report_month,
            "scheduled_release_at": release_at.isoformat(),
            "nonfarm_payrolls_k": int(payroll[report_month] - payroll[previous]),
            "unemployment_rate": float(unemployment[report_month]),
            "previous_unemployment_rate": float(unemployment[previous]),
            "average_hourly_earnings_mom": float(change),
            "average_hourly_earnings_usd": str(wages[report_month]),
            "previous_average_hourly_earnings_usd": str(wages[previous]),
            "evidence": "Official monthly observations, not the full release narrative. Payroll growth and wage growth are calculated against the preceding month in the same response. No release timestamp is supplied by the API; scheduled_release_at is local configuration. Revisions and qualitative recession context are unavailable; use unknown when evidence is insufficient.",
        }
    except (ValueError, KeyError, TypeError, InvalidOperation, OverflowError):
        return None
