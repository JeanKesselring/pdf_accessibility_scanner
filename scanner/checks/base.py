from __future__ import annotations
from abc import ABC, abstractmethod
from scanner.models import CheckResult, Status


class BaseCheck(ABC):
    id: str
    name: str
    standard: str
    goal: str
    testing_type: str

    @abstractmethod
    def run(self, doc) -> CheckResult:
        ...

    def _result(self, status: Status, message: str, details: dict = None, ai_assessed: bool = False) -> CheckResult:
        return CheckResult(
            id=self.id,
            name=self.name,
            status=status,
            testing_type=self.testing_type,
            standard=self.standard,
            goal=self.goal,
            ai_assessed=ai_assessed,
            message=message,
            details=details or {},
        )

    def _pass(self, message: str, details: dict = None, ai_assessed: bool = False) -> CheckResult:
        return self._result("pass", message, details, ai_assessed)

    def _fail(self, message: str, details: dict = None, ai_assessed: bool = False) -> CheckResult:
        return self._result("fail", message, details, ai_assessed)

    def _warning(self, message: str, details: dict = None, ai_assessed: bool = False) -> CheckResult:
        return self._result("warning", message, details, ai_assessed)

    def _error(self, message: str, details: dict = None) -> CheckResult:
        return self._result("error", message, details, False)
