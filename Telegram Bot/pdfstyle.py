"""Shared, larger and more colourful PDF style (landscape A4).
Import AFTER a script's own style/table definitions to override them:
    from pdfstyle import H, H2, P, SM, B, CELL, table, Image, PAGE"""
import re
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Table, TableStyle, Image as _RLImage

PAGE = landscape(A4)
SCALE = 1.45          # portrait widths (180 mm) -> landscape (261 mm)
FS = 1.32             # font scale for tables
NAVY, BLUE, TEAL = "#16325c", "#2a78d6", "#0e8f7e"
ZEBRA, GRIDC = "#eef4fb", "#c9d6e8"
GREEN_TXT, RED_TXT = "#13804a", "#c0392b"

ss = getSampleStyleSheet()
H = ParagraphStyle("Hx", parent=ss["Heading1"], fontName="Helvetica-Bold", fontSize=24, leading=30,
                   textColor=colors.white, backColor=colors.HexColor(NAVY), borderPadding=(10, 10, 10, 10),
                   spaceBefore=4, spaceAfter=18)
H2 = ParagraphStyle("H2x", parent=ss["Heading2"], fontName="Helvetica-Bold", fontSize=16, leading=20,
                    textColor=colors.white, backColor=colors.HexColor(BLUE), borderPadding=(5, 8, 5, 8),
                    spaceBefore=16, spaceAfter=10)
P = ParagraphStyle("Px", parent=ss["BodyText"], fontSize=12, leading=16.5, textColor=colors.HexColor("#14213d"))
SM = ParagraphStyle("SMx", parent=P, fontSize=10.5, leading=14, textColor=colors.HexColor("#3d4a5c"))
B = ParagraphStyle("Bx", parent=P, leftIndent=14, bulletIndent=3, spaceAfter=3)
CELL = ParagraphStyle("CELLx", parent=P, fontSize=10.5, leading=13.5)

_POS = re.compile(r"^(\+|Rs )\s*[\d,.]+")
_NEG = re.compile(r"^-(Rs )?\s*[\d,.]+")


def fit(widths, total=180 * mm):
    """rescale column widths so the table keeps the same total width (used after adding a column)"""
    s = sum(widths)
    return [w * total / s for w in widths]


def table(rows, widths, font=7.8, right_from=1, extra=()):
    f = round(font * FS, 1)
    t = Table(rows, colWidths=[w * SCALE for w in widths], repeatRows=1)
    st = [("FONT", (0, 0), (-1, -1), "Helvetica", f), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", f),
          ("TEXTCOLOR", (0, 1), (-1, -1), colors.HexColor("#14213d")),
          ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(NAVY)), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
          ("ALIGN", (right_from, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
          ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 4),
          ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor(GRIDC)),
          ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor(NAVY))]
    for r in range(2, len(rows), 2):
        st.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor(ZEBRA)))
    # green / red money values
    skip = ("invest", "premium", "spot", "stop", "target", "strike", "drawdown", "capital", "lot", "exit", "period")
    two_col = len(rows[0]) == 2
    for r in range(1, len(rows)):
        for c, v in enumerate(rows[r]):
            label = str(rows[r][0] if two_col else rows[0][c]).lower()
            if any(w in label for w in skip):
                continue
            if isinstance(v, str) and c > 0:
                s = v.strip()
                if _NEG.match(s):
                    st.append(("TEXTCOLOR", (c, r), (c, r), colors.HexColor(RED_TXT)))
                elif _POS.match(s) and ("Rs" in s or "K" in s or "%" in s):
                    st.append(("TEXTCOLOR", (c, r), (c, r), colors.HexColor(GREEN_TXT)))
    ex = []
    for e in extra:
        e = list(e)
        if e[0] == "FONT" and len(e) >= 5:
            e[4] = round(e[4] * FS, 1)
        if e[0] == "BACKGROUND" and e[1][1] == 0:
            continue
        if e[0] == "TEXTCOLOR":
            continue                  # money colouring above replaces the old red text
        ex.append(tuple(e))
    t.setStyle(TableStyle(st + ex))
    return t


class Image(_RLImage):
    def __init__(self, path, width=None, height=None, **kw):
        super().__init__(path, width=width * SCALE if width else None, height=height * SCALE if height else None, **kw)
