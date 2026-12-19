"""
Builds HexQuest-Documentation.pdf from README.md (so the two never disagree), in the game's look:
a night-blue cover with the gold hex icon, parchment pages, Cinzel Decorative titles and Philosopher text
(the game's own fonts), a clickable table of contents, one screenshot, and an appendix describing every
part of the code.

    backend/.venv/Scripts/python tools/make_docs_pdf.py
"""
import json
import math
import os
import re
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, Image, KeepTogether, NextPageTemplate,
                                PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "HexQuest-Documentation.pdf"
FONTS = ROOT / "Assets" / "Resources" / "Fonts"
# Team and supervisors for the cover. Kept outside the repository (it is public): the folder that holds
# HEXQUEST, or the file named by HEXQUEST_TEAM. Without it the cover has no names.
TEAM = Path(os.environ.get("HEXQUEST_TEAM", ROOT / "docs" / "team.json"))

NAVY, NIGHT, PANEL = colors.HexColor("#16213E"), colors.HexColor("#0B1022"), colors.HexColor("#24345E")
GOLD, AMBER, CREAM = colors.HexColor("#F5C451"), colors.HexColor("#8A5A12"), colors.HexColor("#F6E7C1")
PARCH, PARCH2, INK = colors.HexColor("#FBF6EA"), colors.HexColor("#F2E8D2"), colors.HexColor("#1E2235")
SOFT, CODEBG, RULE = colors.HexColor("#4A4E63"), colors.HexColor("#EDE3CB"), colors.HexColor("#C9A24A")
PLAYERS = ["#1F6BFF", "#FF2E2E", "#FFC400", "#16C24F", "#B03CFF", "#00D2D2"]

pdfmetrics.registerFont(TTFont("Cinzel", str(FONTS / "CinzelDecorative-Bold.ttf")))
pdfmetrics.registerFont(TTFont("Philo", str(FONTS / "Philosopher-Regular.ttf")))
pdfmetrics.registerFont(TTFont("Philo-B", str(FONTS / "Philosopher-Bold.ttf")))
pdfmetrics.registerFontFamily("Philo", normal="Philo", bold="Philo-B", italic="Philo", boldItalic="Philo-B")

W, H = A4
M = 20 * mm

S = {
    "body": ParagraphStyle("body", fontName="Philo", fontSize=10.3, leading=14.2, textColor=INK, spaceAfter=5),
    "h1": ParagraphStyle("h1", fontName="Cinzel", fontSize=20, leading=25, textColor=NAVY, spaceBefore=4,
                         spaceAfter=2),
    "h2": ParagraphStyle("h2", fontName="Philo-B", fontSize=13.5, leading=17, textColor=AMBER, spaceBefore=9,
                         spaceAfter=4),
    "h3": ParagraphStyle("h3", fontName="Philo-B", fontSize=11.5, leading=15, textColor=NAVY, spaceBefore=6,
                         spaceAfter=3),
    "bullet": ParagraphStyle("bullet", fontName="Philo", fontSize=10.3, leading=14.2, textColor=INK, leftIndent=14,
                             bulletIndent=3, spaceAfter=2),
    "code": ParagraphStyle("code", fontName="Courier", fontSize=8.4, leading=11, textColor=colors.HexColor("#2B2A33"),
                           splitLongWords=True),
    "cell": ParagraphStyle("cell", fontName="Philo", fontSize=8.9, leading=11.6, textColor=INK),
    "cellh": ParagraphStyle("cellh", fontName="Philo-B", fontSize=9, leading=11.6, textColor=NAVY),
    "caption": ParagraphStyle("caption", fontName="Philo", fontSize=8.8, leading=11.5, textColor=SOFT,
                              alignment=TA_CENTER, spaceAfter=8),
    "toc0": ParagraphStyle("toc0", fontName="Philo-B", fontSize=11.5, leading=17, textColor=NAVY, leftIndent=8),
    "toc1": ParagraphStyle("toc1", fontName="Philo", fontSize=9.8, leading=13, textColor=SOFT, leftIndent=26),
}


