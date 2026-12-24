#!/usr/bin/env python3
"""Refresh RTSP findings from Opr and add newly discovered streams.

Pipeline (default: runs probe/verify on the SSH host to avoid local firewall
and VPN restrictions, matching the existing workflow):

  1. Export current RTSP endpoints from Opr's PostgreSQL database over SSH.
  2. Diff against the local probed-device snapshot.
  3. Probe only new endpoints (unauthenticated RTSP DESCRIBE).
  4. Verify actual playback (DESCRIBE -> SETUP -> PLAY -> RTP -> TEARDOWN).
  5. Merge results into:
       rtsp_available_streams.csv   (all DESCRIBE candidates)
       rtsp_streams_verified.csv    (all verified attempts)
       rtsp_playable_streams.csv    (vlc_playable == yes)
  6. Save the updated probed-device snapshot.
  7. With --open-vlc, open only the newly playable streams in VLC.

No credentials are guessed. Endpoints already in the snapshot are skipped,
including previously unavailable ones (they are still counted as probed).

Examples:
  scripts/update_rtsp_findings.py --dry-run
  scripts/update_rtsp_findings.py
  scripts/update_rtsp_findings.py --open-vlc
  scripts/update_rtsp_findings.py --limit 20 --dry-run
"""

import argparse
import csv
import fcntl
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path


SQL = """\
SELECT coalesce(json_agg(t), '[]'::json)
FROM (
  SELECT d.id,
         host(d.ip) AS ip,
         d.device_type::text AS device_type,
         d.country_code,
         d.city,
         d.manufacturer,
         d.model,
         r.port,
         (pr.data->'payload') AS probe
  FROM (
    SELECT DISTINCT device_id, port
    FROM scan_results
    WHERE service = 'rtsp' OR port = 554
  ) r
  JOIN devices d ON d.id = r.device_id
  LEFT JOIN LATERAL (
    SELECT data
    FROM probe_results p
    WHERE p.device_id = d.id AND p.service = 'rtsp'
    ORDER BY captured_at DESC
    LIMIT 1
  ) pr ON true
  ORDER BY d.ip, r.port
) t;
"""


def key_of(dev):
    return (str(dev.get("ip", "")).strip(), int(dev.get("port", 554) or 554))


def csv_key(row):
    return (
        str(row.get("ip", "")).strip(),
        int(row.get("port", 554) or 554),
        (row.get("stream_url") or "").strip(),
    )


def run(cmd, **kwargs):
    return subprocess.run(cmd, check=False, **kwargs)


def run_checked(cmd):
    rc = run(cmd).returncode
    if rc != 0:
        raise SystemExit(f"command failed ({rc}): {' '.join(map(str, cmd))}")


def ssh_run(args, remote_cmd):
    return run_checked(
        ["ssh", "-o", "BatchMode=yes", args.ssh_host, remote_cmd]
    )


def scp_to(args, local_path, remote_path):
    run_checked(["scp", "-q", str(local_path), f"{args.ssh_host}:{remote_path}"])


def scp_from(args, remote_path, local_path):
    run_checked(["scp", "-q", f"{args.ssh_host}:{remote_path}", str(local_path)])


def fetch_current_devices(args):
    sql_quoted = shlex.quote(SQL)
    remote = (
        f"cd {shlex.quote(args.db_dir)} && "
        "docker compose exec -T postgres psql -U opr -d opr -At -c "
        f"{sql_quoted}"
    )
    proc = run(
        ["ssh", "-o", "BatchMode=yes", args.ssh_host, remote],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        sys.exit(
            "failed to query Opr database over SSH:\n" + (proc.stderr or proc.stdout)
        )
    raw = proc.stdout.strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        sys.exit(f"could not parse DB export as JSON: {exc}\n{raw[:500]}")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        sys.exit("unexpected DB export format")
    return data


def load_json_list(path):
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, list) else []


def read_csv(path):
    if not path.exists():
        return [], []
    with open(path, "r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def write_csv(path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=fieldnames, extrasaction="ignore", restval=""
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})
    os.replace(tmp, path)


