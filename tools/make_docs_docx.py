"""Build HexQuest-Documentation.docx from README.md: an editable Word copy of the documentation PDF.

The first page has blank fields for the team, the supervisors and the course details, to fill in by hand.
Needs python-docx (pip install python-docx). Run from anywhere:

    python tools/make_docs_docx.py [output.docx]

On Windows with Word installed, the table of contents is filled in automatically after saving (Word
is driven in the background). Elsewhere, open the file in Word, right-click the contents and choose
Update Field.
"""
import ast
import os
import re
import subprocess
import sys
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "HexQuest-Documentation.docx"

NAVY = RGBColor(0x1E, 0x2A, 0x4A)
AMBER = RGBColor(0xA8, 0x6A, 0x12)
GREY = RGBColor(0x6B, 0x6B, 0x6B)
BODY_FONT, CODE_FONT = "Calibri", "Consolas"
TEXT_WIDTH_CM = 16.0


# ---------------------------------------------------------------------------- low-level helpers

def shade(el, fill):
    pr = el.get_or_add_tcPr() if el.tag.endswith("}tc") else el.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    pr.append(shd)


def para_border(p, side="bottom", color="C9A24A", size=8):
    pPr = p._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    b = OxmlElement(f"w:{side}")
    for k, v in (("val", "single"), ("sz", str(size)), ("space", "4"), ("color", color)):
        b.set(qn(f"w:{k}"), v)
    bdr.append(b)
    pPr.append(bdr)


def field(p, code):
    """Insert a Word field (PAGE, TOC ...) into paragraph p."""
    r = p.add_run()
    for kind, text in (("begin", None), (None, code), ("separate", None), (None, ""), ("end", None)):
        if kind:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
            if kind == "begin":
                el.set(qn("w:dirty"), "true")
        elif text:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = f" {text} "
        else:
            el = OxmlElement("w:t")
            el.text = "Right-click and choose Update Field to build the contents." if "TOC" in code else "1"
        r._r.append(el)
    return r


def hyperlink(p, text, url):
    rel = p.part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                           is_external=True)
    h = OxmlElement("w:hyperlink")
    h.set(qn("r:id"), rel)
    r = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")
    for tag, attr, val in (("w:color", "w:val", "2F5597"), ("w:u", "w:val", "single")):
        e = OxmlElement(tag)
        e.set(qn(attr), val)
        rPr.append(e)
    r.append(rPr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    r.append(t)
    h.append(r)
    p._p.append(h)


INLINE = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\)|(?<![\w*])\*[^*\s][^*]*?\*(?![\w*]))")


def inline(p, text, size=None, color=None):
    """Add markdown-ish inline text (bold, italic, code, links) to paragraph p."""
    for part in INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            r = p.add_run(part[2:-2]); r.bold = True
        elif part.startswith("`") and part.endswith("`"):
            r = p.add_run(part[1:-1]); r.font.name = CODE_FONT
            r.font.size = Pt((size or 11) - 1.5)
            r.font.color.rgb = RGBColor(0x7A, 0x3E, 0x10)
            continue
        elif part.startswith("[") and "](" in part:
            label, url = re.match(r"\[([^\]]+)\]\(([^)]+)\)", part).groups()
            if url.startswith("http"):
                hyperlink(p, label, url)
                continue
            r = p.add_run(label)
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            r = p.add_run(part[1:-1]); r.italic = True
        else:
            r = p.add_run(part)
        if size:
            r.font.size = Pt(size)
        if color:
            r.font.color.rgb = color


def picture(container, path, width_cm):
    full = ROOT / path
    if not full.exists():
        return False
    p = container.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.add_run().add_picture(str(full), width=Cm(width_cm))
    return True


# ---------------------------------------------------------------------------- document setup

def setup(doc):
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Cm(2.5))
    sec.top_margin, sec.bottom_margin = Cm(2.3), Cm(2.2)
    st = doc.styles
    normal = st["Normal"]
    normal.font.name, normal.font.size = BODY_FONT, Pt(11)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.12
    for name, size, color, before, after in (("Title", 34, NAVY, 0, 6), ("Heading 1", 18, NAVY, 0, 10),
                                             ("Heading 2", 14, AMBER, 14, 6), ("Heading 3", 12, NAVY, 10, 4)):
        s = st[name]
        s.font.name, s.font.size, s.font.bold, s.font.color.rgb = BODY_FONT, Pt(size), True, color
        rpr = s.element.get_or_add_rPr()
        fonts = rpr.find(qn("w:rFonts"))
        if fonts is None:
            fonts = OxmlElement("w:rFonts"); rpr.append(fonts)
        for k in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            fonts.set(qn(k), BODY_FONT)
        for k in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            if fonts.get(qn(k)) is not None:
                del fonts.attrib[qn(k)]
        s.font.italic = False
        pf = s.paragraph_format
        pf.space_before, pf.space_after, pf.keep_with_next = Pt(before), Pt(after), True
    st["Heading 1"].paragraph_format.page_break_before = True
    for name in ("List Bullet", "List Bullet 2", "List Number"):
        st[name].font.name, st[name].font.size = BODY_FONT, Pt(11)
        st[name].paragraph_format.space_after = Pt(3)