# ---------------------------------------------------------------------------- page decoration

def hexagon(c, cx, cy, r, stroke=None, fill=None, width=1.0, rot=90):
    p = c.beginPath()
    for k in range(7):
        a = math.radians(rot + 60 * k)
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        p.moveTo(x, y) if k == 0 else p.lineTo(x, y)
    p.close()
    if stroke is not None:
        c.setStrokeColor(stroke)
        c.setLineWidth(width)
    if fill is not None:
        c.setFillColor(fill)
    c.drawPath(p, stroke=stroke is not None, fill=fill is not None)


def cover(c, doc):
    """A quiet title page: parchment, the small icon, the title in the game's display face."""
    c.saveState()
    c.setFillColor(PARCH)
    c.rect(0, 0, W, H, stroke=0, fill=1)
    icon = ROOT / "Assets" / "Icon" / "hexquest_icon.png"
    c.drawImage(str(icon), W / 2 - 17 * mm, H - 100 * mm, 34 * mm, 34 * mm, mask="auto")
    c.setFillColor(NAVY)
    c.setFont("Cinzel", 40)
    c.drawCentredString(W / 2, H - 122 * mm, "HexQuest")
    c.setFillColor(AMBER)
    c.setFont("Philo-B", 14)
    c.drawCentredString(W / 2, H - 132 * mm, "A saga of territory & cunning")
    c.setStrokeColor(RULE)
    c.setLineWidth(0.8)
    c.line(W / 2 - 45 * mm, H - 139 * mm, W / 2 + 45 * mm, H - 139 * mm)
    c.setFillColor(INK)
    c.setFont("Philo-B", 13)
    c.drawCentredString(W / 2, H - 150 * mm, "Project documentation")
    c.setFillColor(SOFT)
    c.setFont("Philo", 10.5)
    c.drawCentredString(W / 2, H - 158 * mm, "The game, its computer players and its distributed game server,")
    c.drawCentredString(W / 2, H - 164 * mm, "and how to set up, run and build all of it")
    team = load_team()
    if team:
        y = H - 184 * mm
        if team.get("supervisors"):
            c.setFillColor(AMBER)
            c.setFont("Philo-B", 11)
            c.drawCentredString(W / 2, y, "Supervised by")
            c.setFillColor(INK)
            c.setFont("Philo", 11)
            for name in team["supervisors"]:
                y -= 6 * mm
                c.drawCentredString(W / 2, y, name)
            y -= 12 * mm
        if team.get("students"):
            c.setFillColor(AMBER)
            c.setFont("Philo-B", 11)
            c.drawCentredString(W / 2, y, "Prepared by")
            for name, sid in team["students"]:
                y -= 6 * mm
                c.setFillColor(INK)
                c.setFont("Philo", 11)
                c.drawRightString(W / 2 + 14 * mm, y, name)          # names end, IDs start, at one column
                c.setFillColor(SOFT)
                c.drawString(W / 2 + 18 * mm, y, sid)
    c.setFont("Philo", 9)
    c.drawCentredString(W / 2, 20 * mm, "Rules version 1.1.0  -  Intelligent Agents & Distributed Systems projects")
    c.restoreState()


