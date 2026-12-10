"""flyceleste training progress -> victoriametrics.

Reads the trainer's log (runs/fly/train.log), its state (train_state.json)
and the live game's progress (brain_live.json, synced from the machine that
runs the game) and imports everything as "name{labels} value timestamp_ms"
lines. Every iteration keeps the moment it finished, so the whole history
shows up, not only what happened since this importer first ran. Re-importing
the same samples is idempotent (victoriametrics deduplicates them).

Iteration lines written since the trainer started stamping them (" t=<epoch>")
carry their real time; older ones are placed by walking back from the next
known time by each iteration's duration (restarts are not visible there, so
the early history is slightly compressed).

usage: flyceleste-metrics RUN_DIR VM_URL [--dry-run]
"""

import json
import os
import re
import sys
import time
import urllib.request

IT_RE = re.compile(
    r"^it\s+(?P<it>\d+) rooms (?P<rooms>\S+) beta (?P<beta>[\d.]+) samples (?P<samples>\d+)"
    r" ds (?P<ds>\d+) loss (?P<loss>\S+) acc (?P<acc>.*?) \|"
    r"(?: ret (?P<ret>[+-][\d.]+) \((?P<eps>\d+) eps\) \|)?"
    r" frontier (?P<front>\S+): solo (?P<solo>[\d.]+) \| (?P<secs>\d+)s"
    r"(?: \((?P<phases>[^)]*)\))?(?: t=(?P<t>\d+))?")
HEADS = {"mx": "left_right", "my": "up_down", "jump": "jump", "dash": "dash", "grab": "grab",
         "move": "move"}  # move: the chunked-move fly picks one of the tutor's 4-frame moves


def esc(v):
    return str(v).replace("\\", "_").replace('"', "_")


def parse_log(path):
    records, solo_all, prog_all = [], None, None

    def per_room(line):
        out = {}
        for kv in line.split(":", 1)[1].split():
            room, _, pct = kv.partition("=")
            try:
                out[room] = float(pct.rstrip("%")) / 100.0
            except ValueError:
                pass
        return out

    with open(path, errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if line.startswith("solo by room:"):
                solo_all = per_room(line)
                continue
            if line.startswith("progress by room:"):
                prog_all = per_room(line)
                continue
            m = IT_RE.match(line)
            if not m:
                continue
            g = m.groupdict()
            rec = {
                "it": int(g["it"]), "rooms": g["rooms"].split(","), "beta": float(g["beta"]),
                "samples": int(g["samples"]), "ds": int(g["ds"]),
                "loss": float(g["loss"]) if g["loss"] != "nan" else None,
                "acc": {}, "ret": float(g["ret"]) if g["ret"] else None,
                "front": g["front"], "solo": float(g["solo"]), "secs": int(g["secs"]),
                "phases": {}, "t": int(g["t"]) if g["t"] else None, "solo_all": solo_all,
                "prog_all": prog_all,
            }
            for kv in g["acc"].split():
                k, _, v = kv.partition("=")
                if k in HEADS:
                    rec["acc"][HEADS[k]] = float(v)
            for part in (g["phases"] or "").split("s "):
                bits = part.strip().rstrip("s").split()
                if len(bits) == 2 and bits[1].isdigit():
                    rec["phases"][bits[0]] = int(bits[1])
            records.append(rec)
            solo_all = prog_all = None
    return records


def place_in_time(records, last_time):
    """Fill missing timestamps by walking back from the next known one."""
    nxt = last_time
    for rec in reversed(records):
        if rec["t"] is not None:
            nxt = rec["t"]
        else:
            rec["t"] = nxt
        nxt = rec["t"] - rec["secs"]


def lines_for(records, route):
    idx = {r: i for i, r in enumerate(route)}
    out = []

    def add(name, value, ts, **labels):
        if value is None:
            return
        lab = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
        out.append(f"{name}{{{lab}}} {value} {ts}" if lab else f"{name} {value} {ts}")

    for rec in records:
        ts = rec["t"] * 1000
        add("flyceleste_iteration", rec["it"], ts)
        add("flyceleste_rooms_unlocked", len(rec["rooms"]), ts)
        add("flyceleste_frontier_index", idx.get(rec["front"], -1) + 1, ts)
        add("flyceleste_frontier_solo", rec["solo"], ts, room=rec["front"])
        add("flyceleste_tutor_share", rec["beta"], ts)
        add("flyceleste_samples", rec["samples"], ts)
        add("flyceleste_dataset_size", rec["ds"], ts)
        add("flyceleste_loss", rec["loss"], ts)
        add("flyceleste_return", rec["ret"], ts)
        add("flyceleste_iteration_seconds", rec["secs"], ts)
        for head, v in rec["acc"].items():
            add("flyceleste_tutor_agreement", v, ts, head=head)
        for phase, v in rec["phases"].items():
            add("flyceleste_phase_seconds", v, ts, phase=phase)
        for room, v in (rec["solo_all"] or {}).items():
            add("flyceleste_room_solo", v, ts, room=room, slot=f"{idx.get(room, 99):02d}")
        for room, v in (rec["prog_all"] or {}).items():
            add("flyceleste_room_progress", v, ts, room=room, slot=f"{idx.get(room, 99):02d}")
    return out


def live_lines(run_dir, route, now_ms):
    path = os.path.join(run_dir, "brain_live.json")
    try:
        with open(path) as fh:
            stats = json.load(fh).get("stats", {})
        mtime_ms = int(os.path.getmtime(path) * 1000)
    except (OSError, ValueError):
        return []
    ts = min(mtime_ms, now_ms)
    cleared = [r for r in stats.get("cleared", []) if r in route]
    furthest = max((route.index(r) + 1 for r in cleared), default=0)
    furthest = min(furthest, len(route) - 1)
    out = [
        f"flyceleste_live_deaths {stats.get('deaths', 0)} {ts}",
        f"flyceleste_live_route_rooms_cleared {len(cleared)} {ts}",
        f"flyceleste_live_furthest_index {furthest + 1} {ts}",
        f'flyceleste_live_furthest_room{{room="{esc(route[furthest])}"}} {furthest + 1} {ts}',
    ]
    for room, rs in (stats.get("rooms") or {}).items():
        out.append(f'flyceleste_live_room_deaths{{room="{esc(room)}"}} {rs.get("deaths", 0)} {ts}')
    return out


def main():
    run_dir, vm = sys.argv[1], sys.argv[2]
    dry = "--dry-run" in sys.argv
    log = os.path.join(run_dir, "train.log")
    try:
        with open(os.path.join(run_dir, "train_state.json")) as fh:
            route = json.load(fh)["rooms"]
    except (OSError, ValueError, KeyError):
        route = []
    records = parse_log(log)
    place_in_time(records, int(os.path.getmtime(log)))
    now_ms = int(time.time() * 1000)
    out = lines_for(records, route) + live_lines(run_dir, route, now_ms)
    out.append(f"flyceleste_route_rooms {len(route)} {now_ms}")
    body = ("\n".join(out) + "\n").encode()
    if dry:
        sys.stdout.write(body.decode()[-3000:])
        print(f"\n{len(out)} lines from {len(records)} iterations")
        return
    req = urllib.request.Request(vm.rstrip("/") + "/api/v1/import/prometheus", data=body, method="POST")
    with urllib.request.urlopen(req, timeout=120) as resp:
        resp.read()
    print(f"imported {len(out)} samples from {len(records)} iterations")


if __name__ == "__main__":
    main()
