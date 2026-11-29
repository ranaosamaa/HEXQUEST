# HexQuest

A turn-based strategy game on a map of hexagons, for 2 to 6 players. Any seat can be a person or a
computer opponent, and people can step in and out of a seat during a match.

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
| **Reinforce** | Pay 6 coins to add a soldier to one of your hexes. More soldiers means a stronger hex. |
| **Attack** | Strike an enemy hex next to one of yours that has at least 2 soldiers. Both sides roll one die per soldier; the higher total wins, and a tie goes to the defender. Win and the hex becomes yours. |
| **Gather** | Collect coins where your hero stands. Hexes with gold deposits give more. |
| **Upgrade** | Pay coins to gather more from now on (up to level 3). |

You can also **Pass** and do nothing.

**Surprises:** the map changes during play. Gold deposits can suddenly grow or dry up, some hexes
become impassable for a few rounds, and in some setups a player can drop out of the match.
Nobody, including the computer players, knows in advance when these will happen.

**Maps:** Medium (91 hexes), Large (127) or Huge (169).

---

## The computer opponents

Every computer player sees exactly what a human sees: the board, the coins and the actions allowed
right now. None of them can peek at future dice or future surprises.

| In the game | Style |
|---|---|
| **Wanderer** (Easy) | Picks any allowed action at random. A gentle first opponent. |
| **Warlord** (Normal) | Looks one step ahead and takes whatever looks best right now. Quick, but short-sighted. |
| **Strategist** (Hard) | Imagines many possible futures before each move and picks the one that ends best. Slower, but strong. |
| **Tactician** (Adaptive) | Watches how each rival plays during the match (who attacks, who expands, who hoards) and changes its priorities: it defends when attacked, races for land against fast expanders and strikes back at its main attacker. It does not remember anything between matches. |
| **Oracle** (Learned) | Taught itself by playing thousands of practice games and keeping what worked. Its judgement is fixed during a real match, so its results are fair and repeatable. |

**Seats you can control in the game:**

- **Friend:** an open seat that a second person joins from their own computer.
- **Take over / Hand back:** take control of any computer seat mid-match, then give it back.
- **Autopilot:** if your connection drops or you keep running out of time, a computer player covers
  your seat until you return.

**The Agent Inspector** (book button in a match) shows what each computer player considered before
its last move and how long it thought. **Chronicles** (main menu) replays any finished match move by
move.

---

## Running the project

The project has two parts:

- **The game server** (Python, `backend/`). It holds the real game, the computer players and the
  saved matches.
- **The game client** (Unity, `Assets/`). It is the window you play in.

Start the server first, then press Play in Unity.

All commands below are for **Git Bash**.

### 1. Install once per PC

| Program | Notes |
|---|---|
| Python 3.12 or newer | python.org. Tick **"Add python.exe to PATH"** in the installer. |
| Unity Hub + Unity **6000.6.9f1** | In Unity Hub: Installs → Install Editor → 6000.6.9f1. |
| Git for Windows | Gives you Git Bash. |
| Docker Desktop | Optional. Only needed to run the server in a container. |

### 2. Install the Python packages (once per copy of the project)

Go to the backend folder:
```bash
cd "/r/Hagat Mohema/26F/DIA/PROJECT/HEXQUEST/backend"
```

Create the environment (skip this if `.venv` already exists):
```bash
python -m venv .venv
```

Activate it:
```bash
source .venv/Scripts/activate
```

Install the packages:
```bash
pip install -r requirements.txt -r requirements-dev.txt
```

Check everything works. It should end with `86 passed`:
```bash
python -m pytest tests -q
```

### 3. Start the server (keep this window open)

Go to the backend folder:
```bash
cd "/r/Hagat Mohema/26F/DIA/PROJECT/HEXQUEST/backend"
```

Activate the environment:
```bash
source .venv/Scripts/activate
```

Start the server:
```bash
python -m uvicorn hexquest.server.app:app --port 8765
```

Wait for `Uvicorn running on http://127.0.0.1:8765`. To check it, open
http://127.0.0.1:8765/health in a browser: it should show `"ok": true`. Stop it with **Ctrl+C**.

### 4. Play in Unity

1. In Unity Hub, click **Add** and pick the `HEXQUEST` folder, then open it. The first time,
   Unity downloads its packages, which takes a few minutes.
2. Open `Assets/Scenes/SampleScene` if it is not already open.
3. Press **Play**, then click **Begin Quest**.
4. The lobby's status chip should say "Server online". Choose the map, opponents, turn timer and
   advisor, then click **Start Quest**.

**No server?** Turn on **Offline practice** in Settings to play simple built-in opponents. The
opponent types, friends, the inspector and replays need the server.

**Playing with a friend on another PC:**
1. On your PC, start the server with `--host 0.0.0.0` added to the command, and allow port 8765
   through Windows Firewall.
2. In the lobby, set one seat to **Friend** and start the match.
3. Find the match code in the in-game **Seats** panel and send it to your friend.
4. Your friend sets the server address in Settings to `ws://<your PC's IP>:8765/ws`.
5. Your friend opens **Join a Quest** from the main menu and enters the code.

### 5. Useful extras

Run these in a second Git Bash window, with the environment activated.

Play computer-vs-computer matches and compare the players:
```bash
python -m hexquest.tournament --agents learner adaptive greedy --games 30 --workers 4
```

Retrain the Oracle (about 6 minutes). Afterwards, restart the server so it loads the new version:
```bash
python -m hexquest.learn.pipeline --games 3000 --runs 3 --eval-games 400
```

List the saved matches:
```bash
python -m hexquest.replay --list
```

Check that every saved match replays exactly:
```bash
python -m hexquest.replay --verify-all
```

Make a backup of the match database:
```bash
python -m hexquest.ops backup
```

Run the server in Docker instead of step 3 (from `backend/`):
```bash
docker compose up -d --build
```

| In the game | Name used in commands |
|---|---|
| Wanderer | `random` |
| Warlord | `greedy` |
| Strategist | `planner` |
| Tactician | `adaptive` |
| Oracle | `learner` |

### Common problems

| Message | Fix |
|---|---|
| `No module named fastapi` / `hexquest` | You are not in `backend/`, or the environment is not active: there is no `(.venv)` at the start of the prompt. |
| `Address already in use` | A server is already running (maybe the Docker one). Stop it, or start with `--port 8766` and change the address in the game's Settings. |
| Lobby says the server is not reachable | Start the server (step 3) and click **Test** in the lobby. |
| Docker command fails on a `/data/...` path in Git Bash | Put `MSYS_NO_PATHCONV=1` in front of the command. |

---

## More documentation

| File | Contents |
|---|---|
| `RUNNING.md` | Every command in more detail, and how to read tournament results. |
| `RULES.md` | The exact rule numbers (version 1.1.0). |
| `RUNBOOK.md` | Deployment, health checks, backups, restore, recovery and rollback. |
| `GAP-STATUS.md` | What the proposal asked for and where each part is implemented and tested. |
