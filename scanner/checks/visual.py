from __future__ import annotations
import io
import struct
import pikepdf
import fitz
from PIL import Image, ImageStat
from scanner.checks.base import BaseCheck
from scanner.models import CheckResult


# ---------------------------------------------------------------------------
# Color math helpers
# ---------------------------------------------------------------------------

def _linearize(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _relative_luminance(r: float, g: float, b: float) -> float:
    return 0.2126 * _linearize(r) + 0.7152 * _linearize(g) + 0.0722 * _linearize(b)


def _contrast_ratio(l1: float, l2: float) -> float:
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _gray_to_rgb(g: float) -> tuple[float, float, float]:
    return g, g, g


def _cmyk_to_rgb(c: float, m: float, y: float, k: float) -> tuple[float, float, float]:
    r = (1 - c) * (1 - k)
    g = (1 - m) * (1 - k)
    b = (1 - y) * (1 - k)
    return r, g, b


# ---------------------------------------------------------------------------
# Check 13: Color Contrast
# ---------------------------------------------------------------------------

class ColorContrastCheck(BaseCheck):
    id = "color_contrast"
    name = "Color Contrast"
    standard = "WCAG 1.4.3; EN 301 549 10.1.4"
    goal = "Ensures readability for users with low vision or color blindness."
    testing_type = "M"

    MIN_RATIO_NORMAL = 4.5
    MIN_RATIO_LARGE = 3.0
    LARGE_TEXT_PT = 18.0
    LARGE_TEXT_BOLD_PT = 14.0

    def run(self, doc) -> CheckResult:
        violations: list[dict] = []
        pages_assessed = 0
        used_fallback = False

        for page_index in range(min(5, len(doc.fitz_doc))):
            fitz_page = doc.fitz_doc[page_index]
            try:
                spans = self._extract_spans_with_colors(fitz_page)
                pages_assessed += 1
            except Exception:
                spans = []

            if not spans:
                try:
                    spans = self._fallback_render_sample(fitz_page)
                    used_fallback = True
                    pages_assessed += 1
                except Exception:
                    continue

            for span in spans:
                fg, bg, font_size, bold, bbox = span
                is_large = (
                    font_size >= self.LARGE_TEXT_PT
                    or (bold and font_size >= self.LARGE_TEXT_BOLD_PT)
                )
                threshold = self.MIN_RATIO_LARGE if is_large else self.MIN_RATIO_NORMAL
                l_fg = _relative_luminance(*fg)
                l_bg = _relative_luminance(*bg)
                ratio = _contrast_ratio(l_fg, l_bg)
                if ratio < threshold:
                    viol: dict = {
                        "page": page_index + 1,
                        "font_size": round(font_size, 1),
                        "contrast_ratio": round(ratio, 2),
                        "required": threshold,
                        "fg_rgb": [round(x, 3) for x in fg],
                        "bg_rgb": [round(x, 3) for x in bg],
                    }
                    if bbox:
                        viol["rect"] = [round(v, 1) for v in bbox]
                    violations.append(viol)

        if pages_assessed == 0:
            return self._warning(
                "Color contrast could not be assessed (no color data found).",
                {"limitation": "ICC-based or undefined color spaces"},
            )

        suffix = " (rendered fallback used)" if used_fallback else ""
        if violations:
            locations = [
                {
                    "page": v["page"],
                    "rect": v["rect"],
                    "message": f"Contrast {v['contrast_ratio']}:1 (need {v['required']}:1)",
                }
                for v in violations[:20]
                if v.get("rect")
            ]
            return self._fail(
                f"{len(violations)} text span(s) fail contrast requirements{suffix}.",
                {"violations": violations[:20], "pages_assessed": pages_assessed,
                 "locations": locations},
            )
        return self._pass(
            f"Color contrast passes on {pages_assessed} sampled page(s){suffix}.",
            {"pages_assessed": pages_assessed},
        )

    def _extract_spans_with_colors(self, page: fitz.Page) -> list[tuple]:
        spans = []
        text_dict = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
        for block in text_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    color_int = span.get("color", 0)
                    r = ((color_int >> 16) & 0xFF) / 255.0
                    g = ((color_int >> 8) & 0xFF) / 255.0
                    b = (color_int & 0xFF) / 255.0
                    font_size = span.get("size", 12.0)
                    flags = span.get("flags", 0)
                    bold = bool(flags & 2**4)
                    bg = (1.0, 1.0, 1.0)
                    bbox = span.get("bbox")  # PDF points, top-left origin
                    spans.append(((r, g, b), bg, font_size, bold, bbox))
        return spans

    def _fallback_render_sample(self, page: fitz.Page) -> list[tuple]:
        spans = []
        mat = fitz.Matrix(1.5, 1.5)
        pix = page.get_pixmap(matrix=mat)
        img_bytes = pix.tobytes("png")
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        scale = 1.5

        text_dict = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
        for block in text_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    bbox = span.get("bbox")
                    if not bbox:
                        continue
                    x0, y0, x1, y1 = [v * scale for v in bbox]
                    x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
                    w, h = img.size
                    x0, y0 = max(0, x0), max(0, y0)
                    x1, y1 = min(w, x1), min(h, y1)
                    if x1 <= x0 or y1 <= y0:
                        continue

                    crop = img.crop((x0, y0, x1, y1))
                    stat = ImageStat.Stat(crop)
                    mean = stat.mean
                    if len(mean) < 3:
                        continue
                    fg = tuple(c / 255.0 for c in mean[:3])

                    pad = 4
                    bg_x0, bg_y0 = max(0, x0 - pad), max(0, y0 - pad)
                    bg_x1, bg_y1 = min(w, x1 + pad), min(h, y1 + pad)
                    bg_crop = img.crop((bg_x0, bg_y0, bg_x1, bg_y1))
                    bg_stat = ImageStat.Stat(bg_crop)
                    bg_mean = bg_stat.mean
                    bg = tuple(c / 255.0 for c in bg_mean[:3])

                    font_size = span.get("size", 12.0)
                    flags = span.get("flags", 0)
                    bold = bool(flags & 2**4)
                    spans.append((fg, bg, font_size, bold, span.get("bbox")))
        return spans


# ---------------------------------------------------------------------------
# Check 18: Reflow Support
# ---------------------------------------------------------------------------

class ReflowSupportCheck(BaseCheck):
    id = "reflow_support"
    name = "Reflow Support"
    standard = "EN 301 549 10.1.4.10; WCAG 1.4.10"
    goal = "Supports mobile reading and extreme zoom."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        struct_root = doc.get_struct_tree_root()
        if struct_root is None:
            return self._fail(
                "Document is not tagged; reflow is not supported without a structure tree."
            )

        notes = []
        try:
            layout = str(doc.pike.Root.get("/PageLayout", "")).lstrip("/")
            if layout in ("SinglePage", "TwoColumnLeft", "TwoColumnRight", "TwoPageLeft", "TwoPageRight"):
                notes.append(f"PageLayout is '{layout}' which may constrain reflow.")
        except Exception:
            pass

        try:
            for page in doc.pike.pages[:3]:
                user_unit = page.get("/UserUnit")
                if user_unit is not None and float(user_unit) > 1:
                    notes.append(f"UserUnit > 1 detected ({user_unit}); may indicate fixed-scale content.")
                    break
        except Exception:
            pass

        if notes:
            return self._warning(
                "Document is tagged but has fixed-layout indicators. " + " ".join(notes)
            )
        return self._pass("Document is tagged and has no fixed-layout indicators; reflow is supported.")


# ---------------------------------------------------------------------------
# Check 22: Target Size
# ---------------------------------------------------------------------------

class TargetSizeCheck(BaseCheck):
    id = "target_size"
    name = "Target Size"
    standard = "WCAG 2.2 (2.5.8)"
    goal = "Prevents accidental clicks for users with motor impairments."
    testing_type = "M"

    MIN_SIZE_POINTS = 18.0  # 24 CSS px * (72/96)

    def run(self, doc) -> CheckResult:
        violations: list[dict] = []
        total = 0

        for page_index in range(len(doc.fitz_doc)):
            page = doc.fitz_doc[page_index]
            for annot in page.annots():
                atype = annot.type[0]
                if atype not in (fitz.PDF_ANNOT_WIDGET, fitz.PDF_ANNOT_LINK):
                    continue
                total += 1
                r = annot.rect
                w, h = r.width, r.height
                if w < self.MIN_SIZE_POINTS or h < self.MIN_SIZE_POINTS:
                    violations.append({
                        "page": page_index + 1,
                        "type": annot.type[1],
                        "width_pt": round(w, 1),
                        "height_pt": round(h, 1),
                        "min_required_pt": self.MIN_SIZE_POINTS,
                        "rect": [round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)],
                    })

        if total == 0:
            return self._warning(
                "No interactive annotations (widgets/links) found to assess target size."
            )
        if violations:
            locations = [
                {
                    "page": v["page"],
                    "rect": v["rect"],
                    "message": f"Too small: {v['width_pt']}×{v['height_pt']} pt (min 18×18)",
                }
                for v in violations
            ]
            return self._fail(
                f"{len(violations)} of {total} interactive element(s) are smaller than "
                "18×18 pt (24×24 CSS px).",
                {"violations": violations, "locations": locations},
            )
        return self._pass(
            f"All {total} interactive element(s) meet the minimum target size of 18×18 PDF points."
        )
