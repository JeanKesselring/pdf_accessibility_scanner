from __future__ import annotations
from typing import Callable
import pikepdf
from scanner.checks.base import BaseCheck
from scanner.models import CheckResult


# ---------------------------------------------------------------------------
# Shared structure-tree walker
# ---------------------------------------------------------------------------

def walk_struct_tree(node: pikepdf.Object, visitor: Callable[[str, pikepdf.Object], None]) -> None:
    try:
        node = node.get_object()
    except Exception:
        return
    if not isinstance(node, pikepdf.Dictionary):
        return

    tag = str(node.get("/S", "")).lstrip("/")
    visitor(tag, node)

    kids = node.get("/K")
    if kids is None:
        return
    try:
        kids = kids.get_object()
    except Exception:
        return

    if isinstance(kids, pikepdf.Array):
        for kid in kids:
            try:
                kid = kid.get_object()
            except Exception:
                continue
            if isinstance(kid, pikepdf.Dictionary):
                walk_struct_tree(kid, visitor)
    elif isinstance(kids, pikepdf.Dictionary):
        walk_struct_tree(kids, visitor)


def _collect_tags(root) -> list[tuple[str, pikepdf.Object]]:
    tags: list[tuple[str, pikepdf.Object]] = []
    walk_struct_tree(root, lambda t, n: tags.append((t, n)))
    return tags


# ---------------------------------------------------------------------------
# Shared location-resolution utilities (used by multiple checks)
# ---------------------------------------------------------------------------

def _get_node_pg_mcid(node):
    """Return (page_ref, first_mcid) from a struct tree node or its /K children."""
    pg = node.get("/Pg")
    mcid = None
    k = node.get("/K")
    if k is not None:
        try:
            k_obj = k.get_object()
            if isinstance(k_obj, pikepdf.Integer):
                mcid = int(k_obj)
            elif isinstance(k_obj, pikepdf.Dictionary):
                if pg is None:
                    pg = k_obj.get("/Pg")
                m = k_obj.get("/MCID")
                if m is not None:
                    try:
                        mcid = int(m)
                    except Exception:
                        pass
            elif isinstance(k_obj, pikepdf.Array):
                for item in k_obj:
                    try:
                        item_obj = item.get_object()
                        if isinstance(item_obj, pikepdf.Integer) and mcid is None:
                            mcid = int(item_obj)
                        elif isinstance(item_obj, pikepdf.Dictionary):
                            if pg is None:
                                pg = item_obj.get("/Pg")
                            m = item_obj.get("/MCID")
                            if m is not None and mcid is None:
                                try:
                                    mcid = int(m)
                                except Exception:
                                    pass
                    except Exception:
                        continue
        except Exception:
            pass
    return pg, mcid


def resolve_page_idx(doc, page_ref):
    """Convert a pikepdf page reference to a 0-based page index."""
    if page_ref is None:
        return None
    try:
        target = page_ref.objgen
        for i in range(len(doc.pike.pages)):
            if doc.pike.pages[i].objgen == target:
                return i
    except Exception:
        pass
    return None


def find_mcid_bbox(fitz_page, mcid: int):
    """Return the combined bbox of all text spans with the given MCID, or None."""
    result = None
    try:
        for block in fitz_page.get_text("rawdict", flags=0).get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if span.get("mcid") != mcid:
                        continue
                    bbox = span.get("bbox")
                    if not bbox:
                        continue
                    if result is None:
                        result = [bbox[0], bbox[1], bbox[2], bbox[3]]
                    else:
                        result[0] = min(result[0], bbox[0])
                        result[1] = min(result[1], bbox[1])
                        result[2] = max(result[2], bbox[2])
                        result[3] = max(result[3], bbox[3])
    except Exception:
        pass
    return result


