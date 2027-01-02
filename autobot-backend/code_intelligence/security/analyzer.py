# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Main SecurityAnalyzer class for comprehensive security analysis.

Issue #712: Extracted from security_analyzer.py for modularity.
Issue #554: Includes semantic analysis via ChromaDB/Redis/LLM infrastructure.
"""

from typing import Any, Dict, FrozenSet, Iterable, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.status_enums import Severity
from code_intelligence.shared.analysis_base import SIMILARITY_MEDIUM, BaseCodeAnalyzer
from code_intelligence.shared.suppression import SECRET_RULE, SECURITY_RULE

from .ast_visitor import SecurityASTVisitor
from .constants import VulnerabilityType
from .finding import SecurityFinding

logger = get_logger(__name__)

_SECRET_TYPES = frozenset(
    {
        VulnerabilityType.HARDCODED_SECRET,
        VulnerabilityType.HARDCODED_PASSWORD,
        VulnerabilityType.HARDCODED_API_KEY,
        VulnerabilityType.HARDCODED_TOKEN,
        VulnerabilityType.JWT_WEAK_SECRET,
    }
)
# Bandit numbers of the same checks; Ruff writes them with an ``S``.
_BANDIT_CODES = {
    **{vuln_type: (105, 106, 107) for vuln_type in _SECRET_TYPES},
    VulnerabilityType.SQL_INJECTION: (608,),
    VulnerabilityType.COMMAND_INJECTION: (102, 307, 602, 604, 605, 607),
    VulnerabilityType.WEAK_HASH_ALGORITHM: (303, 324),
    VulnerabilityType.WEAK_ENCRYPTION: (304, 413),
    VulnerabilityType.INSECURE_RANDOM: (311,),
    VulnerabilityType.PICKLE_USAGE: (301, 403),
    VulnerabilityType.YAML_LOAD_UNSAFE: (506,),
    VulnerabilityType.DEBUG_MODE_ENABLED: (201,),
}


class SecurityAnalyzer(BaseCodeAnalyzer):
    """
    Main security pattern analyzer.

    Issue #554: Now includes optional semantic analysis via ChromaDB/Redis/LLM
    infrastructure for detecting semantically similar security vulnerabilities.
    Issue #12660: The scan/cache skeleton (``__init__``, ``analyze_file``,
    ``analyze_directory``, ``analyze_directory_async``,
    ``_should_exclude``, ``cache_analysis_results``, ``get_cached_analysis``)
    now lives in ``BaseCodeAnalyzer``; this class only provides the AST
    visitor, the suppression codes, and the security-shaped summary/report methods.
    """

    AST_VISITOR_CLASS = SecurityASTVisitor
    SEMANTIC_COLLECTION_NAME = "security_analysis_vectors"
    CACHE_PREFIX = "security_analysis"

    def _suppression_codes(self, finding: SecurityFinding) -> FrozenSet[str]:
        """A security rule obeys ``# nosec`` and ``# noqa`` with its Bandit/Ruff code."""
        bandit = _BANDIT_CODES.get(finding.vulnerability_type, ())
        codes = {SECURITY_RULE, *(f"B{number}" for number in bandit), *(f"S{number}" for number in bandit)}
        if finding.vulnerability_type in _SECRET_TYPES:
            codes.add(SECRET_RULE)
        return frozenset(codes)

    def _suppression_lines(self, finding: SecurityFinding) -> Iterable[int]:
        """A finding about a whole handler is suppressed at its first line only."""
        if finding.vulnerability_type == VulnerabilityType.MISSING_INPUT_VALIDATION:
            return (finding.line_start,)
        return super()._suppression_lines(finding)

    def get_summary(self) -> Dict[str, Any]:
        """Get summary of security findings."""
        from code_intelligence.shared.scoring import (
            calculate_score_from_severity_counts,
            get_risk_level_from_score,
        )

        by_severity: Dict[str, int] = {}
        by_type: Dict[str, int] = {}
        by_owasp: Dict[str, int] = {}

        for finding in self.results:
            sev = finding.severity.value
            by_severity[sev] = by_severity.get(sev, 0) + 1
            vtype = finding.vulnerability_type.value
            by_type[vtype] = by_type.get(vtype, 0) + 1
            owasp = finding.owasp_category
            by_owasp[owasp] = by_owasp.get(owasp, 0) + 1

        security_score = calculate_score_from_severity_counts(by_severity)
        total_findings = len(self.results)
        critical_count = by_severity.get("critical", 0)
        high_count = by_severity.get("high", 0)
        files_analyzed = (
            self.total_files_scanned if self.total_files_scanned > 0 else len(set(f.file_path for f in self.results))
        )

        return {
            "total_findings": total_findings,
            "by_severity": by_severity,
            "by_type": by_type,
            "by_owasp_category": by_owasp,
            "security_score": security_score,
            "risk_level": get_risk_level_from_score(security_score),
            "critical_issues": critical_count,
            "high_issues": high_count,
            "files_analyzed": files_analyzed,
            "files_with_issues": len(set(f.file_path for f in self.results)),
            "suppressed_findings": getattr(self.results, "suppressed_findings", 0),
            "files_not_analysed": getattr(self.results, "files_not_analysed", 0),
        }

    def _get_risk_level(self, score: int) -> str:
        """Get risk level based on security score (deprecated)."""
        if score >= 90:
            return "low"
        elif score >= 70:
            return "medium"
        elif score >= 50:
            return "high"
        else:
            return "critical"

    def generate_report(self, format: str = "json") -> str:
        """Generate security report."""
        import json

        report = {
            "summary": self.get_summary(),
            "findings": [f.to_dict() for f in self.results],
            "recommendations": self._get_top_recommendations(),
        }

        if format == "json":
            return json.dumps(report, indent=2)
        elif format == "markdown":
            return self._generate_markdown_report(report)
        else:
            return json.dumps(report, indent=2)

    def _get_top_recommendations(self) -> List[str]:
        """Get top security recommendations based on findings."""
        recommendations = []
        sorted_findings = sorted(self.results, key=lambda f: -Severity.rank_of(f.severity.value))

        seen_types = set()
        for finding in sorted_findings[:10]:
            if finding.vulnerability_type not in seen_types:
                recommendations.append(f"[{finding.severity.value.upper()}] {finding.recommendation}")
                seen_types.add(finding.vulnerability_type)

        return recommendations

    def _generate_markdown_report(self, report: Dict) -> str:
        """Generate markdown-formatted report."""
        md = ["# Security Analysis Report\n"]

        summary = report["summary"]
        md.append("## Summary\n")
        md.append(f"- **Security Score**: {summary['security_score']}/100\n")
        md.append(f"- **Risk Level**: {summary['risk_level'].upper()}\n")
        md.append(f"- **Total Findings**: {summary['total_findings']}\n")
        md.append(f"- **Critical Issues**: {summary['critical_issues']}\n")
        md.append(f"- **High Issues**: {summary['high_issues']}\n\n")

        if report["recommendations"]:
            md.append("## Top Recommendations\n")
            for rec in report["recommendations"]:
                md.append(f"- {rec}\n")
            md.append("\n")

        if report["findings"]:
            md.append("## Findings\n")
            for finding in report["findings"][:20]:
                md.append(f"### {finding['vulnerability_type']}\n")
                md.append(f"- **Severity**: {finding['severity']}\n")
                md.append(f"- **File**: {finding['file_path']}:{finding['line_start']}\n")
                md.append(f"- **Description**: {finding['description']}\n")
                md.append(f"- **OWASP**: {finding['owasp_category']}\n")
                if finding.get("cwe_id"):
                    md.append(f"- **CWE**: {finding['cwe_id']}\n")
                md.append(f"- **Fix**: {finding['recommendation']}\n\n")

        return "".join(md)

    # Issue #554: Async semantic analysis methods
    # Issue #12660: analyze_directory_async/cache_analysis_results/
    # get_cached_analysis now live on BaseCodeAnalyzer; only the
    # domain-specific metadata_keys below remain here.

    async def _find_semantic_duplicates(
        self,
        items: List[SecurityFinding],
    ) -> List[Dict[str, Any]]:
        """Find semantically similar security vulnerabilities using LLM embeddings."""
        try:
            return await self._find_semantic_duplicates_with_extraction(
                items=items,
                code_extractors=["current_code"],
                metadata_keys={
                    "vulnerability_type": "vulnerability_type",
                    "file_path": "file_path",
                    "line_start": "line_start",
                    "description": "description",
                    "owasp_category": "owasp_category",
                },
                min_similarity=SIMILARITY_MEDIUM,
            )
        except Exception as e:
            logger.warning("Semantic duplicate detection failed: %s", e)
            return []
