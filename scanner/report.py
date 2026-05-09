from __future__ import annotations
import json
import dataclasses
from scanner.models import ScanReport, CheckResult


def _asdict(obj):
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: _asdict(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, list):
        return [_asdict(i) for i in obj]
    if isinstance(obj, dict):
        return {k: _asdict(v) for k, v in obj.items()}
    return obj


class ReportBuilder:
    @staticmethod
    def build(pdf_path: str, pdf_version: str, results: list[CheckResult]) -> ScanReport:
        counts: dict[str, int] = {"total": len(results), "passed": 0, "failed": 0, "warnings": 0, "errors": 0}
        for r in results:
            if r.status == "pass":
                counts["passed"] += 1
            elif r.status == "fail":
                counts["failed"] += 1
            elif r.status == "warning":
                counts["warnings"] += 1
            elif r.status == "error":
                counts["errors"] += 1
        return ScanReport(
            file=pdf_path,
            timestamp="",
            pdf_version=pdf_version,
            summary=counts,
            checks=results,
        )

    @staticmethod
    def to_json(report: ScanReport, indent: int = 2) -> str:
        return json.dumps(_asdict(report), indent=indent, ensure_ascii=False)

    @staticmethod
    def write(report: ScanReport, output_path: str) -> None:
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(ReportBuilder.to_json(report))
