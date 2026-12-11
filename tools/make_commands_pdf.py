"""
HexQuest-Commands.pdf: every command for running each part of the project, and nothing else.

    backend/.venv/Scripts/python tools/make_commands_pdf.py

Writes HexQuest-Commands.pdf in the project folder. Explanations live in the README and the documentation;
this is the sheet to keep open while working. Each group says where its commands run.
"""
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import CondPageBreak, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "HexQuest-Commands.pdf"
FONTS = ROOT / "Assets" / "Resources" / "Fonts"

NAVY, AMBER, INK = colors.HexColor("#16213E"), colors.HexColor("#8A5A12"), colors.HexColor("#1E2235")
SOFT, CODEBG, RULE = colors.HexColor("#4A4E63"), colors.HexColor("#F1EADA"), colors.HexColor("#C9A24A")
COMMENT = colors.HexColor("#7A6A4A")

pdfmetrics.registerFont(TTFont("Cinzel", str(FONTS / "CinzelDecorative-Bold.ttf")))
pdfmetrics.registerFont(TTFont("Philo", str(FONTS / "Philosopher-Regular.ttf")))
pdfmetrics.registerFont(TTFont("Philo-B", str(FONTS / "Philosopher-Bold.ttf")))

S = {
    "title": ParagraphStyle("title", fontName="Cinzel", fontSize=26, leading=32, textColor=NAVY, alignment=TA_CENTER),
    "sub": ParagraphStyle("sub", fontName="Philo", fontSize=10.5, leading=14, textColor=SOFT, alignment=TA_CENTER,
                          spaceAfter=10),
    "h1": ParagraphStyle("h1", fontName="Philo-B", fontSize=14, leading=18, textColor=NAVY, spaceBefore=10,
                         spaceAfter=1),
    "where": ParagraphStyle("where", fontName="Philo", fontSize=9, leading=12, textColor=AMBER, spaceAfter=4),
    "code": ParagraphStyle("code", fontName="Courier", fontSize=8.3, leading=10.6, textColor=INK),
}

