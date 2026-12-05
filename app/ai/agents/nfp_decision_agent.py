from datetime import datetime, timezone
import json

from app.ai.jev_analyzer import JevAnalyzer
from app.ai.jev_schemas import NFPJudgments
from app.models import AnalysisAbstention, NFPExpectation, FailedNFPAnalysis
from app.nfp_release import NFP_SOURCE_URLS, validate_nfp_release
from app.nfp_api import BLS_API_URL, parse_nfp_api


class NFPDecisionAnalyzer(JevAnalyzer):
    source = "nfp"
    schema = NFPJudgments
    expectation_type = NFPExpectation
    failure_type = FailedNFPAnalysis

    def __init__(self, expectations_path="app/nfp_expectations.json"):
        super().__init__(expectations_path)

    @property
    def event_key(self):
        return f"bls-empsit-{self.expectations.report_month}"

    def in_release_window(self):
        elapsed = (datetime.now(timezone.utc) - self.expectations.release_at).total_seconds()
        return 0 <= elapsed < self.expectations.window_seconds

    def rejection_reason(self, content, url):
        if url not in (*NFP_SOURCE_URLS, BLS_API_URL):
            return "URL is not an official BLS Employment Situation release."
        if not self.in_release_window():
            return "Outside the configured NFP release window."
        validate = parse_nfp_api if url == BLS_API_URL else validate_nfp_release
        if not validate(content, self.expectations.report_month, self.expectations.release_at):
            if url == BLS_API_URL:
                return "NFP API report month, event identity or required observations do not match the configured release."
            return "NFP report month, embargo timestamp or required figures do not match the configured release."
        return None

    async def analyze_content(self, content, content_id_for_logging="N/A"):
        is_api = content.lstrip().startswith("{")
        reason = self.rejection_reason(content, BLS_API_URL if is_api else NFP_SOURCE_URLS[0])
        if reason:
            return AnalysisAbstention(source="nfp", reason=reason)
        if is_api:
            content = json.dumps(parse_nfp_api(content, self.expectations.report_month, self.expectations.release_at))
        result = await super().analyze_content(content, content_id_for_logging)
        if not self.in_release_window():
            return AnalysisAbstention(source="nfp", reason="NFP release window expired during analysis.")
        return result
