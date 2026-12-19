"""
Builds HexQuest-Codebase-Guide.pdf: a walk through the whole codebase - file structure, how the parts relate,
diagrams, and the critical code with notes. Code excerpts are read from the source files at build time
(with their file and line numbers), so the guide always shows the code as it is.

    backend/.venv/Scripts/python tools/make_code_guide_pdf.py

Same quiet parchment style as tools/make_docs_pdf.py (whose fonts, colours and helpers it reuses).
"""
import ast
import re
import subprocess
from pathlib import Path

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, KeepTogether, NextPageTemplate, PageBreak,
                                PageTemplate, Paragraph, Spacer, Table, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents

import make_docs_pdf as base
from make_docs_pdf import AMBER, INK, M, NAVY, PARCH, PARCH2, RULE, S, SOFT, H, W, heading, inline, table

ROOT = base.ROOT
OUT = ROOT / "docs" / "HexQuest-Codebase-Guide.pdf"
BACK = ROOT / "backend" / "hexquest"
UNITY = ROOT / "Assets" / "Scripts"

CODE = ParagraphStyle("gcode", fontName="Courier", fontSize=7.5, leading=9.4, textColor=colors.HexColor("#25242C"))
CODEHEAD = ParagraphStyle("gcodehead", fontName="Philo-B", fontSize=8.6, leading=11, textColor=AMBER)
NOTE = ParagraphStyle("note", parent=S["body"], fontSize=9.8, leading=13.4, textColor=INK)
TREE = ParagraphStyle("tree", fontName="Courier", fontSize=7.8, leading=10.2, textColor=INK)
COMMENT = "#7A7468"
CODEBG = colors.HexColor("#EFE6D0")


def cover(c, doc):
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
    c.drawCentredString(W / 2, H - 132 * mm, "Codebase guide")
    c.setStrokeColor(RULE)
    c.setLineWidth(0.8)
    c.line(W / 2 - 45 * mm, H - 139 * mm, W / 2 + 45 * mm, H - 139 * mm)
    c.setFillColor(SOFT)
    c.setFont("Philo", 10.5)
    c.drawCentredString(W / 2, H - 150 * mm, "Every part of the project, how the parts fit together,")
    c.drawCentredString(W / 2, H - 156 * mm, "and the code that matters most - explained")
    c.setFont("Philo", 9)
    c.drawCentredString(W / 2, 20 * mm, "Python game server and agents  -  Unity client  -  distributed deployment")
    c.restoreState()


class Doc(BaseDocTemplate):
    def __init__(self, path):
        super().__init__(str(path), pagesize=base.A4, leftMargin=M, rightMargin=M, topMargin=20 * mm,
                         bottomMargin=20 * mm, title="HexQuest - Codebase guide", author="HexQuest project",
                         subject="Architecture, file structure and critical code of HexQuest")
        frame = Frame(M, 20 * mm, W - 2 * M, H - 40 * mm, id="body")
        self.addPageTemplates([PageTemplate("cover", [Frame(0, 0, W, H, id="c")], onPage=cover),
                               PageTemplate("page", [frame], onPage=page)])

    def afterFlowable(self, f):
        if isinstance(f, Paragraph) and getattr(f, "toc_level", None) is not None:
            self.notify("TOCEntry", (f.toc_level, f.getPlainText(), self.page, getattr(f, "anchor", None)))


def page(c, doc):
    base.page(c, doc)
    c.saveState()
    c.setFillColor(PARCH)
    c.rect(W - M - 60 * mm, H - 12.4 * mm, 60 * mm, 5 * mm, stroke=0, fill=1)
    c.setFillColor(SOFT)
    c.setFont("Philo", 9)
    c.drawRightString(W - M, H - 11 * mm, "Codebase guide")
    c.restoreState()


# ---------------------------------------------------------------------------- code excerpts

def _esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _code_line(line: str, lang: str) -> str:
    """Monospace line; comments greyed (a comment marker outside quotes)."""
    marker = "#" if lang == "py" else "//"
    cut, q = -1, None
    i = 0
    while i < len(line):
        ch = line[i]
        if q:
            if ch == "\\":
                i += 2
                continue
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif line.startswith(marker, i):
            cut = i
            break
        i += 1
    lead = len(line) - len(line.lstrip(" "))
    body, comment = (line, "") if cut < 0 else (line[:cut], line[cut:])
    out = "&nbsp;" * lead + _esc(body[lead:]).replace("  ", "&nbsp; ")
    if comment:
        out += f'<font color="{COMMENT}">{_esc(comment)}</font>'
    return out or "&nbsp;"


def code_box(path: Path, first: int, lines, lang: str):
    rel = path.relative_to(ROOT).as_posix()
    last = first + len(lines) - 1
    rows = [[Paragraph(f"{rel}  -  lines {first}-{last}", CODEHEAD)]]
    rows += [[Paragraph(_code_line(l.rstrip(), lang), CODE)] for l in lines]
    t = Table(rows, colWidths=[W - 2 * M], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 1), (-1, -1), CODEBG), ("BACKGROUND", (0, 0), (-1, 0), PARCH2),
                           ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE), ("LINEBEFORE", (0, 1), (0, -1), 1.2, RULE),
                           ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                           ("TOPPADDING", (0, 0), (-1, -1), 0.4), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.4),
                           ("TOPPADDING", (0, 0), (-1, 0), 3), ("BOTTOMPADDING", (0, 0), (-1, 0), 3)]))
    return t


def _trim(lines, first, start=None, end=None, drop_doc=False, max_lines=70):
    if drop_doc:
        out, in_doc, done = [], False, False
        for l in lines:
            s = l.strip()
            if not done and (s.startswith('"""') or in_doc):
                if s.startswith('"""') and (s.count('"""') == 2 and len(s) > 3) and not in_doc:
                    done = True
                    continue
                in_doc = not in_doc if s.count('"""') == 1 else in_doc
                if not in_doc:
                    done = True
                continue
            out.append(l)
        lines = out
    lo, hi = 0, len(lines)
    if start:
        lo = next(i for i, l in enumerate(lines) if start in l)
    if end:
        hi = next(i for i, l in enumerate(lines) if i >= lo and end in l) + 1
    picked = lines[lo:hi]
    if len(picked) > max_lines:
        picked = picked[:max_lines] + [" " * (len(picked[0]) - len(picked[0].lstrip())) + "..."]
    return picked, first + lo


def py(path: str, qualname: str, **kw):
    p = BACK / path
    src = p.read_text(encoding="utf-8")
    tree = ast.parse(src)
    node = tree
    for part in qualname.split("."):
        node = next(n for n in ast.iter_child_nodes(node)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == part)
    start = (node.decorator_list[0].lineno if getattr(node, "decorator_list", None) else node.lineno)
    lines = src.splitlines()[start - 1:node.end_lineno]
    picked, first = _trim(lines, start, **kw)
    return code_box(p, first, picked, "py")


def cs(path: str, signature: str, **kw):
    p = UNITY / path
    lines = p.read_text(encoding="utf-8").splitlines()
    i = next(k for k, l in enumerate(lines) if re.search(signature, l))
    depth, j, opened = 0, i, False
    while j < len(lines):
        depth += lines[j].count("{") - lines[j].count("}")
        opened = opened or "{" in lines[j]
        if opened and depth <= 0:
            break
        j += 1
    block = [l[8:] if l.startswith("        ") else l for l in lines[i:j + 1]]
    picked, first = _trim(block, i + 1, **kw)
    return code_box(p, first, picked, "cs")


# ---------------------------------------------------------------------------- diagrams

DW = W - 2 * M
NODE_BG = colors.HexColor("#FFFCF3")
KEY_BG = colors.HexColor("#F4E7C2")
ACCENT = colors.HexColor("#3E5C9A")


def box(d, x, y, w, h, title, sub="", fill=NODE_BG, stroke=RULE, title_size=8.6):
    d.add(Rect(x, y, w, h, rx=4, ry=4, fillColor=fill, strokeColor=stroke, strokeWidth=0.8))
    lines = [l for l in sub.split("\n") if l] if sub else []
    total = 10 + 9 * len(lines)
    ty = y + h / 2 + total / 2 - 8
    d.add(String(x + w / 2, ty, title, fontName="Philo-B", fontSize=title_size, fillColor=NAVY, textAnchor="middle"))
    for k, l in enumerate(lines):
        d.add(String(x + w / 2, ty - 10 - 9 * k, l, fontName="Philo", fontSize=7, fillColor=SOFT, textAnchor="middle"))