def load_team() -> dict:
    try:
        return json.loads(TEAM.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def page(c, doc):
    c.saveState()
    c.setFillColor(PARCH)
    c.rect(0, 0, W, H, stroke=0, fill=1)
    c.setFillColor(SOFT)
    c.setFont("Cinzel", 9)
    c.drawString(M, H - 11 * mm, "HexQuest")
    c.setFont("Philo", 9)
    c.drawRightString(W - M, H - 11 * mm, "Project documentation")
    c.setStrokeColor(RULE)
    c.setLineWidth(0.5)
    c.line(M, H - 13 * mm, W - M, H - 13 * mm)
    hexagon(c, W / 2, 12.1 * mm, 4.2 * mm, stroke=RULE, width=0.6)     # a quiet hex around the number
    c.setFillColor(SOFT)
    c.setFont("Philo", 8.5)
    c.drawCentredString(W / 2, 11 * mm, str(doc.page))
    c.restoreState()


class Doc(BaseDocTemplate):
    def __init__(self, path):
        super().__init__(str(path), pagesize=A4, leftMargin=M, rightMargin=M, topMargin=20 * mm,
                         bottomMargin=20 * mm, title="HexQuest - Project documentation",
                         author="HexQuest project", subject="Game, computer players, distributed server, running")
        frame = Frame(M, 20 * mm, W - 2 * M, H - 40 * mm, id="body")
        self.addPageTemplates([PageTemplate("cover", [Frame(0, 0, W, H, id="c")], onPage=cover),
                               PageTemplate("page", [frame], onPage=page)])

    def afterFlowable(self, f):
        if isinstance(f, Paragraph) and getattr(f, "toc_level", None) is not None:
            key = getattr(f, "anchor", None)
            self.notify("TOCEntry", (f.toc_level, f.getPlainText(), self.page, key))


# ---------------------------------------------------------------------------- markdown -> flowables

def slug(text: str) -> str:
    t = re.sub(r"[`*]", "", text).strip().lower()
    t = re.sub(r"[^\w\- ]", "", t)
    return t.replace(" ", "-")


def esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def inline(t: str) -> str:
    """Markdown inline -> ReportLab paragraph markup."""
    parts = re.split(r"(`[^`]+`)", t)
    out = []
    for p in parts:
        if p.startswith("`") and p.endswith("`") and len(p) > 1:
            out.append(f'<font name="Courier" size="8.8" color="#6B3E0A">{esc(p[1:-1])}</font>')
            continue
        p = esc(p)
        p = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", p)
        p = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", p)
        p = re.sub(r"\[([^\]]+)\]\(#([^)]+)\)", r'<a href="#\2" color="#1F4FBF">\1</a>', p)
        p = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", p)
        out.append(p)
    return "".join(out)


def code_block(lines):
    text = "<br/>".join(esc(l).replace("  ", "&nbsp;&nbsp;") or "&nbsp;" for l in lines)
    t = Table([[Paragraph(text, S["code"])]], colWidths=[W - 2 * M - 8])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), CODEBG),
                           ("LINEBEFORE", (0, 0), (0, -1), 1.2, RULE),
                           ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                           ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return [t, Spacer(1, 6)]


def image(path: str, width: float, caption: str = ""):
    p = ROOT / path
    if not p.exists():
        return []
    from PIL import Image as PImage
    w, h = PImage.open(p).size
    img = Image(str(p), width=width, height=width * h / w)
    frame = Table([[img]], colWidths=[width + 4])
    frame.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), RULE), ("LEFTPADDING", (0, 0), (-1, -1), 2),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), 2),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    out = [frame]
    if caption:
        out.append(Paragraph(inline(caption), S["caption"]))
    return [KeepTogether(out)]


def table(rows):
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    cells = [r for r in cells if not all(re.fullmatch(r":?-{2,}:?", c) for c in r)]
    ncol = max(len(r) for r in cells)
    cells = [r + [""] * (ncol - len(r)) for r in cells]
    total = W - 2 * M
    lens = [max(min(len(r[i]), 60) for r in cells) + 4 for i in range(ncol)]
    widths = [total * l / sum(lens) for l in lens]
    widths = [max(w, 18 * mm) for w in widths]
    scale = total / sum(widths)
    widths = [w * scale for w in widths]
    data = [[Paragraph(inline(c), S["cellh"] if i == 0 else S["cell"]) for c in r] for i, r in enumerate(cells)]
    t = Table(data, colWidths=widths, repeatRows=1)
    style = [("BACKGROUND", (0, 0), (-1, 0), PARCH2), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("LINEABOVE", (0, 0), (-1, 0), 0.8, RULE),
             ("LINEBELOW", (0, 0), (-1, 0), 0.8, RULE), ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
             ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
             ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5)]
    t.setStyle(TableStyle(style))
    return [t, Spacer(1, 8)]