def header_footer(section):
    section.different_first_page_header_footer = True
    hp = section.header.paragraphs[0]
    hp.text = ""
    r = hp.add_run("HexQuest  ·  Project documentation")
    r.font.size, r.font.color.rgb = Pt(9), GREY
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    fp = section.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field(fp, "PAGE").font.size = Pt(9)


# ---------------------------------------------------------------------------- title page

def title_page(doc):
    for _ in range(2):
        doc.add_paragraph()
    picture(doc, "Assets/Icon/hexquest_icon_256.png", 3.4)
    t = doc.add_paragraph(style="Title")
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    t.add_run("HexQuest")
    p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("A saga of territory & cunning"); r.italic = True; r.font.size = Pt(14); r.font.color.rgb = AMBER
    p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("Project documentation"); r.font.size = Pt(16); r.bold = True; r.font.color.rgb = NAVY
    p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(24)
    r = p.add_run("Designing Intelligent Agents (SWE412)  ·  Distributed Systems (CSC 410)")
    r.font.size = Pt(11.5); r.font.color.rgb = GREY

    def block(title, rows, cols):
        h = doc.add_paragraph()
        h.paragraph_format.space_before, h.paragraph_format.space_after = Pt(10), Pt(4)
        h.paragraph_format.keep_with_next = True
        r = h.add_run(title); r.bold = True; r.font.color.rgb = AMBER; r.font.size = Pt(12)
        widths = [Cm(w) for w in cols[1]]
        tbl = doc.add_table(rows=1 + rows, cols=len(cols[0]))
        tbl.style = "Table Grid"
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        for i, name in enumerate(cols[0]):
            c = tbl.rows[0].cells[i]
            c.text = ""
            rr = c.paragraphs[0].add_run(name); rr.bold = True; rr.font.size = Pt(10); rr.font.color.rgb = NAVY
            shade(c._tc, "F1E6C8")
        for row in tbl.rows:
            for i, c in enumerate(row.cells):
                c.width = widths[i]
                c.paragraphs[0].paragraph_format.space_after = Pt(2)
        for row in tbl.rows[1:]:
            row.height = Cm(0.75)

    block("Team members", 5, (["Name", "Student ID", "Role"], [7.0, 4.0, 5.0]))
    block("Supervised by", 2, (["Name", "Title"], [8.0, 8.0]))
    block("Details", 0, (["Faculty / University", "Academic year", "Submission date"], [7.0, 4.5, 4.5]))
    # the details table has a header row only: add one empty row to write in
    tbl = doc.tables[-1]
    row = tbl.add_row(); row.height = Cm(0.75)
    for i, c in enumerate(row.cells):
        c.width = tbl.rows[0].cells[i].width
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    h = doc.add_paragraph()                      # not a heading style, so it stays out of its own contents
    h.paragraph_format.space_after = Pt(10)
    r = h.add_run("Contents"); r.bold = True; r.font.size = Pt(18); r.font.color.rgb = NAVY
    field(doc.add_paragraph(), 'TOC \\o "1-2" \\h \\z \\u')


# ---------------------------------------------------------------------------- README conversion

def table_rows(lines):
    rows = []
    for l in lines:
        cells = [c.strip() for c in l.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) or c == "" for c in cells) and any(cells):
            continue
        rows.append(cells)
    return rows


