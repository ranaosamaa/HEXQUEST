# HexQuest operations runbook

How to start, check, back up, recover and roll back the game service. Commands run from `backend/`
with the virtual environment active (`source .venv/Scripts/activate`), or inside the container
(`docker compose exec server ...`).

| What | Where |
|---|---|
| Service | `uvicorn hexquest.server.app:app --port 8765` (local) or `docker compose up -d` (host) |
| Match database | `$HEXQUEST_DB`, default `backend/data/hexquest.db` (container: `/data/hexquest.db`, volume `hexquest-data`) |
| Deployed model | `backend/models/learner_best.json` (registry: `backend/models/registry.json`) |
| Logs | stdout/stderr, one JSON object per line (`docker compose logs -f`) |
| Health | `GET /health` → `{"ok": true, "db": "ok", ...}`; `GET /metrics` for counters |

---

## 1. Start

**Local (development):**
```bash
cd backend && source .venv/Scripts/activate
python -m uvicorn hexquest.server.app:app --port 8765
```

**Team host (Docker):**
```bash
cd backend
docker compose up -d --build
docker compose ps                 # STATUS must become "healthy" (Docker runs /health every 30 s)
python -m hexquest.ops smoke --url http://<host>:8765
```
The smoke test checks `/health`, starts a short match over the WebSocket, waits for a playable STATE and
confirms the match was written to the database. **Exit code 1 means roll back (section 6).**

## 2. Check that it is healthy

```bash
curl http://<host>:8765/health        # ok must be true, db must be "ok"
curl http://<host>:8765/metrics       # matches_live, connections_open, actions
python -m hexquest.ops check          # SQLite integrity + every finished match replays exactly
```

## 3. Backups

Online backups are safe while the server is running (SQLite backup API, consistent snapshot):
```bash
python -m hexquest.ops backup --out data/backups --keep 14
# container:
docker compose exec server python -m hexquest.ops backup --out /data/backups --keep 14
```
Schedule it daily (cron on Linux, Task Scheduler on Windows). Keep at least one copy **off the host**
(copy `data/backups/` to the team drive). Model files are small JSON and are versioned in Git.

## 4. Restore a backup

1. Stop the service: `docker compose stop` (or Ctrl+C on the local server).
2. Restore (the current file is kept as `hexquest.db.before-restore`):
   ```bash
   python -m hexquest.ops restore data/backups/hexquest-YYYYMMDD-HHMMSS.db --force
   ```
3. `python -m hexquest.ops check` and start the service again (section 1).

## 5. Recovery after a crash or restart

Nothing has to be done by hand:

- Every accepted action is committed to the database **before** it is broadcast, and a full state
  snapshot is written every round.
- Matches that were running stay `running` in the database. When a player's client reconnects (Unity does
  this automatically with its saved seat token), the server rebuilds the match from the last snapshot plus
  the following actions, validates every state hash, and the match continues where it stopped.
- If the database refuses a write, the affected match **pauses** (clients get `ERROR persistence_failure`)
  instead of continuing with unsaved history. Free disk space / fix permissions, restart the service; the
  match resumes from the last saved action.

To see what would be recovered: `python -m hexquest.replay --list` (status `running`).

## 6. Deploy a new version and roll back

```bash
git pull
docker compose build
HEXQUEST_TAG=$(git rev-parse --short HEAD) docker compose up -d
python -m hexquest.ops smoke --url http://<host>:8765
```
If the smoke test fails, roll back to the previous image or commit:
```bash
git checkout <previous-commit> && docker compose up -d --build      # or: HEXQUEST_TAG=<previous> docker compose up -d
python -m hexquest.ops smoke --url http://<host>:8765
```
The database schema is backwards compatible (tables are only added, never changed), so rolling back the
code does not require restoring data. If a release did damage data, restore the last backup (section 4).

**Model rollback:** the registry keeps every checkpoint. To redeploy an older one, copy its file over
`models/learner_best.json` (see `models/registry.json` → `file`) and restart. A model whose file hash does
not match is rejected at load and the Learner plays with the Greedy weights (shown as `fallback-greedy`).

## 7. Retrain the Learner

```bash
python -m hexquest.learn.pipeline --games 3000 --runs 3 --eval-games 400
```
Trains three seeds, evaluates on held-out seeds, registers everything, writes `reports/learning_*.md`, and
deploys only a statistically supported improvement. Restart the service to load a newly deployed model.

## 8. Controlled failure demonstration (for the final demo)

| Failure | How to trigger | Expected behaviour |
|---|---|---|
| Client network loss | Disable Wi-Fi on the Unity machine for ~10 s | Banner "Reconnecting...", the autopilot (or Pass) covers the seat, the board is restored from a SNAPSHOT on reconnect |
| Backend restart | `docker compose restart` (or Ctrl+C and start) during a match | Unity reconnects; the match is rebuilt from snapshot + action log and continues |
| Agent crash / timeout | `python -m hexquest.tournament --agents greedy random` is unaffected; in tests, `tests/test_agents.py` injects crashing and slow agents | The turn becomes Pass; after 5 failures the seat drops out |
| Corrupt model | Edit a weight in `models/learner_best.json` and restart | The Learner logs a rejected model and plays as `fallback-greedy` |

## 9. Unity build check

The client is not built in CI (that needs a Unity licence as a secret). Compile it locally in batch mode
(Unity must be closed for this project):
```powershell
& "C:\Program Files\Unity\Hub\Editor\6000.6.9f1\Editor\Unity.exe" -batchmode -quit -projectPath . -logFile unity-build.log
Select-String -Path unity-build.log -Pattern "error CS"
```
No `error CS` lines means every script compiles.
