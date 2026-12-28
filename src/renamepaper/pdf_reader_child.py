"""Liest PDFs in einem eigenen Prozess (gestartet von pdf_reader.py, eine JSON-Zeile je Auftrag und Antwort).

Hängt oder stürzt MuPDF bei einer defekten PDF ab, trifft das nur diesen Prozess. Die Datei läuft als Skript
ohne das Paket und darf deshalb nichts aus renamepaper importieren.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import sys
from typing import Any

# PyMuPDF bringt onnxruntime mit, das seine Nutzung an Microsoft meldet, sobald es geladen ist. Zum Lesen von Text wird
# es nicht gebraucht. So lässt es sich hier nicht laden, auch nicht von einer neuen Version von PyMuPDF.
sys.modules["onnxruntime"] = None  # type: ignore[assignment]

import pymupdf  # noqa: E402

# Ohne eingebettete Bilder: Sie werden nicht gebraucht, kosten bei Scans aber Sekunden und viel Speicher
_TEXT_DICT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES


class ReadFailure(Exception):
    """Grund, aus dem die PDF nicht lesbar ist: missing, denied, empty, damaged oder password."""


def _open(path: str) -> Any:
    try:
        with open(path, "rb") as handle:
            if not handle.read(1):
                raise ReadFailure("empty")
    except FileNotFoundError as exc:
        raise ReadFailure("missing") from exc
    except PermissionError as exc:
        raise ReadFailure("denied") from exc
    try:
        try:
            doc = pymupdf.open(path)
        except Exception:
            if not path.startswith("\\\\?\\") and path.isprintable():
                raise
            # MuPDF öffnet weder überlange Windows-Pfade zuverlässig noch Namen, die kein gültiges UTF-8 sind
            doc = pymupdf.open(stream=Path(path).read_bytes(), filetype="pdf")
    except Exception as exc:
        raise ReadFailure("damaged") from exc
    if doc.needs_pass:
        doc.close()
        raise ReadFailure("password")
    return doc


def _links(page: Any) -> list[dict[str, Any]]:
    try:
        return [{"uri": str(link["uri"]), "y0": float(link["from"].y0)} for link in page.get_links() if link.get("uri")]
    except Exception:
        return []


def read_front(path: str) -> dict[str, Any]:
    """Metadaten, XMP, die ersten Seiten (bei Büchern und Scans bis zu 10) und der Text der letzten Seite."""
    with _open(path) as doc:
        page_count = len(doc)
        result: dict[str, Any] = {
            "page_count": page_count, "meta": doc.metadata or {}, "xmp": "",
            "texts": [], "dicts": [], "links": [], "last_text": "",
        }
        try:
            result["xmp"] = doc.get_xml_metadata() or ""
        except Exception:
            pass

        def add_pages(start: int, stop: int) -> None:
            for idx in range(start, min(stop, page_count)):
                page = doc[idx]
                result["texts"].append(page.get_text("text") or "")
                result["dicts"].append(page.get_text("dict", flags=_TEXT_DICT_FLAGS) or {})
                result["links"].append(_links(page))

        add_pages(0, 3)
        low_front_text = sum(len(text.strip()) for text in result["texts"][:2]) < 250
        if page_count >= 40 or low_front_text:
            add_pages(3, 10)
        if page_count >= 2:
            result["last_text"] = doc[page_count - 1].get_text("text") or ""
        return result


def read_first_page(path: str) -> dict[str, Any]:
    """Nur Seite 1, für den schnellen Vergleich mit Nachbardateien."""
    with _open(path) as doc:
        page_count = len(doc)
        if page_count <= 0:
            return {"page_count": 0, "meta": {}, "texts": [""], "links": [[]]}
        page = doc[0]
        return {
            "page_count": page_count,
            "meta": doc.metadata or {},
            "texts": [page.get_text("text") or ""],
            "links": [_links(page)],
        }


_READERS = {"front": read_front, "first_page": read_first_page}


def handle(request: dict[str, Any]) -> dict[str, Any]:
    try:
        return _READERS[request["what"]](request["path"])
    except ReadFailure as exc:
        return {"error": str(exc)}
    except Exception as exc:
        return {"error": "damaged", "detail": type(exc).__name__}


def main() -> None:
    # MuPDF schreibt Warnungen nach stdout; die Antworten gehen deshalb über eine eigene Kopie der Leitung
    replies = os.fdopen(os.dup(1), "w", encoding="ascii", newline="\n")
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    limit = int(sys.argv[1])
    replies.write("{}\n")  # bereit; das Zeitlimit je Datei soll den Programmstart nicht enthalten
    replies.flush()
    for line in sys.stdin.buffer:
        # Endet die App, während MuPDF hängt, beendet das System diesen Prozess (unter Windows ein Job Object)
        if hasattr(signal, "alarm"):
            signal.alarm(limit)
        reply = json.dumps(handle(json.loads(line)))
        if hasattr(signal, "alarm"):
            signal.alarm(0)
        replies.write(reply + "\n")
        replies.flush()


if __name__ == "__main__":
    main()
