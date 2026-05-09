from __future__ import annotations
from typing import Any
import pikepdf
import fitz


class PDFDocument:
    def __init__(self, path: str):
        self.path = path
        self.pike: pikepdf.Pdf = pikepdf.open(path)
        self.fitz_doc: fitz.Document = fitz.open(path)
        self.pdf_version: str = self._read_version()
        self.xmp: dict[str, Any] = self._parse_xmp()

    def _read_version(self) -> str:
        try:
            fmt = self.fitz_doc.metadata.get("format", "")
            if fmt.startswith("PDF "):
                return fmt[4:]
            return fmt or "unknown"
        except Exception:
            return "unknown"

    def _parse_xmp(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        try:
            with self.pike.open_metadata() as meta:
                for key in ("dc:title", "pdf:Language", "pdfuaid:part", "dc:language"):
                    try:
                        val = meta.get(key)
                        if val is not None:
                            result[key] = str(val)
                    except Exception:
                        pass
        except Exception:
            pass
        return result

    def get_struct_tree_root(self):
        try:
            return self.pike.Root.get("/StructTreeRoot")
        except Exception:
            return None

    def render_page_as_png(self, page_index: int, dpi: int = 150) -> bytes:
        page = self.fitz_doc[page_index]
        mat = fitz.Matrix(dpi / 72, dpi / 72)
        pix = page.get_pixmap(matrix=mat)
        return pix.tobytes("png")

    def close(self) -> None:
        try:
            self.fitz_doc.close()
        except Exception:
            pass
        try:
            self.pike.close()
        except Exception:
            pass

    def __enter__(self) -> "PDFDocument":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    @classmethod
    def open(cls, path: str) -> "PDFDocument":
        return cls(path)
