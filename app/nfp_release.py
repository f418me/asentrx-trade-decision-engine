"""BLS release identity checks, also shipped in the independent web monitor.

Keep both copies identical; the monitor's contract tests enforce this boundary.
No network, HTML parser, model provider or trading dependency belongs here.
"""

import re
from datetime import datetime
from zoneinfo import ZoneInfo


NFP_SOURCE_URLS = (
    "https://www.bls.gov/news.release/empsit.nr0.htm",
    "https://www.bls.gov/news.release/empsit.htm",
)


def validate_nfp_release(content: str, report_month: str, release_at: datetime) -> str | None:
    """Return the release text only when its embargo, month and figures match.

    The next-release notice is deliberately excluded. A cached prior report
    mentioning the upcoming month/date must never satisfy the identity checks.
    """
    text = " ".join(content.replace("\u2013", "-").replace("\u2014", "-").split())
    start = re.search(r"Transmission of material in this news release is embargoed until\b", text, re.I)
    heading = re.search(r"THE EMPLOYMENT SITUATION\s*-\s*([A-Za-z]+\s+\d{4})\b", text, re.I)
    if not start or not heading or start.start() >= heading.start():
        return None
    try:
        month = datetime.strptime(heading.group(1), "%B %Y")
    except ValueError:
        return None
    if month.strftime("%Y-%m") != report_month:
        return None
    # Only the embargo block preceding the report heading establishes its date.
    stamp = re.search(
        r"(\d{1,2}:\d{2})\s*a\.?\s*m\.?\s*\(ET\)\s*"
        r"([A-Za-z]+),\s*([A-Za-z]+\s+\d{1,2},\s*\d{4})\b",
        text[start.end():heading.start()], re.I,
    )
    if not stamp or release_at.tzinfo is None:
        return None
    try:
        displayed = datetime.strptime(f"{stamp[1]} {stamp[3]}", "%H:%M %B %d, %Y")
        displayed = displayed.replace(tzinfo=ZoneInfo("America/New_York"))
    except ValueError:
        return None
    if displayed != release_at or displayed.strftime("%A").lower() != stamp[2].lower():
        return None
    body = re.split(r"_{3,}|The Employment Situation for\b", text[heading.end():], maxsplit=1, flags=re.I)[0]
    month_name = month.strftime("%B")
    # Require actual figures in the narrative, not just a title or table links.
    payroll = re.search(r"Total nonfarm payroll employment\b((?:[^.]|\.(?=\d))*)", body, re.I)
    # The opening sentence often also contains unemployment. Its percentage
    # cannot stand in for a missing payroll figure.
    payroll_clause = re.split(r"\band the unemployment rate\b", payroll[1], flags=re.I)[0] if payroll else ""
    if (not re.search(rf"\b{month_name}\b", payroll_clause, re.I)
            or not re.search(r"\d|unchanged", payroll_clause, re.I)):
        return None
    if not re.search(r"unemployment rate\b.{0,160}?\d+(?:\.\d+)?\s+percent\b", body, re.I):
        return None
    if not re.search(
        rf"In {month_name}\s*,\s*average hourly earnings for all employees on private nonfarm payrolls\b"
        r"(?:[^.]|\.(?=\d)){0,160}?(?:\d+(?:\.\d+)?\s+percent\b|unchanged\b)", body, re.I,
    ):
        return None
    return text[start.start():heading.end()] + " " + body.strip()