def arrow(d, x1, y1, x2, y2, label="", color=ACCENT, both=False, dash=None, lx=None, ly=None, anchor="middle"):
    d.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=0.9, strokeDashArray=dash))

    def head(xa, ya, xb, yb):
        import math
        a = math.atan2(yb - ya, xb - xa)
        L, s = 6, 0.42
        d.add(Polygon([xb, yb, xb - L * math.cos(a - s), yb - L * math.sin(a - s),
                       xb - L * math.cos(a + s), yb - L * math.sin(a + s)], fillColor=color, strokeColor=color,
                      strokeWidth=0.3))
    head(x1, y1, x2, y2)
    if both:
        head(x2, y2, x1, y1)
    if label:
        d.add(String(lx if lx is not None else (x1 + x2) / 2, ly if ly is not None else (y1 + y2) / 2 + 3, label,
                     fontName="Philo", fontSize=6.8, fillColor=AMBER, textAnchor=anchor))


def zone(d, x, y, w, h, label):
    d.add(Rect(x, y, w, h, rx=6, ry=6, fillColor=None, strokeColor=colors.HexColor("#D9C79A"), strokeWidth=0.7,
               strokeDashArray=[3, 2]))
    d.add(String(x + 6, y + h - 10, label, fontName="Philo-B", fontSize=7.4, fillColor=AMBER))


def figure(d, caption):
    return KeepTogether([d, Paragraph(caption, S["caption"])])


def sequence(actors, messages, height_per=17, caption=""):
    """A sequence diagram: actors across, messages (from, to, label[, dashed]) down."""
    n = len(actors)
    top = 26
    h = top + 14 + height_per * len(messages) + 8
    d = Drawing(DW, h)
    xs = [DW * (k + 0.5) / n for k in range(n)]
    for x, a in zip(xs, actors):
        box(d, x - 48, h - top, 96, 20, a, title_size=8)
        d.add(Line(x, h - top, x, 4, strokeColor=colors.HexColor("#CDBB8E"), strokeWidth=0.6, strokeDashArray=[2, 2]))
    y = h - top - 16
    for m in messages:
        f, t, label = m[0], m[1], m[2]
        dash = [3, 2] if len(m) > 3 and m[3] else None
        if f == t:
            x = xs[f]
            d.add(Rect(x - 3, y - 6, 6, 10, fillColor=KEY_BG, strokeColor=RULE, strokeWidth=0.5))
            d.add(String(x + 8, y - 3, label, fontName="Philo", fontSize=6.9, fillColor=INK))
        else:
            arrow(d, xs[f], y, xs[t], y, dash=dash)
            d.add(String((xs[f] + xs[t]) / 2, y + 2.5, label, fontName="Philo", fontSize=6.9, fillColor=INK,
                         textAnchor="middle"))
        y -= height_per
    return figure(d, caption)


def d_overview():
    d = Drawing(DW, 300)
    zone(d, 4, 168, 150, 128, "Unity client  (Assets/Scripts)")
    box(d, 14, 236, 130, 34, "AppFlow + screens", "menus, lobby, HUD, inspector")
    box(d, 14, 180, 130, 46, "GameController", "board view, dice, captions,\nversioned updates")
    zone(d, 176, 168, 300, 128, "Game server  (backend/hexquest)")
    box(d, 186, 236, 130, 34, "server/", "protocol - session - app")
    box(d, 186, 180, 130, 46, "store.py", "SQLite / PostgreSQL:\nmoves, snapshots, results", fill=KEY_BG)
    box(d, 336, 236, 130, 34, "engine + rules", "the deterministic game")
    box(d, 336, 180, 130, 46, "agents/", "Wanderer, Warlord, Strategist,\nTactician, Oracle")
    arrow(d, 144, 253, 186, 253, "WebSocket", both=True)
    arrow(d, 251, 236, 251, 226)
    arrow(d, 316, 253, 336, 253)
    arrow(d, 401, 236, 401, 226)
    zone(d, 4, 8, 236, 148, "Distributed deployment  (dist/)")
    box(d, 14, 104, 100, 30, "gateway", "routes players")
    box(d, 130, 104, 100, 30, "workers", "run matches", fill=KEY_BG)
    box(d, 14, 22, 100, 34, "matchmaker", "+ supervisor")
    box(d, 130, 22, 100, 34, "Redis", "leases, queues")
    arrow(d, 114, 119, 130, 119)
    arrow(d, 180, 104, 180, 56, both=True)
    arrow(d, 114, 39, 130, 39, both=True)
    zone(d, 252, 8, 224, 148, "Tools around the same engine")
    box(d, 262, 104, 98, 34, "tournament", "agent vs agent")
    box(d, 368, 104, 98, 34, "learn/", "train the Oracle")
    box(d, 262, 22, 98, 34, "loadtest", "scale & failover")
    box(d, 368, 22, 98, 34, "build_app", "downloadable game")
    d.add(String(120, 82, "a worker = the game server + leases", fontName="Philo", fontSize=6.8, fillColor=AMBER,
                 textAnchor="middle"))
    return figure(d, "Figure 1 - The big picture: one engine and one set of agents, used by the server, the "
                     "distributed deployment and every tool.")


def d_layers():
    d = Drawing(DW, 250)
    rows = [
        (205, [("rules.py", "every number"), ("board.py", "hex geometry")]),
        (160, [("engine.py", "state, actions, dice, events")]),
        (115, [("agents/", "5 agents + evaluator"), ("runner.py", "safe matches"), ("store.py", "persistence")]),
        (70, [("tournament / learn/ / env", "experiments"), ("server/", "protocol, session, app"),
              ("replay / ops", "audit & operations")]),
        (25, [("matchmaking.py", "policy"), ("dist/", "coord, worker, gateway, matchmaker"),
              ("cluster / loadtest / __main__", "launchers")]),
    ]
    for y, items in rows:
        n = len(items)
        w = (DW - 20 - 12 * (n - 1)) / n
        for k, (t, s) in enumerate(items):
            box(d, 10 + k * (w + 12), y, w, 34, t, s, fill=KEY_BG if t in ("engine.py", "server/") else NODE_BG)
    for y in (205, 160, 115, 70):
        arrow(d, DW / 2, y - 1, DW / 2, y - 10, color=RULE)
    d.add(String(DW - 6, 242, "each layer uses only the ones above it", fontName="Philo", fontSize=7, fillColor=AMBER,
                 textAnchor="end"))
    return figure(d, "Figure 2 - Python package layers. Nothing below the engine knows about networking, and the "
                     "engine knows nothing about agents, servers or storage.")


def d_turn():
    d = Drawing(DW, 150)
    box(d, 6, 96, 92, 40, "new_game", "map + dice seed,\nevent schedule")
    box(d, 120, 96, 104, 40, "legal_actions", "what the current\nseat may do")
    box(d, 246, 96, 104, 40, "agent / human", "choose(observation)", fill=KEY_BG)
    box(d, 372, 96, 104, 40, "apply_action", "costs, dice, capture;\nsteps += 1")
    box(d, 372, 22, 104, 40, "_advance", "next active seat;\nround wrap")
    box(d, 246, 22, 104, 40, "_apply_events", "shift / block / dropout\n(hidden schedule)")
    box(d, 120, 22, 104, 40, "scores, winners", "20 per hex + 1 per coin")
    arrow(d, 98, 116, 120, 116)
    arrow(d, 224, 116, 246, 116)
    arrow(d, 350, 116, 372, 116)
    arrow(d, 424, 96, 424, 62)
    arrow(d, 372, 42, 350, 42, "new round")
    arrow(d, 298, 62, 172, 96, "loop until done", lx=230, ly=82)
    arrow(d, 372, 30, 224, 30, "round > 40", lx=300, ly=18)
    return figure(d, "Figure 3 - One turn in the engine. The same loop runs in the server, the headless runner, "
                     "the trainer and the learning environment.")


