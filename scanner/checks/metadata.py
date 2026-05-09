from __future__ import annotations
import re
import pikepdf
from scanner.checks.base import BaseCheck
from scanner.models import CheckResult

_BCP47_RE = re.compile(r"^[a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8})*$")


class DocumentTitleCheck(BaseCheck):
    id = "document_title"
    name = "Document Title"
    standard = "Matterhorn FC 06-003; WCAG 2.4.2"
    goal = "Ensures users know which document is open."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        issues = []

        title = doc.xmp.get("dc:title", "").strip()
        if not title:
            try:
                info = doc.pike.docinfo
                title = str(info.get("/Title", "")).strip()
            except Exception:
                pass
        if not title:
            issues.append("No dc:title found in XMP or document info dictionary.")

        try:
            vp = doc.pike.Root.get("/ViewerPreferences")
            if vp is not None:
                display = vp.get("/DisplayDocTitle")
                if display is None or not bool(display):
                    issues.append("ViewerPreferences/DisplayDocTitle is not set to true.")
            else:
                issues.append("No ViewerPreferences entry; DisplayDocTitle cannot be confirmed.")
        except Exception as e:
            issues.append(f"Could not read ViewerPreferences: {e}")

        if issues:
            return self._fail("; ".join(issues), {"title_found": title or None, "issues": issues})
        return self._pass(f"Document title present: '{title}'", {"title": title})


class PrimaryLanguageCheck(BaseCheck):
    id = "primary_language"
    name = "Primary Language"
    standard = "Matterhorn FC 11-001; PDF/UA 7.1"
    goal = "Allows screen readers to use correct pronunciation."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        lang = None
        try:
            raw = doc.pike.Root.get("/Lang")
            if raw is not None:
                lang = str(raw).strip()
        except Exception:
            pass

        if not lang:
            lang = doc.xmp.get("pdf:Language", "").strip() or doc.xmp.get("dc:language", "").strip()

        if not lang:
            return self._fail("No language declaration found in document catalog (/Lang) or XMP.")

        if not _BCP47_RE.match(lang):
            return self._fail(
                f"Language tag '{lang}' does not appear to be valid BCP47.",
                {"lang": lang},
            )

        return self._pass(f"Primary language declared: '{lang}'", {"lang": lang})


class PdfUaIdentifierCheck(BaseCheck):
    id = "pdf_ua_identifier"
    name = "PDF/UA Identifier"
    standard = "Matterhorn FC 06-002; ISO 14289-1"
    goal = "Validates technical accessibility format."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        part = doc.xmp.get("pdfuaid:part", "").strip()
        if not part:
            return self._fail(
                "XMP metadata does not contain pdfuaid:part. Document does not declare PDF/UA conformance."
            )
        if part not in ("1", "2"):
            return self._warning(
                f"pdfuaid:part value '{part}' is unexpected (expected 1 or 2).",
                {"pdfuaid_part": part},
            )
        return self._pass(f"PDF/UA-{part} identifier present.", {"pdfuaid_part": part})


class SecurityPermissionsCheck(BaseCheck):
    id = "security_permissions"
    name = "Security Permissions"
    standard = "Matterhorn Checkpoint 26; BehiG"
    goal = "Prevents locking out assistive technology."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        if not doc.pike.is_encrypted:
            return self._pass("Document is not encrypted; no accessibility permission restrictions.")

        try:
            allowed = doc.pike.allow_accessibility
        except Exception as e:
            return self._error(f"Could not read encryption permissions: {e}")

        if allowed:
            return self._pass("Document is encrypted but allows content extraction for accessibility.")
        return self._fail(
            "Document encryption disables content copying for accessibility (screen readers may be blocked)."
        )
