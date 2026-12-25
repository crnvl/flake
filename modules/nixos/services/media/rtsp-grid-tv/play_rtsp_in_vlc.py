#!/usr/bin/env python3
"""Open verified RTSP streams in VLC.

Reads the CSV from verify_rtsp_playback.py (e.g. rtsp_playable_streams.csv).
For each row it chooses RTP-over-TCP when the stream supports it, because TCP
works reliably behind home NAT/firewalls. UDP-only streams get a fixed client
port pair plus an automatic RTSP/UDP NAT hole-punch before VLC is launched, so
VLC can receive the camera's UDP RTP packets.

Modes:
  default      Launch all streams at once in separate VLC windows (non-blocking).
  --sequential Open streams one at a time, waiting until each window closes.
  --playlist   Queue all streams in one VLC instance's playlist.

Examples:
  scripts/play_rtsp_in_vlc.py
  scripts/play_rtsp_in_vlc.py rtsp_playable_streams.csv --start 5
  scripts/play_rtsp_in_vlc.py --sequential
  scripts/play_rtsp_in_vlc.py --timeout 20      # auto-close each after 20s
  scripts/play_rtsp_in_vlc.py --no-prepunch
  scripts/play_rtsp_in_vlc.py --dry-run --list
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
import verify_rtsp_playback as rtsp_verify


def choose_transport(row, mode):
    tcp = row.get("play_tcp", "").lower() == "yes"
    udp = row.get("play_udp", "").lower() == "yes"
    if mode == "tcp":
        return "tcp"
    if mode == "udp":
        return "udp"
    # auto: prefer RTSP interleaved TCP when available; it works behind NAT.
    if tcp:
        return "tcp"
    return "udp"


def vlc_url(row):
    url = (row.get("stream_url") or "").strip()
    if not url:
        url = f"rtsp://{row['ip']}:{row['port']}"
    return url


def port_pair_free(port):
    s1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s1.bind(("0.0.0.0", port))
        s2.bind(("0.0.0.0", port + 1))
        return True
    except OSError:
        return False
    finally:
        s1.close()
        s2.close()


def allocate_udp_ports(count, port_range, check_free=True):
    try:
        lo_s, hi_s = port_range.split("-", 1)
        lo, hi = int(lo_s), int(hi_s)
    except (ValueError, AttributeError):
        raise SystemExit(f"invalid --udp-port-range: {port_range!r} (expected LO-HI)")
    if lo % 2:
        lo += 1
    ports = []
    p = lo
    while p + 1 <= hi and len(ports) < count:
        if not check_free or port_pair_free(p):
            ports.append(p)
        p += 2
    if len(ports) < count:
        raise SystemExit(
            f"not enough free even UDP port pairs in {port_range} "
            f"for {count} UDP stream(s)"
        )
    return ports


def prepunch_udp(row, cport, connect_timeout=2.5, phase_timeout=3.0, media_timeout=1.2):
    """Open a short RTSP session with client_port=cport-cport+1 and send UDP
    punches to the camera's advertised server_port. Returns (ok, detail)."""
    ip = str(row.get("ip", "")).strip()
    port = int(row.get("port", 554) or 554)
    url = vlc_url(row)
    s1 = s2 = None
    conn = None
    session = ""
    aggregate = url
    try:
        s1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s1.bind(("0.0.0.0", cport))
        s2.bind(("0.0.0.0", cport + 1))

        conn = rtsp_verify.RtspConn(ip, port, connect_timeout)
        msg = conn.request(
            "DESCRIBE", url, {"Accept": "application/sdp"}, timeout=phase_timeout
        )
        if msg is None:
            return False, "DESCRIBE no response"
        status, headers, body, _ = msg
        if status != 200:
            return False, f"DESCRIBE {status}"
        content_base = rtsp_verify.sanitize_content_base(
            headers.get("content-base"), url
        )
        if content_base:
            aggregate = content_base
        tracks, _, _ = rtsp_verify.parse_sdp(
            body.decode("latin1", "replace"), url, content_base
        )
        video = [t for t in tracks if t["type"] == "video"]
        if not video:
            return False, "no video track in SDP"
        track = video[0]
        setup_uris = [track["uri"]] + track.get("alt_uris", [])
        setup_headers = {
            "Transport": f"RTP/AVP;unicast;client_port={cport}-{cport + 1}"
        }
        setup_ok = False
        last_status = None
        transport_header = ""
        for suri in setup_uris:
            msg = conn.request("SETUP", suri, dict(setup_headers), timeout=phase_timeout)
            if msg is None:
                last_status = None
                continue
            status, sh, _, _ = msg
            last_status = status
            if status == 200:
                session = rtsp_verify.parse_session(sh)
                transport_header = sh.get("transport", "")
                setup_ok = True
                break
        if not setup_ok:
            return False, f"SETUP {last_status or 'no response'}"

        m = re.search(r"server_port=(\d+)(?:-(\d+))?", transport_header)
        if not m:
            return False, "no server_port in SETUP response"
        server_port = int(m.group(1))

        play_headers = {"Range": "npt=0.000-"}
        if session:
            play_headers["Session"] = session
        play_urls = [aggregate]
        if url.rstrip("/") != aggregate.rstrip("/"):
            play_urls.append(url)
        played = False
        play_status = None
        for play_url in play_urls:
            msg = conn.request("PLAY", play_url, play_headers, timeout=phase_timeout)
            play_status = msg[0] if msg else None
            if msg is not None and msg[0] == 200:
                aggregate = play_url
                played = True
                break
        if not played:
            return False, f"PLAY {play_status or 'no response'}"

        # Punch from the exact UDP ports VLC will later bind.
        rtp_punch = b"\x80\x00\x00\x01" + b"\x00" * 8
        rtcp_punch = b"\x80\xc9\x00\x01" + b"\x00" * 4
        got_reply = False
        deadline = time.monotonic() + media_timeout
        while time.monotonic() < deadline:
            s1.sendto(rtp_punch, (ip, server_port))
            s2.sendto(rtcp_punch, (ip, server_port + 1))
            readable, _, _ = select.select([s1, s2], [], [], 0.2)
            if readable:
                got_reply = True
                break
        s1.sendto(rtp_punch, (ip, server_port))
        s2.sendto(rtcp_punch, (ip, server_port + 1))

        teardown_headers = {"Session": session} if session else {}
        try:
            conn.request("TEARDOWN", aggregate, teardown_headers, timeout=1.0)
        except OSError:
            pass
        if got_reply:
            return True, f"client_port {cport}-{cport + 1}, RTP path confirmed"
        return True, f"client_port {cport}-{cport + 1}, punched to {server_port}"
    except Exception as exc:
        return False, str(exc)
    finally:
        if conn is not None:
            conn.close()
        for s in (s1, s2):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass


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
        help="RTP transport selection (default: auto from CSV; prefers TCP)",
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
        "--udp-port-range",
        default="7000-7998",
        help="even UDP port range used for NAT-punched VLC clients (default: 7000-7998)",
    )
    ap.add_argument(
        "--prepunch-concurrency",
        type=int,
        default=8,
        help="parallel prepunch handshakes in default mode (default: 8)",
    )
    ap.add_argument(
        "--no-prepunch",
        action="store_true",
        help="skip UDP NAT punch and let VLC choose ephemeral UDP ports",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="print VLC commands without launching VLC or punching UDP",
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
        udp_count = 0
        for idx, row in selected:
            tr = choose_transport(row, args.transport)
            url = vlc_url(row)
            lines.append(f"#EXTINF:-1,stream #{idx} {row.get('ip', '')}")
            if tr == "tcp":
                # Per-item VLC option: force RTP-over-TCP for TCP streams.
                lines.append("#EXTVLCOPT:rtsp-tcp")
            else:
                udp_count += 1
            lines.append(url)
        if udp_count and not args.no_prepunch:
            print(
                "[!] note: --playlist cannot NAT-punch UDP streams; "
                "UDP-capable streams may fail behind NAT. Use default mode "
                "for UDP-only streams.",
                file=sys.stderr,
            )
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

    transports = {
        pos: choose_transport(row, args.transport)
        for pos, (idx, row) in enumerate(selected, 1)
    }
    udp_positions = [pos for pos, tr in transports.items() if tr == "udp"]
    use_ports = not args.no_prepunch or args.dry_run
    port_by_pos = {}
    if udp_positions and use_ports:
        ports = allocate_udp_ports(
            len(udp_positions), args.udp_port_range, check_free=not args.dry_run
        )
        port_by_pos = dict(zip(udp_positions, ports))

    if not args.sequential:
        # Parallel mode: prepunch all UDP NAT mappings, then launch every VLC
        # window immediately and keep going even if some streams fail.
        if udp_positions and not args.dry_run and not args.no_prepunch:
            print(
                f"[*] punching UDP NAT mappings for {len(udp_positions)} "
                f"stream(s) on ports {args.udp_port_range}...",
                file=sys.stderr,
            )
            workers = min(max(1, args.prepunch_concurrency), len(udp_positions))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {
                    pool.submit(prepunch_udp, selected[pos - 1][1], port_by_pos[pos]): pos
                    for pos in udp_positions
                }
                for fut in as_completed(futs):
                    pos = futs[fut]
                    idx, row = selected[pos - 1]
                    try:
                        ok, detail = fut.result()
                    except Exception as exc:
                        ok, detail = False, str(exc)
                    if ok:
                        print(
                            f"[*] UDP punch ok {row.get('ip')}:{row.get('port')} "
                            f"port {port_by_pos[pos]} ({detail})",
                            file=sys.stderr,
                        )
                    else:
                        print(
                            f"[!] UDP punch failed {row.get('ip')}:{row.get('port')} "
                            f"port {port_by_pos.get(pos)}: {detail}; launching anyway",
                            file=sys.stderr,
                        )

        launched = 0
        for pos, (idx, row) in enumerate(selected, 1):
            tr = transports[pos]
            url = vlc_url(row)
            cmd = [vlc, "--no-one-instance"]
            if tr == "tcp":
                cmd.append("--rtsp-tcp")
            elif pos in port_by_pos and not args.no_prepunch:
                cmd.append(f"--rtp-client-port={port_by_pos[pos]}")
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
        tr = transports[pos]
        url = vlc_url(row)
        cport = port_by_pos.get(pos)
        if (
            tr == "udp"
            and cport
            and not args.dry_run
            and not args.no_prepunch
        ):
            ok, detail = prepunch_udp(row, cport)
            if ok:
                print(
                    f"[*] UDP punch ok {row.get('ip')}:{row.get('port')} "
                    f"port {cport} ({detail})",
                    file=sys.stderr,
                )
            else:
                print(
                    f"[!] UDP punch failed {row.get('ip')}:{row.get('port')} "
                    f"port {cport}: {detail}; launching anyway",
                    file=sys.stderr,
                )
        cmd = [vlc, "--no-one-instance"]
        if tr == "tcp":
            cmd.append("--rtsp-tcp")
        elif cport and not args.no_prepunch:
            cmd.append(f"--rtp-client-port={cport}")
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
