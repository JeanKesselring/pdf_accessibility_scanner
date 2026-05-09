from __future__ import annotations
import pikepdf
from scanner.checks.base import BaseCheck
from scanner.models import CheckResult

STANDARD_14 = {
    "Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique",
    "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique",
    "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic",
    "Symbol", "ZapfDingbats",
}


def _is_subsetted(base_name: str) -> bool:
    return len(base_name) > 7 and base_name[6] == "+" and base_name[:6].isalpha()


def _collect_fonts(pike_pdf: pikepdf.Pdf) -> list[pikepdf.Object]:
    seen = set()
    fonts = []
    for page in pike_pdf.pages:
        try:
            res = page.get("/Resources")
            if res is None:
                continue
            font_dict = res.get("/Font")
            if font_dict is None:
                continue
            for name in font_dict.keys():
                font_obj = font_dict[name]
                try:
                    font_obj = font_obj.get_object()
                except Exception:
                    pass
                obj_id = id(font_obj)
                if obj_id not in seen:
                    seen.add(obj_id)
                    fonts.append(font_obj)
        except Exception:
            continue
    return fonts


def _base_name(font_obj: pikepdf.Object) -> str:
    try:
        raw = str(font_obj.get("/BaseFont", ""))
        return raw.lstrip("/")
    except Exception:
        return ""


class UnicodeMappingCheck(BaseCheck):
    id = "unicode_mapping"
    name = "Unicode Mapping"
    standard = "Matterhorn Checkpoint 10; ISO 14289-1"
    goal = "Prevents garbled text when read by assistive software."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        missing: list[str] = []
        warned: list[str] = []

        for font_obj in _collect_fonts(doc.pike):
            name = _base_name(font_obj)
            subtype = str(font_obj.get("/Subtype", "")).lstrip("/")

            base = name[7:] if _is_subsetted(name) else name
            if base in STANDARD_14 and not _is_subsetted(name):
                continue
            if base in ("Symbol", "ZapfDingbats"):
                continue

            if subtype == "Type0":
                has_to_unicode = font_obj.get("/ToUnicode") is not None
                try:
                    desc_fonts = font_obj["/DescendantFonts"]
                    cid_font = desc_fonts[0].get_object()
                    has_to_unicode = has_to_unicode or cid_font.get("/ToUnicode") is not None
                except Exception:
                    pass
            else:
                has_to_unicode = font_obj.get("/ToUnicode") is not None

            if not has_to_unicode:
                missing.append(name or f"<unnamed {subtype}>")

        repl_pages, repl_locations = self._check_replacement_chars(doc)
        if repl_pages:
            warned.extend(repl_pages)

        if missing:
            return self._fail(
                f"{len(missing)} font(s) missing ToUnicode map.",
                {"fonts_missing_to_unicode": missing, "replacement_char_pages": warned,
                 "locations": repl_locations},
            )
        if warned:
            return self._warning(
                "Unicode replacement characters (U+FFFD) found in extracted text.",
                {"replacement_char_pages": warned, "locations": repl_locations},
            )
        return self._pass("All fonts have ToUnicode maps; no replacement characters found.")

    def _check_replacement_chars(self, doc) -> tuple[list[str], list[dict]]:
        pages: list[str] = []
        locations: list[dict] = []
        seen_pages: set[int] = set()
        for i in range(len(doc.fitz_doc)):
            try:
                raw = doc.fitz_doc[i].get_text("rawdict")
                for block in raw.get("blocks", []):
                    if block.get("type") != 0:
                        continue
                    for line in block.get("lines", []):
                        for span in line.get("spans", []):
                            has_repl = any(ch.get("c") == 65533
                                           for ch in span.get("chars", []))
                            if not has_repl:
                                continue
                            bbox = span.get("bbox")
                            if bbox:
                                locations.append({
                                    "page": i + 1,
                                    "rect": [round(v, 1) for v in bbox],
                                    "message": "Text with missing unicode mapping (U+FFFD)",
                                })
                            if i not in seen_pages:
                                seen_pages.add(i)
                                pages.append(f"page {i + 1}")
            except Exception:
                continue
        return pages, locations


class FontEmbeddingCheck(BaseCheck):
    id = "font_embedding"
    name = "Font Embedding"
    standard = "PDF/UA 7.1; Matterhorn Checkpoint 31"
    goal = "Ensures visual consistency and font availability for magnification."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        not_embedded: list[str] = []

        for font_obj in _collect_fonts(doc.pike):
            name = _base_name(font_obj)
            subtype = str(font_obj.get("/Subtype", "")).lstrip("/")

            base = name[7:] if _is_subsetted(name) else name
            if base in STANDARD_14:
                continue

            embedded = self._is_embedded(font_obj, subtype)
            if not embedded:
                not_embedded.append(name or f"<unnamed {subtype}>")

        if not_embedded:
            return self._fail(
                f"{len(not_embedded)} font(s) not embedded.",
                {"fonts_not_embedded": not_embedded},
            )
        return self._pass("All non-standard fonts are embedded.")

    def _is_embedded(self, font_obj: pikepdf.Object, subtype: str) -> bool:
        try:
            if subtype == "Type0":
                desc_fonts = font_obj.get("/DescendantFonts")
                if desc_fonts is None:
                    return False
                cid_font = desc_fonts[0].get_object()
                return self._has_font_file(cid_font)
            return self._has_font_file(font_obj)
        except Exception:
            return False

    def _has_font_file(self, font_obj: pikepdf.Object) -> bool:
        try:
            fd = font_obj.get("/FontDescriptor")
            if fd is None:
                return False
            fd = fd.get_object()
            return any(fd.get(k) is not None for k in ("/FontFile", "/FontFile2", "/FontFile3"))
        except Exception:
            return False
