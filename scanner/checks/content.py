from __future__ import annotations
import re
import fitz
import pikepdf
from scanner.checks.base import BaseCheck
from scanner.checks.structure import walk_struct_tree, node_location, resolve_page_idx
from scanner.models import CheckResult

_VAGUE_LINK_RE = re.compile(
    r"^\s*(click\s+here|here|more|read\s+more|link|this|go|continue|learn\s+more|details?)\s*$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Check 9: Alternative Text (M + H)
# ---------------------------------------------------------------------------

class AlternativeTextCheck(BaseCheck):
    id = "alternative_text"
    name = "Alternative Text"
    standard = "WCAG 1.1.1; Matterhorn FC 13-001"
    goal = "Provides textual descriptions for visual content."
    testing_type = "M+H"

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        struct_root = doc.get_struct_tree_root()

        missing: list[str] = []
        with_alt: list[tuple[str, str, object]] = []  # (tag, alt_text, node)
        missing_nodes: list[tuple[str, object]] = []

        if struct_root is not None:
            def check_alt(tag: str, node):
                if tag not in ("Figure", "Formula", "Image"):
                    return
                alt = node.get("/Alt")
                if alt is None:
                    missing.append(tag)
                    missing_nodes.append((tag, node))
                else:
                    alt_text = str(alt).strip()
                    if not alt_text:
                        missing.append(tag)
                        missing_nodes.append((tag, node))
                    else:
                        with_alt.append((tag, alt_text, node))
            walk_struct_tree(struct_root, check_alt)

        # Collect pages that have images at the pixel level (regardless of tags).
        # This catches images that exist but are completely absent from the struct tree.
        pages_with_images: set[int] = set()
        for i in range(len(doc.fitz_doc)):
            try:
                imgs = [
                    inf for inf in doc.fitz_doc[i].get_image_info(xrefs=True)
                    if inf.get("bbox")
                    and (inf["bbox"][2] - inf["bbox"][0]) >= 10
                    and (inf["bbox"][3] - inf["bbox"][1]) >= 10
                ]
                if imgs:
                    pages_with_images.add(i)
            except Exception:
                pass

        total_tagged = len(missing) + len(with_alt)

        if total_tagged == 0 and not pages_with_images:
            return self._warning("No images found (neither tagged Figure/Image nodes nor pixel-level images).")

        locations = self._resolve_locations(doc, missing_nodes)

        # Detect pages that have actual images but zero Figure/Image struct nodes
        if struct_root is not None:
            tagged_pages: set[int] = set()
            def collect_page(tag: str, node):
                if tag not in ("Figure", "Formula", "Image"):
                    return
                from scanner.checks.structure import _get_node_pg_mcid
                pg, _ = _get_node_pg_mcid(node)
                if pg is None:
                    return
                idx = resolve_page_idx(doc, pg)
                if idx is not None:
                    tagged_pages.add(idx)
            walk_struct_tree(struct_root, collect_page)
            untagged_image_pages = pages_with_images - tagged_pages
        else:
            # No struct tree at all: every page with images is untagged
            untagged_image_pages = pages_with_images

        for page_idx in sorted(untagged_image_pages):
            fitz_page = doc.fitz_doc[page_idx]
            try:
                imgs = [
                    inf for inf in fitz_page.get_image_info(xrefs=True)
                    if inf.get("bbox")
                    and (inf["bbox"][2] - inf["bbox"][0]) >= 10
                    and (inf["bbox"][3] - inf["bbox"][1]) >= 10
                ]
                for inf in imgs:
                    bbox = inf["bbox"]
                    locations.append({
                        "page": page_idx + 1,
                        "rect": [round(v, 1) for v in bbox],
                        "message": "Image on page has no <Figure> tag — alt text cannot be provided",
                    })
                    missing.append("Figure (untagged)")
            except Exception:
                pass

        total = len(missing) + len(with_alt)
        m_status = "fail" if missing else "pass"
        m_msg = (
            f"{len(missing)} of {total} image/figure element(s) are missing alt text."
            if missing else
            f"All {total} image/figure element(s) have alt text."
        )

        if self.agent and with_alt:
            ai_worst = "pass"
            ai_messages: list[str] = []
            for tag, alt_text, node in with_alt[:5]:
                png = self._render_node_image(doc, node)
                prompt = (
                    "TASK: Judge whether this alt text adequately describes the image shown.\n"
                    f"ALT TEXT: \"{alt_text}\"\n"
                    "CRITERIA:\n"
                    "  pass — alt text conveys the essential content a blind user needs "
                    "(main subject, key details, any text visible in the image).\n"
                    "  warning — alt text is present but too vague, generic, or misses "
                    "important details.\n"
                    "  fail — alt text is absent, generic (e.g. 'image', 'figure', 'photo', "
                    "'graphic'), meaningless, or does not match what is shown.\n"
                    'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "one sentence"}'
                )
                if png:
                    resp = self.agent.ask_vision(prompt, png)
                else:
                    resp = self.agent.ask_text(prompt)
                ai_messages.append(f"[{tag}] \"{alt_text[:40]}\" → {resp.message}")
                if resp.status == "fail":
                    ai_worst = "fail"
                elif resp.status == "warning" and ai_worst == "pass":
                    ai_worst = "warning"

            combined = "fail" if "fail" in (m_status, ai_worst) else (
                "warning" if "warning" in (m_status, ai_worst) else "pass"
            )
            return self._result(
                combined,
                f"Machine: {m_msg} | AI: {'; '.join(ai_messages)}",
                {"missing_count": len(missing), "total": total,
                 "missing_tags": missing, "locations": locations},
                ai_assessed=True,
            )

        return self._result(m_status, m_msg,
                            {"missing_count": len(missing), "total": total,
                             "missing_tags": missing, "locations": locations})

    def _resolve_locations(self, doc, missing_nodes: list) -> list[dict]:
        """Resolve each struct node missing alt text to the best available bbox."""
        from scanner.checks.structure import _get_node_pg_mcid
        locations: list[dict] = []

        for tag, node in missing_nodes:
            # First: precise MCID-based location (works when image is inside marked content)
            loc = node_location(doc, node, f"Missing alt text ({tag})")
            if loc:
                locations.append(loc)
                continue

            # Second: find the page, then locate images on it
            pg, _ = _get_node_pg_mcid(node)
            if pg is None:
                continue
            page_idx = resolve_page_idx(doc, pg)
            if page_idx is None:
                continue
            fitz_page = doc.fitz_doc[page_idx]

            try:
                imgs = [
                    inf for inf in fitz_page.get_image_info(xrefs=True)
                    if inf.get("bbox")
                    and (inf["bbox"][2] - inf["bbox"][0]) >= 10
                    and (inf["bbox"][3] - inf["bbox"][1]) >= 10
                ]
                if len(imgs) == 1:
                    # Unambiguous: only one image on this page
                    bbox = imgs[0]["bbox"]
                    locations.append({
                        "page": page_idx + 1,
                        "rect": [round(v, 1) for v in bbox],
                        "message": f"Missing alt text ({tag})",
                    })
                elif imgs:
                    # Multiple images on the page — can't pinpoint which one
                    r = fitz_page.rect
                    locations.append({
                        "page": page_idx + 1,
                        "rect": [0, 0, round(r.width, 1), round(r.height, 1)],
                        "message": f"Missing alt text ({tag}) — image on this page",
                        "level": "page",
                    })
            except Exception:
                pass

        return locations

    def _render_node_image(self, doc, node) -> bytes | None:
        """Render the image associated with a struct node to PNG bytes for vision checking."""
        from scanner.checks.structure import _get_node_pg_mcid
        pg, _ = _get_node_pg_mcid(node)
        if pg is None:
            return None
        page_idx = resolve_page_idx(doc, pg)
        if page_idx is None:
            return None
        fitz_page = doc.fitz_doc[page_idx]

        # Find the image bbox on this page
        clip = None
        try:
            imgs = [
                inf for inf in fitz_page.get_image_info(xrefs=True)
                if inf.get("bbox")
                and (inf["bbox"][2] - inf["bbox"][0]) >= 10
                and (inf["bbox"][3] - inf["bbox"][1]) >= 10
            ]
            if len(imgs) == 1:
                clip = fitz.Rect(imgs[0]["bbox"])
            elif not imgs:
                return None
            # Multiple images: render full page so Gemma has context
        except Exception:
            return None

        try:
            mat = fitz.Matrix(2.0, 2.0)  # 144 dpi — sharp enough for vision
            pix = fitz_page.get_pixmap(matrix=mat, clip=clip)
            return pix.tobytes("png")
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Check 14: Tab Order (M + H)
# ---------------------------------------------------------------------------

class TabOrderCheck(BaseCheck):
    id = "tab_order"
    name = "Tab Order"
    standard = "WCAG 2.4.3; Matterhorn FC 28-001"
    goal = "Crucial for users who navigate exclusively with a keyboard."
    testing_type = "M+H"

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        pages_without_s = []
        for i, page in enumerate(doc.pike.pages):
            try:
                tabs = str(page.get("/Tabs", "")).lstrip("/")
                if tabs != "S":
                    pages_without_s.append(i + 1)
            except Exception:
                pages_without_s.append(i + 1)

        total_pages = len(doc.pike.pages)
        if pages_without_s:
            m_status = "fail"
            m_msg = f"{len(pages_without_s)} of {total_pages} page(s) missing /Tabs=S (structure-based tab order)."
        else:
            m_status = "pass"
            m_msg = f"All {total_pages} page(s) have /Tabs=S."

        # Only highlight pages that actually have interactive widgets — tab order
        # is irrelevant on pages without form fields, so avoid flooding every page.
        locations = []
        for p in pages_without_s:
            try:
                fitz_page = doc.fitz_doc[p - 1]
                if not list(fitz_page.widgets()):
                    continue
                r = fitz_page.rect
                locations.append({
                    "page": p,
                    "rect": [0, 0, round(r.width, 1), round(r.height, 1)],
                    "message": "Page missing structure-based tab order (/Tabs=S)",
                    "level": "page",
                })
            except Exception:
                pass

        if self.agent:
            widgets = []
            for page_index in range(len(doc.fitz_doc)):
                page = doc.fitz_doc[page_index]
                for w in page.widgets() or []:
                    r = w.rect
                    widgets.append({
                        "page": page_index + 1,
                        "name": w.field_name or "",
                        "x": round(r.x0, 1),
                        "y": round(r.y0, 1),
                    })
            if widgets:
                context = str(widgets[:20])
                prompt = (
                    "TASK: Assess whether the form field tab order follows a logical visual sequence.\n"
                    f"CONTEXT: Form fields (page, name, x, y): {context}\n"
                    "CRITERIA: pass=fields are ordered top-to-bottom, left-to-right in a predictable way; "
                    "fail=order is random or jumps around the page; warning=minor issues.\n"
                    'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "brief explanation"}'
                )
                ai = self.agent.ask_text(prompt)
                combined = "fail" if "fail" in (m_status, ai.status) else (
                    "warning" if "warning" in (m_status, ai.status) else "pass"
                )
                return self._result(
                    combined,
                    f"Machine: {m_msg} | AI: {ai.message}",
                    {"pages_without_tabs_s": pages_without_s, "locations": locations},
                    ai_assessed=True,
                )

        return self._result(m_status, m_msg,
                            {"pages_without_tabs_s": pages_without_s, "locations": locations})


# ---------------------------------------------------------------------------
# Check 15: Form Labels (M + H)
# ---------------------------------------------------------------------------

class FormLabelsCheck(BaseCheck):
    id = "form_labels"
    name = "Form Labels"
    standard = "WCAG 3.3.2; Matterhorn FC 11-005"
    goal = "Informs users what input is required in each field."
    testing_type = "M+H"

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        missing: list[dict] = []
        labeled: list[tuple[str, str]] = []

        for page_index in range(len(doc.fitz_doc)):
            page = doc.fitz_doc[page_index]
            for w in page.widgets() or []:
                name = (w.field_name or "").strip()
                tooltip = (w.field_label or "").strip()
                if not name and not tooltip:
                    r = w.rect
                    missing.append({
                        "label": f"page {page_index + 1}: <unnamed field>",
                        "page": page_index + 1,
                        "rect": [round(r.x0, 1), round(r.y0, 1),
                                 round(r.x1, 1), round(r.y1, 1)],
                    })
                else:
                    labeled.append((name, tooltip))

        if not missing and not labeled:
            return self._warning("No form fields found.")

        m_status = "fail" if missing else "pass"
        m_msg = (
            f"{len(missing)} field(s) have no name or tooltip (label)."
            if missing else
            f"All {len(labeled)} field(s) have names or tooltips."
        )
        locations = [
            {"page": m["page"], "rect": m["rect"], "message": "Form field missing label"}
            for m in missing
        ]

        if self.agent and labeled:
            samples = labeled[:10]
            context = "\n".join(f"  name='{n}' tooltip='{t}'" for n, t in samples)
            prompt = (
                "TASK: Assess whether form field labels are descriptive for screen reader users.\n"
                f"CONTEXT:\n{context}\n"
                "CRITERIA: pass=labels clearly describe the required input; "
                "fail=labels are absent, generic, or cryptic; warning=some are marginal.\n"
                'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "brief explanation"}'
            )
            ai = self.agent.ask_text(prompt)
            combined = "fail" if "fail" in (m_status, ai.status) else (
                "warning" if "warning" in (m_status, ai.status) else "pass"
            )
            return self._result(
                combined,
                f"Machine: {m_msg} | AI: {ai.message}",
                {"fields_without_label": [m["label"] for m in missing],
                 "locations": locations},
                ai_assessed=True,
            )

        return self._result(
            m_status, m_msg,
            {"fields_without_label": [m["label"] for m in missing], "locations": locations},
        )


# ---------------------------------------------------------------------------
# Check 16: Descriptive Links (M + H)
# ---------------------------------------------------------------------------

class DescriptiveLinksCheck(BaseCheck):
    id = "descriptive_links"
    name = "Descriptive Links"
    standard = "WCAG 2.4.4; Matterhorn FC 13-002"
    goal = "Provides context for users navigating list of links."
    testing_type = "M+H"

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        vague: list[dict] = []
        good: list[dict] = []

        for page_index in range(len(doc.fitz_doc)):
            page = doc.fitz_doc[page_index]
            links = page.get_links()
            for link in links:
                if link.get("kind") not in (fitz.LINK_URI, fitz.LINK_GOTO):
                    continue
                rect = fitz.Rect(link["from"])
                anchor_text = page.get_textbox(rect).strip()
                if not anchor_text:
                    continue
                entry = {
                    "page": page_index + 1,
                    "text": anchor_text,
                    "uri": link.get("uri", ""),
                    "rect": [round(rect.x0, 1), round(rect.y0, 1),
                             round(rect.x1, 1), round(rect.y1, 1)],
                }
                if _VAGUE_LINK_RE.match(anchor_text):
                    vague.append(entry)
                else:
                    good.append(entry)

        total = len(vague) + len(good)
        if total == 0:
            return self._warning("No hyperlinks found to assess.")

        m_status = "fail" if vague else "pass"
        m_msg = (
            f"{len(vague)} of {total} link(s) use non-descriptive anchor text."
            if vague else
            f"All {total} link(s) have non-generic anchor text."
        )
        locations = [
            {"page": v["page"], "rect": v["rect"], "message": f"Vague link: '{v['text']}'"}
            for v in vague
        ]

        if self.agent and good:
            samples = good[:8]
            context = "\n".join(f"  text='{e['text']}'" for e in samples)
            prompt = (
                "TASK: Assess whether hyperlink anchor texts are descriptive of their destinations.\n"
                f"CONTEXT (sample links):\n{context}\n"
                "CRITERIA: pass=anchor texts are meaningful without surrounding context; "
                "fail=texts are vague or provide no destination information; warning=mixed.\n"
                'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "brief explanation"}'
            )
            ai = self.agent.ask_text(prompt)
            combined = "fail" if "fail" in (m_status, ai.status) else (
                "warning" if "warning" in (m_status, ai.status) else "pass"
            )
            return self._result(
                combined,
                f"Machine: {m_msg} | AI: {ai.message}",
                {"vague_links": vague[:10], "total_links": total, "locations": locations},
                ai_assessed=True,
            )

        return self._result(
            m_status, m_msg,
            {"vague_links": vague[:10], "total_links": total, "locations": locations},
        )


# ---------------------------------------------------------------------------
# Check 17: MathML for STEM (M + H)
# ---------------------------------------------------------------------------

class MathMLCheck(BaseCheck):
    id = "mathml_for_stem"
    name = "MathML for STEM"
    standard = "Matterhorn FC 17-001; PDF/UA-2"
    goal = "Vital for higher-ed STEM accessibility."
    testing_type = "M+H"

    _MATH_SYMBOLS_RE = re.compile(
        r"[∫∑∏√∞±≠≤≥÷×αβγδεζηθιλμνξπρστυφχψωΩΔΣΠ∂∇∈∉⊂⊃∪∩]"
    )

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        struct_root = doc.get_struct_tree_root()

        formula_tags: list[tuple[str, str]] = []
        missing_nodes: list[object] = []
        has_math_symbols = False

        if struct_root is not None:
            def collect(tag: str, node):
                if tag == "Formula":
                    alt = str(node.get("/Alt", "")).strip()
                    formula_tags.append((tag, alt))
                    if not alt:
                        missing_nodes.append(node)
            walk_struct_tree(struct_root, collect)

        if not formula_tags:
            for i in range(min(5, len(doc.fitz_doc))):
                text = doc.fitz_doc[i].get_text()
                if self._MATH_SYMBOLS_RE.search(text):
                    has_math_symbols = True
                    break

        if not formula_tags and not has_math_symbols:
            return self._warning("No Formula tags or math symbols detected; check may not be applicable.")

        if not formula_tags and has_math_symbols:
            m_status, m_msg = "fail", "Math symbols detected in text but no <Formula> structure tags found."
        else:
            missing_alt = [(t, a) for t, a in formula_tags if not a]
            if missing_alt:
                m_status = "fail"
                m_msg = f"{len(missing_alt)} of {len(formula_tags)} Formula tag(s) lack Alt text (MathML/LaTeX)."
            else:
                m_status = "pass"
                m_msg = f"All {len(formula_tags)} Formula tag(s) have Alt text."

        locations = [
            loc for node in missing_nodes
            for loc in [node_location(doc, node, "Formula missing MathML/LaTeX alt text",
                                      fallback_page=True)]
            if loc
        ]

        # When math symbols appear in plain text but no <Formula> tags exist,
        # locate the actual spans so the user can see what needs to be tagged.
        if not formula_tags and has_math_symbols:
            seen: set = set()
            for i in range(min(5, len(doc.fitz_doc))):
                try:
                    for block in doc.fitz_doc[i].get_text("dict", flags=0).get("blocks", []):
                        if block.get("type") != 0:
                            continue
                        for line in block.get("lines", []):
                            for span in line.get("spans", []):
                                if not self._MATH_SYMBOLS_RE.search(span.get("text", "")):
                                    continue
                                bbox = span.get("bbox")
                                if not bbox or len(bbox) < 4:
                                    continue
                                key = (i, round(bbox[0]), round(bbox[1]))
                                if key in seen:
                                    continue
                                seen.add(key)
                                locations.append({
                                    "page": i + 1,
                                    "rect": [round(v, 1) for v in bbox],
                                    "message": "Math content not tagged as <Formula>",
                                })
                except Exception:
                    continue

        if self.agent and formula_tags:
            samples = formula_tags[:5]
            context = "\n".join(f"  alt='{a}'" for _, a in samples if a)
            if context:
                prompt = (
                    "TASK: Assess whether math formula Alt texts are valid MathML or LaTeX descriptions.\n"
                    f"CONTEXT:\n{context}\n"
                    "CRITERIA: pass=Alt texts contain valid MathML or LaTeX notation; "
                    "fail=Alt texts are plain language descriptions or empty; warning=partial.\n"
                    'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "brief explanation"}'
                )
                ai = self.agent.ask_text(prompt)
                combined = "fail" if "fail" in (m_status, ai.status) else (
                    "warning" if "warning" in (m_status, ai.status) else "pass"
                )
                return self._result(
                    combined,
                    f"Machine: {m_msg} | AI: {ai.message}",
                    {"formula_count": len(formula_tags), "locations": locations},
                    ai_assessed=True,
                )

        return self._result(m_status, m_msg,
                            {"formula_count": len(formula_tags), "locations": locations})


# ---------------------------------------------------------------------------
# Check 21: Consistent Help (H — AI vision)
# ---------------------------------------------------------------------------

class ConsistentHelpCheck(BaseCheck):
    id = "consistent_help"
    name = "Consistent Help"
    standard = "WCAG 2.2 (3.2.6)"
    goal = "Reduces cognitive load for students with neurodivergence."
    testing_type = "H"

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        if self.agent is None:
            return self._warning("AI check skipped: no Ollama agent configured.")

        n = len(doc.fitz_doc)
        indices = list({0, n // 2, n - 1}) if n > 2 else list(range(n))
        images = [doc.render_page_as_png(i, dpi=100) for i in indices]

        prompt = (
            "TASK: Assess whether a help mechanism is present and consistently placed across these PDF pages.\n"
            "CONTEXT: These are rendered pages from the same PDF document (first, middle, last pages).\n"
            "CRITERIA: pass=a help link, contact info, or support section is present and in the same "
            "location on each page; warning=help exists but placement is inconsistent; "
            "fail=no help mechanism found where one would be expected (e.g., a form document).\n"
            'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "brief explanation"}'
        )

        statuses = []
        messages = []
        for idx, png in zip(indices, images):
            resp = self.agent.ask_vision(prompt, png)
            statuses.append(resp.status)
            messages.append(f"Page {idx + 1}: {resp.message}")

        worst = "pass"
        for s in statuses:
            if s == "fail":
                worst = "fail"
                break
            if s == "warning":
                worst = "warning"

        return self._result(
            worst,
            " | ".join(messages),
            {"pages_sampled": indices},
            ai_assessed=True,
        )
