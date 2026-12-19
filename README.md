<p align="center"><img src="Assets/Icon/hexquest_icon_256.png" width="128" alt="HexQuest icon"></p>

# HexQuest

A turn-based strategy game on a map of hexagons, for 2 to 6 players. Any seat can be a person or a
computer opponent, and people can step in and out of a seat during a match. Behind the game runs a game
server that can be spread over several machines: it matches players together, runs many matches at once
and keeps every match going when one of its machines fails.

![Main menu](images/01_main_menu.png)

| | |
|---|---|
| ![A match in progress](images/04_match.png) | ![Choosing the party in the lobby](images/02_lobby.png) |
| A match in progress: your territory is blue, the computer players own the other colours | The lobby: choose the opponents, the map and the match options |
| ![The Agent Inspector](images/06_agent_inspector.png) | ![Find a Match](images/03_find_a_match.png) |
| The Agent Inspector: what each computer player considered and how long it thought | Find a Match: the server puts waiting players together |
| ![The Agents](images/09_the_agents.png) | ![The style coach](images/10_style_coach.png) |
| The Agents (main menu): how each computer player plays | How the style coach changes an agent's style during a match |

![Chronicles](images/07_chronicles.png)
*Chronicles: every match ever played can be replayed move by move.*

---

## Contents