def node_location(doc, node, message: str, fallback_page: bool = False):
    """Resolve a struct tree node to a {page, rect, message} location dict, or None."""
    pg, mcid = _get_node_pg_mcid(node)
    if pg is None:
        return None
    page_idx = resolve_page_idx(doc, pg)
    if page_idx is None:
        return None
    fitz_page = doc.fitz_doc[page_idx]

    if mcid is not None:
        bbox = find_mcid_bbox(fitz_page, mcid)
        if bbox:
            return {"page": page_idx + 1, "rect": [round(v, 1) for v in bbox], "message": message}

    if fallback_page:
        r = fitz_page.rect
        return {"page": page_idx + 1,
                "rect": [0, 0, round(r.width, 1), round(r.height, 1)],
                "message": message,
                "level": "page"}
    return None


# ---------------------------------------------------------------------------
# Check 4: Tag Tree Presence
# ---------------------------------------------------------------------------

class TagTreePresenceCheck(BaseCheck):
    id = "tag_tree_presence"
    name = "Tag Tree Presence"
    standard = "Matterhorn FC 01-005; PDF/UA 7.1"
    goal = "Essential backbone for assistive technology interaction."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        try:
            mark_info = doc.pike.Root.get("/MarkInfo")
            marked = bool(mark_info.get("/Marked")) if mark_info else False
        except Exception:
            marked = False

        struct_root = doc.get_struct_tree_root()

        if struct_root is None:
            return self._fail("No StructTreeRoot found; document is not tagged.")
        if not marked:
            return self._warning(
                "StructTreeRoot exists but MarkInfo/Marked is not set to true.",
                {"struct_tree_root_present": True, "marked": False},
            )

        tags = _collect_tags(struct_root)
        if len(tags) <= 1:
            return self._warning(
                "StructTreeRoot is present but appears empty.",
                {"tag_count": len(tags)},
            )

        return self._pass(
            f"Document is tagged with {len(tags)} structural elements.",
            {"tag_count": len(tags), "marked": True},
        )


# ---------------------------------------------------------------------------
# Check 5: Artifact Marking (H — AI vision)
# ---------------------------------------------------------------------------

class ArtifactMarkingCheck(BaseCheck):
    id = "artifact_marking"
    name = "Artifact Marking"
    standard = "Matterhorn FC 01-001; PDF/UA 7.1"
    goal = "Prevents screen readers from announcing redundant visual noise."
    testing_type = "H"

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        if self.agent is None:
            return self._warning("AI check skipped: no Ollama agent configured.")

        pages_to_check = min(3, len(doc.fitz_doc))
        worst_status = "pass"
        messages = []

        for i in range(pages_to_check):
            png = doc.render_page_as_png(i, dpi=120)
            prompt = (
                "TASK: Assess whether decorative PDF elements are properly marked as Artifacts.\n"
                "CONTEXT: This is a rendered page from a PDF document.\n"
                "CRITERIA: pass=decorative elements (lines, borders, backgrounds, page numbers, headers/footers) "
                "appear to be visually distinct decorations that a screen reader should skip; "
                "fail=no artifact marking is visible and decorative noise is present; "
                "warning=unclear or mixed.\n"
                'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "brief explanation"}'
            )
            resp = self.agent.ask_vision(prompt, png)
            messages.append(f"Page {i + 1}: {resp.message}")
            if resp.status == "fail" or (resp.status == "warning" and worst_status == "pass"):
                worst_status = resp.status

        return self._result(
            worst_status,
            " | ".join(messages),
            {"pages_checked": pages_to_check},
            ai_assessed=True,
        )


# ---------------------------------------------------------------------------
# Check 6: Heading Hierarchy
# ---------------------------------------------------------------------------