def d_agents():
    d = Drawing(DW, 170)
    box(d, 180, 126, 120, 34, "Agent  (base.py)", "reset(), choose(), label")
    box(d, 4, 66, 88, 36, "RandomAgent", "Wanderer")
    box(d, 100, 66, 100, 36, "StyledAgent", "coach picks a style")
    box(d, 208, 66, 100, 36, "GreedyAgent", "Warlord: lookahead", fill=KEY_BG)
    box(d, 316, 66, 70, 36, "features.py", "12 features,\nevaluate()", title_size=7.8)
    box(d, 394, 66, 86, 36, "PlannerAgent", "Strategist: rollouts", title_size=7.8)
    box(d, 150, 8, 110, 36, "AdaptiveAgent", "Tactician: BDI")
    box(d, 270, 8, 110, 36, "LearnerAgent", "Oracle: learned weights")
    box(d, 394, 8, 86, 36, "model_io.py", "load + verify", title_size=7.8)
    for x in (48, 150, 258, 437):
        arrow(d, 240, 126, x, 102, color=RULE)
    arrow(d, 240, 66, 205, 44, color=RULE)
    arrow(d, 276, 66, 325, 44, color=RULE)
    arrow(d, 308, 84, 316, 84, dash=[2, 2])
    arrow(d, 394, 84, 386, 84, dash=[2, 2])
    arrow(d, 380, 26, 394, 26, dash=[2, 2])
    d.add(String(DW - 4, 150, "solid: inherits   dashed: uses", fontName="Philo", fontSize=7, fillColor=AMBER,
                 textAnchor="end"))
    return figure(d, "Figure 4 - The agent family. Warlord, Tactician and Oracle share one move chooser and differ "
                     "in their weights; the Strategist plans with simulated futures; a StyledAgent plays a seat "
                     "with any of the four and lets a coach (LLM or rules) switch between them.")


def d_learning():
    d = Drawing(DW, 120)
    steps = [("trainer.py", "self-play games,\nTD(lambda) updates"), ("checkpoints", "held-out tests\nevery 250 games"),
             ("evaluate.py", "paired games vs the\nuntrained version"), ("registry.json", "every run recorded,\nstatus"),
             ("learner_best.json", "promoted only if\nthe gain is significant")]
    w = (DW - 20 - 4 * 14) / 5
    for k, (t, s) in enumerate(steps):
        box(d, 10 + k * (w + 14), 54, w, 46, t, s, fill=KEY_BG if k == 4 else NODE_BG)
        if k:
            arrow(d, 10 + k * (w + 14) - 14, 77, 10 + k * (w + 14), 77)
    box(d, DW - 10 - w, 4, w, 34, "LearnerAgent", "the Oracle in matches")
    arrow(d, DW - 10 - w / 2, 54, DW - 10 - w / 2, 38)
    d.add(String(10, 18, "pipeline.py runs the whole chain in one command and writes a report", fontName="Philo",
                 fontSize=7.2, fillColor=AMBER))
    return figure(d, "Figure 5 - How the Oracle is trained, tested and deployed.")


def d_tables():
    d = Drawing(DW, 190)
    box(d, 180, 128, 120, 52, "matches", "id, rules, seed, status,\nsettings, scores, final hash", fill=KEY_BG)
    kids = [("match_players", "who controls\neach seat"), ("actions", "every move,\nits state hash"),
            ("snapshots", "full state\neach round"), ("events", "shift, block,\ndropout"),
            ("seat_changes", "takeover,\nhandback"), ("agent_decisions", "inspector\ntraces"),
            ("rejections", "refused\nrequests")]
    w = (DW - 20 - 6 * 8) / 7
    for k, (t, s) in enumerate(kids):
        x = 10 + k * (w + 8)
        box(d, x, 30, w, 50, t, s, fill=KEY_BG if t == "actions" else NODE_BG, title_size=7.8)
        arrow(d, 240, 128, x + w / 2, 80, color=RULE)
    box(d, 360, 140, 110, 34, "players", "client id, display name")
    d.add(String(DW / 2, 10, "actions: primary key (match, seq)  -  replay = new_game(seed, rules) + actions in order, every hash checked",
                 fontName="Philo", fontSize=7.2, fillColor=AMBER, textAnchor="middle"))
    return figure(d, "Figure 6 - The match database. One schema for SQLite and PostgreSQL.")


def d_client():
    d = Drawing(DW, 230)
    box(d, 10, 186, 120, 34, "GameBootstrap", "the only scene component")
    box(d, 10, 130, 120, 40, "AppFlow", "canvases, screens, launcher,\ntransitions", fill=KEY_BG)
    box(d, 150, 186, 150, 34, "Screens (UI/)", "menu, lobby, find, join, settings")
    box(d, 150, 130, 150, 40, "GameController", "applies STATE/RESULT,\ninput, effects", fill=KEY_BG)
    box(d, 320, 186, 150, 34, "LocalServerLauncher", "starts Server/hexquest-server")
    box(d, 320, 130, 150, 40, "IGameConnection", "the only way to the server")
    box(d, 320, 70, 70, 40, "WebSocket", "reconnect,\nversions", title_size=7.8)
    box(d, 395, 70, 75, 40, "Mock / Replay", "offline, Chronicles", title_size=7.8)
    box(d, 10, 70, 140, 40, "HudController", "plate, action bar, feed,\ncaption, seats")
    box(d, 160, 70, 140, 40, "DiceTray, Inspector", "dice animation,\nagent decisions")
    box(d, 10, 10, 290, 40, "HexGridView - CellView - LeaderView - FxManager - CameraController",
        "the board, territory colours, heroes, effects", title_size=7.8)
    arrow(d, 70, 186, 70, 170)
    arrow(d, 130, 160, 150, 160)
    arrow(d, 130, 200, 150, 200)
    arrow(d, 300, 150, 320, 150, both=True)
    arrow(d, 360, 130, 355, 110)
    arrow(d, 420, 130, 430, 110)
    arrow(d, 200, 130, 100, 110, color=RULE)
    arrow(d, 225, 130, 225, 110, color=RULE)
    arrow(d, 155, 130, 155, 50, color=RULE)
    return figure(d, "Figure 10 - The Unity client. Everything is built in code from one bootstrap component "
                     "(AppFlow also starts the LocalServerLauncher); the GameController never knows which kind of "
                     "connection it talks to.")


def d_build():
    d = Drawing(DW, 150)
    box(d, 10, 96, 120, 40, "backend/ (Python)", "server, agents, models")
    box(d, 10, 30, 120, 40, "Assets/ (Unity)", "the game client")
    box(d, 160, 96, 140, 40, "PyInstaller", "hexquest-server.exe\n(Python + Oracle inside)")
    box(d, 160, 30, 140, 40, "BuildStandalone.cs", "Unity batch build,\nicon applied")
    box(d, 330, 60, 140, 46, "Build/HexQuest/", "HexQuest.exe\nServer/hexquest-server.exe", fill=KEY_BG)
    box(d, 330, 4, 140, 30, "HexQuest-Windows.zip", "")
    arrow(d, 130, 116, 160, 116)
    arrow(d, 130, 50, 160, 50)
    arrow(d, 300, 116, 330, 92)
    arrow(d, 300, 50, 330, 74)
    arrow(d, 400, 60, 400, 34)
    d.add(String(230, 140, "tools/build_app.py runs all of it", fontName="Philo", fontSize=7.2, fillColor=AMBER,
                 textAnchor="middle"))
    return figure(d, "Figure 12 - Building the downloadable game.")


# ---------------------------------------------------------------------------- file tree