def gallery(rows):
    """The README's 2-column screenshot table: images row, captions row, repeated."""
    out = []
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows[2:]]
    for i in range(0, len(cells) - 1, 2):
        imgs, caps = cells[i], cells[i + 1]
        for im, cap in zip(imgs, caps):
            m = re.match(r"!\[[^\]]*\]\(([^)]+)\)", im)
            if m:
                out += image(m.group(1), 128 * mm, cap)
    return out


def heading(text, level):
    style = {1: S["h1"], 2: S["h2"], 3: S["h3"]}[level]
    a = slug(text)
    p = Paragraph(f'<a name="{a}"/>{inline(text)}', style)
    p.anchor = a
    p.toc_level = 0 if level == 1 else (1 if level == 2 else None)
    if level == 1:
        rule = Table([[""]], colWidths=[W - 2 * M], rowHeights=[2])
        rule.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, -1), 1.4, GOLD)]))
        return [CondPageBreak(90 * mm), p, rule, Spacer(1, 6)]
    return [CondPageBreak(30 * mm), p]


def convert(md: str):
    lines = md.splitlines()
    story, i = [], 0
    skip_section = False
    para = []

    def flush():
        if para:
            story.append(Paragraph(inline(" ".join(x.strip() for x in para)), S["body"]))
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("<p ") or s.startswith("# "):         # icon line and the title: on the cover
            i += 1
            continue
        if s.startswith("## "):
            flush()
            title = s[3:].strip()
            skip_section = title.lower() == "contents"
            if not skip_section:
                story += heading(title, 1)
                if title.lower() == "how the game works":
                    story += image("images/04_match.png", 125 * mm,
                                   "A match in progress: your territory is blue, the computer players own the other colours")
            i += 1
            continue
        if skip_section:
            i += 1
            continue
        if s == "---":
            flush()
            i += 1
            continue
        if s.startswith("### "):
            flush()
            story += heading(s[4:], 2)
            i += 1
            continue
        if s.startswith("```"):
            flush()
            j = i + 1
            block = []
            indent = len(line) - len(line.lstrip())
            while j < len(lines) and not lines[j].strip().startswith("```"):
                block.append(lines[j][indent:] if lines[j][:indent].strip() == "" else lines[j])
                j += 1
            story += code_block(block)
            i = j + 1
            continue
        if s.startswith("|"):
            flush()
            j = i
            rows = []
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append(lines[j])
                j += 1
            if "![" not in rows[min(2, len(rows) - 1)]:
                story += table(rows)
            elif "images/04_match.png" not in "".join(rows):  # the opening screenshot gallery is left out
                story += gallery(rows)                        # other image tables (charts): one per row
            i = j
            continue
        m = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", s)
        if m:
            flush()
            cap = ""
            if i + 1 < len(lines) and lines[i + 1].strip().startswith("*") and not lines[i + 1].strip().startswith("**"):
                cap = lines[i + 1].strip().strip("*")
                i += 1
            if m.group(2) == "images/system_overview.png":    # the overview figure is kept
                story += image(m.group(2), W - 2 * M, cap)
            i += 1                                            # other pictures are left out (one is added below)
            continue
        b = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)", line)
        if b:
            flush()
            depth = len(b.group(1)) // 2
            text = b.group(3)
            j = i + 1
            while j < len(lines) and lines[j].strip() and not re.match(r"^\s*([-*]|\d+\.)\s+", lines[j]) \
                    and not lines[j].strip().startswith(("```", "|", "#")):
                text += " " + lines[j].strip()
                j += 1
            marker = b.group(2)
            bullet = "•" if marker in "-*" else marker
            st = ParagraphStyle("b%d" % depth, parent=S["bullet"], leftIndent=14 + 14 * depth,
                                bulletIndent=3 + 14 * depth)
            story.append(Paragraph(inline(text), st, bulletText=bullet))
            i = j
            continue
        if not s:
            flush()
            i += 1
            continue
        para.append(s)
        i += 1
    flush()
    return story