def add_table(doc, lines):
    rows = table_rows(lines)
    if not rows:
        return
    ncol = max(len(r) for r in rows)
    images = any(re.search(r"!\[", c) for r in rows for c in r)
    header = not images and any(rows[0])
    if images:
        rows = [r for r in rows if any(r)]
    tbl = doc.add_table(rows=len(rows), cols=ncol)
    tbl.style = "Table Grid"
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    lens = [max(len(re.sub(r"[`*]", "", r[i])) if i < len(r) else 0 for r in rows) for i in range(ncol)]
    if images:
        widths = [TEXT_WIDTH_CM / ncol] * ncol
    else:
        weights = [min(max(n, 6), 70) for n in lens]
        widths = [TEXT_WIDTH_CM * w / sum(weights) for w in weights]
    size = 9.5 if ncol >= 3 or max(lens) > 60 else 10
    for ri, r in enumerate(rows):
        for ci in range(ncol):
            cell = tbl.rows[ri].cells[ci]
            cell.width = Cm(widths[ci])
            text = r[ci] if ci < len(r) else ""
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(1)
            p.paragraph_format.line_spacing = 1.0
            m = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", text)
            if m:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.add_run().add_picture(str(ROOT / m.group(2)), width=Cm(widths[ci] - 0.4))
                continue
            if header and ri == 0:
                inline(p, text.replace("**", ""), size=size, color=NAVY)
                for run in p.runs:
                    run.bold = True
                shade(cell._tc, "F1E6C8")
            else:
                inline(p, text, size=size, color=GREY if images else None)
    if header:
        tr = tbl.rows[0]._tr.get_or_add_trPr()
        rh = OxmlElement("w:tblHeader"); rh.set(qn("w:val"), "true"); tr.append(rh)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def add_code(doc, lines):
    tbl = doc.add_table(rows=1, cols=1)
    cell = tbl.rows[0].cells[0]
    cell.width = Cm(TEXT_WIDTH_CM)
    shade(cell._tc, "F4F1EA")
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.0
    longest = max((len(l) for l in lines), default=1)
    size = max(7.0, min(9.0, round(TEXT_WIDTH_CM * 28.35 * 0.92 / (longest * 0.55) * 2) / 2))  # fit the widest line
    for k, l in enumerate(lines):
        r = p.add_run(l)
        r.font.name, r.font.size = CODE_FONT, Pt(size)
        if k < len(lines) - 1:
            r.add_break()
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def convert(doc, md):
    lines = md.splitlines()
    i, skip_section = 0, False
    para = []

    def flush():
        if para:
            p = doc.add_paragraph()
            inline(p, " ".join(s.strip() for s in para))
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("## "):
            flush()
            skip_section = s[3:].strip().lower() == "contents"
            if not skip_section:
                doc.add_paragraph(s[3:].strip(), style="Heading 1")
            i += 1
            continue
        if skip_section:
            i += 1
            continue
        if s.startswith("<") or s == "---" or s.startswith("# "):
            flush(); i += 1; continue
        if s.startswith("```"):
            flush()
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("```"):
                j += 1
            add_code(doc, lines[i + 1:j])
            i = j + 1
            continue
        if s.startswith("#### ") or s.startswith("### "):
            flush()
            level = 3 if s.startswith("#### ") else 2
            doc.add_paragraph(s.lstrip("#").strip(), style=f"Heading {level}")
            i += 1
            continue
        if s.startswith("|"):
            flush()
            j = i
            while j < len(lines) and lines[j].strip().startswith("|"):
                j += 1
            add_table(doc, lines[i:j])
            i = j
            continue
        m = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", s)
        if m:
            flush()
            picture(doc, m.group(2), 13.5)
            i += 1
            continue
        lm = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if lm:
            flush()
            indent, marker, text = len(lm.group(1)), lm.group(2), lm.group(3)
            j = i + 1
            cont_indent = indent + len(marker) + 1
            while j < len(lines) and lines[j].strip() and not re.match(r"^\s*([-*]|\d+\.)\s+", lines[j]) \
                    and len(lines[j]) - len(lines[j].lstrip()) >= min(cont_indent, 2) and not lines[j].strip().startswith(("|", "```")):
                text += " " + lines[j].strip()
                j += 1
            numbered = marker[0].isdigit()
            if indent >= 2:
                style = "List Bullet 2"
            else:
                style = "List Number" if numbered else "List Bullet"
            p = doc.add_paragraph(style=style)
            if numbered and indent < 2:
                # restartable numbering is fiddly in python-docx: write the number itself instead
                p.style = doc.styles["Normal"]
                p.paragraph_format.left_indent = Cm(0.9)
                p.paragraph_format.first_line_indent = Cm(-0.6)
                p.paragraph_format.space_after = Pt(3)
                p.add_run(marker + "  ")
            inline(p, text)
            i = j
            continue
        if not s:
            flush(); i += 1; continue
        para.append(line)
        i += 1
    flush()


def appendix(doc):
    src = (ROOT / "tools" / "make_docs_pdf.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.Assign) and
                getattr(n.targets[0], "id", "") == "APPENDIX")
    groups = ast.literal_eval(node.value)
    doc.add_paragraph("Appendix: what each part of the code does", style="Heading 1")
    p = doc.add_paragraph()
    inline(p, "The Python modules are in `backend/hexquest/`; the Unity scripts are in `Assets/Scripts/`.")
    for group, rows in groups:
        doc.add_paragraph(group, style="Heading 2")
        add_table(doc, ["| Part | What it does |", "|---|---|"] + [f"| `{a}` | {b} |" for a, b in rows])


def main():
    doc = Document()
    setup(doc)
    header_footer(doc.sections[0])
    title_page(doc)
    convert(doc, (ROOT / "README.md").read_text(encoding="utf-8"))
    appendix(doc)
    doc.core_properties.title = "HexQuest - Project documentation"
    doc.core_properties.author = ""
    doc.save(OUT)
    print("wrote", OUT)
    if os.name == "nt":
        refresh_in_word(OUT)


def refresh_in_word(path: Path) -> None:
    """Let Word fill in the table of contents and page numbers, then save. Skipped if Word is missing."""
    ps = (f"$w = New-Object -ComObject Word.Application; $w.Visible = $false; "
          f"$d = $w.Documents.Open('{path}'); $d.TablesOfContents.Item(1).Update(); $d.Fields.Update() | Out-Null; "
          f"$d.Save(); $d.Close(); $w.Quit()")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True, timeout=180)
        print("contents filled in by Word")
    except (OSError, subprocess.SubprocessError):
        print("Word not available: open the file and update the contents field by hand")


if __name__ == "__main__":
    main()
