

> **Note:** This service is a component of the [aSentrX Project](https://github.com/f418me/aSentrX). Please see the main repository for a complete architectural overview.

# aSentrX Trade Decision Engine

The aSentrX Trade Decision Engine receives monitor notifications, asks Jev typed questions in one API request, and applies local Python policies before the existing Bitfinex trade gates. All schemas, policies and tests live in this repository. There is no LLM fallback or dependency on an evaluation repository.

## NFP deployment: December 4, 2026

The prepared event is the **November 2026 Employment Situation**, due
**December 4 at 08:30 EST / 13:30 UTC / 14:30 Europe/Zurich**.
The engine image includes `app/nfp_expectations.json`; the dated snapshot is
`app/nfp_expectations_2026_12_04.json`. The window has expired: deploying the fix
does not replay this report. The monitor now needs a Logfire write token; the
local deploy helper stages the available token without printing it.

| Baseline | Value |
| --- | --- |
| Nonfarm payrolls | +90,000 |
| Unemployment | 4.1% |
| Average hourly earnings, month over month | +0.3% |
| Earnings, year over year (context only) | +3.0% |
| Weekly hours (context only) | 34.4 |

Sources, checked December 3: [BLS release schedule](https://www.bls.gov/schedule/2026/12_sched_list.htm)
and [Finviz consensus calendar](https://finviz.com/calendar/economic?dateFrom=2026-12-03).
Participation is unset because that calendar publishes no consensus.
The baseline is fixed in the image and is not refreshed automatically.

The monitor starts at **14:27 Zurich**. Both monitor and engine accept this
release only during **[14:30, 14:35) Zurich**. The engine checks the official BLS
URL and report month before reserving the event. The primary source is a single
BLS Public Data API query for seasonally adjusted payroll, unemployment and
hourly earnings series. The engine checks current/previous observations and
recomputes payroll and wage changes from the original response. Optional HTML
mode retains its embargo/narrative checks. It checks time again after Jev; the
trading layer checks expiry before and after quote retrieval. The deadline limits
new submissions; it does **not** cancel an already submitted limit order or close
an open position. A slow exchange response can arrive after the deadline.

API, summary and full-release URLs and arbitrary payload IDs share one event key,
`bls-empsit-2026-11`. Deduplication remains per-process memory: deploy before the
window, run **one engine machine with one worker**, and avoid restarting it within
the window. Analysis failures and abstentions consume the event; transport errors
at the monitor are retried only while the window remains open.

The existing live trading parameters are unchanged:

| Confidence tier | Threshold | Order amount (long / short) | Leverage |
| --- | --- | --- | --- |
| High | 0.90 | +1.0 / -1.0 BTC | 60 |
| Medium | 0.85 | +0.5 / -0.5 BTC | 30 |

NFP uses the FED settings, `tBTCF0:USTF0`, a 1% limit-price offset, and
`PROD_EXECUTION=True` from the checked-in Fly configuration. Fly secrets can
override these values. No risk parameters were increased for this event.
A soft payroll **and** soft monthly-wage surprise with unemployment at/above
baseline yields long; the reverse yields short. Mixed, in-line, growth-scare,
unknown or low-confidence outcomes do not trade.

### Deploy the three prepared services

From the parent `asentrx-dev` directory, deploy the engine, then the monitor,
then the scheduler. `--ha=false` prevents Fly from creating an extra standby
machine during these deployments; it does not remove existing extra machines.
If the engine already has multiple machines, reduce it to one before the event.
The monitor and scheduler are background workers without inbound HTTP services.
Remote builds do not require a local Docker daemon.

```bash
cd asentrx-web-monitor
poetry install --no-root
poetry run python scripts/deploy_stack.py          # local preflight only
poetry run python scripts/deploy_stack.py --deploy # stages Logfire; deploys all three
```

The helper reads only `LOGFIRE_TOKEN` from the shell, monitor `.env`, or engine
`.env`, and imports it to the monitor via stdin with `--stage`. It then deploys
the engine, monitor and scheduler with `--ha=false --remote-only`. It changes no
risk parameters. Run `fly auth login` first if your session has expired.

Existing secrets remain required: engine `TYPESAFE_API_KEY`, `BFX_API_KEY`,
`BFX_API_SECRET`, `NOTIFY_AUTH_TOKEN`, `LOGFIRE_TOKEN`; monitor
`TRADE_ENGINE_AUTH_TOKEN` matching the engine token, plus `LOGFIRE_TOKEN`;
scheduler `FLY_API_TOKEN`. Fly secrets override event/source settings in
`fly.toml`, so remove stale overrides before a future release. `.env` files are
excluded from container builds. The configured dates remain December 4; update
all three services together for another event.

### Reachability and missing-report alarm

On December 4, HTTP probes from running Fly machines in **lax and fra** found
BLS HTML/text/PDF and the DOL PDF blocked with 403. The
[BLS Public Data API](https://www.bls.gov/developers/api_signature_v2.htm) returned
200 with all November series: payroll change -6k, unemployment 4.0%, derived
monthly hourly-earnings change +0.2%. The real public response is retained in
`tests/fixtures/bls_api_november_2026.json`. This proves reachability after release,
not timely publication within the trading window. Missing, stale or partial
observations never reach Jev. API evidence has no full release narrative; missing
context can still lead Jev to abstain. Existing confidence and trading gates apply.

`app/nfp_watchdog.py` runs independently of the monitors. A valid authenticated
notification inside the window records `monitor_release_received` before
analysis. If none arrives by release +300s it emits **ERROR
`monitor_release_missing`** to Logfire, once per engine process/event. A neutral
or abstaining analysis does not create a missing-report alarm. A process booted
after expiry skips the historical alarm. Keep the engine running, with one worker,
and avoid restarts during the event; receipt and deduplication state are in memory.
Invalid watchdog configuration emits `monitor_watchdog_unavailable`.

Monitor errors use service `asentrx-web-monitor` / environment `prod-monitor`;
watchdog events use `asentrx-decision-engine` / `prod-engine`. Ready-to-copy
Logfire alert queries live in the monitor repository at
`ops/logfire/monitor_errors.sql` and `ops/logfire/nfp_release_missing.sql`.
Create the two Custom query alerts once, check every minute, choose **the query
starts having results**, and select an existing notification channel. A Fly
deploy enables event export; it does not create Logfire alert rules or channels.
See the monitor README for the full setup and a source-only Fly probe.

Local validation is offline; no live Jev, exchange or notification calls are
made. The API fixture was captured from Fly; the optional HTML fixtures remain
synthetic. Image builds use Fly's remote builder; a local Docker daemon is not
required.

## Jev Configuration and Policy

Set `TYPESAFE_API_KEY`, `JEV_MODEL=typesafe:jev-1.13.0`, `JEV_CONFIDENCE_THRESHOLD=0.85` and `JEV_TIMEOUT_SECONDS=10` in `.env` or Fly secrets. The model is pinned to the version used in the live FOMC tests; evaluate future versions before changing it. The old `MODEL` and other model-provider keys are no longer used. Keep `PROD_EXECUTION=False` for initial evaluation.

Each analysis has one output schema and no tools or fallback. All questions are sent together. An overall timeout and zero agent retries bound waiting; timeout or provider failure produces `success_analysis_failed` without a trade. Unknown answers or missing, invalid or low confidence produce `success_no_action` without invoking the trader.

- **FOMC:** An explicit fresh rate decision is required. Signed rate surprise versus the baseline takes precedence over guidance. When rates match, more dovish guidance is positive, more hawkish guidance negative, and in-line/mixed guidance neutral. Missing guidance prevents a decision only when rates match.
- **CPI:** Jev compares headline/core monthly and annual readings to the baseline. A difference of at least 0.1 percentage point counts as a surprise. A core surprise is required for direction; conflicting readings are neutral. Missing readings abstain.
- **PCE:** A separate BEA Personal Income and Outlays path requires the configured reporting month, official release URL and release window. Monthly core PCE must surprise by at least 0.1 percentage point for direction. Annual core and headline comparisons veto conflicting signals; unknown or low-confidence answers abstain. In-line monthly core yields no trade. Quarterly GDP PCE figures are not monthly PCE data.
- **NFP:** Payroll surprises require at least 30k difference; unemployment and monthly wages require 0.1 percentage point. Soft payrolls and wages with unemployment at/above baseline are positive; the reverse is negative. Conflicts or a growth scare are neutral; unknown inputs abstain.
- **Truth Social:** Jev classifies the catalyst, concrete new action, transmission and timing. Python maps risk-on/off to up/down, vetoes contradictions, and retains the existing timing and sizing gates. `novelty_score` is now binary (1 for supported new action, otherwise 0). This is a text judgment, not verification against market history or prior posts.

`confidence` is the minimum provider confidence of the fields needed by the policy, including release relevance. It is **not** an estimated probability of a profitable trade and is not calibrated to the former LLM confidence. Existing trade thresholds, amounts and leverage remain configured separately; re-evaluate them on held-out releases before live use. CPI/NFP numeric `actual_*` fields remain null because these schemas classify comparisons rather than extract arbitrary numbers.

Console logs and Logfire's `jev_analysis_completed` include content ID/hash, exact baseline, model, policy version, judgments, provider confidence, decision and elapsed milliseconds. `jev_analysis_failed` records failures and elapsed time. No extra model call generates explanations. Actual end-to-end latency still includes the monitor, network and exchange; measure it in dry runs.

## Observability and Operational Limits

Set `LOGFIRE_TOKEN` and `LOGFIRE_ENVIRONMENT` to export structured events to Logfire.
Console logging remains available without a token. Sentry is not used.

Search for `trade_outcome` and the notification's `content_id` to inspect the final
decision. Outcomes are `no_trade`, `dry_run`, `submitted` or `submission_failed`.
The event includes `reason_code` and `reason`, with confidence, thresholds and
order parameters where applicable. Reasons cover duplicates, unavailable analyzers,
analysis failures, abstentions, irrelevant content, neutral signals and rejected
trade gates. `submitted` means the trader returned success, not that a fill was verified.
Logfire export failures for this summary do not change the trade outcome.

Deduplication is in memory, per process, and resets on restart. IDs are marked
before analysis, so a failed analysis cannot be retried with the same ID in that
process. Multiple workers or machines do not share this state and can submit
duplicate orders; this is not durable, exactly-once execution.

CPI and NFP use the FED confidence, order-size and leverage settings. Truth Social
uses the separate `TS_*` settings. PCE uses independent `PCE_*` thresholds, sizes,
leverage and limit offset. Review the effective environment before deployment:
the checked-in `fly.toml` enables `PROD_EXECUTION=True` and uses different sizing
and leverage from `.env-example`. Local dry-run settings do not make Fly deployments
dry runs. Refresh each relevant expectations JSON before its next release.

## Core Features

-   **Modular FastAPI Service:** Built with a clean separation of concerns, making it easy to extend and maintain.
-   **Jev Analysis and Python Policies:**
    -   **FED Decision Agent:** Jev identifies the announced rate change and guidance; Python compares them against the baseline to determine the Bitcoin signal.
    -   **NFP Decision Agent:** Analyzes official BLS Employment Situation releases against the current labor-market baseline.
    -   **CPI Decision Agent:** Analyzes official BLS Consumer Price Index releases against the current inflation baseline, with core CPI weighted most heavily.
    -   **PCE Decision Agent:** Analyzes monthly BEA Personal Income and Outlays releases against a dated PCE baseline, with separate risk settings and strict event-window checks.
    -   **Social Media Agent:** Jev classifies the event, concrete new action, transmission and timing; local policy determines whether it is tradeable and its Bitcoin direction.
-   **Source-Based Routing:** Incoming notifications are routed by `type` (`web-monitor` or `truthsocial`) and optional macro `source` (`fed`, `nfp`, `cpi`, `pce`). Existing clients without `source` retain URL/content detection; BEA URLs route to PCE, and BLS Employment Situation URLs route to NFP regardless of a conflicting source hint, with release validation.
-   **Authenticated Notifications:** Monitor clients must send `Authorization: Bearer <NOTIFY_AUTH_TOKEN>` before any analysis or trade logic runs.
-   **Configurable Trading Logic:** Centralized and distinct management of trade parameters (amounts, leverage, confidence thresholds) for both FED and Social Media events via environment variables.
-   **Automated Trading:** Integrates with the Bitfinex API to execute `LIMIT` orders. Features a `PROD_EXECUTION` flag for safe "dry runs".
-   **Containerized & Reproducible:** Uses **uv** for dependency management and **Docker/Docker Compose** for easy, consistent deployment.
-   **Robust Testing Suite:** Includes a comprehensive set of unit and end-to-end tests using `pytest` to ensure reliability.

## Project Structure

```
asentrx-trade-decision-engine/
├── app/
│   ├── main.py             # FastAPI entry point & routing logic
│   ├── config.py           # Centralized configuration from .env
│   ├── models.py           # Pydantic models for API payloads & AI outputs
│   ├── expectations.json       # Configurable file for FED expectations
│   ├── nfp_expectations.json   # Configurable file for NFP expectations
│   ├── cpi_expectations.json   # Configurable file for CPI expectations
│   ├── pce_expectations.json   # PCE baseline, report month and UTC release window
│   ├── ai/
│   │   ├── jev_analyzer.py    # Single request, timeout and audit logging
│   │   ├── jev_schemas.py     # Typed questions for each source
│   │   ├── jev_policy.py      # Local decisions and abstention
│   │   └── agents/            # Source-specific entry points
│   ├── trading/
│   │   └── trade_decision_manager.py
...
```

---

## Getting Started

### Prerequisites

-   Python 3.12+
-   [uv](https://docs.astral.sh/uv/getting-started/installation/)
-   [Docker](https://www.docker.com/products/docker-desktop/) (only for container deployment)

### Setup and Run Locally (with uv)

Python 3.12 is selected by `.python-version`. `uv.lock` is committed; use `uv sync --locked` for reproducible installs. The application is not installed as a Python package. Production images install only runtime dependencies with `uv sync --locked --no-dev`.

1.  **Clone the repository:**
    ```bash
    git clone https://github.com/f418me/asentrx-trade-decision-engine.git
    cd asentrx-trade-decision-engine
    ```

2.  **Set up environment variables:**
    Copy the example `.env-example` file to `.env` and fill in the required values (e.g., API keys, notification settings).
    ```bash
    cp .env-example .env
    ```

3.  **Install dependencies:**
    Install the locked dependencies (including the development group):
    ```bash
    uv sync --locked
    ```

4.  **Run the application:**
    The application will be served by Uvicorn and accessible at `http://localhost:8000`.
    ```bash
    uv run --locked uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
    ```

### Setup and Run (with Docker)

1.  **Clone the repository and set up the environment:**
    Follow steps 1 and 2 from the local setup guide above.

2.  **Build and run the Docker container:**
    This will start the service in a detached container.
    ```bash
    docker-compose up --build -d
    ```

3.  **Check the logs:**
    ```bash
    docker-compose logs -f
    ```

### Slack Trade Alerts

Trade alerts use a channel-specific [Slack incoming webhook](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/).
Create a Slack app, enable Incoming Webhooks, and authorize the destination channel.
Set these variables in the engine's local `.env` or Fly secrets:

```dotenv
SLACK_NOTIFICATIONS_ENABLED=True
SLACK_WEBHOOK_URL=<your-secret-incoming-webhook-url>
```

Notifications default to disabled (including in `fly.toml`). Set the enabled flag
as a Fly secret or change the deployment configuration to enable them.
The URL is a credential: never commit it. No Slack bot token or channel ID is needed.
Old `SMS_NOTIFICATIONS_ENABLED` and `TWILIO_*` settings are no longer used and can
be removed from local/deployment secrets.

Alerts follow eligible FED/CPI/NFP/PCE and Truth Social order attempts, including
failures, with symbol, size, leverage, confidence and content ID.
LIVE / DRY RUN and Submitted / Failed / Simulated are explicit; Submitted does
not mean filled. Analyzer abstentions also send a separate `NO TRADE` alert with
source, LIVE / DRY RUN mode, reason, content ID, Jev field-confidence threshold
and available field confidence values. Below-threshold fields are marked. This
uses the same webhook and enabled flag, without submitting an order.
Neutral signals, downstream trade-gate rejections, irrelevant content and
analysis failures still do not send these alerts. Duplicate requests and PCE
URL/time rejections before analysis also remain silent to avoid repeated alerts.
Trading rules are unchanged.

Delivery is best effort after an order attempt or analysis abstention, using one background worker and
a bounded in-memory queue (100 waiting alerts). Slack HTTP requests do not block
the API event loop. Queuing is not delivery confirmation. Full queues drop alerts
with a diagnostic event. HTTP uses 2-second connect and 3-second read timeouts,
no redirects and no retries. Shutdown stops accepting alerts, waits up to five
seconds for the worker, and discards remaining queued alerts. Alerts are not durable.
Console logs and Logfire events `slack_notification_sent` /
`slack_notification_failed` record delivery outcomes; notifier logs omit the
webhook URL, message body and raw exception details.
Slack telemetry failures do not change the delivery result.

### Running Tests

PCE preparation: **November 25, 2026, 14:30 Europe/Zurich / 13:30 UTC**,
covering October 2026. See [PCE event runbook and test cases](tests/testdata/pce-nov-2026/README.md)
for baseline sources, separate risk settings, deployment order and known limitations.

The checked-in FOMC baseline targets **October 28, 2026, 19:00 Europe/Zurich**,
which is now a past event. Its pre-release expectation was hold / 0bp / hawkish,
rechecked October 27; this is not a baseline for the next FOMC or a statement of the actual result.
See [October expectations and scenarios](tests/testdata/fomc-oct-2026/README.md)
for sources, dissenting forecasts, safe test commands and limitations.
Refresh expectations before deployment. September fixtures remain historical regressions.

The test suite is divided into several categories using pytest markers.

-   **`unit`**: Fast tests for individual components.
-   **`e2e`**: End-to-end tests that mock external services.
-   **`live_jev`**: Live Jev API tests; no trader is constructed. These also carry the deprecated `live_llm` alias so existing `-m "not live_llm"` commands remain offline.

You can run tests as follows:

**1. Run all tests (including the live Jev tests):**
```bash
uv run --locked pytest
```

**2. Run only the fast unit and mocked E2E tests:**
This is the recommended command for CI/CD and most local testing.
```bash
uv run --locked pytest -m "not live_jev"
```

**3. Run only the live Jev integration tests:**
The expected-hike case checks Jev's classification separately and accepts either a neutral decision or an abstention caused by valid confidence below the configured threshold. Incorrect classification, missing confidence and provider failures still fail the test. Directional cases still require the expected direction.

Requires `TYPESAFE_API_KEY` and `PROD_EXECUTION=False` in the environment or `.env`. Tests make paid API calls. `.env.test` can supply the provider key; application settings are loaded at import time.
```bash
uv run --locked pytest -m live_jev
```

---

## API Usage Examples (cURL)

You can test the source-specific notification endpoints using `curl`.

Use only a local instance started with `PROD_EXECUTION=False` for these synthetic
examples, never the production URL. They make real Jev API calls and do not
guarantee a directional signal. Use a new content ID for each repeat test.
Without an initialized Bitfinex client, the trade manager is unavailable even
in dry-run mode; mocked E2E tests exercise the complete flow without credentials.

### Example 1: Simulating a "Dovish" FED Announcement (`web-monitor`)

This payload contains text that should be interpreted by the **FED Decision Agent**.

```bash
curl -X 'POST' \
  'http://localhost:8000/notify/web-monitor' \
  -H 'accept: application/json' \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <NOTIFY_AUTH_TOKEN>' \
  -d '{
  "uuid": "curl-test-dovish-001",
  "type": "web-monitor",
  "url": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20240131a.htm",
  "content-id": "monetary20240131a",
  "content": "In a surprising move, the Federal Open Market Committee (FOMC) announced today they will not only hold interest rates steady but also signaled a potential rate cut sooner than anticipated. Chairman Powell mentioned concerns about slowing economic growth, suggesting a more accommodative monetary policy is necessary.",
  "ip": "127.0.0.1"
}'
```

### Example 2: Simulating a "Hawkish" Social Media Post (`truthsocial`)

This payload contains text that should be interpreted by the **Social Media Agent**.

```bash
curl -X 'POST' \
  'http://localhost:8000/notify/truth-social' \
  -H 'accept: application/json' \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <NOTIFY_AUTH_TOKEN>' \
  -d '{
  "uuid": "curl-test-tariffs-001",
  "type": "truthsocial",
  "url": "https://truthsocial.com/@user/123",
  "username": "realDonaldTrump",
  "content-id": "123",
  "content": "The massive tariffs on China are working. Billions are pouring into our treasury. We will be forced to increase them even further if they don't start playing fair. AMERICA FIRST!",
  "ip": "127.0.0.1"
}'
```

**Expected Response (for both):**

If analysis reaches the trade decision manager:
```json
{
  "status": "success",
  "message": "Notification processed and trade logic triggered."
}
```
`success` confirms that trade logic ran; it does not confirm an order submission
or fill. The manager can still reject a neutral or below-threshold signal.
Check `jev_analysis_completed` for Jev answers and `trade_outcome` for the final
decision and reason.

Other HTTP 200 statuses include `success_no_action`, `success_analysis_failed`
and `success_trade_manager_unavailable`. Duplicate notifications return HTTP 409;
an unavailable source analyzer returns HTTP 503. Do not treat HTTP 200 alone as
proof that analysis or trading succeeded.