1. [System overview](#system-overview)
2. [How the game works](#how-the-game-works)
3. [The computer opponents](#the-computer-opponents)
4. [Changing style during a match: the LLM style coach](#changing-style-during-a-match-the-llm-style-coach)
5. [Playing together and other features](#playing-together-and-other-features)
6. [Quick start: the downloadable game](#quick-start-the-downloadable-game)
7. [Setting up the project](#setting-up-the-project)
8. [Playing from the project](#playing-from-the-project)
9. [The distributed server](#the-distributed-server)
10. [How the server stays correct when things fail](#how-the-server-stays-correct-when-things-fail)
11. [Measured performance](#measured-performance)
12. [Working with the computer players](#working-with-the-computer-players)
13. [Saved matches and replays](#saved-matches-and-replays)
14. [Operations: health, backups, recovery, updates](#operations-health-backups-recovery-updates)
15. [Building the downloadable game](#building-the-downloadable-game)
16. [Reference](#reference)
17. [What the project covers](#what-the-project-covers)
18. [Common problems](#common-problems)

---

## System overview

![System overview](images/system_overview.png)
*The big picture: one engine and one set of agents, used by the game server, the distributed deployment and every tool.*

| Part | What it does |
|---|---|
| **Unity client** | The game the player sees: menus, lobby, board, inspector. It sends each move to the server over a WebSocket and draws the updates it gets back. |
| **Game server** | Checks every move against the rules, runs the computer players (the agents) and saves every move and result in the database. |
| **Distributed deployment** | The same game server run as several workers behind a gateway, with a matchmaker, a supervisor and Redis, so matches keep going when one machine fails. |
| **Tools** | Tournaments, Oracle training, load tests and the game build, all using the same engine and agents. |

---

## How the game works

Each player is a hero with a small home territory in a corner of the map. The match lasts a fixed
number of rounds (40 by default). In every round each hero takes **one** action, one after another.

**The goal:** when the last round ends, the highest score wins.
You get **20 points for every hex you own** and **1 point for every coin you still hold**.
If two players tie, the one with more land wins.

**The six actions**

| Action | What it does |
|---|---|
| **Move** | Walk your hero to a neighbouring hex. |
| **Claim** | Pay 10 coins to take an empty hex next to your land. |
| **Reinforce** | Pay 6 coins to add a soldier to one of your hexes (at most 9). More soldiers means a stronger hex. |
| **Attack** | Strike an enemy hex next to one of yours that has at least 2 soldiers. Both sides roll one die per soldier; the higher total wins, and a tie goes to the defender. Win and the hex becomes yours. |
| **Gather** | Collect coins where your hero stands. Hexes with gold deposits give more. |
| **Upgrade** | Pay coins to gather more from now on (up to level 3). |

You can also **Pass** and do nothing.

**Surprises:** the map changes during play. Gold deposits can suddenly grow or dry up, some hexes
become impassable for a few rounds, and in some setups a player can drop out of the match.
Nobody, including the computer players, knows in advance when these will happen.

**Maps:** Medium (91 hexes), Large (127) or Huge (169).

The exact numbers are in [the rules table](#the-rules-in-numbers-version-110) at the end.

---

## The computer opponents

Every computer player sees exactly what a human sees: the board, the coins and the actions allowed
right now. None of them can peek at future dice or future surprises.

| In the game | Style |
|---|---|
| **Wanderer** (Easy) | Picks any allowed action at random. A gentle first opponent. |
| **Warlord** (Normal) | Looks one step ahead and takes whatever looks best right now. Quick, but short-sighted. |
| **Strategist** (Hard) | Imagines many possible futures before each move and picks the one that ends best. Slower, but strong. |
| **Tactician** (Adaptive) | Watches how each rival plays during the match (who attacks, who expands, who hoards), commits to an intention (defend, retaliate, expand, enrich, exploit a dropout, grow) and keeps it for a few turns unless something important happens, such as being attacked. It does not remember anything between matches. |
| **Oracle** (Learned) | Taught itself by playing thousands of practice games and keeping what worked. Its judgement is fixed during a real match, so its results are fair and repeatable. |

These names are used everywhere in the game: in the lobby, on the seats, in the move feed, in the
captions and in the Agent Inspector. A second copy of the same opponent gets a number ("Warlord 2").
**The Agents** in the main menu explains on one page each how every opponent plays.

The agent chosen for a seat in the lobby is the style it **starts** with. With the style coach on (the
default), the Warlord, Strategist, Tactician and Oracle can switch to one another's style during the match;
see the next section.

### How the agents judge a position: the 12 features

The Warlord, Tactician and Oracle share one evaluator (`backend/hexquest/agents/features.py`). It scores a
position for one seat as a weighted sum of 12 features, all seen from that seat:

value = w1 x f1 + w2 x f2 + ... + w12 x f12

| # | Feature | What it measures | Initial weight |
|---|---|---|---|
| 1 | `cell_share` | My hexes / hexes on the board | 2.0 |
| 2 | `cell_lead` | My hexes minus the best rival's, / hexes on the board | 2.0 |
| 3 | `resources` | My unspent coins / 60 | 0.5 |
| 4 | `score_margin` | My final-score formula (20 per hex + 1 per coin) minus the best rival's, / 200: the actual goal | 10.0 |
| 5 | `income_here` | What Gather would give on my hero's hex / 14 | 0.6 |
| 6 | `owned_deposit` | Gold deposits on my hexes / 20 | 1.0 |
| 7 | `garrison` | Soldiers on my hexes / half the board | 3.0 |
| 8 | `exposed` | My hexes next to an enemy hex with at least as many soldiers / 8 | -2.0 |
| 9 | `attack_options` | My hexes (2+ soldiers) that outnumber a neighbouring enemy hex / 8 | 1.5 |
| 10 | `expandable` | Empty hexes next to my land that I could claim / 12 | 0.8 |
| 11 | `upgrade_early` | My gather level x (1 - game progress): upgrading pays early, not late | 1.5 |
| 12 | `late_resources` | Coins / 60 x game progress: coins count towards the final score | 0.0 |

The divisions keep every feature in roughly the same range, so the weights can be compared. The initial
weights were tuned by hand; the score margin weighs most because it is what decides the match, and
`exposed` is the only penalty.
- **Warlord** plays with these weights unchanged.
- **Tactician** starts from them and raises the features that serve its current intention (for example
  `garrison` and `exposed` when it defends, `expandable` when it expands).
- **Oracle** started training from them and learned its own weights by self-play (TD(lambda)); in a match
  they are frozen.
- **Strategist** uses the evaluator only to shortlist moves, then judges them by simulating futures.

**How strong they are** (measured in computer-vs-computer tournaments):
- **Oracle:** beats the Warlord in about 71% of two-player games. Each of its three training runs scored
  about 31 points more per game than the untrained version (95% confidence interval ±2).
- **Strategist:** wins most often when all five play together (43% of five-player games), but takes
  about 400 ms per move against the others' under 1 ms.
- **Tactician:** on par with or slightly better than the Warlord (52-57% over 300 games).
- **All of them against each other:** see [Agents as strategies: the game-theory view](#agents-as-strategies-the-game-theory-view).

---

## Changing style during a match: the LLM style coach

Each thinking opponent (Warlord, Strategist, Tactician, Oracle) can play in the style of any of the four.
The lobby sets the style a seat **starts** with; during the match a **style coach** may switch it:

1. Every 4 rounds, or sooner when it has lost 2 or more hexes, the agent asks its coach.
2. The coach gets a short description of the position, with only public information: the round, its score
   and rank, how far it leads or trails, hexes lost and gained since the last check, threatened borders,
   free land, each rival's score and growth, and its current style.
3. The coach answers with a style and a one-sentence reason. From that turn on, that style's algorithm
   makes the moves. Each style keeps its own memory for the whole match (for example the Tactician's
   beliefs about its rivals).

The Wanderer is the random baseline and is never coached. The coach only chooses *which* algorithm
decides: every move is still made by that algorithm, from the same view of the board and within the same
time limit.

**Lobby setting "Coach":**

| Option | What happens |
|---|---|
| **LLM coach** (default) | A large language model (Groq) reads the description and chooses. If there is no key, no internet, or the answer is slow (over about 3 s) or unusable, the rule coach decides that time instead. |
| **Rule coach** | Fixed rules choose: losing land or a threatened border -> Tactician; a close endgame, or far behind -> Strategist; a clear lead -> Oracle; early with plenty of free land -> Warlord; otherwise no change. |
| **Fixed style** | No switching: every agent keeps its lobby style. |

| | |
|---|---|
| ![The style coach setting in the lobby](images/02_lobby.png) | ![The Agents: the style coach page](images/10_style_coach.png) |
| The lobby: each seat's starting style and the Coach setting | The Agents (main menu): how the style coach works |

Every switch appears in the move feed as **STYLE** ("Strategist switches from Warlord to Tactician style
(the LLM coach): ..."). The Agent Inspector shows `style.current`, `style.coach` (`llm`, `rules`, or why
the LLM was not used) and `style.reason` for every decision.

### Getting and adding the Groq API key

The LLM coach uses Groq, a free online service for language models. HexQuest works without a key (the rule
coach then decides); the key is only needed for the LLM coach and for rephrased rulebook answers.

**Get a key (free, about two minutes):**
1. Open https://console.groq.com and sign up or log in (an email address or a Google or GitHub account).
2. In the menu on the left, open **API Keys** (or go straight to https://console.groq.com/keys).
3. Click **Create API Key**, give it a name (for example `hexquest`) and click **Submit**.
4. Copy the key right away: it starts with `gsk_` and Groq shows it **only once**. If you lose it, delete
   it on the same page and create a new one.

Keep the key private: anyone who has it can use your Groq account. Never paste it into the README, the
code, a screenshot or a chat.

**Add it to HexQuest:**
1. Create a plain text file named exactly `.env` (nothing before the dot, no `.txt` at the end). In Git
   Bash, from the `backend` folder:
   ```bash
   notepad .env
   ```
   Notepad asks whether to create the file: click **Yes**.
2. Type this one line, with your key after the `=` (no spaces, no quotes):
   ```
   GROQ_API_KEY=gsk_...
   ```
   Optionally add a second line to choose the model: `GROQ_MODEL=openai/gpt-oss-120b`.
3. Save and close Notepad.
4. Put the file where HexQuest looks for it:

| How you run HexQuest | Where the `.env` file goes |
|---|---|
| From the project (`uvicorn`, the cluster, tournaments) | `backend/.env` |
| The downloadable game | Next to `HexQuest.exe` (copy it: `cp backend/.env Build/HexQuest/.env`) |
| Docker Compose | `backend/.env`: Compose reads it and passes the key to the containers |

5. Restart the server (or the game) so it reads the file, and check it (below). With Docker:
   `docker compose up -d` again.

Instead of a file you can set the environment variable `GROQ_API_KEY` (it takes priority). `.env` files
are ignored by Git and by Docker builds, so the key is never committed or baked into an image.

Optional settings, in the same file or the environment:
- `GROQ_MODEL`: the model, `openai/gpt-oss-120b` by default. `openai/gpt-oss-20b` and `qwen/qwen3.8-27b`
  also work. Groq retires models from time to time: if `/health` shows `HTTP 404`, pick one from the list
  at https://console.groq.com/docs/models.
- `HEXQUEST_LLM=off`: turns the LLM off; the agents use the rule coach.

The same key also lets **Ask the Rulebook** rephrase its answers.

**Check it:** restart the server and open http://127.0.0.1:8765/health. The `llm` part shows
`"configured": true` and the model. The lobby also shows "LLM coach ready" under the quest settings, or a
note that there is no key. After a failed call (for example a rate limit) the server rests the LLM for a
minute and uses the rule coach meanwhile.

---

## Playing together and other features

- **Find a Match** (main menu): choose how many players you want (2-6) and when computer players may fill
  empty seats (after 10, 20 or 45 seconds, or never), then click **Search**. Everyone searching for the
  same match size is put in the same match.
  - To try it alone, choose "after 10 s": computer players join you when nobody else comes.
  - To be matched with someone, start a second copy of the game (or let a friend search) with the same size.
- **Friend seats:** in the lobby, set a seat to **Friend** and start the match. Give your friend the match
  code from the in-game **Seats** panel; they open **Join a Quest** from the main menu and enter it.
  Choosing "Spectate" there lets someone watch without a seat.
- **Take over / Hand back:** in the **Seats** panel the host can take control of any computer seat and
  give it back later (between turns). The computer player keeps its memory of the match.
- **Autopilot:** if your connection drops or you keep running out of time, a computer player covers your
  seat until you return. Your game reconnects by itself, and the board is restored exactly.
- **Turn timer and Advisor** (lobby): a time limit per turn, and an advisor that shows the exact odds of
  an attack and suggests a move. Matches played with the advisor are marked as assisted.
- **Agent Inspector** (book button during a match): for each computer player, its agent type and
  architecture, the moves it considered with their values, how long it thought, and the Oracle's training
  curve. For the Tactician it shows its beliefs, desires and current intention. With the style coach on it
  shows the current style, which coach chose it and why.
- **The Agents** (main menu): one page per opponent on how it plays, and a page on the style coach.
- **Chronicles** (main menu): replays any saved match with play, pause, step, speed and a time slider.
  The **Hall of Fame** under the list counts wins per champion across every game server.
- **Ask the Rulebook** (How to Play, last page): type a rules question ("what happens if my attack fails?").
  The answer is taken only from the rulebook, and the sections it came from are shown with it.
- **Many games at once:** the server can be split over several machines. If the one running your match
  crashes, the match moves to another one within a few seconds and carries on from the last move. The
  game shows "Game server lost - moving your match..." and then continues.
- **Offline practice** (Settings): play simple built-in opponents without any server.
- **Window and display:** the game starts in a resizable window. **Fullscreen** is in Settings, or press
  **F11**. Every screen scales to fit the window, whatever its size or shape. **UI size** (70-100%) makes
  the interface smaller to leave more room for the map.

---

## Quick start: the downloadable game

The downloadable game is a folder with `HexQuest.exe`; no Unity, Python or other installs are needed to
**play** it. This repository does not include it (the `Build/` folder is not committed), so it has to be
built once with one command: follow [Setting up the project](#setting-up-the-project), then
[Building the downloadable game](#building-the-downloadable-game). After that:

1. Double-click `Build/HexQuest/HexQuest.exe`, or unzip `Build/HexQuest-Windows.zip` anywhere (for example
   on another PC) and double-click `HexQuest.exe` there.
2. Click **Begin Quest**, choose the opponents, then **Start Quest**.
3. Optional, for the LLM style coach: create a file named `.env` next to `HexQuest.exe` with your Groq
   key in it (see [Getting and adding the Groq API key](#getting-and-adding-the-groq-api-key)). Without
   it the rule coach switches the styles.

The game starts its own server in the background and stops it when you quit. It saves matches in the
project's `backend/data/` folder when the game folder is inside the project, otherwise in a `data` folder
inside the game folder. It never uses your user profile.

The first time, Windows SmartScreen or your antivirus may warn about an unknown app, because the files are
not digitally signed: choose **More info > Run anyway**. Windows Firewall may also ask about network
access; allowing private networks is only needed to play with friends on other PCs.

---

## Setting up the project

All commands below are for **Git Bash**. Commands that start with `python -m hexquest` run from the
`backend` folder with the Python environment active.

**About paths:** `<your-folder>` stands for the folder that contains your copy of `HEXQUEST`, written the Git
Bash way: drive letter in lower case after a slash, forward slashes, and quotes if it contains spaces. For
example, if the project is in `C:\Users\Sam\Documents\HEXQUEST`, then `<your-folder>` is
`/c/Users/Sam/Documents`.

### Install once per PC

| Program | Notes |
|---|---|
| Python 3.12 or newer | python.org. Tick **"Add python.exe to PATH"** in the installer. |
| Unity Hub + Unity **6000.6.9f1** | In Unity Hub: Installs > Install Editor > 6000.6.9f1, with Windows Build Support. |
| Git for Windows | Gives you Git Bash. |
| Docker Desktop | Optional. Only needed for the Docker version of the distributed server. |

### Get the project

Download it with Git into a folder of your choice. This creates a `HEXQUEST` folder there:
```bash
cd "<your-folder>"
```
```bash
git clone <repository-url> HEXQUEST
```
(Or download the repository as a ZIP from its web page and unzip it into `<your-folder>`.)

### Install the Python packages (once per copy of the project)

Go to the backend folder:
```bash
cd "<your-folder>/HEXQUEST/backend"
```

Create the environment (skip this if `.venv` already exists):
```bash
python -m venv .venv
```

Activate it. The prompt then starts with `(.venv)`; do this in every new Git Bash window:
```bash
source .venv/Scripts/activate
```

Install the packages. Run this again after updating the project, because new packages are sometimes added:
```bash
pip install -r requirements.txt -r requirements-dev.txt
```

Check everything works. It should end with `121 passed, 2 skipped`:
```bash
python -m pytest tests -q
```
The 2 skipped tests need a PostgreSQL database server. They run automatically in CI (GitHub Actions on
every push); skipping them on your PC is normal.

---

## Playing from the project

### 1. Start the server (keep this window open)

```bash
python -m uvicorn hexquest.server.app:app --port 8765
```
Wait for `Uvicorn running on http://127.0.0.1:8765`. To check it, open http://127.0.0.1:8765/health in a
browser: it should show `"ok": true`. Stop it with **Ctrl+C**.

### 2. Play in Unity

1. In Unity Hub, click **Add** and pick the `HEXQUEST` folder, then open it. The first time, Unity
   downloads its packages, which takes a few minutes.
2. Open `Assets/Scenes/SampleScene` if it is not already open.
3. Press **Play**, then click **Begin Quest**.
4. The lobby's status chip should say "Server online". Choose the map, opponents, turn timer, advisor
   and style coach, then click **Start Quest**. For the LLM coach, put your Groq key in `backend/.env`
   first (see [Getting and adding the Groq API key](#getting-and-adding-the-groq-api-key)).

**No server?** Turn on **Offline practice** in Settings. The named opponents, friends, Find a Match, the
Inspector and replays need the server.

### 3. Playing with a friend on another PC

1. On your PC, start the server so other computers can reach it, and allow port 8765 through Windows
   Firewall when asked:
   ```bash
   python -m uvicorn hexquest.server.app:app --port 8765 --host 0.0.0.0
   ```
2. In the lobby, set one seat to **Friend** and start the match.
3. Find the match code in the in-game **Seats** panel and send it to your friend.
4. Your friend sets the server address in Settings to `ws://<your PC's IP>:8765/ws`.
5. Your friend opens **Join a Quest** from the main menu and enters the code.

Running tournaments at the same time works, but they use a lot of CPU, so opponents may feel slower.

---

## The distributed server

Instead of one server program, the distributed version runs several programs that work together. The
game connects to it exactly as to the single server, so nothing changes in the game's Settings.

```
 game clients / test bots
          |  WebSocket
          v
   +-------------+        +-------------------------+
   |  gateway(s) |------->|  game servers (workers) |  each match runs on exactly one worker
   +-------------+        +-------------------------+
        |    |                  |           |
        |    +----- Redis ------+           |  every move is saved before it is announced
        |   (who runs what, queues)         v
        |           |                 +------------+
        +---------->| matchmaker  |   | PostgreSQL |  matches, moves, snapshots, results
                    | + supervisor|   +------------+
```

| Part | What it does |
|---|---|
| **Gateway** (port 8765) | The only address players connect to. Sends each player to the game server that runs their match and moves them if that server fails. Several gateways can run side by side. |
| **Game servers ("workers")** (ports 9101, 9102, ...) | Each runs many matches: checks every move, runs the computer players, saves every move. |
| **Matchmaker and supervisor** | Groups players who pressed **Find a Match** and places new matches on the least busy worker. Restarts the matches of a crashed worker on the others. A second copy can wait as a standby. |
| **Redis** (port 6390 locally) | Shared memory the parts use to coordinate: which worker runs which match, which workers are alive, the matchmaking queue. Locally, a built-in stand-in is used, so nothing needs installing. |
| **Database** | Every match, move, snapshot and result. Locally a SQLite file; in the Docker version PostgreSQL. |

### Run it on this PC

Stop the normal server first, because both use port 8765. Then start a gateway, the matchmaker and 3 game
servers (keep this window open):
```bash
python -m hexquest.cluster up --workers 3
```
Wait for `HexQuest cluster is up`, then press Play in Unity (or start `HexQuest.exe`). Stop everything with
**Ctrl+C**.

The same, but crashed game servers are started again automatically:
```bash
python -m hexquest.cluster up --workers 3 --restart
```

More gateways (on ports 8765, 8766, ...):
```bash
python -m hexquest.cluster up --workers 3 --gateways 2
```

What is running where:
- http://127.0.0.1:8765/cluster shows the workers, how busy each one is, which worker runs which match,
  and the matchmaking queue.
- http://127.0.0.1:8765/metrics shows the counters: matches, moves, failovers and matchmaking.

**Crash demo:** during a match, open Task Manager, find a `python` process whose command line contains
`hexquest.cluster worker`, and end it. The game shows "Game server lost - moving your match to another
server...", and a few seconds later the match continues from the last move on another game server.

Each part can also be started on its own, which is how Docker runs them:

| Command | Starts |
|---|---|
| `python -m hexquest.cluster gateway --port 8765 --redis redis://HOST:6379/0 --db DATABASE` | A gateway |
| `python -m hexquest.cluster worker --port 9101 --redis ... --db ...` | A game server |
| `python -m hexquest.cluster matchmaker --redis ...` | The matchmaker and supervisor |
| `python -m hexquest.cluster redis --port 6379` | The built-in Redis stand-in |

`DATABASE` is a SQLite file path or a PostgreSQL address such as
`postgresql://hexquest:hexquest@localhost:5432/hexquest`.

### Run it with Docker (real Redis and PostgreSQL)

Start **Docker Desktop** first and wait until it says the engine is running (`docker info` then answers
without an error). From the `backend` folder, start a gateway, the matchmaker, 3 game servers, Redis and
PostgreSQL (a primary and a hot-standby copy):
```bash
docker compose up -d --build --scale worker=3
```
For the LLM style coach, put `GROQ_API_KEY=...` in `backend/.env` before this command (Compose reads it
and passes it to every container). After changing the key, run the command again.

Check it. Look for `"ok": true` and `"workers": 3`:
```bash
curl http://127.0.0.1:8765/health
```

PostgreSQL runs as a **primary** that receives every write and a **hot standby** that copies it
continuously. The Chronicles, replays and Hall of Fame are read from the standby. Check that the standby
is replicating (it answers `t` for "in recovery"):
```bash
docker compose exec postgres-standby psql -U hexquest -c "select pg_is_in_recovery()"
```
The primary's side of the same link (`streaming`, and how far the copy is behind):
```bash
docker compose exec postgres psql -U hexquest -c "select client_addr, state, replay_lag from pg_stat_replication"
```
The gateway's `/health` shows the standby under `read_replica`: whether it is up, how many seconds of
changes it still has to apply (`lag_s`, 0 when it has everything), and how many reads went to the standby
and how many to the primary. If you ran an older version of this file, recreate the databases once so the
standby can be set up: `docker compose down -v` (this deletes the saved matches in Docker).

**Playing against it.** The cluster's gateway uses port 8765, the same as the single server, so the game
connects to it with no change in Settings. The game starts its own bundled server only when nothing
answers on that port. Matches played this way are saved in the Docker PostgreSQL database, not in
`backend/data`; the two histories are separate.

**Looking inside the database:**
```bash
docker compose exec postgres psql -U hexquest
```
For example, `select status, count(*) from matches group by status;`. Every move takes effect once, so
these two checks always answer `0` (no move number saved twice, no request applied twice):
```sql
select count(*) from (select match_id, seq from actions group by 1, 2 having count(*) > 1) d;
select count(*) from (select match_id, request_id from applied_requests group by 1, 2 having count(*) > 1) d;
```
Type `\q` to leave.

Watch the logs (one JSON line per event):
```bash
docker compose logs -f gateway matchmaker worker
```

Crash demo: kill one game server container. Its matches move to the others within a few seconds:
```bash
docker kill $(docker compose ps -q worker | head -n 1)
```

Add capacity. New workers register themselves and get new matches:
```bash
docker compose up -d --scale worker=5
```

Stop everything. The saved matches stay in Docker volumes (`backend_hexquest-pg` and `backend_hexquest-pg-standby`) and
are there again after the next `up`:
```bash
docker compose down
```
Stop everything **and delete the saved matches** (both database copies start empty next time):
```bash
docker compose down -v
```
After changing Python code, rebuild the image and restart the containers that use it (the databases keep
running and keep their data):
```bash
docker compose up -d --build --scale worker=3
```

To run the single server in one container instead:
```bash
docker build -t hexquest-server .
```
```bash
MSYS_NO_PATHCONV=1 docker run -d --name hexquest -p 8765:8765 -v hexquest-data:/data hexquest-server
```

---

## How the server stays correct when things fail

| Problem | How it is handled |
|---|---|
| **Keeping every player's view identical** | A match has one authoritative copy, on one worker. That worker applies the match's moves one at a time, saves each one, and only then announces it. Every update carries a version number (the move count); players' games ignore anything older than what they already have, and after a reconnect they receive a full snapshot. |
| **Conflicting or invalid moves** | A move must name the current turn, come from the seat's owner, be legal and have a fresh request id. Anything else is refused with a reason and the player's game is resynchronised. Seat changes only happen between turns. |
| **A move sent twice** (lost reply, reconnect, failover) | Each move's request id is saved in the same transaction as the move, and the database refuses a second copy. A worker that takes over a crashed worker's match reloads these ids, so a resent move is refused there too ("duplicate request") and the player gets the current board. Every move takes effect exactly once. |
| **Matching players and choosing a server** | The matchmaker groups waiting players oldest first and fills empty seats with computer players after the chosen wait. It removes the tickets before creating the match, so no player is seated twice. New matchmade matches are placed with the **Contract Net** protocol: the matchmaker announces the match to every live worker, each one bids (its load, how fast its database saves are, its open connections) or refuses (full, shutting down), and the cheapest bid wins. If the winner cannot create the match, the next bid gets it. Matches started from the lobby, and recovered matches, use "power of two choices" (two random workers with free room, the less busy one wins), which is faster. Matched players get up to 15 seconds to connect before the first turn. |
| **More matches** | Matches are independent, so they spread over workers. More workers and gateways are added by starting more processes or containers; they register themselves. |
| **A player disconnects** | The match keeps running. The autopilot covers the seat; the game reconnects with its seat token and gets the board back exactly. |
| **A game server crashes** | Each worker holds a 4-second lease on each of its matches and renews it every second. When a worker dies, its leases expire, the supervisor gives each of its matches to a live worker, and that worker rebuilds the match from the database (last snapshot plus the moves after it, every state checked). Gateways move the players there with their seat tokens. |
| **A game server is cut off or stalls** | Before every save a worker checks that its lease is still certainly valid; if not, it stops the match without saving anything. If an out-of-date copy still tries to save, the database refuses the duplicate move number and that copy stops: there is always exactly one history. |
| **A game server is shut down on purpose** | It stops its matches and hands their leases back at once, so they continue elsewhere immediately. |
| **The matchmaker crashes** | A standby matchmaker takes over when the leader's lease expires. Waiting players stay in the queue. |
| **A gateway crashes** | Players reconnect (to any gateway) with their seat tokens. Matches are not affected. |
| **The database refuses a save** | The match pauses instead of continuing with unsaved history, and continues from the last saved move once the problem is fixed. |
| **The database's main copy is busy** | History pages read the hot standby. A match is read from the standby only once the standby shows it finished. Changes reach the standby in commit order, so it then has every move. A match still running, or one the standby has not received yet, is read from the main copy, so players always see their own latest match. If the standby is down, reads go to the main copy. |
| **Counting wins across servers** | Each game server keeps its own copy of the Hall of Fame and only ever adds to its own counter. The copies are shared through Redis every second and merged by taking, for each server, the larger count. Merging gives the same result in any order and any number of times (a CRDT), so no locking is needed, and a crashed server's wins survive in every other copy and in the database. |
| **Server speed** | Each worker saves the moves of all its matches through one writer that groups whatever is waiting into one transaction ("group commit"); every move is still saved before it is announced. Computer players think on one queue per worker, so many thinking at once cannot slow all of them down. |

---

## Measured performance

How to repeat the measurements: each one starts its own temporary servers, so stop any running server or
cluster first. Each takes several minutes, and the reports (Markdown with a chart, plus JSON) are written
to `backend/reports/ds/`.

Capacity: how many matches 1, 2 and 4 game servers can hold at normal game speed, with a Strategist in
every match. `--failover` also kills a game server mid-run and measures how fast its matches come back:
```bash
python -m hexquest.loadtest bench --workload capacity --workers 1 2 4 --matches 4 8 16 32 --failover
```

Stress: the most moves per second, with computer players that do not pause:
```bash
python -m hexquest.loadtest bench --workload stress --workers 1 2 4 --matches 8 16 32 64 --failover
```

Load any running server (the single server, the cluster or Docker) with 16 matches for 30 seconds:
```bash
python -m hexquest.loadtest run --url ws://127.0.0.1:8765/ws --matches 16 --duration 30
```

The same against Docker, killing one game server after 8 seconds; it fails if any match is lost or
inconsistent:
```bash
python -m hexquest.loadtest run --url ws://127.0.0.1:8765/ws --matches 6 --duration 30 --kill-at 8 --kill-cmd "docker kill $(docker compose ps -q worker | head -n 1)" --require-recovery
```

### Results on the development PC

The machine had 16 logical CPUs, Windows 11 and Python 3.13. Each part was a separate process, using the
built-in Redis stand-in and one shared SQLite file.

**Capacity** (normal pacing; Strategist, Warlord, Wanderer and one player per match):

| Game servers | Matches held within the targets | Moves per second at 32 matches | Compared with 1 server |
|---|---|---|---|
| 1 | 8 | 11.0 | 1.00x |
| 2 | 16 | 20.7 | 1.88x |
| 4 | 32 | 28.8 | 2.62x |

"Within the targets" means:
- player moves answered within 0.5 s, 95% of the time;
- computer turns delayed by at most 1.5 s beyond their planned pause, 95% of the time;
- every match keeping at least 75% of its normal pace, with no errors.

Capacity doubles with each doubling of game servers.

**Stress** (no pauses, cheap computer players):

| Game servers | Moves per second at 64 matches | Response time, 95% of moves |
|---|---|---|
| 1 | 947 | 94 ms |
| 2 | 1,434 | 83 ms |
| 4 | 1,268 | 144 ms |

Here the shared SQLite file is the limit, because it lets only one program save at a time. The diagnosis,
with 4 workers:

| Setup | Moves per second |
|---|---|
| Each worker with its own in-memory database | 3,665 |
| One shared SQLite file | 1,160 |
| One shared SQLite file with group commit | 1,541 |

This is why the Docker version uses PostgreSQL.

**Consistency and recovery:**
- About 3,000 stored matches replayed exactly, with every state check matching.
- No move was missing, repeated or out of order.
- Hard-killing a game server lost no matches. Players were back in their matches on other servers after a
  median of 4.6-4.7 seconds (at most 6.2 s): the 4-second lease plus the time to rebuild the match.

**Problems the measurements found, and their fixes:**
- **Two copies of a match:** saving moves blocked a worker under load, its heartbeats came late, and a
  second copy of its matches started elsewhere. The database refused the stale copy's moves, so nothing
  was corrupted. Fixed with the writer thread and the lease check before every save.
- **Collapse with many Strategists:** all thinking at once on one worker dropped it from 6.4 to 0.6 moves
  per second at 16 matches. Fixed with one thinking queue per worker.
- **Slow replies to players while a Strategist thought:** 244 ms. Workers now switch to answering players
  more often: 14 ms.
- **Uneven placement:** every match started in the same second went to the same worker, so 4 workers
  performed like 1. Fixed with power-of-two-choices placement.

---

## Working with the computer players

The names used in commands are the technical ones:

| In the game | In commands |
|---|---|
| Wanderer | `random` |
| Warlord | `greedy` |
| Strategist | `planner` |
| Tactician | `adaptive` |
| Oracle | `learner` |

### Tournaments (computer vs computer)

Tournaments do not need the server. Each agent plays every seat in turn; `--games` is how many games:
```bash
python -m hexquest.tournament --agents learner adaptive greedy --games 30 --workers 4
```

More examples:
```bash
python -m hexquest.tournament --agents greedy random --games 200
```
```bash
python -m hexquest.tournament --agents planner greedy --games 40
```
```bash
python -m hexquest.tournament --agents adaptive greedy random --games 90 --events
```

Options:
- `--workers 4` uses four CPU cores. Check how many you have with `echo $NUMBER_OF_PROCESSORS`.
- `--events` turns on the surprise events.
- `--db data/tournament.db` saves every game so it can be replayed.
- `--out <folder>` saves the results somewhere else; `--no-save` only prints the table; `--no-charts` skips
  the charts.
- `--coach rules` (or `--coach llm`) lets the thinking agents change style during each game, as in the
  game. The default, `off`, keeps every agent in one style so results are reproducible; `llm` needs the key
  and makes results depend on the model's answers.
- The Strategist is slow, so use fewer games with it (about 40 gives a rough picture).

To change the Strategist's strength, put the settings in quotes:
```bash
python -m hexquest.tournament --agents "planner:rollouts=30,horizon=3" greedy --games 60
```

#### How a tournament measures performance

- **Fair games.** Game *g* is played on the map made from seed *g* (seeds 0, 1, 2, ... or from `--seed`).
  The seats rotate by one every game, so each agent plays every seat equally often when the number of
  games is a multiple of the number of players. The "Win rate by seat" chart shows whether a seat advantage
  is left.
- **Same conditions for everyone.** Every agent sees only the public board and gets the same time budget
  (5 s per decision).
- **What is recorded.** After every game, for each agent: the final score, the hexes it holds, whether it
  won, every decision's thinking time and any failures.

| Measure | How it is worked out |
|---|---|
| **Win rate** | Games won / games played. A tie for first (same score and same number of hexes) gives each tied agent an equal share of the win. |
| **95% CI** of the win rate | Wilson score interval. If it includes the fair share (1 / number of players), the difference from an average agent could be luck: play more games. Two agents whose intervals do not overlap are clearly different. |
| **Score** | Final score: 20 per hex + 1 per coin kept. |
| **Margin** | Own score minus the best rival's score in the same game. Positive: won by that much. Negative: how far behind the winner. |
| **Cells** | Hexes held at the end. |
| **Efficiency** | Final score / (starting coins + all coins gathered). How well an agent turned income into points. |
| **p50 / p95 ms** | Median and 95th-percentile time per decision, measured around the agent's `choose` call only. |
| **Failures** | Crashes, illegal moves and decisions slower than 1.5 x the time budget. Each one is played as a Pass. Should be 0. |
| **Head to head** | For each pair of agents, the share of their shared games in which the first finished ahead of the second (ties count half). |

Intervals for averages (score, margin, cells, efficiency) are the average ± 1.96 standard errors.

#### Saved results and charts

Every tournament saves its results in its own folder,
`backend/reports/tournaments/<date>-<time>_<agents>/`, always in the same layout:

| File | Contents |
|---|---|
| `report.md` | The settings, the results table, the head-to-head table, how it was measured and the charts. Open it in VS Code (Markdown preview) or on GitHub. |
| `summary.csv` | One row per agent: every measure above with its interval. Opens in Excel. |
| `games.csv` | One row per agent per game: seed, seat, score, margin, hexes, rank, win share, efficiency, decision times, failures. For your own analysis. |
| `results.json` | All of the above in one file (format `hexquest-tournament/1`). The charts are drawn from it. |
| `charts/*.png` | Seven charts (below). |

The charts are drawn by a separate script (it needs matplotlib, which is in `requirements-dev.txt`):
1. Win rate with its 95% interval and the fair share.
2. Score margin over the best rival, as box plots.
3. Hexes held at the end.
4. Time per decision (median and 95th percentile).
5. Win rate by seat.
6. Win rate as the games accumulate.
7. A head-to-head heat map.

Each agent keeps the same colour in every chart and every run, so runs can be compared side by side.
The tournament draws them automatically; to draw them again, for an older run or after changing the
script:
```bash
python -m hexquest.tournament_charts --latest
```
```bash
python -m hexquest.tournament_charts --all
```
```bash
python -m hexquest.tournament_charts "reports/tournaments/<run folder>"
```

Example: 100 games of five agents (`--agents learner planner adaptive greedy random --games 100 --workers 8`):

| | |
|---|---|
| ![Win rate](images/tournament_win_rate.png) | ![Score margin](images/tournament_score_margin.png) |
| Win rate with its 95% interval; dashed line: the fair share | Score margin over the best rival in each game |
| ![Head to head](images/tournament_head_to_head.png) | ![Time per decision](images/tournament_decision_time.png) |
| Head to head: how often the row agent finished ahead of the column agent in the same game | Time per decision (log scale): median and 95th percentile |

**Reading a result:** the Strategist wins 43% of five-player games (fair share 20%, interval 34-53%),
then the Oracle 25% (18-34%). The Warlord (17%) and the Tactician (15%) overlap the Oracle's interval, so
this tournament cannot separate those three; the Wanderer never wins. The Strategist pays for its lead in
time: about 400 ms per move against 0.5 ms for the Oracle (median on the development PC). Head to head, the Strategist
finishes ahead of every rival (60-70% of games), the Oracle ahead of the Tactician (65%) and the Warlord (61%), and
every agent ahead of the Wanderer in every game.

### Retrain the Oracle (about 6 minutes)

```bash
python -m hexquest.learn.pipeline --games 3000 --runs 3 --eval-games 400
```
It does four things:
1. Trains three independent runs.
2. Tests each against the untrained version on games it never trained on.
3. Records every version in `backend/models/registry.json` and writes a report to `backend/reports/`.
4. Makes the best run the active Oracle only if its improvement is statistically supported.

**Latest retraining (19 December 2026, report `backend/reports/learning_20261219-094453.md`):** the
same settings as above, 9000 training games in about 6.5 minutes. All three runs again beat the Warlord in
71% of held-out two-player games (95% interval 66-75%, untrained version 50%) and scored 30.7 ± 2.0 points
more per game than the untrained version, so the result is the same as the previous training. The new
run `04cbd498` was made the active Oracle; its learned weights differ from the previous ones by at most
0.02 (for example `resources` 0.40, `income_here` 0.45, `expandable` -0.15, `late_resources` -0.19).

Restart the server afterwards so it loads the new version. For the downloadable game, rebuild the server
(see [Building the downloadable game](#building-the-downloadable-game)).

A damaged model file is detected (its fingerprint no longer matches) and refused: the Oracle then plays
with the Warlord's judgement and shows as `fallback-greedy` in the Inspector.

### Train the Oracle on several processes (parameter server)

Self-play games are independent, so they can be played by several worker processes at once. This
process keeps the weights (the parameter server). Each worker takes the current weights, plays a few
games, works out how the weights should change and sends that back:
```bash
python -m hexquest.learn.distributed --workers 4 --mode sync --games 800 --baseline
```
```bash
python -m hexquest.learn.distributed --workers 4 --mode async --games 800
```
- `--mode sync`: every step, all workers start from the same weights and the server averages their
  results before one update. Every step waits for the slowest worker.
- `--mode async`: each worker's result is applied as soon as it arrives. Nobody waits, but a result may
  have been worked out on weights that are already a few updates old. This is reported as "staleness".
- `--baseline` also runs the same number of games on one worker and prints the speed-up (on the
  development PC: about 3x with 4 workers; the rest goes to starting processes and moving data).
- The result is saved as `backend/models/learner_distributed.json`. It does not replace the active Oracle.

### Agents as strategies: the game-theory view

Treat a two-player match as a game where each player's choice is *which agent to play*. This command
plays every pair of agents on paired maps (each map from both seats) and works out the payoff matrix and
its equilibria. It writes `backend/reports/game_theory.md`:
```bash
python -m hexquest.gametheory --agents random greedy adaptive learner "planner:rollouts=20" --games 60 --workers 8
```
It is played on the 61-hex board: on the default 91-hex board two heroes rarely meet in a two-player
game, and every capable agent ties.

Results (60 games per pair, win rate of the row agent):

| | Wanderer | Warlord | Tactician | Oracle | Strategist |
|---|---|---|---|---|---|
| **Wanderer** | 0.50 | 0.00 | 0.00 | 0.00 | 0.00 |
| **Warlord** | 1.00 | 0.50 | 0.48 | 0.23 | 0.28 |
| **Tactician** | 1.00 | 0.52 | 0.50 | 0.27 | 0.32 |
| **Oracle** | 1.00 | 0.77 | 0.73 | 0.50 | 0.57 |
| **Strategist** | 1.00 | 0.72 | 0.68 | 0.43 | 0.50 |

- The game is **constant-sum**: one player's win rate is the other's loss, so every outcome is
  Pareto optimal.
- The Oracle is the **best response** to every agent, including the Strategist (57%).
- Removing agents that are always beaten by another one (iterated elimination of strictly dominated
  strategies) leaves only the Oracle. The only **Nash equilibrium**, pure or mixed, is (Oracle, Oracle).
- The one-step Warlord and the adaptive Tactician are about even. Both lose to the agents that look
  further ahead (Strategist) or learned their judgement (Oracle).
- In two-player games the Oracle beats the Strategist; with five players the Strategist wins more often
  (see the tournament above). Which agent is "best" depends on the table, which is one reason the style
  coach switches styles during a match.

---

## Saved matches and replays

Every match the server plays is saved, with every move, dice roll, surprise event and seat change, so it
can be replayed exactly.

List recent matches:
```bash
python -m hexquest.replay --list
```

Show one match move by move:
```bash
python -m hexquest.replay --show <match id>
```

Re-play every saved match and check that each one comes out exactly the same:
```bash
python -m hexquest.replay --verify-all
```

In the game: main menu > **Chronicles**.

---

## Operations: health, backups, recovery, updates

**Health and checks**

Health: `ok` must be true and `db` must be `"ok"`:
```bash
curl http://127.0.0.1:8765/health
```

Counters (matches, connections, moves):
```bash
curl http://127.0.0.1:8765/metrics
```

Database check (the SQLite file is intact and every finished match replays exactly):
```bash
python -m hexquest.ops check
```

After any start or update, run the smoke test against a running server. It checks health, plays a short
match over the network and confirms it was saved. Exit code 1 means roll back:
```bash
python -m hexquest.ops smoke --url http://127.0.0.1:8765
```

**Backups** (SQLite; safe while the server is running). This writes a consistent copy into
`backend/data/backups/` and keeps the newest 14:
```bash
python -m hexquest.ops backup --out data/backups --keep 14
```
Schedule it daily (Task Scheduler on Windows) and keep a copy on another drive.

For the Docker version (PostgreSQL), back up:
```bash
docker compose exec postgres pg_dump -U hexquest hexquest > backup.sql
```
and restore, with the gateway, matchmaker and workers stopped:
```bash
docker compose exec -T postgres psql -U hexquest hexquest < backup.sql
```

**Restore a SQLite backup**
1. Stop the server.
2. Restore. The current file is kept as `hexquest.db.before-restore`:
   ```bash
   python -m hexquest.ops restore data/backups/hexquest-YYYYMMDD-HHMMSS.db --force
   ```
3. Run `python -m hexquest.ops check`, then start the server again.

**Recovery after a crash or restart:** nothing needs to be done by hand.
- Every accepted move is saved before it is announced, and a full snapshot is saved every round.
- Running matches stay "running" in the database. When a player's game reconnects, the server rebuilds the
  match from the last snapshot plus the moves after it, checks every state, and the match continues.
- `python -m hexquest.replay --list` shows which matches would be resumed (status `running`).

**Updates and rollback**
- Update the code, restart, and run the smoke test.
- If the smoke test fails, go back to the previous version of the code and restart. Saved data never
  needs restoring for a code rollback, because database tables are only ever added, never changed.
- If a release damaged data, restore the last backup.
- With Docker: `docker compose up -d --build`. Workers are replaced one by one and their matches continue
  on the others.

**Oracle rollback:** every trained version stays listed in `backend/models/registry.json`. Copy an older
version's file over `backend/models/learner_best.json` and restart.

**Failure demonstrations**

| Failure | How to trigger it | What happens |
|---|---|---|
| Player's network drops | Turn off Wi-Fi on the game's PC for about 10 s | "Reconnecting..." banner; the autopilot covers the seat; the board is restored on reconnect |
| Server restart | Stop the server with Ctrl+C during a match and start it again | The game reconnects; the match is rebuilt from the saved moves and continues |
| Game server crash (distributed) | End a worker process, or `docker kill` a worker container | Within about 4-6 s its matches continue on other workers; the game shows "moving your match" |
| Matchmaker crash (distributed) | Stop and restart the matchmaker | Queued players stay in the queue; matching resumes |
| Computer player failure | Built into the tests (crashing and slow agents) | The turn becomes Pass; after 5 failures the seat drops out |
| Damaged Oracle file | Edit a number in `backend/models/learner_best.json` and restart | The Oracle is refused and plays as `fallback-greedy` |

**Checking the Unity scripts compile** (Unity must be closed). Run this in PowerShell from the project
folder; no `error CS` lines means every script compiles:
```powershell
& "C:\Program Files\Unity\Hub\Editor\6000.6.9f1\Editor\Unity.exe" -batchmode -quit -projectPath . -logFile unity-build.log; Select-String -Path unity-build.log -Pattern "error CS"
```

---

## Building the downloadable game

The downloadable game is a folder with:
- `HexQuest.exe`: the game.
- `Server/hexquest-server.exe`: the game server, with Python, every package and the trained Oracle inside.

**How it behaves:**
- When the game starts, it starts this server in the background (no window) and stops it when you quit.
  If the game crashes, the server notices and stops itself too.
- If a server is already running on the same address (the Python server, the cluster or Docker), the game
  uses that one and starts nothing.
- If Settings points at another computer, the game connects there and starts nothing.
- If port 8765 is taken by something else, set the address in Settings to another port (for example
  `ws://127.0.0.1:8766/ws`); the game then starts its server on that port.
- The server writes its messages to `Server/server.log`.

### Before the first build

| Needed | How to check |
|---|---|
| The Python environment with all packages, including the packaging tool PyInstaller | Done by [Setting up the project](#setting-up-the-project) (`requirements-dev.txt` includes PyInstaller). `backend/.venv/Scripts/python -m PyInstaller --version` prints a version. |
| Unity **6000.6.9f1** with **Windows Build Support** | Unity Hub > Installs > 6000.6.9f1 > the gear icon > Add modules > Windows Build Support (Mono). Installed in the default place (`C:\Program Files\Unity\Hub\Editor\6000.6.9f1`), it is found automatically; otherwise add `--unity "<path to Unity.exe>"` to the build command. |
| The Unity editor is closed | Unity cannot build a project that is open in the editor. |

You do not need to open the project in Unity first: the build imports it by itself. The very first build
therefore takes longer (Unity prepares its `Library` folder, about 5-15 minutes); later builds take a few
minutes.

### Build it

1. Open Git Bash in the project folder:
   ```bash
   cd "<your-folder>/HEXQUEST"
   ```
2. Run the build (this one command does the whole build):
   ```bash
   backend/.venv/Scripts/python tools/build_app.py
   ```
3. Wait until it prints `Done.` It shows each step as it goes:
   - `server bundled: ...`: the server, Python and the Oracle are packed into `backend/dist/hexquest-server/`.
   - `game built: ...`: Unity built the game into `Build/HexQuest/`, with the hex icon, and copied the
     server next to it into `Build/HexQuest/Server/`.
   - `zip: ...`: everything was zipped into `Build/HexQuest-Windows.zip` (about 75 MB), ready to copy or send.
4. Play:
   ```bash
   ./Build/HexQuest/HexQuest.exe
   ```
   Or open the `Build/HexQuest` folder in File Explorer and double-click `HexQuest.exe`.

If something fails, the message says which step. The full Unity log is `Build/unity-build.log`.
`Build/` and `backend/dist/` exist only on your PC; they are not part of the repository.

### Rebuilding after changes

| Command | Use it when |
|---|---|
| `backend/.venv/Scripts/python tools/build_app.py --game-only` | Only Unity code changed (reuses the packed server) |
| `backend/.venv/Scripts/python tools/build_app.py --server-only` | Only Python code changed (then rebuild the game, or copy `backend/dist/hexquest-server` to `Build/HexQuest/Server`) |
| `backend/.venv/Scripts/python tools/build_app.py --no-zip` | Skip the zip |
| Unity menu **HexQuest > Build Windows App** | The same game build from inside the editor (uses the last packed server) |
| Unity menu **HexQuest > Apply App Icon** | Re-apply the icon after redrawing it |

Redraw the icon (it is generated, not hand-drawn):
```bash
backend/.venv/Scripts/python tools/make_icon.py
```

Re-take the screenshots in this README. Run this from the project folder; the game plays itself for about two
minutes, saves the pictures into `images/` and closes:
```bash
./Build/HexQuest/HexQuest.exe -screenshots "$PWD/images"
```

The packed server runs every server command without Python, for example a whole cluster:
```bash
./Build/HexQuest/Server/hexquest-server.exe cluster up --workers 3
```

---

## Reference

### The rules in numbers (version 1.1.0)

| Rule | Value |
|---|---|
| Board | Hex grid of radius 5 (91 hexes, default), 6 (127) or 7 (169) |
| Players | 2-6, starting in the corners, taking turns in a fixed rotation, one action per turn |
| Rounds | 40 by default (lobby: 20 / 30 / 40 / 60) |
| Start | 20 coins, a home hex with 2 soldiers and a deposit of 4 |
| Deposits | 30% of the other hexes have a deposit of 1-6; surges can raise it to at most 12 |
| Move | To a neighbouring hex that is not blocked and has no other hero on it |
| Claim | 10 coins: an empty, unblocked hex next to your land, with 1 soldier |
| Reinforce | 6 coins: +1 soldier on one of your hexes, at most 9 |
| Attack | From your hex with at least 2 soldiers into a neighbouring enemy hex. Each side rolls one die per soldier; the higher total wins and ties go to the defender. **Win:** the hex is yours with (attackers - 1) soldiers, and the source keeps 1. **Loss:** the source loses 1 soldier (minimum 1). |
| Gather | 2 + 2 x your gather level + the deposit of the hex your hero stands on |
| Upgrade | 16 + 12 x current level coins; at most level 3 |
| Pass | Always allowed |
| Score | 20 per hex owned + 1 per coin left; ties go to the player with more land |
| Surprise events (each round, hidden until they happen) | Resource shift 15% (deposits within 2 hexes of a random hex change by 4 up or down); blocked hexes 10% (3 hexes impassable for 3 rounds, never under a hero); dropout 0% by default (2% in event experiments; never below two players) |
| A player who drops out | Their hexes stay on the board: they can be attacked but are never reinforced |

Changing any of these numbers means changing the rules version. Saved matches keep the rules they were
played with, so they still replay, and Oracle versions trained on older rules are marked out of date.

### Timing and failure settings

| Setting | Default | Notes |
|---|---|---|
| Computer player thinking pause | 1.2 s | A little longer after an attack, so the dice and captions finish first |
| Computer player time limit | 5 s | Over 7.5 s, a crash or an illegal move becomes Pass; 5 failures and the seat drops out |
| Player turn timer | Lobby: off / 30 / 60 / 120 s | When time runs out, the turn is passed |
| Missed turns before the autopilot | 3 | Then the autopilot plays, or the seat drops out (lobby "If I drop" setting) |
| Disconnect policy | Autopilot (Warlord) | Alternative "pass": wait 20 s each turn, then pass |
| Seat changes | Between turns only | Refused while that seat's computer player is thinking |
| Game server lease | 4 s, renewed every 1 s | How long a crashed worker's matches wait before moving |

### Ports and addresses

| Port | Used by |
|---|---|
| 8765 | The single server, or the cluster's first gateway (only one of them at a time) |
| 8766 and up | More gateways (`--gateways`) |
| 9101 and up | Game servers in the cluster |
| 6390 | The built-in Redis stand-in of `cluster up` |
| 6379 / 5432 | Redis / PostgreSQL in Docker |

### Server addresses (HTTP)

| Address | What it returns |
|---|---|
| `/health` | Whether the server (and its database, Redis and workers) is working |
| `/metrics` | Counters: matches, connections, moves, failovers, matchmaking |
| `/cluster` | (gateway) Workers, their load, which worker runs which match, the queue |
| `/agents`, `/models`, `/training/curve` | Computer players, Oracle versions, the Oracle's training curve |
| `/matches`, `/matches/<id>`, `/matches/<id>/replay` | Saved matches, one match in full, a match prepared for replay |
| `/halloffame` | Wins and games per champion, merged from every game server |
| `/rules/ask?q=...` | Ask the Rulebook: the answer, and the rulebook sections it came from |
| `/agents/types` | Each computer player's agent type and architecture, and the Oracle's learning parts |
| `ws://.../ws` | The game connection |

### Environment variables

| Variable | Meaning | Default |
|---|---|---|
| `HEXQUEST_DB` | Match database: a SQLite file or a `postgresql://` address | `backend/data/hexquest.db` |
| `HEXQUEST_REDIS` | Redis address for the distributed server | `redis://127.0.0.1:6379/0` |
| `HEXQUEST_AGENT_DELAY` | Computer player thinking pause in seconds | 1.2 |
| `HEXQUEST_AGENT_THREADS` | Computer players thinking at once per game server | 1 |
| `HEXQUEST_WORKER_URL` | How gateways reach a game server | `ws://<its own address>:<port>/ws` |
| `HEXQUEST_WORKER_CAPACITY` | Most matches per game server | 50 |
| `HEXQUEST_READ_DB` | Read-only copy (hot standby) for the history pages | not set: the main database |
| `HEXQUEST_PLACEMENT` | How the matchmaker places new matches: `contract-net` or `p2c` | `contract-net` |
| `GROQ_API_KEY` | The Groq key for the LLM style coach and Ask the Rulebook; also read from a `.env` file (see [Getting and adding the Groq API key](#getting-and-adding-the-groq-api-key)) | not set: the rule coach decides, the rulebook quotes passages |
| `GROQ_MODEL` | The style coach's model | `openai/gpt-oss-120b` |
| `HEXQUEST_LLM` | `off` turns every LLM call off | on |
| `HEXQUEST_LOG_LEVEL` | Log detail | INFO |

### Project layout

| Folder | Contents |
|---|---|
| `Assets/` | The Unity game: scripts, art, sounds, the icon |
| `backend/hexquest/` | The game rules, computer players, server, distributed server, tools |
| `backend/tests/` | Automated tests |
| `backend/models/` | The trained Oracle and its version registry |
| `backend/deploy/` | PostgreSQL replication scripts used by Docker Compose (primary and hot standby) |
| `backend/data/` | Saved matches (not in Git) |
| `backend/reports/` | Tournament results and charts (`tournaments/`), training, performance and game-theory reports |
| `tools/` | Build script, icon and art generators, the PDF generators |
| `docs/` | The documentation, codebase guide, commands and work-division PDFs, the presentation, and `team.json` (the names on the documentation cover) |
| `images/` | The screenshots in this README |
| `Build/` | The built downloadable game (not in Git) |

---

## What the project covers

The same game serves two courses: Designing Intelligent Agents and Distributed Systems. This section
maps each course's topics onto the parts of HexQuest that implement them.

### Designing Intelligent Agents

**The task environment (PEAS).** One description holds for every seat, human or computer:

| | HexQuest |
|---|---|
| **Performance measure** | Final score (20 per hex + 1 per coin) and winning; in training, the score margin over the best rival |
| **Environment** | A hex map of 61-169 hexes with deposits, rival heroes and their land, and hidden events (deposit surges and depletions, rockslides, dropouts) |
| **Actuators** | The seven deeds: Move, Claim, Reinforce, Attack, Gather, Upgrade, Pass |
| **Sensors** | The public board: owners, soldiers, deposits, blocked hexes, every hero's position, coins and level, the round. Never future dice or future events |

**Properties of the environment:**
- **Fully observable** for the present: the whole board is public. The future is hidden: dice and events
  are not.
- **Stochastic** (dice and events) and **strategic** (rivals choose too).
- **Sequential**: claims and upgrades pay off many turns later.
- **Static while an agent thinks** (turn-based), with a time limit per decision.
- **Discrete**: hexes, coins and deeds.
- **Multi-agent and competitive**: 2-6 seats, any mix of humans and computer players.
- **Known rules**: the agents may simulate the engine, but not its hidden random numbers.

**Agent types and architectures.** The Inspector shows each computer player's type and architecture
during a match:

| Agent | Type | Architecture |
|---|---|---|
| Wanderer | Random baseline (no use of percepts) | None: a uniform choice among legal deeds |
| Warlord | Utility-based agent | Deliberative: simulates each legal deed once and maximises a utility function of the resulting position |
| Strategist | Goal-based agent with a world model | Deliberative planning: Monte Carlo simulation of several rounds, with a model of the opponents' play |
| Tactician | Model-based, utility-based agent | **BDI** (see below) |
| Oracle | Learning agent | Utility-based, with a utility function learned by self-play |
| Any of the four, coached | Hybrid: a deliberative meta-level over the four agents | A **style coach** (an LLM, or rules) reasons about the situation every few rounds and chooses which agent acts; that agent then decides each move |

**The Oracle as a learning agent:**

| Component | In HexQuest |
|---|---|
| Performance element | The frozen one-step lookahead that picks deeds during a match |
| Critic | The final score margin, compared after each training game with what the Oracle predicted |
| Learning element | The TD(lambda) update of the weights after every training game |
| Problem generator | Exploration: a random deed 20% of the time at first, falling to 3% |

**The Tactician as a BDI agent (practical reasoning):**
- **Beliefs** are its profile of every rival: who attacks it, who expands, who hoards, dropouts and
  deposit changes. It revises them every turn from the public board only.
- **Desires** are options scored from those beliefs: defend, retaliate, expand, enrich, exploit a dropout
  and grow.
- **Intention:** it commits to the strongest desire. It keeps that intention for up to 4 turns while it
  stays relevant. It reconsiders early when the world changes in a way that matters (it is attacked, a
  seat drops out, a deposit shifts). This balances being too bold (never reconsidering) against being too
  cautious (reconsidering every turn).
- **Means-ends reasoning:** the intention selects the plan, by emphasising the parts of its evaluation
  that serve it (for example soldiers and exposed borders for "defend"). A one-step lookahead then picks
  the concrete deed.

**LLM reasoning (the style coach).** A layered design: the language model never picks a move; it reasons
about the *situation* in words and chooses the decision procedure (the style), and the chosen agent does
the search. This keeps every move legal, fast and inside the time limit, while the high-level choice can
use common-sense reasoning about the whole match (who is winning, who is attacking, how much time is
left). The prompt carries public information only, so the coached agent still sees no more than a human.
The coach fails safe: no key, no network, a timeout or an unknown answer falls back to the deterministic
rule coach, and the reason is shown in the Inspector.

**Communication between agents:**
- **Speech acts.** Every message between the server, the computer players and the human clients carries
  a FIPA-ACL performative: `request` (a move, a seat change), `agree` / `refuse` (the server's answer),
  `inform` (new state, events, decisions), `failure` (errors).
- **Contract Net.** The matchmaker places matches with this protocol: `cfp` to every game server,
  `propose` / `refuse` bids, `accept-proposal` to the cheapest bid, `reject-proposal` to the others.

**Rational choice between agents (game theory).** The meta-game analysis treats the agents as strategies.
It covers the payoff matrix, best responses, dominance, Nash equilibria and Pareto optimality (see
[Agents as strategies](#agents-as-strategies-the-game-theory-view)).

**Retrieval-augmented generation.** Ask the Rulebook:
1. Checks the question (length limit, control characters removed).
2. Retrieves the best-matching rulebook passages with BM25. The passages are built from the live rules,
   so the numbers are always current.
3. Answers only from those passages and names the sections it used, or says the rulebook does not cover
   the question.

An optional language model can rewrite the answer. It is told to use only the passages, and if it fails
or refuses, the quoted answer is used (fail closed).

**Other requirements:**

| Requirement | How it is met |
|---|---|
| Fair play | Every computer player sees only what a human sees; dice and events are hidden until they happen; a time limit per decision |
| Training and evaluation | One command trains several runs, compares them on unseen games with confidence intervals, records every version and deploys only a real improvement |
| A learning environment | A standard turn-by-turn environment with action masks on the same rules, for training other agents |
| Reproducible experiments | Seeded matches; every move saved; every match replays exactly; tournaments report win rates with confidence intervals |
| Humans and agents together | Any seat human or computer; take over and hand back mid-match; autopilot for absent players; advisor for assisted play |

### Distributed Systems

**The system model:**
- **Partially synchronous.** Messages and processes are usually timely, but not always.
- **Failures are crashes** (no Byzantine behaviour). They are detected by heartbeats and lease timeouts:
  a worker that misses its 4-second lease is suspected. A suspicion can be wrong (a slow worker, a cut
  link), which is why fencing exists (below).
- **Time.** Leases are measured with each process's own monotonic clock, never compared across machines,
  so clock drift between machines cannot break them. The order of events in a match comes from the move
  number, a logical clock, not from wall-clock time.

**Ordering and consistency:**
- **Total order per match.** The worker that owns a match is its single sequencer: it numbers every move
  (`seq`) and everyone applies the moves in that order.
- **Linearisability per match.** A move is saved before it is announced, and only the lease holder may
  save, so every player sees one history that agrees with real-time order.
- **CAP choice for matches: consistency.** During a partition, a worker that cannot renew its lease stops
  its matches (self-fencing). A stale copy that still tries to save is refused by the database (the move
  number is the fencing token). The match pauses for a few seconds rather than splitting into two
  histories.
- **CAP choice for the history pages and the Hall of Fame: availability.** They read a replica or a CRDT
  and may be a moment behind.

**Course topics:**

| Course topic | In HexQuest |
|---|---|
| Client-server and RPC semantics | Moves are requests with ids. Saving the id with the move gives **at-most-once** execution, including across failover. Clients resend until they see a reply, so each move takes effect **exactly once**. |
| Replication | **State machine replication:** a match is rebuilt on any worker from its snapshot and move log, every state checked by hash. **PostgreSQL primary and hot standby** (streaming replication), with read routing that keeps read-your-writes. |
| Leader election and coordination | Leases for match ownership and for the active matchmaker (with a standby), heartbeats and self-fencing |
| Load balancing and task allocation | Contract Net for matchmade matches; power of two choices for lobby matches and recovery |
| Conflict-free replicated data types | The Hall of Fame: a grow-only counter per champion, merged by taking each server's maximum. Merging is commutative, associative and idempotent. |
| Distributed machine learning | Data-parallel Oracle training with a parameter server, synchronous (all-reduce) or asynchronous (stale gradients measured) |
| Authoritative multiplayer server, state sync, turns | One copy of each match; versioned updates; snapshots after reconnects; stale or duplicate moves refused |
| Matchmaking for 2-6 players | Find a Match; computer players fill empty seats |
| Persistence, reconnection, failure recovery | Snapshots plus the move log in PostgreSQL; failover to another worker; standby matchmaker |
| Deployment as separate containers | Docker Compose: Redis, PostgreSQL primary and standby, gateway, matchmaker, a scalable number of workers |
| Performance evaluation | The capacity and stress experiments above: response time, throughput, match capacity, recovery time |

Testing: 121 automated tests. They cover the rules, every agent (including the BDI commitment and the
style coach with a stand-in for the Groq API), saving and replay, the server protocol and its performatives, exactly-once moves
after a restart, the CRDT's merge laws, replica read routing, the rulebook answers, the game-theory
solution concepts, parameter-server training, seat control, reconnects, matchmaking by Contract Net and a
real crash of a game server in the middle of a match. A further 2 tests need PostgreSQL. On every push,
GitHub Actions also runs the PostgreSQL tests, the Docker build, the full Docker deployment, and a test
that kills a worker container under load.

---

## Common problems

| Message | Fix |
|---|---|
| `No module named fastapi` / `hexquest` | You are not in `backend`, or the environment is not active (no `(.venv)` at the start of the prompt). |
| `No module named redis` / `psycopg` / `fakeredis` | Run the `pip install` command from [Setting up the project](#setting-up-the-project) again. |
| `Address already in use` | A server is already running (maybe the cluster, Docker or `HexQuest.exe`). Stop it, or start with `--port 8766` and change the address in the game's Settings. |
| `the cluster did not become healthy` | A port it needs (8765, 9101 and up, 6390) is taken, usually by the single server still running. Stop it, or pass `--port` / `--worker-port`. |
| The lobby says the server is not reachable | Start the server and click **Test** in the lobby. With `HexQuest.exe`, look in `Build/HexQuest/Server/server.log`. |
| `tools/build_app.py`: Unity build failed | Close the Unity editor and run it again. The full log is `Build/unity-build.log`. |
| Windows warns about `HexQuest.exe` | The files are not digitally signed: choose **More info > Run anyway**. |
| A Docker command fails on a `/data/...` path in Git Bash | Put `MSYS_NO_PATHCONV=1` in front of the command. |
| The lobby says "No GROQ_API_KEY on the server" | Put the key in `backend/.env` (from the project) or in `.env` next to `HexQuest.exe`, then restart the server or the game. `/health` shows `"llm": {"configured": true}` when it is found. |
| `/health` shows `"llm"` with a `last_error` such as `HTTP 401` or `HTTP 429` | 401: the key is wrong. 404: the model was retired; set another `GROQ_MODEL`. 429: the free-tier rate limit; try `GROQ_MODEL=openai/gpt-oss-20b`. The rule coach covers meanwhile. |
| The game stutters during a tournament | Tournaments use a lot of CPU; wait for it to finish. |