class HeadingHierarchyCheck(BaseCheck):
    id = "heading_hierarchy"
    name = "Heading Hierarchy"
    standard = "WCAG 1.3.1; Matterhorn FC 14-003"
    goal = "Allows users to skim and navigate via structure."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        struct_root = doc.get_struct_tree_root()
        if struct_root is None:
            return self._warning("No structure tree; heading hierarchy cannot be assessed.")

        headings: list[tuple[str, int, object]] = []

        def collect(tag: str, node):
            if tag == "H":
                headings.append(("H", 1, node))
            elif tag in ("H1", "H2", "H3", "H4", "H5", "H6"):
                headings.append((tag, int(tag[1]), node))

        walk_struct_tree(struct_root, collect)

        if not headings:
            return self._warning("No heading tags (H, H1-H6) found in structure tree.")

        violations = []
        locations = []
        current_level = 0

        for tag, level, node in headings:
            msg = None
            if current_level == 0:
                if level > 1:
                    violations.append(f"First heading is {tag} (should be H1).")
                    msg = f"First heading is {tag} — expected H1"
            elif level > current_level + 1:
                violations.append(f"Heading level skipped: jumped from H{current_level} to {tag}.")
                msg = f"Heading jump: H{current_level} → {tag}"
            if msg:
                loc = node_location(doc, node, msg, fallback_page=True)
                if loc:
                    locations.append(loc)
            current_level = level

        if violations:
            return self._fail(
                f"{len(violations)} heading hierarchy violation(s).",
                {"violations": violations, "heading_count": len(headings), "locations": locations},
            )
        return self._pass(
            f"Heading hierarchy is valid ({len(headings)} headings).",
            {"heading_count": len(headings)},
        )


# ---------------------------------------------------------------------------
# Check 7: List Structure
# ---------------------------------------------------------------------------

class ListStructureCheck(BaseCheck):
    id = "list_structure"
    name = "List Structure"
    standard = "Matterhorn Checkpoint 16; PDF21"
    goal = "Ensures screen readers identify and count list items correctly."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        struct_root = doc.get_struct_tree_root()
        if struct_root is None:
            return self._warning("No structure tree; list structure cannot be assessed.")

        violations: list[str] = []
        violated_nodes: list[object] = []
        list_count = 0

        def check_list(tag: str, node):
            nonlocal list_count
            if tag != "L":
                return
            list_count += 1
            prev = len(violations)
            kids = node.get("/K")
            if kids is None:
                violations.append(f"List #{list_count} has no children.")
                violated_nodes.append(node)
                return
            try:
                kids = kids.get_object()
            except Exception:
                return

            items = kids if isinstance(kids, pikepdf.Array) else [kids]
            for item in items:
                try:
                    item = item.get_object()
                except Exception:
                    continue
                if not isinstance(item, pikepdf.Dictionary):
                    continue
                item_tag = str(item.get("/S", "")).lstrip("/")
                if item_tag != "LI":
                    violations.append(
                        f"List #{list_count} has a non-LI child: <{item_tag}>."
                    )
                    continue
                li_kids = item.get("/K")
                if li_kids is None:
                    violations.append(f"LI in list #{list_count} has no children.")
                    continue
                try:
                    li_kids = li_kids.get_object()
                except Exception:
                    continue
                li_items = li_kids if isinstance(li_kids, pikepdf.Array) else [li_kids]
                li_tags = set()
                for lic in li_items:
                    try:
                        lic = lic.get_object()
                    except Exception:
                        continue
                    if isinstance(lic, pikepdf.Dictionary):
                        li_tags.add(str(lic.get("/S", "")).lstrip("/"))
                if "LBody" not in li_tags:
                    violations.append(
                        f"LI in list #{list_count} is missing required <LBody> child."
                    )
            if len(violations) > prev:
                violated_nodes.append(node)

        walk_struct_tree(struct_root, check_list)

        if list_count == 0:
            return self._warning("No <L> list tags found in structure tree.")
        if violations:
            locations = [
                loc for node in violated_nodes
                for loc in [node_location(doc, node, "List structure violation (missing LI/LBody)",
                                          fallback_page=True)]
                if loc
            ]
            return self._fail(
                f"{len(violations)} list structure violation(s) across {list_count} list(s).",
                {"violations": violations, "list_count": list_count, "locations": locations},
            )
        return self._pass(
            f"All {list_count} list(s) have correct L→LI→LBody structure."
        )