DESC = {
    "Assets/": "the Unity game",
    "Assets/Scripts/": "all client code (C#), built in code - no hand-made prefabs",
    "Assets/Scripts/Art/": "sprite loading from the generated art manifest",
    "Assets/Scripts/Audio/": "music and sound effects",
    "Assets/Scripts/Core/": "hex coordinates (axial), neighbours, distance, world mapping",
    "Assets/Scripts/Data/": "Models.cs: every message, field for field with the server",
    "Assets/Scripts/Game/": "AppFlow, GameController, settings, the bundled-server launcher",
    "Assets/Scripts/Net/": "IGameConnection and its three implementations",
    "Assets/Scripts/UI/": "every screen, the HUD, dice tray, inspector, UI toolkit",
    "Assets/Scripts/View/": "the board: cells, heroes, water, effects, camera, colours",
    "Assets/Editor/": "build script for the downloadable game, art importer",
    "Assets/Resources/": "generated art, audio, fonts (loaded at run time)",
    "Assets/Icon/": "the app icon (generated)",
    "Assets/Scenes/": "SampleScene: holds only GameBootstrap",
    "backend/": "the Python side",
    "backend/hexquest/": "the package: rules, engine, agents, server, distribution, tools",
    "backend/hexquest/agents/": "the six computer players, their shared evaluator and agent types",
    "backend/hexquest/learn/": "training, evaluation and the promotion pipeline for the Oracle",
    "backend/hexquest/server/": "the game server: wire protocol, matches, HTTP + WebSocket app",
    "backend/hexquest/dist/": "the distributed deployment: coordination, worker, gateway, matchmaker",
    "backend/tests/": "pytest suite (121 tests + 2 PostgreSQL tests)",
    "backend/deploy/": "PostgreSQL primary and hot-standby setup scripts",
    "backend/models/": "the deployed Oracle, its registry and every training run",
    "backend/reports/": "tournament, training and performance reports",
    "backend/data/": "saved matches (not in Git)",
    "tools/": "art/audio/icon generators, the app build, these PDFs",
    "images/": "README screenshots",
    ".github/workflows/": "CI: tests, PostgreSQL, Docker, failover check",
}
FILE_DESC = {
    "rules.py": "RulesConfig: every number, versioned (1.1.0)",
    "board.py": "hex board geometry, cached per radius",
    "engine.py": "GameState, legal actions, apply, dice, events, hash",
    "runner.py": "request_action safety wrapper, play_match",
    "tournament.py": "agent-vs-agent tournaments, reports",
    "stats.py": "Wilson and mean confidence intervals",
    "env.py": "PettingZoo-style learning environment",
    "store.py": "MatchStore (SQLite/PostgreSQL), rebuild, replay",
    "replay.py": "list / show / export / verify saved matches",
    "ops.py": "backup, restore, check, smoke test",
    "matchmaking.py": "ticket grouping policy",
    "cluster.py": "start any distributed role or a whole cluster",
    "loadtest.py": "load tests, scaling experiments, audits",
    "__main__.py": "single entry point; the bundled server",
    "base.py": "Agent interface",
    "features.py": "12 features + evaluate()",
    "common.py": "expected_value, playout policy",
    "random_agent.py": "Wanderer",
    "greedy.py": "Warlord",
    "planner.py": "Strategist",
    "adaptive.py": "Tactician (BDI)",
    "styled.py": "coached playing styles (StyledAgent)",
    "llm.py": "Groq client, API key from .env",
    "crdt.py": "grow-only counters, the Hall of Fame",
    "rulebook.py": "Ask the Rulebook (BM25 retrieval)",
    "gametheory.py": "payoff matrix, equilibria",
    "distributed.py": "parameter-server training",
    "learner.py": "Oracle",
    "model_io.py": "save/load/verify model files",
    "trainer.py": "TD(lambda) self-play training",
    "evaluate.py": "paired evaluation",
    "pipeline.py": "train, test, register, promote",
    "protocol.py": "message builders and parsing",
    "session.py": "Match, MatchManager, group commit",
    "app.py": "FastAPI app, routes, local matchmaker",
    "coord.py": "Redis keys: leases, queues, leader",
    "worker.py": "worker runtime: heartbeat, fencing",
    "gateway.py": "client routing and failover",
    "matchmaker.py": "matchmaking + failure supervisor",
    "build_app.py": "one-command downloadable game build",
    "make_icon.py": "draws the hex icon",
    "make_docs_pdf.py": "the documentation PDF",
    "make_code_guide_pdf.py": "this guide",
}


def file_tree():
    files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                           capture_output=True, text=True).stdout.split("\n")
    keep = []
    for f in files:
        if not f or f.endswith(".meta") or f.startswith(("Packages/", "ProjectSettings/", "Assets/Resources/",
                                                          "Assets/Welcome/", "Assets/Settings/", "backend/models/runs/",
                                                          "backend/reports/", "images/", "tools/fonts/")):
            continue
        if f.endswith((".png", ".asset", ".unity", ".slnx")) and not f.startswith("Assets/Icon/"):
            continue
        keep.append(f)
    tree = {}
    for f in keep:
        node = tree
        for part in f.split("/")[:-1]:
            node = node.setdefault(part + "/", {})
        node.setdefault("__files__", []).append(f.split("/")[-1])
    out = []

    def walk(node, prefix, path):
        dirs = sorted(k for k in node if k != "__files__")
        fl = sorted(node.get("__files__", []))
        entries = [(d, True) for d in dirs] + [(f, False) for f in fl]
        for k, (name, is_dir) in enumerate(entries):
            last = k == len(entries) - 1
            branch = "`-- " if last else "|-- "
            full = path + name
            desc = DESC.get(full) if is_dir else FILE_DESC.get(name)
            if not is_dir and name.endswith(".cs"):
                desc = None
            out.append((prefix + branch + name, desc))
            if is_dir:
                walk(node[name], prefix + ("    " if last else "|   "), full)
    walk(tree, "", "")
    # collapse long C# file lists into one line per folder
    rows = []
    for text, desc in out:
        rows.append((text, desc))
    extra = [("Assets/Resources/  Art/, Audio/, Fonts/", "generated sprites, music and sounds; the game's fonts"),
             ("backend/models/runs/, backend/reports/", "one folder per training run; generated reports")]
    return rows, extra


def tree_flowables():
    rows, extra = file_tree()
    data = []
    for text, desc in rows:
        data.append([Paragraph(_esc(text).replace(" ", "&nbsp;"), TREE),
                     Paragraph(_esc(desc) if desc else "", ParagraphStyle("td", parent=S["cell"], fontSize=8,
                                                                         leading=10.2, textColor=SOFT))])
    t = Table(data, colWidths=[80 * mm, W - 2 * M - 80 * mm], repeatRows=0)
    t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                           ("LEFTPADDING", (0, 0), (-1, -1), 2), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    out = [t, Spacer(1, 6), Paragraph("Not listed line by line:", S["h3"])]
    out += [Paragraph(f"\u2022 <font name=\"Courier\" size=\"8.6\">{_esc(a)}</font>: {b}", S["bullet"]) for a, b in extra]
    return out


# ---------------------------------------------------------------------------- the text

def P(t):
    return Paragraph(inline(t), S["body"])


def B(items):
    return [Paragraph(inline(t), S["bullet"], bulletText="\u2022") for t in items]


def N(t):
    """A note under a code excerpt."""
    box_ = Table([[Paragraph(inline(t), NOTE)]], colWidths=[W - 2 * M])
    box_.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                              ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                              ("LINEBEFORE", (0, 0), (0, -1), 1.6, AMBER)]))
    return [Spacer(1, 3), box_, Spacer(1, 9)]


def T(md_rows):
    return table(md_rows)


def H1(t):
    return heading(t, 1)


def H2(t):
    return heading(t, 2)


def SNIP(title, flow, note):
    return [CondPageBreak(60 * mm), Paragraph(inline(title), S["h3"]), flow] + N(note)


