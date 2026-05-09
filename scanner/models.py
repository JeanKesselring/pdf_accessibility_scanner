from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Literal

Status = Literal["pass", "fail", "warning", "error"]
TestingType = Literal["M", "H", "M+H"]


@dataclass
class CheckResult:
    id: str
    name: str
    status: Status
    testing_type: TestingType
    standard: str
    goal: str
    ai_assessed: bool
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class ScanReport:
    file: str
    timestamp: str
    pdf_version: str
    summary: dict[str, int]
    checks: list[CheckResult]