# ---------------------------------------------------------------------------
# Check 8: Table Markup (M + H)
# ---------------------------------------------------------------------------

class TableMarkupCheck(BaseCheck):
    id = "table_markup"
    name = "Table Markup"
    standard = "WCAG 1.3.1; Matterhorn FC 15-001"
    goal = "Makes data tables understandable for blind users."
    testing_type = "M+H"

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        struct_root = doc.get_struct_tree_root()
        if struct_root is None:
            return self._warning("No structure tree; table markup cannot be assessed.")

        table_count = 0
        violations: list[str] = []
        table_summaries: list[str] = []
        violated_nodes: list[object] = []

        def check_table(tag: str, node):
            nonlocal table_count
            if tag != "Table":
                return
            table_count += 1
            th_tags = []
            all_tags = []

            def collect_inner(t: str, n):
                all_tags.append(t)
                if t == "TH":
                    scope = str(n.get("/A", pikepdf.Dictionary()).get("/Scope", "")).lstrip("/")
                    th_tags.append(scope or "<no scope>")

            walk_struct_tree(node, collect_inner)

            has_violation = False
            if not th_tags:
                violations.append(f"Table #{table_count} has no <TH> header cells.")
                has_violation = True
            else:
                missing_scope = [s for s in th_tags if not s or s == "<no scope>"]
                if missing_scope:
                    violations.append(
                        f"Table #{table_count}: {len(missing_scope)} TH cell(s) missing Scope attribute."
                    )
                    has_violation = True
            if has_violation:
                violated_nodes.append(node)
            table_summaries.append(f"Table #{table_count}: tags={all_tags[:20]}, TH scopes={th_tags}")

        walk_struct_tree(struct_root, check_table)

        locations = []
        for vnode in violated_nodes:
            loc = node_location(doc, vnode, "Table missing proper header markup", fallback_page=True)
            if loc:
                locations.append(loc)

        if table_count == 0:
            m_status, m_msg = "warning", "No <Table> tags found in structure tree."
        elif violations:
            m_status, m_msg = "fail", f"{len(violations)} table markup issue(s)."
        else:
            m_status, m_msg = "pass", f"All {table_count} table(s) have TH cells with Scope."

        if self.agent and table_summaries:
            context = "\n".join(table_summaries[:5])
            prompt = (
                "TASK: Assess PDF table markup quality for screen reader accessibility.\n"
                f"CONTEXT:\n{context}\n"
                "CRITERIA: pass=tables have proper header/data relationships; "
                "fail=headers missing or ambiguous; warning=partial or unclear.\n"
                'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "brief explanation"}'
            )
            ai = self.agent.ask_text(prompt)
            combined_status = "fail" if "fail" in (m_status, ai.status) else (
                "warning" if "warning" in (m_status, ai.status) else "pass"
            )
            return self._result(
                combined_status,
                f"Machine: {m_msg} | AI: {ai.message}",
                {"machine_violations": violations, "table_count": table_count,
                 "locations": locations},
                ai_assessed=True,
            )

        return self._result(m_status, m_msg,
                            {"violations": violations, "table_count": table_count,
                             "locations": locations})


# ---------------------------------------------------------------------------
# Check 12: Logical Reading Order (H — AI vision)
# ---------------------------------------------------------------------------

