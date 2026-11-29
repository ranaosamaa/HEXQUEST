"""
Inspect, verify and replay saved matches.

    python -m hexquest.replay --list                  recent matches in the database
    python -m hexquest.replay --verify <match_id>     re-run from seed + action log, check every state hash
    python -m hexquest.replay --verify-all            verify every finished match
    python -m hexquest.replay --show <match_id>       step-by-step log (actor, action, dice, events)
    python -m hexquest.replay --export <match_id> out.json   full record for offline analysis

Use --db to pick a database file (default: $HEXQUEST_DB or backend/data/hexquest.db).
"""
import argparse
import json
import sys

from .rules import ACTION_NAMES
from .store import DEFAULT_DB, MatchStore, replay_frames, verify_match


def _fmt_action(row, coords):
    name = ACTION_NAMES[row["action_type"]]
    if row["dst"] is not None and row["dst"] >= 0:
        name += f" {coords[row['dst']]}"
    if row["action_type"] == 3:
        name += f"  dice {row['roll_a']} vs {row['roll_b']} -> {'captured' if row['won'] else 'repelled'}"
    if row["failure"]:
        name += f"  [{row['failure']}]"
    return name


def export_match(store: MatchStore, match_id: str) -> dict:
    return {"match": store.get_match(match_id), "actions": store.actions(match_id),
            "events": store.events(match_id), "seat_changes": store.seat_changes(match_id),
            "rejections": store.rejections(match_id), "decisions": store.decisions(match_id)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="HexQuest saved-match tools")
    ap.add_argument("--db", default=DEFAULT_DB)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true")
    g.add_argument("--verify")
    g.add_argument("--verify-all", action="store_true")
    g.add_argument("--show")
    g.add_argument("--export", nargs=2, metavar=("MATCH_ID", "OUT"))
    ap.add_argument("--limit", type=int, default=30)
    a = ap.parse_args(argv)
    store = MatchStore(a.db)

    if a.list:
        rows = store.list_matches(a.limit)
        print(f"{'match id':28} {'source':10} {'status':10} {'seats':40} {'actions':>7} scores")
        for m in rows:
            seats = ",".join(s["agent_name"] or s["controller_type"] for s in m["seats"])
            print(f"{m['id']:28} {m['source'] or '':10} {m['status']:10} {seats:40} {m['n_actions']:7} {m['final_scores']}")
        if not rows:
            print("(no matches saved yet)")
        return 0

    if a.verify or a.verify_all:
        ids = [a.verify] if a.verify else [m["id"] for m in store.list_matches(10**6, status="finished")]
        bad = 0
        for mid in ids:
            r = verify_match(store, mid)
            bad += 0 if r["reproduced"] else 1
            print(f"{mid:28} {r['steps']:5} steps  mismatches {r['mismatches']}  final hash "
                  f"{'ok' if r['final_hash_ok'] else 'DIFFERENT'}  -> {'REPRODUCED' if r['reproduced'] else 'FAILED'}")
        print(f"\n{len(ids) - bad}/{len(ids)} matches reproduced exactly")
        return 1 if bad else 0

    if a.show:
        match = store.get_match(a.show)
        if not match:
            print("no such match", file=sys.stderr)
            return 1
        events = {}
        for e in store.events(a.show):
            events.setdefault(e["seq"], []).append(e)
        coords = None
        for row, _, after, _, ok in replay_frames(store, a.show):
            if row is None:
                coords = after.board.coords
                print(f"match {a.show}  seed {match['map_seed']}  rules {match['rules_version']}  "
                      f"{match['player_count']} seats")
                for s in match["seats"]:
                    print(f"  seat {s['seat']}: {s['controller_type']:6} {s['controller_id']} {s['model_version'] or ''}")
                continue
            flag = "" if ok else "   <-- HASH MISMATCH"
            print(f"#{row['seq']:4} r{row['round']:<3} seat {row['seat']} ({row['actor_type']:9}) "
                  f"{_fmt_action(row, coords)}  {row['latency_ms']:.0f} ms{flag}")
            for e in events.get(row["seq"], []):
                print(f"        EVENT round {e['round']}: {e['kind']} {e['payload'].get('cells', '')}")
        for c in store.seat_changes(a.show):
            print(f"seat change: seat {c['seat']} {c['previous']} -> {c['new']} ({c['reason']}, "
                  f"{'accepted' if c['accepted'] else 'rejected'}) at turn {c['effective_turn']}")
        print(f"final scores {match['final_scores']}  winners {match['winners']}")
        return 0

    mid, out = a.export
    with open(out, "w") as f:
        json.dump(export_match(store, mid), f, indent=1, default=str)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
