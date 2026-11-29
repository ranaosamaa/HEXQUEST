# HexQuest rules, version 1.1.0 (frozen)

The canonical values live in `backend/hexquest/rules.py` (`RulesConfig`). This page documents them.
**Any change to a number below must bump `RULES_VERSION`**; stored matches keep the rules they were played
with (so they still replay), and registered Learner models trained on an older version are marked
`stale` until they are re-evaluated.

| Rule | Value |
|---|---|
| Board | hex grid, radius 5 (91 cells, default), 6 (127) or 7 (169); six-neighbour adjacency, axial coordinates |
| Players | 2-6, starting on the board's corners, rotating turn order, one action per turn |
| Rounds | 40 by default (lobby: 20 / 30 / 40 / 60) |
| Start | 20 resources, a home cell with garrison 2 and deposit 4 |
| Deposits | 30% of the other cells get a deposit of 1-6 (seeded); surges cap at 12 |
| Move | leader to an adjacent, unblocked cell not occupied by another leader |
| Claim | 10 resources: a neutral, unblocked cell adjacent to your territory, garrison 1 |
| Reinforce | 6 resources: +1 garrison on an owned cell, maximum 9 |
| Attack | from an owned cell with garrison >= 2 into an adjacent enemy cell. Each side rolls one d6 per garrison unit; higher total wins, ties favour the defender. Win: the cell is captured with garrison (attacker - 1), the source keeps 1. Loss: the source loses 1 unit (minimum 1). |
| Gather | 2 + 2 x gather level + deposit of the leader's cell |
| Upgrade | 16 + 12 x current level resources; maximum level 3 |
| Pass | always legal |
| Score | 20 per owned cell + 1 per unspent resource; ties broken by territory |
| Events (per round, seeded, hidden until they happen) | resource shift 15% (deposits within radius 2 of a random cell change by ±4), blocked cells 10% (3 cells impassable for 3 rounds, never under a leader), dropout 0% by default (2% in event experiments; never below two active players) |
| Dropout / removal | a removed seat's cells stay on the board (attackable, never reinforced) |

## Changes from 1.0.0

- Every economic amount doubled (start resources, deposits, costs, gathering, surges) and the score per
  cell doubled with them, so the balance is unchanged but the numbers are larger.
- Maps are larger: 91, 127 or 169 cells (61 is still accepted by the engine for tests).
- Agent features and rewards are normalised by the rules' own units, so hand-tuned weights keep their
  meaning; the Learner was retrained for 1.1.0 (v1.0 models are marked stale in the registry).

## Timing and failures (service settings, not rules)

| Setting | Default | Notes |
|---|---|---|
| Agent decision budget | 5 s | over 1.5 x budget, a crash or an illegal action → Pass; 5 failures → removed |
| Human turn timer | lobby choice (off / 30 / 60 / 120 s) | expiry → Pass |
| Missed human turns before action | 3 | then autopilot or dropout, per lobby disconnect policy |
| Disconnect policy | autopilot (Greedy) | alternative "pass": wait 20 s grace per turn, then Pass |
| Seat changes | between turns only | refused with `mid_turn` while that seat's agent is computing |