# ---------------------------------------------------------------------------- appendix: the code

APPENDIX = [
    ("The game rules and simulation", [
        ("rules.py", "Every rule number in one versioned configuration (version 1.1.0): costs, gathering, deposits, scoring, events, board sizes."),
        ("board.py", "Hex-grid geometry: axial coordinates, neighbours, the three board sizes."),
        ("engine.py", "The deterministic game: state, legal actions, applying an action, dice from a seeded random stream, surprise events, scores, saving and restoring a state."),
        ("runner.py", "Plays a whole match between agents, with per-decision time limits and failure handling; optionally saves every move."),
        ("env.py", "A standard turn-by-turn learning environment (reset, step, observe, action masks) on the same rules, for training other agents."),
        ("stats.py", "Confidence intervals for win rates and paired comparisons."),
    ]),
    ("The computer players", [
        ("agents/random_agent.py", "Wanderer: any legal action at random."),
        ("agents/greedy.py", "Warlord: tries every legal action one step ahead and keeps the best by the shared evaluator."),
        ("agents/planner.py", "Strategist: shortlists the best actions, then plays many possible futures of each (Monte Carlo rollouts) and picks the best average."),
        ("agents/adaptive.py", "Tactician: a BDI agent; beliefs about each rival, scored desires, an intention it commits to for a few turns, and a plan that re-weights its judgement."),
        ("agents/learner.py, model_io.py", "Oracle: the Warlord's lookahead with weights learned by self-play; loads and verifies the trained model and falls back safely if it is damaged."),
        ("agents/styled.py", "The style coach: a StyledAgent plays a seat in one of four styles and asks its coach (an LLM, or fixed rules) every few rounds which style to use."),
        ("llm.py", "The Groq client for the style coach and the rulebook; reads GROQ_API_KEY from the environment or a .env file."),
        ("agents/features.py, common.py, base.py", "The shared position evaluator, helpers and the agent interface; the lobby names and agent types of every agent."),
        ("learn/distributed.py", "Oracle training on several processes with a parameter server, synchronous or asynchronous."),
        ("gametheory.py", "Plays every pair of agents and finds best responses, dominated agents and Nash equilibria."),
        ("rulebook.py", "Ask the Rulebook: rulebook passages built from the live rules, BM25 search, quoted or model-written answers."),
    ]),
    ("Training and experiments", [
        ("learn/trainer.py", "Self-play training of the Oracle (temporal-difference learning) with checkpoints and a training log."),
        ("learn/evaluate.py", "Paired, seeded evaluation of one agent against another with confidence intervals."),
        ("learn/pipeline.py", "One command: several training runs, held-out evaluation, the model registry, promotion only on a real gain, and reports."),
        ("tournament.py", "Computer-vs-computer tournaments with win rates, margins, territory, efficiency, latency and failures; can save every game."),
    ]),
    ("Saving, replaying and operating", [
        ("store.py", "The match database on SQLite or PostgreSQL: matches, players, moves and their request ids, events, seat changes, decisions, snapshots; rebuilding and verifying a match; reads from a hot standby."),
        ("crdt.py", "Grow-only counters that merge without locks; the Hall of Fame."),
        ("replay.py", "Lists, shows, exports and verifies saved matches."),
        ("ops.py", "Backup, restore, database check and the post-start smoke test."),
    ]),
    ("The game server", [
        ("server/protocol.py", "The messages exchanged with the game, field for field, each with its FIPA performative."),
        ("server/session.py", "Server-owned matches: seats and tokens, turns, timers, autopilot, takeover and hand-back, saving before announcing, the group-commit writer, the agent thinking queue, leases."),
        ("server/app.py", "The single-process server: the WebSocket connection, HTTP pages for menus and operations, and matchmaking without Redis."),
        ("__main__.py", "One entry point for every server program; the bundled server of the downloadable game."),
    ]),
    ("The distributed server", [
        ("matchmaking.py", "The matchmaking policy: grouping waiting players, filling seats with computer players, match settings."),
        ("dist/coord.py", "Coordination in Redis: worker registry, match leases, command queues, matchmaking tickets, leader election, power-of-two-choices placement."),
        ("dist/worker.py", "A game worker: heartbeats, leases, self-fencing, commands, bids, Hall of Fame gossip, graceful drain."),
        ("dist/gateway.py", "The connection layer: routing players to the right worker, proxying, failover, cluster pages."),
        ("dist/matchmaker.py", "The matchmaker (Contract Net placement) and failure supervisor, with a standby copy."),
        ("cluster.py", "Starts any part, or a whole cluster on one PC."),
        ("loadtest.py", "Load tests, the capacity and stress experiments, failure injection and the consistency audit."),
    ]),
    ("The Unity game", [
        ("Game/", "The application flow (menus, lobby, match, replays, pause), the match controller, settings, the launcher of the bundled server."),
        ("Net/", "The connection to the server (reconnect, matchmaking, versioned updates), offline practice and replay playback."),
        ("UI/", "Every screen: main menu, lobby, Find a Match, join, settings, how to play, HUD, dice tray, Agent Inspector, Chronicles, pause, game over; the screen toolkit."),
        ("View/", "The hex map, cells, heroes, water, effects, camera and colours."),
        ("Data/, Core/, Audio/, Art/", "The message models, hex coordinates, sound and art loading."),
        ("Editor/", "The build script for the downloadable game and the icon."),
    ]),
    ("Tests, builds and tools", [
        ("backend/tests/", "118 tests: rules, agents, learner, saving and replay, the protocol, seats and reconnects, matchmaking, the distributed server with a real worker crash, and the course features (agent types, BDI, performatives, exactly-once moves, CRDT, replica reads, rulebook, game theory, parameter server); plus 2 PostgreSQL tests."),
        (".github/workflows/ci.yml", "Continuous integration: tests with PostgreSQL, replay checks, the local cluster benchmark, the Docker image, the full Docker deployment and a worker-kill test."),
        ("backend/Dockerfile, docker-compose.yml", "The server image (every role) and the distributed deployment with Redis and PostgreSQL (primary and hot standby)."),
        ("tools/build_app.py", "Builds the downloadable game: packs the server, builds the Unity player, zips it."),
        ("tools/make_icon.py, make_art.py, make_audio.py", "Generate the icon, the art and the sounds."),
        ("tools/make_docs_pdf.py", "Builds this document from the README."),
        ("tools/make_code_guide_pdf.py", "Builds the codebase guide."),
    ]),
]


def appendix():
    story = heading("Appendix: what each part of the code does", 1)
    story.append(Paragraph("The Python modules are in <font name=\"Courier\">backend/hexquest/</font>; the Unity "
                           "scripts are in <font name=\"Courier\">Assets/Scripts/</font>.", S["body"]))
    for group, rows in APPENDIX:
        story += heading(group, 2)
        story += table(["| Part | What it does |", "|---|---|"] + [f"| `{a}` | {b} |" for a, b in rows])
    return story


def main():
    md = (ROOT / "README.md").read_text(encoding="utf-8")
    toc = TableOfContents()
    toc.levelStyles = [S["toc0"], S["toc1"]]
    toc.dotsMinLevel = 0
    story = [NextPageTemplate("page"), PageBreak(),
             Paragraph("Contents", S["h1"]), Spacer(1, 6), toc, PageBreak()]
    story += convert(md)
    story += appendix()
    Doc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