def content():
    s = []
    # ------------------------------------------------------------------ 1
    s += H1("1. The big picture")
    s += [P("HexQuest is one game with two halves that share the same core. The **Python backend** owns the "
            "rules, the computer players, saving and the network server; the **Unity client** is only a window "
            "onto a match: it draws what the server says and sends what the player chooses. Every rule is decided "
            "on the server, so a human, a computer player or a test bot all play exactly the same game."),
          d_overview(),
          P("Three ideas hold the whole codebase together:")]
    s += B(["**One deterministic engine.** `engine.py` is the only implementation of the rules. Given a seed and "
            "a list of actions it always produces the same game, so every match can be saved as its seed plus its "
            "moves and replayed exactly. The server, the tournaments, the trainer, the learning environment, the "
            "replay viewer and the load tester all call the same functions.",
            "**One authoritative copy of each match.** The server (or, in the distributed version, exactly one "
            "worker) owns a match. It applies moves one at a time, saves each move, and only then announces it. "
            "Clients never change game state; they receive numbered updates.",
            "**Everything behind interfaces.** Agents share one `choose()` method; the client talks to an "
            "`IGameConnection` that may be the real server, the offline mock or a replay; the store speaks SQLite "
            "or PostgreSQL; the match manager may or may not have a cluster `ownership` object. Each piece can be "
            "swapped or tested on its own."])
    s += [P("The following chapters go from the bottom up: rules and engine, agents and learning, storage, the "
            "server, the distributed deployment, the Unity client, and finally the build, tests and tooling. "
            "Code excerpts are copied from the source files when this guide is built; each one names its file "
            "and lines.")]

    # ------------------------------------------------------------------ 2
    s += H1("2. File structure")
    s += [P("The repository has two roots: `Assets/` is the Unity project and `backend/` is the Python package. "
            "`tools/` holds the generators and build scripts. Generated assets, Unity metadata (`.meta`) and data "
            "folders are summarised at the end instead of being listed one by one.")]
    s += tree_flowables()
    s += H2("How the Python package is layered")
    s += [d_layers(),
          P("The layering is strict in one direction. `rules.py` has no imports from the project; `engine.py` "
            "imports only rules and board; agents import the engine; `runner.py`, `store.py` and the server build "
            "on agents and engine; the distributed package builds on the server. This is why the engine can be "
            "reused by the training environment and the load tester without dragging in networking.")]

    # ------------------------------------------------------------------ 3
    s += H1("3. Rules and the game engine")
    s += [P("`rules.py` defines `RulesConfig`, a frozen dataclass with every number in the game and a "
            "`RULES_VERSION` (1.1.0). Every saved match stores its full rules, so old matches still replay after "
            "a rules change, and trained Oracle models record the rules version they were trained on."),
          P("`board.py` builds the hex board once per radius: axial coordinates, the six-neighbour list of every "
            "cell, start corners and distances. `engine.py` holds the game itself."),
          d_turn()]
    s += SNIP("Deterministic dice: a splitmix64 stream inside the state",
              py("engine.py", "_splitmix"),
              "The dice are not Python's `random` module: they come from a counter-based generator whose whole "
              "state is one integer, `GameState.rng`. Copying a state copies its dice, so `clone()` is cheap, "
              "and the same seed with the same actions always rolls the same numbers. This is the foundation of "
              "replay, of the hash checks in the database and of failover (a rebuilt match continues with exactly "
              "the dice it would have had).")
    s += SNIP("Applying an action - the attack branch",
              py("engine.py", "apply_action", drop_doc=True),
              "`apply_action` trusts its caller: legality is checked once, by `legal_actions`, before anyone gets "
              "here. An attack rolls one die per soldier on each side from the shared stream; ties go to the "
              "defender; a win moves all but one attacker into the captured hex. It returns `(atk, dfn, won)` so "
              "the server can report the dice, and `advance=False` lets the trainer and agents look at the "
              "position right after a move, before the turn passes.")
    s += SNIP("What an agent may see",
              py("engine.py", "observation"),
              "Fairness is enforced in one place. An observation is the full public board with the two secrets "
              "removed: the event schedule (future surprises) and the dice state (future rolls). Agents only ever "
              "receive observations, so none of them can peek. Agents that need to imagine dice (Warlord, "
              "Strategist) draw their own random numbers.")
    s += SNIP("The state hash used for every integrity check",
              py("engine.py", "state_hash"),
              "Every saved move stores the hash of the state after it. Replay, restart recovery and failover "
              "recompute the hash at every step and refuse to continue if one differs, so a corrupted or edited "
              "log is detected instead of silently producing a different game.")

    # ------------------------------------------------------------------ 4
    s += H1("4. The computer players")
    s += [d_agents(),
          P("Every agent implements `reset(match_info)` and `choose(obs, seat, legal, deadline)` and fills "
            "`last_trace` with what it considered; the server sends that trace to the Agent Inspector. "
            "`agents/__init__.py` maps specs (`greedy`, `planner`, ...) to classes, to the names players see "
            "(Warlord, Strategist, ...) and to their agent type, which the Inspector shows."),
          T(["| Agent | Type | Architecture |", "|---|---|---|",
             "| Wanderer | random baseline | none |",
             "| Warlord | utility-based | one-step lookahead |",
             "| Strategist | goal-based, with a world model | Monte Carlo planning |",
             "| Tactician | model-based, utility-based | BDI |",
             "| Oracle | learning agent | lookahead with learned utility |",
             "| Any of the four, coached | hybrid (meta-level) | a coach (LLM or rules) chooses which agent acts |"]),
          P("**The shared evaluator** (`features.py`) scores a position for one seat as a weighted sum of 12 "
            "features: cell share and lead, resources, projected score margin (the actual goal), income where "
            "the hero stands, owned deposits, garrison, exposed cells, attack options, expandable cells, an "
            "early-game upgrade term and a late-game resource term. Warlord uses hand-tuned weights, the "
            "Tactician re-weights them during a match, and the Oracle learns them."),
          T(["| # | Feature (`FEATURE_NAMES`) | Measures, for this seat | Weight |", "|---|---|---|---|",
             "| 1 | `cell_share` | my hexes / board size | 2.0 |",
             "| 2 | `cell_lead` | my hexes - best rival's, / board size | 2.0 |",
             "| 3 | `resources` | coins / `resource_unit` (60) | 0.5 |",
             "| 4 | `score_margin` | my score formula - best rival's, / `score_unit` (200) | 10.0 |",
             "| 5 | `income_here` | Gather yield on my hero's hex / `income_unit` (14) | 0.6 |",
             "| 6 | `owned_deposit` | deposits on my hexes / (5 x `start_deposit`) | 1.0 |",
             "| 7 | `garrison` | soldiers on my hexes / (board size / 2) | 3.0 |",
             "| 8 | `exposed` | my hexes next to an enemy hex with >= soldiers / 8 | -2.0 |",
             "| 9 | `attack_options` | my hexes that out-garrison an enemy neighbour / 8 | 1.5 |",
             "| 10 | `expandable` | claimable neutral hexes / 12 | 0.8 |",
             "| 11 | `upgrade_early` | gather level x (1 - progress) | 1.5 |",
             "| 12 | `late_resources` | coins / 60 x progress | 0.0 |"]),
          P("The weights are `DEFAULT_WEIGHTS`. `features()` computes all 12 in one pass over the board and `evaluate()` is their dot product with "
            "the weights. The divisions keep the features on similar scales. `DEFAULT_WEIGHTS` are hand-tuned: "
            "`score_margin` dominates because it decides the match, and `exposed` is the only penalty. The "
            "Oracle's training starts from them; its learned weights are stored in `models/learner_best.json`.")]
    s += SNIP("Valuing a move when dice are unknown",
              py("agents/common.py", "expected_value"),
              "Agents never see the real dice stream, so an attack is valued by sampling several possible rolls "
              "with the agent's own random generator and averaging the resulting positions. Every other action is "
              "deterministic and evaluated once. `advance=False` keeps the evaluation inside the same round.")
    s += SNIP("Warlord: one-step lookahead (also the core of Tactician and Oracle)",
              py("agents/greedy.py", "GreedyAgent.choose"),
              "The whole Warlord is this loop. `action_bias` is a hook that returns zero here; the Tactician "
              "overrides it to prefer retaliation or attacks on the leader. The tiny random tie-break keeps "
              "choices reproducible for a given seed, and the trace records every candidate's value for the "
              "inspector.")
    s += SNIP("Strategist: flat Monte Carlo with a shortlist",
              py("agents/planner.py", "PlannerAgent.choose"),
              "The Strategist first shortlists the best actions by one-step value, then plays many short random "
              "futures from each (rollouts), all candidates sharing the same dice for each rollout (common random "
              "numbers, which cuts noise). It is by far the most expensive agent - about 170 ms per decision early "
              "in a game and much more later - which is why the server gives agent thinking its own queue "
              "(section 7).")
    s += SNIP("Tactician: beliefs, desires, intention",
              py("agents/adaptive.py", "AdaptiveAgent.deliberate", drop_doc=True, end="self.weights = tuple(w)"),
              "Beliefs are the rival profiles that `adapt()` updates every turn from the public board. "
              "`generate_desires()` scores six options from them (defend, retaliate, expand, enrich, exploit a "
              "dropout, grow). The agent keeps its intention for up to four turns while it stays relevant, and "
              "reconsiders early only when the world changes (it is attacked, a seat drops out, a deposit "
              "shifts). The intention's plan emphasises the evaluator features that serve it; the shared one-step "
              "lookahead then picks the deed.")
    s += SNIP("Oracle: learned weights with a safety net",
              py("agents/learner.py", "LearnerAgent.choose"),
              "At match time exploration is off (`epsilon = 0`) and the weights are frozen, so results are "
              "repeatable. A crash or an overrun deadline never costs the Oracle its turn: it falls back to the "
              "Warlord's choice for that move and records why.")
    s += SNIP("Changing style during a match: the coached agent",
              py("agents/styled.py", "StyledAgent.choose"),
              "`seat_agent()` wraps a lobby seat in a StyledAgent when the lobby's style coach is on (the Wanderer "
              "is never wrapped). Every 4 rounds, or sooner after losing 2 hexes, `_consult` builds a plain "
              "description of the public position (`situation()`, `describe()`) and asks the coach for one of "
              "the four styles. The chosen style's own agent (created once and kept, with its memory) then makes "
              "the move under the remaining deadline. The trace gains a `style` section for the Inspector, and "
              "`pop_style_change()` lets the server announce a switch as a `style_change` EVENT.")
    s += SNIP("The LLM coach and its fallback",
              py("agents/styled.py", "LLMCoach.decide"),
              "The system prompt describes the game and the four styles and asks for JSON only "
              "(`{\"style\": ..., \"reason\": ...}`). `llm.GroqClient.chat_json` posts one OpenAI-style chat "
              "request to Groq in JSON mode with only the standard library, within about 3 seconds. A missing "
              "key, a network error, an HTTP error or an unknown style raises `LLMError`, and the deterministic "
              "`RuleCoach` decides instead; the trace records why. After a service error the client rests for a "
              "minute so turns do not keep waiting on a service that is down.")
    s += SNIP("Where the key comes from",
              py("llm.py", "setting"),
              "The environment wins; otherwise a `.env` file in the working folder, in `backend/`, or next to the "
              "bundled server and the game (`HexQuest.exe`). Docker Compose passes `GROQ_API_KEY` from "
              "`backend/.env` to the containers; `.dockerignore` and `.gitignore` keep the file out of images and "
              "Git. `/health` reports whether a key was found.")
    s += [CondPageBreak(70 * mm), Paragraph("Getting and adding the Groq API key", S["h3"]),
          P("Without a key everything works and the rule coach decides. To use the LLM coach:")]
    s += [Paragraph(inline(t), S["bullet"], bulletText=f"{k}.") for k, t in enumerate([
        "Sign up or log in at https://console.groq.com (free), open **API Keys** "
        "(https://console.groq.com/keys) and click **Create API Key**.",
        "Copy the key at once: it starts with `gsk_` and is shown only once. Keep it private.",
        "In Git Bash, in `backend/`, run `notepad .env` and let Notepad create the file. The name is exactly "
        "`.env`, with no `.txt`.",
        "Write one line, `GROQ_API_KEY=gsk_...` (no spaces, no quotes), optionally `GROQ_MODEL=...` on a "
        "second line, and save.",
        "For the downloadable game, copy the file next to `HexQuest.exe` (`cp backend/.env Build/HexQuest/.env`). "
        "Docker Compose reads `backend/.env` itself.",
        "Restart the server, the game or `docker compose up -d`, and open http://127.0.0.1:8765/health: "
        "`llm.configured` must be `true`. A `last_error` of `HTTP 401` means a wrong key, `HTTP 404` a retired "
        "model (change `GROQ_MODEL`), `HTTP 429` the free-tier rate limit.",
    ], 1)]
    s += [Spacer(1, 6)]
    s += SNIP("Refusing a damaged model",
              py("agents/model_io.py", "load_model"),
              "A model file stores its feature names, weights and a `model_id` derived from the weights. Any "
              "mismatch (edited file, different code version) raises, and `resolve_model` then plays with the "
              "hand-tuned weights under the name `fallback-greedy`, which is visible in the Inspector.")
    s += SNIP("Asking an agent for a move, safely",
              py("runner.py", "request_action"),
              "Both the server and every headless tool call agents through this wrapper. A crash, an illegal "
              "action or a decision slower than 1.5 times its budget all become a Pass with the reason recorded, "
              "so a broken agent can lose turns but can never break a match. After repeated failures the caller "
              "removes the seat.")

    # ------------------------------------------------------------------ 5
    s += H1("5. Learning and experiments")
    s += [d_learning(),
          P("`learn/trainer.py` plays thousands of games in which the Oracle picks the best-valued position "
            "(exploring with a small probability), records the features of every position it created, and after "
            "each game moves its weights towards the real outcome. The goal feature (score margin) is frozen so "
            "the agent cannot learn to ignore the score.")]
    s += SNIP("TD(lambda) targets and the weight update",
              py("learn/trainer.py", "update_weights"),
              "Each position's target is a lambda-return blending the final result with the next position's "
              "value (`lambda_targets`, just above this function). The update is plain gradient descent on the "
              "squared error of a linear model, with error clipping and an optional pull back towards the "
              "starting weights.")
    s += SNIP("Deciding whether a new model is really better",
              py("learn/evaluate.py", "paired_improvement"),
              "Old and new weights play the same held-out map seeds from the same seats against the same "
              "opponent, so map and dice luck cancel out. The per-game margin differences give a 95% confidence "
              "interval; `pipeline.py` promotes a run only when that interval is entirely above zero.")
    s += SNIP("Training on several processes: the parameter server",
              py("learn/distributed.py", "ParameterServer"),
              "`learn/distributed.py` keeps the weights in one process. Workers take a copy, play a few self-play "
              "games each and send back an averaged gradient. In `sync` mode every step waits for all workers and "
              "averages their gradients (like all-reduce); in `async` mode each gradient is applied when it "
              "arrives and its staleness (how many updates happened meanwhile) is recorded.")
    s += SNIP("Agents as strategies: finding the equilibrium",
              py("gametheory.py", "fictitious_play"),
              "`gametheory.py` plays every pair of agents on paired maps to build a win-rate payoff matrix, then "
              "finds best responses, iterated elimination of dominated agents, pure Nash equilibria and, with "
              "fictitious play, the mixed equilibrium. The result is in `backend/reports/game_theory.md`: the "
              "Oracle is the only equilibrium.")
    s += [P("`tournament.py` plays every agent in every seat over many seeds (optionally in parallel processes) "
            "and reports win rates with Wilson confidence intervals (`stats.py`), score margins, territory, "
            "resource efficiency, decision latency and failures. `env.py` wraps the engine as a PettingZoo-style "
            "environment with fixed-size observations and action masks, so outside learning libraries can train "
            "on the real rules.")]

    # ------------------------------------------------------------------ 6
    s += H1("6. Saving, replaying and recovering")
    s += [d_tables(),
          P("`store.py` is the only code that talks to the database. Writes go through small methods "
            "(`create_match`, `log_action`, `snapshot`, `finish_match`, ...); reads return plain dictionaries. "
            "The same SQL runs on SQLite and PostgreSQL: placeholders and column types are translated, and "
            "upserts use `ON CONFLICT`, which both accept.")]
    s += SNIP("Transactions that nest (the basis of group commit)",
              py("store.py", "MatchStore._tx"),
              "Every write method opens `_tx()`. Only the outermost block commits, so the server's group-commit "
              "writer can wrap many matches' writes in one transaction while the individual methods stay "
              "unchanged. A PostgreSQL connection that dropped is reconnected once.")
    s += SNIP("Rebuilding a match from the log",
              py("store.py", "rebuild_state", drop_doc=True),
              "This is restart recovery and failover in one function: load the last snapshot, check its hash, "
              "then re-apply every later action and check each resulting hash. The `(match_id, seq)` primary key "
              "on `actions` also guarantees that two servers can never both save move N of the same match.")
    s += [P("**Exactly-once moves.** `log_action` saves the move's request id in `applied_requests` in the same "
            "transaction as the move, with `(match_id, request_id)` as the primary key. A worker that restores a "
            "match reloads these ids, so a move the client resends after a failover is refused as a duplicate "
            "instead of being played twice.")]
    s += SNIP("Reading from the hot standby without losing your own writes",
              py("store.py", "ReplicaReads._source", drop_doc=True),
              "History pages read a PostgreSQL hot standby when `HEXQUEST_READ_DB` is set. A match is served by "
              "the standby only once the standby shows it finished: replication replays commits in order, so its "
              "moves are then all there. Anything else, or any standby error, goes to the primary.")
    s += [P("`replay.py` lists, shows, exports and verifies saved matches from the command line, and the "
            "server's `/matches/{id}/replay` endpoint turns the same replay into frames for the Chronicles "
            "screen. `ops.py` provides backup (SQLite online backup API), restore, an integrity-and-replay check "
            "and a post-deploy smoke test.")]

    # ------------------------------------------------------------------ 7
    s += H1("7. The game server")
    s += [P("The server is three modules. `protocol.py` builds every message exactly as the Unity models expect "
            "(field names, nesting and integer enums) and parses incoming actions. `session.py` holds the "
            "matches. `app.py` is the FastAPI application: the WebSocket endpoint, read-only HTTP routes for "
            "menus and operations, and an in-process matchmaker for the single-server mode."),
          P("**A match lives on the server, not on a socket.** Connections attach to a `Match` and detach from "
            "it; when they drop, the match keeps going. Each human seat belongs to whoever holds its secret seat "
            "token (only a hash is stored), which is how a reconnecting client, a friend joining with a code, or "
            "a matchmade player claims a seat."),
          sequence(["Unity client", "app.py", "Match (session)", "Writer thread", "Database"],
                   [(0, 1, "ACTION {turn_id, request_id, ...}"), (1, 2, "handle_action: validate"),
                    (2, 2, "wake the driver with the move"), (2, 2, "_apply: lease check, apply_action"),
                    (2, 3, "submit(action, events, snapshot)"), (3, 4, "one transaction for queued writes"),
                    (4, 3, "committed", True), (3, 2, "resume", True),
                    (2, 0, "RESULT {seq}, EVENT, DECISION, STATE {version}", True),
                    (0, 0, "drop stale versions, animate")],
                   caption="Figure 7 - Life of one move. Nothing is announced before it is durable.")]
    s += SNIP("Speech acts: a performative on every message",
              py("server/protocol.py", "performative"),
              "Every outgoing message is stamped once on its way out (`stamp`): moves and seat changes are "
              "`request`s, the server answers `agree` or `refuse`, state, events and agent decisions are "
              "`inform`, errors are `failure`. The Unity models carry the same field.")
    s += SNIP("The driver: the only code that changes a match",
              py("server/session.py", "Match.run", end="except asyncio.CancelledError"),
              "One asyncio task per match plays it turn by turn. It decides how the current seat is played - by "
              "its agent, by the autopilot, by a connected human (waiting with a deadline) or as an absent seat "
              "(grace period, then Pass) - and loops until the game ends. Because only this task changes state, "
              "there are no races between turns, timers, seat changes and network messages.")
    s += SNIP("Validating a player's move",
              py("server/session.py", "Match.handle_action", end="self.waiting[1].set_result"),
              "Every request is checked in a fixed order: the match is running, the request id is new "
              "(idempotency), it names the current turn and state revision (no stale clicks), it comes from the "
              "owner of the seat whose turn it is, the turn is still open, and the move is legal. A refusal is "
              "logged with a stable code and the client is sent a fresh state. An accepted move is handed to the "
              "driver through a future, never applied here.")
    s += SNIP("Persist before broadcast",
              py("server/session.py", "Match._apply", end="await self.broadcast(res)"),
              "The heart of consistency. The new state is computed on a copy; the move, any events and the round "
              "snapshot are written; only after the write succeeds does the copy become the match state and the "
              "result go out. `_check_lease` first makes sure this server still owns the match (section 8). If "
              "the write fails, a `PersistenceError` pauses the match instead of continuing with history that "
              "was never saved.")
    s += SNIP("Group commit: one writer thread for all matches",
              py("server/session.py", "GroupCommitWriter._run"),
              "Database writes never run on the event loop (a slow or locked database would otherwise freeze "
              "heartbeats and every other match). Matches queue their writes; the writer takes whatever is "
              "queued, commits it in one transaction and wakes each match. If a batch fails it retries the units "
              "one by one, so one bad write (for example a duplicate move number) fails alone.")
    s += SNIP("Restoring a match only with its lease",
              py("server/session.py", "MatchManager.locate"),
              "When a player joins a match this server does not have in memory, it is rebuilt from the database - "
              "but in the distributed deployment only after winning the match's lease, so two servers can never "
              "both restore it. A per-match lock stops the supervisor and a gateway from restoring the same match "
              "twice on one server.")
    s += SNIP("Ask the Rulebook: retrieval before generation",
              py("rulebook.py", "ask", drop_doc=True),
              "The rulebook passages are generated from the live `RulesConfig`, so every number is current. BM25 "
              "finds the best passages; below a minimum score the answer is that the rulebook does not cover the "
              "question. The answer is quoted from the passages, or rewritten by an optional language model that "
              "may use only those passages; if that fails, the quoted answer is used.")
    s += [P("Other responsibilities of `session.py`:")]
    s += B(["**Seat control:** takeover and handback only between turns (refused with `mid_turn` while that seat's "
            "agent is thinking), host-authorised, every request logged.",
            "**Autopilot:** a Warlord plays a disconnected or repeatedly timed-out human until they return.",
            "**Agent thinking queue:** agent decisions run on a small thread pool (one thread by default), so many "
            "matches' Strategists queue instead of all slowing down together.",
            "**Matchmade starts:** a matchmade match waits up to 15 s for its reserved players before the first "
            "turn.",
            "**Hall of Fame:** when a match completes, `record_champions` adds the winner to this server's own "
            "counter (section 8)."])

    # ------------------------------------------------------------------ 8
    s += H1("8. The distributed deployment")
    s += [P("The distributed version splits the server into processes that can run on different machines. "
            "The game protocol does not change: a client cannot tell whether it is talking to the single server "
            "or to a gateway."),
          T(["| Process | Module | Job |", "|---|---|---|",
             "| Gateway | `dist/gateway.py` | Accepts every client socket, finds the worker that owns the client's match, proxies messages both ways, and moves the client if that worker fails |",
             "| Worker | `dist/worker.py` + the server | Runs matches (it *is* the game server with an `ownership` object), heartbeats its load, renews its leases, executes commands |",
             "| Matchmaker | `dist/matchmaker.py` | Leader-elected; forms matches from tickets and restarts orphaned matches on live workers |",
             "| Coordination | `dist/coord.py` | All Redis keys: worker registry, match leases, command queues, tickets, gateway inboxes, leader lease |",
             "| Launcher | `cluster.py` | Starts any role, or a whole local cluster with an embedded Redis stand-in |"])]
    s += SNIP("Taking over a match: leases in Redis",
              py("dist/coord.py", "Coordinator.acquire"),
              "A lease is a Redis key with an expiry. `SET ... NX` makes taking a free lease atomic, so of two "
              "workers racing for an orphaned match exactly one wins. Every acquisition increments an epoch "
              "counter for auditing. `renew()` (next to it) extends a worker's leases every second and reports any "
              "that now belong to someone else.")
    s += SNIP("Self-fencing in the worker heartbeat",
              py("dist/worker.py", "WorkerRuntime._heartbeat"),
              "Each heartbeat publishes the worker's load and renews its leases. A lease found in another worker's "
              "hands evicts the local copy at once. If the worker cannot reach Redis for most of a lease period, "
              "it stops all its matches itself, because the supervisor may already be restarting them elsewhere. "
              "Together with the lease check before every save and the database's unique move numbers, this rules "
              "out two live copies of a match.")
    s += SNIP("Placing a matchmade match: Contract Net",
              py("dist/matchmaker.py", "MatchmakerService.call_for_proposals"),
              "The matchmaker sends a call for proposals (`cfp`) to every live worker. Each answers within a "
              "second with `propose` and a cost, or `refuse` when it is full or shutting down (`worker.bid`). The "
              "cheapest bid is awarded the match; if that worker cannot create it, the next bid is tried, and the "
              "losers are told `reject-proposal`. Set `HEXQUEST_PLACEMENT=p2c` to use power of two choices instead.")
    s += SNIP("Choosing a worker quickly: power of two choices",
              py("dist/coord.py", "pick_worker"),
              "Used for lobby matches and recovery, where speed matters more than a precise bid. Load reports are "
              "up to a heartbeat old. Always choosing the least-loaded worker sent every match that "
              "started in the same second to the same worker; picking two eligible workers at random and taking "
              "the less loaded one spreads them, and `recent` counts placements the caller made since the last "
              "report.")
    s += [sequence(["Player", "Gateway", "Redis", "Matchmaker", "Worker"],
                   [(0, 1, "QUEUE {players, fill_after}"), (1, 2, "ticket + alive key"),
                    (1, 0, "QUEUED (every second)", True), (3, 2, "read tickets, form_matches"),
                    (3, 2, "remove tickets (claim them)"), (3, 4, "cfp: bid for this match?"),
                    (4, 3, "propose {cost}", True), (3, 4, "accept-proposal: create match"),
                    (4, 3, "match id + seat tokens", True), (3, 2, "push MATCH_FOUND to gateway inbox"),
                    (1, 0, "MATCH_FOUND {match_id, token}", True), (0, 1, "JOIN {token}"),
                    (1, 4, "proxy to the owner"), (4, 0, "JOINED, SNAPSHOT", True)],
                   caption="Figure 8 - Matchmaking across the cluster.")]
    s += SNIP("Grouping waiting players",
              py("matchmaking.py", "form_matches"),
              "A pure function of the tickets and the clock, shared by the single server and the matchmaker "
              "service and unit-tested without any network: full tables first (oldest first), then, once the "
              "oldest waiting player has waited long enough, a smaller group whose empty seats computer players "
              "will fill.")
    s += SNIP("The matchmaker never seats a player twice",
              py("dist/matchmaker.py", "MatchmakerService.match_tick", start="for group in groups"),
              "Tickets are removed from Redis before the match is created; if any removal fails (the player "
              "cancelled meanwhile) the others are put back. If the worker cannot create the match, every ticket "
              "is restored. Only the elected leader runs this loop; a standby takes over when its lease lapses.")
    s += SNIP("A Hall of Fame without locks: a CRDT",
              py("crdt.py", "GCounter"),
              "Each worker counts wins only in its own slot of a grow-only counter. Copies are shared through a "
              "Redis hash every heartbeat and saved in the database; merging takes the larger count per slot. "
              "Merge is commutative, associative and idempotent, so every copy converges whatever the order, and "
              "a crashed worker's wins survive in the others.")
    s += [sequence(["Player", "Gateway", "Worker A", "Supervisor", "Worker B"],
                   [(2, 2, "crashes"), (1, 0, "NOTICE failover", True),
                    (3, 3, "lease of A expired: orphan"), (3, 4, "command: recover match"),
                    (4, 4, "acquire lease, rebuild from DB"), (1, 4, "JOIN {match, token}"),
                    (4, 1, "JOINED, SNAPSHOT", True), (1, 0, "NOTICE recovered + SNAPSHOT", True),
                    (4, 0, "the match continues", True)],
                   caption="Figure 9 - Failover after a worker crash (about 4.7 s in the measurements).")]
    s += SNIP("Moving a player after a worker dies",
              py("dist/gateway.py", "ClientSession.failover"),
              "The gateway keeps the client's socket open. It learned the match id and seat token when the JOINED "
              "message passed through, so it can re-join on the new owner by itself (`route_join` retries until "
              "a worker holds the lease). The client sees two notices and a snapshot, and its version check "
              "discards anything older.")

    # ------------------------------------------------------------------ 9
    s += H1("9. The Unity client")
    s += [d_client(),
          P("The scene contains a single component, `GameBootstrap`, which creates `AppFlow`. `AppFlow` builds "
            "the world, four UI canvases, every screen and the HUD in code (the `UIKit` toolkit), owns navigation "
            "and starts the bundled server. `GameController` turns server messages into what is drawn and player "
            "input into requests. Everything is in the `HexQuest` namespace."),
          T(["| Folder | Contents |", "|---|---|",
             "| `Game/` | `AppFlow` (app shell, screenshot tour), `GameController`, `UserSettings` (PlayerPrefs), `LocalServerLauncher` |",
             "| `Net/` | `IGameConnection`; `WebSocketGameConnection` (real server), `MockGameServer` (offline practice), `ReplayConnection` (Chronicles) |",
             "| `UI/` | `UiScreen` base, `UIKit` and controls, every screen (including `AgentsScreen`, how each agent plays), `HudController`, `DiceTray`, `InspectorScreen`, `TitleBackground` |",
             "| `View/` | `HexGridView`, `CellView`, `LeaderView`, `WaterView`, `FxManager`, `CameraController`, `Palette`, `ProceduralArt` |",
             "| `Data/`, `Core/` | `Models.cs` (every message), `HexCoord` (axial coordinates) |"])]
    s += SNIP("Versioned updates on the client",
              cs("Net/WebSocketGameConnection.cs", r"void Dispatch\(string json\)", end='case "QUEUED":'),
              "Network work runs on background tasks; every message is queued and dispatched from `Update()` on "
              "Unity's main thread. A `STATE` older than the last version is ignored, a `SNAPSHOT` (after joining, "
              "a resync or a failover) resets the version, and a `RESULT` whose sequence number is already "
              "covered is dropped, so the board never steps backwards or repeats a move.")
    s += SNIP("Reconnecting automatically",
              cs("Net/WebSocketGameConnection.cs", r"async Task RunAsync\(", max_lines=60),
              "After a drop the connection retries with exponential backoff and sends `JOIN` with the saved seat "
              "token; the server answers with a snapshot that rebuilds the board. A heartbeat detects silent "
              "network loss. The token is also stored in settings, so \"Resume last\" works after the game was "
              "closed.")
    s += SNIP("Showing a move: dice only when you are in the fight",
              cs("Game/GameController.cs", r"void OnResult\(ResultMessage r\)"),
              "Accepted results go to the move feed. Attacks involving a local player play the dice tray with "
              "the server's real dice before the board effects; other players' moves get a large caption with "
              "the rolls written out instead.")
    s += SNIP("Starting the bundled server",
              cs("Game/LocalServerLauncher.cs", r"IEnumerator Run\(string wsUrl\)", end="proc.BeginErrorReadLine"),
              "Only for a local address and only if nothing answers there yet - a server started by hand, the "
              "cluster or Docker is used as it is. The game passes its own process id, and the server exits by "
              "itself when that process disappears (section 10).")
    s += SNIP("Scaling the interface to any window",
              cs("Game/AppFlow.cs", r"CanvasScaler NewCanvas\("),
              "Every screen is laid out in a 1920 x 1080 design area. `Expand` mode scales that whole area to fit "
              "inside the window whatever its shape, so nothing overlaps in small or unusual windows; extra room "
              "goes to the edges. The UI size setting (70-100%) only ever makes things smaller.")

    # ------------------------------------------------------------------ 10
    s += H1("10. Build, deployment and tests")
    s += [d_build(),
          P("`backend/hexquest/__main__.py` is a single entry point for every server program, which lets "
            "PyInstaller freeze the whole backend into `hexquest-server.exe`. When frozen, `cluster.py` starts "
            "roles by re-running the same executable, and `store.py` picks the project's `backend/data` folder "
            "(or the game folder's `data/`) for saved matches.")]
    s += SNIP("The server stops when the game stops",
              py("__main__.py", "_watch_parent"),
              "The game passes `--parent-pid`. A small thread checks that process every second (with "
              "`OpenProcess`/`WaitForSingleObject` on Windows) and exits the server when it is gone, so a crashed "
              "game never leaves a server running in the background.")
    s += [T(["| Deployment | What runs |", "|---|---|",
             "| Development | `uvicorn hexquest.server.app:app` (single process, SQLite) |",
             "| Local cluster | `python -m hexquest.cluster up` (gateway, matchmaker, N workers, Redis stand-in, SQLite) |",
             "| Docker Compose | redis, postgres primary + hot standby, gateway, matchmaker, worker x N - one image for every role |",
             "| Downloadable game | `HexQuest.exe` + `Server/hexquest-server.exe` (single process, started by the game) |"]),
          P("**Tests** (`backend/tests/`) mirror the layers: `test_engine.py` (rules, determinism, events), "
            "`test_agents.py` (every agent plays legally, fails safely), `test_learner.py` (training maths, model "
            "verification), `test_persistence_env.py` (saving, replay, tamper detection, the environment, the "
            "Tactician), `test_server.py` (protocol fields, full matches, seats, reconnect, restart recovery, "
            "persistence failure), `test_distributed.py` (matchmaking, leases, leader election, an in-process "
            "cluster surviving a worker crash, group commit, Contract Net placement), `test_course_features.py` "
            "(agent types, BDI, performatives, exactly-once moves after a restart, CRDT laws, "
            "replica reads, the rulebook, game theory, the parameter server), `test_styles.py` (the coached agent, "
            "both coaches, the Groq client against a local stand-in, the key lookup, style changes over the "
            "WebSocket) and `test_postgres.py`."),
          P("**CI** (`.github/workflows/ci.yml`) runs the tests against a real PostgreSQL service, a tournament "
            "with full replay verification, a small local-cluster benchmark with a worker kill, the Docker image, "
            "the full Docker Compose deployment, and a load test that kills a worker container and fails on any "
            "lost or inconsistent match.")]

    # ------------------------------------------------------------------ 11
    s += H1("11. Rules that hold everything together")
    s += [P("These invariants cut across modules; most bugs would come from breaking one of them.")]
    s += B(["**Only `engine.py` changes game state**, and only the match driver calls it on the server. Clients, "
            "agents and tools work on copies or observations.",
            "**Saved before shown.** No message describes a move that is not in the database.",
            "**One owner per match.** A worker writes only while it certainly holds the lease; the database "
            "rejects a second move N.",
            "**Every move once.** A request id is saved with its move; a resent move is refused, even on another "
            "worker after failover.",
            "**Agents see observations only.** No dice state, no event schedule.",
            "**Seeds make everything reproducible.** Map, events and dice derive from the match seed; agents use "
            "their own seeded generators.",
            "**Rules changes need a version bump** in `RULES_VERSION`; saved matches keep their own rules.",
            "**Message fields are a contract.** `protocol.py` and `Assets/Scripts/Data/Models.cs` must match field "
            "for field; `test_server.py` checks the key sets.",
            "**Specs vs names.** Code and the database use specs (`planner`); everything players see uses the "
            "lobby names (Strategist) via `display_name()`.",
            "**Agent thinking and database writes stay off the event loop**, so heartbeats, timers and other "
            "matches keep running."])
    return s


def main():
    toc = TableOfContents()
    toc.levelStyles = [S["toc0"], S["toc1"]]
    toc.dotsMinLevel = 0
    story = [NextPageTemplate("page"), PageBreak(), Paragraph("Contents", S["h1"]), Spacer(1, 6), toc, PageBreak()]
    def flat(items):
        for it in items:
            if isinstance(it, list):
                yield from flat(it)
            else:
                yield it
    story += list(flat(content()))
    Doc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
