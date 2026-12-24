#!/usr/bin/env python3
"""Open verified RTSP streams in VLC, one at a time.

Reads the CSV from verify_rtsp_playback.py (e.g. rtsp_playable_streams.csv).
For each row it chooses UDP or TCP based on the play_tcp/play_udp columns:
  - TCP-only streams get VLC's --rtsp-tcp flag
  - UDP-capable streams use VLC's default RTP-over-UDP transport

Modes:
  default      Launch all streams at once in separate VLC windows (non-blocking).
  --sequential Open streams one at a time, waiting until each window closes.
  --playlist   Queue all streams in one VLC instance's playlist.

Examples:
  scripts/play_rtsp_in_vlc.py
  scripts/play_rtsp_in_vlc.py rtsp_playable_streams.csv --start 5
  scripts/play_rtsp_in_vlc.py --playlist
  scripts/play_rtsp_in_vlc.py --timeout 20      # auto-close each after 20s
  scripts/play_rtsp_in_vlc.py --dry-run --list
"""

import argparse
import csv
import shutil
import os
import subprocess
import sys
import tempfile
import threading
import time


def choose_transport(row, mode):
    tcp = row.get("play_tcp", "").lower() == "yes"
    udp = row.get("play_udp", "").lower() == "yes"
    if mode == "tcp":
        return "tcp"
    if mode == "udp":
        return "udp"
    # auto
    if tcp and not udp:
        return "tcp"
    if udp:
        return "udp"
    if tcp:
        return "tcp"
    return "udp"


def vlc_url(row):
    url = (row.get("stream_url") or "").strip()
    if not url:
        url = f"rtsp://{row['ip']}:{row['port']}"
    return url


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "input",
        nargs="?",
        default="rtsp_playable_streams.csv",
        help="CSV of streams (default: rtsp_playable_streams.csv)",
    )
    ap.add_argument(
        "--vlc",
        default="vlc",
        help="VLC executable to run (default: vlc; use cvlc for terminal mode)",
    )
    ap.add_argument(
        "--transport",
        choices=["auto", "udp", "tcp"],
        default="auto",
        help="RTP transport selection (default: auto from CSV columns)",
    )
    ap.add_argument(
        "--start",
        type=int,
        default=1,
        help="1-based row number to start from",
    )
    ap.add_argument(
        "--timeout",
        type=float,
        default=0.0,
        help="seconds before auto-closing each VLC window (0 = leave open)",
    )
    ap.add_argument(
        "--sequential",
        action="store_true",
        help="open one stream at a time and wait for each VLC window to close",
    )
    ap.add_argument(
        "--stagger",
        type=float,
        default=0.25,
        help="seconds between VLC launches in parallel mode (default: 0.25)",
    )
    ap.add_argument(
        "--playlist",
        action="store_true",
        help="queue all selected streams in one VLC instance instead of one at a time",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="print VLC commands without running them",
    )
    ap.add_argument(
        "--list",
        action="store_true",
        help="list matching streams and transports without running VLC",
    )
    args = ap.parse_args()

    with open(args.input, "r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))

    selected = []
    for idx, row in enumerate(rows, 1):
        if idx < args.start:
            continue
        if row.get("vlc_playable", "").lower() == "no":
            continue
        selected.append((idx, row))

    if not selected:
        sys.exit("no playable streams found in input CSV")

    vlc = shutil.which(args.vlc) if not args.dry_run else args.vlc
    if not args.dry_run and not vlc:
        sys.exit(f"error: VLC executable not found: {args.vlc}")

    if args.list:
        for idx, row in selected:
            tr = choose_transport(row, args.transport)
            print(f"{idx:3d}  {tr.upper():3s}  {vlc_url(row)}")
        return

    if args.playlist:
        lines = ["#EXTM3U"]
        for idx, row in selected:
            tr = choose_transport(row, args.transport)
            url = vlc_url(row)
            lines.append(f"#EXTINF:-1,stream #{idx} {row.get('ip', '')}")
            if tr == "tcp":
                # Per-item VLC option: force RTP-over-TCP for TCP-only streams.
                lines.append("#EXTVLCOPT:rtsp-tcp")
            lines.append(url)
        fd, playlist_path = tempfile.mkstemp(prefix="opr-rtsp-", suffix=".m3u")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        cmd = [vlc, "--no-one-instance", playlist_path]
        print(f"[*] Opening {len(selected)} streams in one VLC playlist")
        if args.dry_run:
            print(" ".join(cmd))
            print(f"--- playlist: {playlist_path}")
            print("\n".join(lines))
            return
        try:
            subprocess.run(cmd, check=False)
        except KeyboardInterrupt:
            pass
        finally:
            try:
                os.unlink(playlist_path)
            except OSError:
                pass
        return

    if not args.sequential:
        # Parallel mode: launch every VLC window immediately and keep going
        # even if some streams fail or never open. No waiting between streams.
        launched = 0
        for pos, (idx, row) in enumerate(selected, 1):
            tr = choose_transport(row, args.transport)
            url = vlc_url(row)
            cmd = [vlc, "--no-one-instance"]
            if tr == "tcp":
                cmd.append("--rtsp-tcp")
            cmd.append(url)
            print(
                f"[{pos}/{len(selected)}] stream #{idx} ({tr.upper()}) {url}",
                file=sys.stderr,
            )
            if args.dry_run:
                print(" ".join(cmd))
                continue
            try:
                proc = subprocess.Popen(cmd, start_new_session=True)
                launched += 1
                if args.timeout > 0:
                    def close_later(p=proc):
                        if p.poll() is None:
                            p.terminate()
                            try:
                                p.wait(timeout=3)
                            except subprocess.TimeoutExpired:
                                p.kill()
                    threading.Timer(args.timeout, close_later).start()
            except OSError as exc:
                print(f"[!] failed to launch VLC for {url}: {exc}", file=sys.stderr)
            if args.stagger > 0 and pos < len(selected):
                time.sleep(args.stagger)
        if not args.dry_run:
            print(f"[*] launched {launched}/{len(selected)} VLC windows", file=sys.stderr)
        return

    for pos, (idx, row) in enumerate(selected, 1):
        tr = choose_transport(row, args.transport)
        url = vlc_url(row)
        cmd = [vlc, "--no-one-instance"]
        if tr == "tcp":
            cmd.append("--rtsp-tcp")
        cmd.append(url)
        print(
            f"[{pos}/{len(selected)}] stream #{idx} ({tr.upper()}) {url}",
            file=sys.stderr,
        )
        if args.dry_run:
            print(" ".join(cmd))
            continue
        try:
            proc = subprocess.Popen(cmd)
            if args.timeout > 0:
                try:
                    proc.wait(timeout=args.timeout)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            else:
                proc.wait()
        except KeyboardInterrupt:
            print("\n[*] stopped by user", file=sys.stderr)
            break
        except OSError as exc:
            print(f"[!] failed to launch VLC: {exc}", file=sys.stderr)
            time.sleep(1)


if __name__ == "__main__":
    main()