# (group, where the commands run, [lines]). Lines starting with "#" are labels inside the code box;
# an empty string separates commands.
GROUPS = [
    ("1. Set up the project (once)", "Git Bash", [
        '# get the project',
        'cd "<your-folder>"',
        'git clone <repository-url> HEXQUEST',
        '',
        '# Python environment and packages',
        'cd "<your-folder>/HEXQUEST/backend"',
        'python -m venv .venv',
        'source .venv/Scripts/activate',
        'pip install -r requirements.txt -r requirements-dev.txt',
        '',
        '# every new terminal: activate the environment again',
        'cd "<your-folder>/HEXQUEST/backend"',
        'source .venv/Scripts/activate',
    ]),
    ("2. The Groq API key (LLM style coach)", "Browser, then Git Bash in backend/ (environment active)", [
        '# 1. get a free key: sign up or log in at console.groq.com, open API Keys, click Create API Key',
        '#    copy it at once (starts with gsk_, shown only once); keep it private',
        'start https://console.groq.com/keys',
        '',
        '# 2. create backend/.env (Notepad asks to create it: Yes); name exactly .env, no .txt',
        'notepad .env',
        '',
        '# 3. type one line (no spaces, no quotes), optionally a model on a second line, then save',
        'GROQ_API_KEY=gsk_...',
        'GROQ_MODEL=openai/gpt-oss-120b',
        '',
        '# 4. the downloadable game reads .env next to HexQuest.exe (run from the HEXQUEST folder)',
        'cp backend/.env Build/HexQuest/.env',
        '',
        '# 5. restart the server / game / Docker, then check: "llm": {"configured": true, ...}',
        'curl http://127.0.0.1:8765/health',
        '',
        '# last_error HTTP 401: wrong key; HTTP 404: model retired (change GROQ_MODEL); HTTP 429: rate limit',
    ]),
    ("3. Tests", "Git Bash, in backend/ (environment active)", [
        '# all tests',
        'python -m pytest tests -q',
        '',
        '# one file, e.g. the style coach',
        'python -m pytest tests/test_styles.py -q',
        '',
        '# the PostgreSQL tests, against a temporary PostgreSQL container',
        'docker run -d --name hq-pg-test -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:16-alpine',
        'HEXQUEST_TEST_PG=postgresql://postgres:test@127.0.0.1:55432/postgres python -m pytest tests/test_postgres.py -q',
        'docker rm -f hq-pg-test',
    ]),
    ("4. The game server (single process)", "Git Bash, in backend/ (environment active); keep the window open", [
        '# start (stop with Ctrl+C)',
        'python -m uvicorn hexquest.server.app:app --port 8765',
        '',
        '# on another port',
        'python -m uvicorn hexquest.server.app:app --port 8766',
        '',
        '# for friends on other PCs: listen on the network',
        'python -m uvicorn hexquest.server.app:app --host 0.0.0.0 --port 8765',
        '',
        '# check it (second terminal)',
        'curl http://127.0.0.1:8765/health',
        'curl http://127.0.0.1:8765/metrics',
    ]),
    ("5. The downloadable game", "Git Bash, in the HEXQUEST folder (Unity editor closed)", [
        '# build: server bundle + Unity game + zip',
        'backend/.venv/Scripts/python tools/build_app.py',
        '',
        '# only Unity code changed / only Python code changed / skip the zip',
        'backend/.venv/Scripts/python tools/build_app.py --game-only',
        'backend/.venv/Scripts/python tools/build_app.py --server-only',
        'backend/.venv/Scripts/python tools/build_app.py --no-zip',
        '',
        '# play',
        './Build/HexQuest/HexQuest.exe',
        '',
        '# retake the README screenshots',
        './Build/HexQuest/HexQuest.exe -screenshots "$PWD/images"',
        '',
        '# the bundled server can also start a whole local cluster',
        './Build/HexQuest/Server/hexquest-server.exe cluster up --workers 3',
    ]),
    ("6. The distributed server on this PC", "Git Bash, in backend/ (environment active); stop with Ctrl+C", [
        '# gateway, matchmaker, 3 workers, embedded Redis, SQLite',
        'python -m hexquest.cluster up --workers 3',
        '',
        '# restart crashed workers automatically',
        'python -m hexquest.cluster up --workers 3 --restart',
        '',
        '# two gateways',
        'python -m hexquest.cluster up --workers 3 --gateways 2',
        '',
        '# check it',
        'curl http://127.0.0.1:8765/health',
    ]),
    ("7. Docker: Redis, PostgreSQL primary + hot standby, gateway, matchmaker, workers",
     "Git Bash, in backend/ (Docker Desktop running; the key, if any, in backend/.env)", [
        '# start (also after code changes or a new key)',
        'docker compose up -d --build --scale worker=3',
        '',
        '# health ("ok": true, "workers": 3, read_replica, llm)',
        'curl http://127.0.0.1:8765/health',
        '',
        '# containers and logs',
        'docker compose ps',
        'docker compose logs -f gateway matchmaker worker',
        '',
        '# replication: the standby answers t; the primary shows the streaming link',
        'docker compose exec postgres-standby psql -U hexquest -c "select pg_is_in_recovery()"',
        'docker compose exec postgres psql -U hexquest -c "select client_addr, state, replay_lag from pg_stat_replication"',
        '',
        '# the database',
        'docker compose exec postgres psql -U hexquest',
        'docker compose exec postgres psql -U hexquest -c "select status, count(*) from matches group by status"',
        '',
        '# exactly-once checks (both answer 0)',
        'docker compose exec postgres psql -U hexquest -c "select count(*) from (select match_id, seq from actions group by 1, 2 having count(*) > 1) d"',
        'docker compose exec postgres psql -U hexquest -c "select count(*) from (select match_id, request_id from applied_requests group by 1, 2 having count(*) > 1) d"',
        '',
        '# crash a worker (its matches move to another one), then scale up',
        'docker kill $(docker compose ps -q worker | head -n 1)',
        'docker compose up -d --scale worker=5',
        '',
        '# backup and restore the PostgreSQL database',
        'docker compose exec postgres pg_dump -U hexquest hexquest > backup.sql',
        'docker compose exec -T postgres psql -U hexquest hexquest < backup.sql',
        '',
        '# stop and keep the data / stop and delete the data',
        'docker compose down',
        'docker compose down -v',
        '',
        '# a single all-in-one container instead',
        'docker build -t hexquest-server .',
        'MSYS_NO_PATHCONV=1 docker run -d --name hexquest -p 8765:8765 -v hexquest-data:/data hexquest-server',
        'docker rm -f hexquest',
    ]),
    ("8. Performance and failure experiments", "Git Bash, in backend/ (environment active)", [
        '# capacity and stress, 1/2/4 workers, with a worker crash',
        'python -m hexquest.loadtest bench --workload capacity --workers 1 2 4 --matches 4 8 16 32 --failover',
        'python -m hexquest.loadtest bench --workload stress --workers 1 2 4 --matches 8 16 32 64 --failover',
        '',
        '# load a running server or the Docker cluster',
        'python -m hexquest.loadtest run --url ws://127.0.0.1:8765/ws --matches 16 --duration 30',
        '',
        '# kill a Docker worker under load and require full recovery',
        'python -m hexquest.loadtest run --url ws://127.0.0.1:8765/ws --matches 6 --duration 30 --kill-at 8 '
        '--kill-cmd "docker kill $(docker compose ps -q worker | head -n 1)" --require-recovery',
    ]),
    ("9. Tournaments (computer vs computer)", "Git Bash, in backend/ (environment active)", [
        'python -m hexquest.tournament --agents learner planner adaptive greedy random --games 100 --workers 8',
        'python -m hexquest.tournament --agents learner adaptive greedy --games 30 --workers 4',
        'python -m hexquest.tournament --agents greedy random --games 200',
        'python -m hexquest.tournament --agents planner greedy --games 40',
        'python -m hexquest.tournament --agents adaptive greedy random --games 90 --events',
        'python -m hexquest.tournament --agents "planner:rollouts=30,horizon=3" greedy --games 60',
        '',
        '# with the style coach (rules: reproducible; llm: needs the key)',
        'python -m hexquest.tournament --agents learner planner adaptive greedy --games 40 --workers 8 --coach rules',
        'python -m hexquest.tournament --agents learner planner adaptive greedy --games 20 --coach llm',
        '',
        '# save every game for replay / only print the table',
        'python -m hexquest.tournament --agents greedy random --games 50 --db data/tournament.db',
        'python -m hexquest.tournament --agents greedy random --games 50 --no-save',
        '',
        '# charts again',
        'python -m hexquest.tournament_charts --latest',
        'python -m hexquest.tournament_charts --all',
        'python -m hexquest.tournament_charts "reports/tournaments/<run folder>"',
    ]),
    ("10. Training the Oracle", "Git Bash, in backend/ (environment active)", [
        '# train 3 runs, test, register, promote only a real improvement',
        'python -m hexquest.learn.pipeline --games 3000 --runs 3 --eval-games 400',
        '',
        '# parameter-server training on several processes',
        'python -m hexquest.learn.distributed --workers 4 --mode sync --games 800 --baseline',
        'python -m hexquest.learn.distributed --workers 4 --mode async --games 800',
    ]),
    ("11. Game theory and the rulebook", "Git Bash, in backend/ (environment active)", [
        'python -m hexquest.gametheory --agents random greedy adaptive learner "planner:rollouts=20" --games 60 --workers 8',
        '',
        'python -m hexquest.rulebook "how much does a claim cost?"',
        'python -m hexquest.rulebook "what happens if my attack fails?" --no-llm',
    ]),
    ("12. Saved matches and operations", "Git Bash, in backend/ (environment active)", [
        'python -m hexquest.replay --list',
        'python -m hexquest.replay --show <match id>',
        'python -m hexquest.replay --verify-all',
        '',
        'python -m hexquest.ops check',
        'python -m hexquest.ops smoke --url http://127.0.0.1:8765',
        'python -m hexquest.ops backup --out data/backups --keep 14',
        'python -m hexquest.ops restore data/backups/<backup file> --force',
    ]),
    ("13. Documents", "Git Bash, in the HEXQUEST folder", [
        'backend/.venv/Scripts/python tools/make_docs_pdf.py',
        'backend/.venv/Scripts/python tools/make_docs_docx.py',
        'backend/.venv/Scripts/python tools/make_code_guide_pdf.py',
        'backend/.venv/Scripts/python tools/make_commands_pdf.py',
        'backend/.venv/Scripts/python tools/make_icon.py',
    ]),
]