class LogicalReadingOrderCheck(BaseCheck):
    id = "logical_reading_order"
    name = "Logical Reading Order"
    standard = "WCAG 1.3.2; Matterhorn FC 09-001"
    goal = "Prevents content from being read out of order."
    testing_type = "H"

    def __init__(self, agent=None):
        self.agent = agent

    def run(self, doc) -> CheckResult:
        if self.agent is None:
            return self._warning("AI check skipped: no Ollama agent configured.")

        pages_to_check = min(3, len(doc.fitz_doc))
        worst_status = "pass"
        messages = []

        for i in range(pages_to_check):
            png = doc.render_page_as_png(i, dpi=120)
            prompt = (
                "TASK: Assess whether the visual reading order of this PDF page is logical.\n"
                "CONTEXT: This is a rendered PDF page.\n"
                "CRITERIA: pass=content flows naturally top-to-bottom, left-to-right, "
                "with multi-column and sidebars handled clearly; "
                "fail=content appears to be in an order that would confuse a screen reader "
                "(e.g. columns interleaved, footnotes before body, captions misplaced); "
                "warning=minor concerns.\n"
                'OUTPUT FORMAT: {"status": "pass|fail|warning", "confidence": 0.0-1.0, "message": "brief explanation"}'
            )
            resp = self.agent.ask_vision(prompt, png)
            messages.append(f"Page {i + 1}: {resp.message}")
            if resp.status == "fail" or (resp.status == "warning" and worst_status == "pass"):
                worst_status = resp.status

        return self._result(
            worst_status,
            " | ".join(messages),
            {"pages_checked": pages_to_check},
            ai_assessed=True,
        )


# ---------------------------------------------------------------------------
# Check 20: Namespaces (PDF 2.0)
# ---------------------------------------------------------------------------

class NamespacesCheck(BaseCheck):
    id = "namespaces"
    name = "Namespaces"
    standard = "ISO 14289-2 (PDF/UA-2)"
    goal = "Future-proofing for multi-format semantic integration."
    testing_type = "M"

    def run(self, doc) -> CheckResult:
        version = doc.pdf_version
        try:
            major, minor = version.split(".")
            is_pdf2 = int(major) >= 2
        except Exception:
            is_pdf2 = False

        if not is_pdf2:
            return self._warning(
                f"PDF version {version} is below 2.0; Namespaces are a PDF 2.0 / PDF/UA-2 concept.",
                {"pdf_version": version},
            )

        struct_root = doc.get_struct_tree_root()
        if struct_root is None:
            return self._fail("No StructTreeRoot; Namespaces cannot be declared.")

        try:
            ns = struct_root.get("/Namespaces")
        except Exception:
            ns = None

        if ns is None:
            return self._fail(
                "PDF 2.0 document lacks /Namespaces array in StructTreeRoot.",
                {"pdf_version": version},
            )
        return self._pass(
            f"Namespaces array present in StructTreeRoot (PDF {version}).",
            {"pdf_version": version},
        )


# ---------------------------------------------------------------------------
# Check 23: Semantic Tags
# ---------------------------------------------------------------------------

class SemanticTagsCheck(BaseCheck):
    id = "semantic_tags"
    name = "Semantic Tags (New)"
    standard = "PDF/UA-2; ISO 32000-2"
    goal = "Improves structural clarity for complex academic papers."
    testing_type = "M"

    MODERN_TAGS = {"Aside", "DocumentFragment", "FENote"}

    def run(self, doc) -> CheckResult:
        struct_root = doc.get_struct_tree_root()
        if struct_root is None:
            return self._warning("No structure tree; semantic tags cannot be assessed.")

        all_tags: set[str] = set()
        walk_struct_tree(struct_root, lambda t, n: all_tags.add(t))

        found = self.MODERN_TAGS & all_tags

        has_note_heuristic = bool({"Note", "Footnote"} & all_tags)

        if found:
            return self._pass(
                f"Modern semantic tags in use: {sorted(found)}.",
                {"modern_tags_found": sorted(found)},
            )
        if has_note_heuristic:
            return self._warning(
                "Footnote-like tags found (<Note>/<Footnote>) but no <FENote> (PDF/UA-2 tag). "
                "Consider upgrading to PDF/UA-2 semantic tags.",
                {"tags_found": sorted(all_tags & {"Note", "Footnote"})},
            )
        return self._warning(
            "No modern PDF/UA-2 semantic tags (Aside, DocumentFragment, FENote) detected. "
            "This is only required for PDF/UA-2 documents.",
            {"all_tags_sample": sorted(all_tags)[:30]},
        )