def merge_rows(old_rows, new_rows, key_fn):
    by_key = {}
    order = []
    for row in old_rows:
        k = key_fn(row)
        if k not in by_key:
            order.append(k)
        by_key[k] = row
    for row in new_rows:
        k = key_fn(row)
        if k not in by_key:
            order.append(k)
        by_key[k] = row
    return [by_key[k] for k in order]


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--ssh-host", default="root@5-htp.store")
    ap.add_argument("--db-dir", default="/opt/opr")
    ap.add_argument("--remote-dir", default="/root/opr-rtsp-probe")
    ap.add_argument("--snapshot", default="scratch/rtsp_devices.json")
    ap.add_argument("--available", default="rtsp_available_streams.csv")
    ap.add_argument("--verified", default="rtsp_streams_verified.csv")
    ap.add_argument("--playable", default="rtsp_playable_streams.csv")
    ap.add_argument("--probe-concurrency", type=int, default=64)
    ap.add_argument("--verify-concurrency", type=int, default=6)
    ap.add_argument(
        "--udp-client-range",
        default="7777-7827",
        help="firewall-allowed UDP port range for verify (empty to disable)",
    )
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="process at most N new endpoints (useful for testing)",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="report new endpoints but do not probe or modify files",
    )
    ap.add_argument(
        "--open-vlc",
        action="store_true",
        help="open newly playable streams in VLC at the end",
    )
    ap.add_argument("--vlc", default="vlc", help="VLC executable for --open-vlc")
    ap.add_argument(
        "--stagger",
        type=float,
        default=0.25,
        help="seconds between VLC launches for --open-vlc",
    )
    args = ap.parse_args()

    snapshot_path = Path(args.snapshot)
    available_path = Path(args.available)
    verified_path = Path(args.verified)
    playable_path = Path(args.playable)

    lock_path = snapshot_path.parent / (snapshot_path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(f"another RTSP update is already running ({lock_path})")

    print("[*] exporting current RTSP endpoint list from Opr database...", file=sys.stderr)
    current = fetch_current_devices(args)
    print(f"[*] database has {len(current)} RTSP endpoints", file=sys.stderr)

    old_snapshot = load_json_list(snapshot_path)
    known = {key_of(d) for d in old_snapshot}
    new_devices = []
    seen_new = set()
    for dev in current:
        k = key_of(dev)
        if k not in known and k not in seen_new:
            seen_new.add(k)
            new_devices.append(dev)

    print(
        f"[*] snapshot has {len(old_snapshot)} probed endpoints; "
        f"{len(new_devices)} new endpoints found",
        file=sys.stderr,
    )
    if not new_devices:
        print("[*] nothing new to probe", file=sys.stderr)
        return

    if args.dry_run:
        for dev in new_devices[: min(len(new_devices), 20)]:
            print(
                f"    {dev.get('ip')}:{dev.get('port')} "
                f"{dev.get('device_type', 'unknown')} "
                f"{dev.get('country_code', '') or ''}",
                file=sys.stderr,
            )
        if len(new_devices) > 20:
            print(f"    ... and {len(new_devices) - 20} more", file=sys.stderr)
        return

    to_probe = (
        new_devices[: args.limit] if args.limit and args.limit > 0 else new_devices
    )
    print(f"[*] probing {len(to_probe)} new endpoints...", file=sys.stderr)

    script_dir = Path(__file__).resolve().parent
    probe_script = script_dir / "probe_rtsp_streams.py"
    verify_script = script_dir / "verify_rtsp_playback.py"
    play_script = script_dir / "play_rtsp_in_vlc.py"

    with tempfile.TemporaryDirectory(prefix="opr-rtsp-update-") as tmpdir:
        tmp = Path(tmpdir)
        new_devices_path = tmp / "new_devices.json"
        new_available_path = tmp / "new_available.csv"
        new_verified_path = tmp / "new_verified.csv"
        new_playable_path = tmp / "new_playable.csv"
        write_json(new_devices_path, to_probe)

        remote_run = (
            f"{args.remote_dir.rstrip('/')}/update-"
            f"{os.getpid()}-{int(time.time())}"
        )
        remote_run_q = shlex.quote(remote_run)
        try:
            ssh_run(args, f"mkdir -p {remote_run_q}")
            scp_to(args, probe_script, f"{remote_run}/probe_rtsp_streams.py")
            scp_to(args, verify_script, f"{remote_run}/verify_rtsp_playback.py")
            scp_to(args, new_devices_path, f"{remote_run}/new_devices.json")

            probe_cmd = (
                f"cd {remote_run_q} && "
                f"python3 probe_rtsp_streams.py new_devices.json "
                f"-o new_available.csv -j {args.probe_concurrency}"
            )
            run_checked(["ssh", "-o", "BatchMode=yes", args.ssh_host, probe_cmd])
            scp_from(
                args,
                f"{remote_run}/new_available.csv",
                new_available_path,
            )

            avail_fields, new_available = read_csv(new_available_path)
            old_avail_fields, old_available = read_csv(available_path)
            merged_available = merge_rows(
                old_available, new_available, key_fn=lambda r: csv_key(r)
            )
            if not avail_fields:
                avail_fields = old_avail_fields
            write_csv(available_path, avail_fields or old_avail_fields, merged_available)

            new_verified = []
            if new_available:
                print(
                    f"[*] verifying {len(new_available)} new DESCRIBE candidates...",
                    file=sys.stderr,
                )
                scp_to(
                    args,
                    new_available_path,
                    f"{remote_run}/new_available.csv",
                )
                verify_cmd = (
                    f"cd {remote_run_q} && "
                    f"python3 verify_rtsp_playback.py new_available.csv "
                    f"-o new_verified.csv --concurrency {args.verify_concurrency}"
                )
                if args.udp_client_range:
                    verify_cmd += f" --udp-client-range {args.udp_client_range}"
                run_checked(["ssh", "-o", "BatchMode=yes", args.ssh_host, verify_cmd])
                scp_from(
                    args,
                    f"{remote_run}/new_verified.csv",
                    new_verified_path,
                )
                new_fields, new_verified = read_csv(new_verified_path)
            else:
                new_fields = []

            verified_fields, old_verified = read_csv(verified_path)
            if not verified_fields:
                verified_fields = new_fields

            merged_verified = merge_rows(
                old_verified, new_verified, key_fn=lambda r: csv_key(r)
            )
            if verified_fields:
                write_csv(verified_path, verified_fields, merged_verified)

                playable_rows = [
                    r
                    for r in merged_verified
                    if (r.get("vlc_playable") or "").lower() == "yes"
                ]
                write_csv(playable_path, verified_fields, playable_rows)
            else:
                playable_rows = []

            new_playable = [
                r
                for r in new_verified
                if (r.get("vlc_playable") or "").lower() == "yes"
            ]

            # Record only endpoints whose probe/verify pipeline completed, so a
            # failed run leaves the remaining endpoints pending for next time.
            write_json(snapshot_path, old_snapshot + to_probe)
        finally:
            run(
                ["ssh", "-o", "BatchMode=yes", args.ssh_host, f"rm -rf {remote_run_q}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        print(
            f"[*] done: {len(new_available)} new DESCRIBE candidates, "
            f"{len(new_playable)} new playable streams; "
            f"totals: {len(merged_available)} available / "
            f"{len(playable_rows)} playable",
            file=sys.stderr,
        )

        if new_playable:
            print("[*] newly playable:", file=sys.stderr)
            for row in new_playable:
                print(f"    {row.get('ip')}:{row.get('port')} {row.get('stream_url')}", file=sys.stderr)

        if args.open_vlc and new_playable:
            fields = verified_fields or list(new_playable[0].keys())
            write_csv(new_playable_path, fields, new_playable)
            cmd = [
                sys.executable,
                str(play_script),
                str(new_playable_path),
                "--stagger",
                str(args.stagger),
                "--vlc",
                args.vlc,
            ]
            run_checked(cmd)

    if args.limit and args.limit > 0 and args.limit < len(new_devices):
        print(
            f"[*] note: --limit {args.limit} processed only the first "
            f"{args.limit} of {len(new_devices)} new endpoints; the rest "
            "remain pending for the next run",
            file=sys.stderr,
        )


if __name__ == "__main__":
    main()