def code_box(lines):
    """One box per command block. A command too long for one line wraps with a hanging indent, so the
    continuation cannot be mistaken for another command."""
    line_style = ParagraphStyle("cl", parent=S["code"], wordWrap="CJK", leftIndent=16, firstLineIndent=-16)
    rows = []
    for line in lines:
        text = _esc(line) if line else "&nbsp;"
        if line.startswith("#"):
            text = f'<font color="#{COMMENT.hexval()[2:]}">{text}</font>'
        rows.append([Paragraph(text, line_style)])
    t = Table(rows, colWidths=[A4[0] - 40 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), CODEBG), ("BOX", (0, 0), (-1, -1), 0.4, RULE),
                           ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                           ("TOPPADDING", (0, 0), (-1, -1), 0.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.6),
                           ("TOPPADDING", (0, 0), (-1, 0), 5), ("BOTTOMPADDING", (0, -1), (-1, -1), 6)]))
    return t


def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def footer(c, doc):
    c.saveState()
    c.setFont("Philo", 8)
    c.setFillColor(SOFT)
    c.drawCentredString(A4[0] / 2, 10 * mm, f"HexQuest  -  commands  -  page {doc.page}")
    c.restoreState()


def main():
    doc = SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title="HexQuest - Commands", author="HexQuest team")
    story = [Paragraph("HexQuest Commands", S["title"]),
             Paragraph("Every command for running each part of the project. Paths in &lt;angle brackets&gt; are "
                       "placeholders.", S["sub"])]
    for title, where, lines in GROUPS:
        story.append(CondPageBreak(60 * mm))
        head = [Paragraph(title, S["h1"]), Paragraph(where, S["where"])]
        blocks, cur = [], []
        for line in lines + [""]:
            if line == "" and cur:
                blocks.append(cur)
                cur = []
            elif line != "" or cur:
                cur.append(line)
        # one box per group; long groups split between commands
        story.append(KeepTogether(head + [code_box(blocks[0])]))
        for b in blocks[1:]:
            story += [Spacer(1, 3), KeepTogether([code_box(b)])]
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
