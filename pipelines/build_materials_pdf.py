#!/usr/bin/env python3
"""
Rebuild survey_materials_main_study_90.pdf from the set manifests.

The PDF is the archival record of what raters were shown. It was originally
split out of survey_materials.pdf by page extraction, with no script, so when
item 75's text changed the PDF silently went stale. This rebuilds it from
survey_data/main_set{1..6}.json, which is the same source the app serves, so
the two cannot drift again.

Run:  python3 pipelines/build_materials_pdf.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

ROOT = Path(__file__).resolve().parent.parent
SURVEY_DATA = ROOT / "pipelines" / "survey_data"
OUT = ROOT / "survey_materials_main_study_90.pdf"
N_SETS = 6
N_ITEMS = 90


def collect() -> dict[int, str]:
    """item number -> problem text, gathered across all six sets."""
    items: dict[int, str] = {}
    for i in range(1, N_SETS + 1):
        data = json.loads((SURVEY_DATA / f"main_set{i}.json").read_text(encoding="utf-8"))
        for p in data["problems"]:
            n = int(p["item_id"].split("_")[1])
            if n in items:
                sys.exit(f"item {n} appears in more than one set")
            items[n] = p["text"]
    missing = sorted(set(range(1, N_ITEMS + 1)) - set(items))
    if missing:
        sys.exit(f"missing items: {missing}")
    return items


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def main() -> None:
    items = collect()

    doc = SimpleDocTemplate(
        str(OUT), pagesize=LETTER,
        leftMargin=0.9 * inch, rightMargin=0.9 * inch,
        topMargin=0.9 * inch, bottomMargin=0.9 * inch,
        title="Main Study Problems", author="",
    )
    title = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=14,
                           leading=18, spaceAfter=14, alignment=TA_LEFT)
    body = ParagraphStyle("body", fontName="Helvetica", fontSize=10,
                          leading=13.5, spaceAfter=9, alignment=TA_LEFT)
    cont = ParagraphStyle("cont", parent=body, leftIndent=18, spaceAfter=9)

    flow = [Paragraph("Main Study Problems", title)]
    for n in range(1, N_ITEMS + 1):
        paras = [p.strip() for p in re.split(r"\n\s*\n", items[n]) if p.strip()]
        for j, para in enumerate(paras):
            text = " ".join(para.split())
            if j == 0:
                flow.append(Paragraph(f"<b>{n}.</b>&nbsp;&nbsp;{esc(text)}", body))
            else:
                flow.append(Paragraph(esc(text), cont))
        flow.append(Spacer(1, 1))

    doc.build(flow)
    print(f"wrote {OUT.relative_to(ROOT)} ({len(items)} items)")


if __name__ == "__main__":
    main()
