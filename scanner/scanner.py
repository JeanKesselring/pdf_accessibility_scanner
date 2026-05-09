from __future__ import annotations
import sys
from datetime import datetime, timezone
from scanner.pdf_loader import PDFDocument
from scanner.checks.ai_agent import OllamaAgent
from scanner.checks.base import BaseCheck
from scanner.checks.metadata import (
    DocumentTitleCheck, PrimaryLanguageCheck,
    PdfUaIdentifierCheck, SecurityPermissionsCheck,
)
from scanner.checks.structure import (
    TagTreePresenceCheck, ArtifactMarkingCheck, HeadingHierarchyCheck,
    ListStructureCheck, TableMarkupCheck, LogicalReadingOrderCheck,
    NamespacesCheck, SemanticTagsCheck,
)
from scanner.checks.fonts import UnicodeMappingCheck, FontEmbeddingCheck
from scanner.checks.content import (
    AlternativeTextCheck, TabOrderCheck, FormLabelsCheck,
    DescriptiveLinksCheck, MathMLCheck, ConsistentHelpCheck,
)
from scanner.checks.visual import ColorContrastCheck, ReflowSupportCheck, TargetSizeCheck
from scanner.models import CheckResult, ScanReport
from scanner.report import ReportBuilder


class Scanner:
    def __init__(
        self,
        skip_ai: bool = False,
        ollama_model: str = "gemma4:e4b",
        ollama_url: str = "http://localhost:11434",
        verbose: bool = False,
    ):
        self.skip_ai = skip_ai
        self.verbose = verbose
        self.agent: OllamaAgent | None = None
        if not skip_ai:
            self.agent = OllamaAgent(base_url=ollama_url, model=ollama_model)

    def synthesize(self, results: list[CheckResult]) -> str:
        if self.agent is None or not self.agent.is_available():
            return ""
        lines = [f"[{r.status.upper()}] {r.name} ({r.standard}): {r.message}"
                 for r in results]
        prompt = (
            "You are a digital accessibility expert. Below are automated scan results for a PDF.\n\n"
            "SCAN RESULTS:\n" + "\n".join(lines) + "\n\n"
            "Write a SHORT accessibility summary (3-4 paragraphs) in Markdown:\n"
            "1. **Verdict** — one sentence overall assessment.\n"
            "2. **What works** — one sentence on passing areas.\n"
            "3. **Issues** — for each FAIL/WARNING, describe concretely what a real user "
            "experiences: e.g. 'A screen reader will announce this image as \"graphic\" with no "
            "description, leaving blind users unable to understand what it shows.' or "
            "'A keyboard-only user tabbing through this form will jump unpredictably between "
            "fields, making it nearly impossible to complete.' Be specific about the disability "
            "and the exact failure moment.\n"
            "4. **Fix first** — one concrete action.\n\n"
            "Be concise. Bold headers. No bullet lists."
        )
        return self.agent.ask_plain_text(prompt)

    def _build_checks(self) -> list[BaseCheck]:
        a = self.agent
        return [
            DocumentTitleCheck(),
            PrimaryLanguageCheck(),
            PdfUaIdentifierCheck(),
            SecurityPermissionsCheck(),
            TagTreePresenceCheck(),
            ArtifactMarkingCheck(agent=a),
            HeadingHierarchyCheck(),
            ListStructureCheck(),
            TableMarkupCheck(agent=a),
            LogicalReadingOrderCheck(agent=a),
            NamespacesCheck(),
            SemanticTagsCheck(),
            UnicodeMappingCheck(),
            FontEmbeddingCheck(),
            AlternativeTextCheck(agent=a),
            TabOrderCheck(agent=a),
            FormLabelsCheck(agent=a),
            DescriptiveLinksCheck(agent=a),
            MathMLCheck(agent=a),
            ConsistentHelpCheck(agent=a),
            ColorContrastCheck(),
            ReflowSupportCheck(),
            TargetSizeCheck(),
        ]

    def scan(self, pdf_path: str) -> ScanReport:
        results: list[CheckResult] = []
        checks = self._build_checks()

        with PDFDocument.open(pdf_path) as doc:
            for check in checks:
                if self.verbose:
                    print(f"  Running: {check.name} ...", file=sys.stderr, end=" ", flush=True)
                try:
                    result = check.run(doc)
                except Exception as e:
                    result = check._error(f"Unexpected error: {e}")
                if self.verbose:
                    print(result.status.upper(), file=sys.stderr)
                results.append(result)

            report = ReportBuilder.build(pdf_path, doc.pdf_version, results)

        report.timestamp = datetime.now(timezone.utc).isoformat()
        return report
