#!/usr/bin/env python3
"""RTSP Grid TV: verified public RTSP streams as a Jellyfin Live TV channel.

Serves on localhost (Jellyfin's M3U tuner and XMLTV provider point here):

    /rtsp-grid.m3u   the channel (tvg-id "rtsp-grid")
    /epg.xml         the guide
    /live.ts         H.264 MPEG-TS: four streams in a 2x2 grid, changing to
                     the next group every --slot-seconds

The stream list is read from the playable CSV produced by
verify_rtsp_playback.py. The file is re-read on every slot, so the hourly
refresh service can replace it while the channel is running. ffmpeg only runs
while someone is watching.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import os
import select
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHANNEL_ID = "rtsp-grid"
CHANNEL_NAME = "RTSP Grid"


def load_streams(path):
    rows = []
    try:
        with open(path, "r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if (row.get("vlc_playable") or "").strip().lower() != "yes":
                    continue
                ip = (row.get("ip") or "").strip()
                port = (row.get("port") or "554").strip() or "554"
                url = (row.get("stream_url") or "").strip()
                if not url:
                    if not ip:
                        continue
                    url = f"rtsp://{ip}:{port}"
                if not url.startswith("rtsp://"):
                    continue
                tcp = (row.get("play_tcp") or "").strip().lower() == "yes"
                rows.append(
                    {
                        "url": url,
                        "ip": ip or url,
                        "port": port,
                        "city": (row.get("city") or "").strip(),
                        "country": (row.get("country_code") or "").strip(),
                        "transport": "tcp" if tcp else "udp",
                    }
                )
    except (OSError, csv.Error, ValueError):
        return []
    return rows


def group_for_slot(rows, slot):
    """Return four tiles for this slot, cycling through the list in order."""
    n = len(rows)
    if n == 0:
        return []
    if n < 4:
        return list(rows) + [None] * (4 - n)
    groups = (n + 3) // 4
    offset = ((slot % groups) * 4) % n
    return [rows[(offset + i) % n] for i in range(4)]


def tile_label(row):
    if row is None:
        return "offline"
    place = ", ".join(x for x in (row["city"], row["country"]) if x)
    return f'{row["ip"]} ({place})' if place else row["ip"]


def m3u(base):
    return (
        "#EXTM3U\n"
        f'#EXTINF:-1 tvg-id="{CHANNEL_ID}" tvg-name="{CHANNEL_NAME}" '
        f'group-title="Public Cams",{CHANNEL_NAME}\n'
        f"{base}/live.ts\n"
    )


def epg(csv_path, base, slot_seconds):
    rows = load_streams(csv_path)
    now = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    fmt = "%Y%m%d%H%M%S +0000"
    listing = "; ".join(tile_label(r) for r in rows) or "no currently verified streams"
    detail = (
        f"Cycles through {len(rows)} verified public RTSP streams, four at a time "
        f"in a 2x2 grid, changing every {slot_seconds} seconds. "
        f"Streams: {listing}."
    )
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<tv generator-info-name="rtsp-grid">',
        f'  <channel id="{CHANNEL_ID}">',
        f"    <display-name>{html.escape(CHANNEL_NAME)}</display-name>",
        "  </channel>",
    ]
    for h in range(-1, 48):
        a = now + dt.timedelta(hours=h)
        b = a + dt.timedelta(hours=1)
        out += [
            f'  <programme start="{a.strftime(fmt)}" stop="{b.strftime(fmt)}" channel="{CHANNEL_ID}">',
            f'    <title lang="en">{html.escape(CHANNEL_NAME)}</title>',
            f'    <sub-title lang="en">{len(rows)} streams, 4-up rotation</sub-title>',
            f'    <desc lang="en">{html.escape(detail)}</desc>',
            '    <category lang="en">Nature</category>',
            "    <live/>",
            "  </programme>",
        ]
    out.append("</tv>")
    return "\n".join(out) + "\n"


def ffmpeg_command(cfg, tiles, ts_offset):
    cmd = [cfg.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin"]
    for tile in tiles:
        if tile is None:
            cmd += ["-f", "lavfi", "-i", "color=c=black:s=640x360:r=15"]
            continue
        cmd += [
            "-thread_queue_size", "512",
            "-rtsp_transport", tile["transport"],
            "-timeout", "5000000",
            "-analyzeduration", "5000000",
            "-probesize", "5000000",
            "-allowed_media_types", "video",
            "-i", tile["url"],
        ]

    filters = []
    for i in range(4):
        filters.append(
            f"[{i}:v]fps=15,"
            "scale=640:360:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "pad=640:360:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,format=yuv420p[v{i}]"
        )
    filters.append(
        "[v0][v1][v2][v3]xstack=inputs=4:"
        "layout=0_0|640_0|0_360|640_360[grid]"
    )
    cmd += [
        "-filter_complex", ";".join(filters),
        "-map", "[grid]",
        "-an",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-tune", "zerolatency",
        "-pix_fmt", "yuv420p",
        "-r", "15",
        "-g", "30",
        "-keyint_min", "15",
        "-sc_threshold", "0",
        "-b:v", "2500k",
        "-maxrate", "3000k",
        "-bufsize", "6000k",
        "-muxdelay", "0",
        "-muxpreload", "0",
        "-output_ts_offset", f"{ts_offset:.3f}",
        "-f", "mpegts",
        "pipe:1",
    ]
    return cmd


class Handler(BaseHTTPRequestHandler):
    cfg = None

    def log_message(self, fmt, *args):
        pass

    def _send(self, body, ctype):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        c = self.cfg
        path = self.path.split("?", 1)[0]
        if path == "/rtsp-grid.m3u":
            return self._send(m3u(c.base), "audio/x-mpegurl")
        if path == "/epg.xml":
            return self._send(
                epg(c.csv, c.base, c.slot_seconds), "application/xml"
            )
        if path == "/live.ts":
            return self.stream()
        self.send_error(404)

    def stream(self):
        c = self.cfg
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        now = time.time()
        slot = int(now // c.slot_seconds)
        # Don't start a grid that is about to be replaced.
        if (slot + 1) * c.slot_seconds - now < 10:
            slot += 1
        conn_start = time.monotonic()

        try:
            while True:
                rows = load_streams(c.csv)
                if not rows:
                    return
                tiles = group_for_slot(rows, slot)
                start = time.time()
                deadline_wall = (slot + 1) * c.slot_seconds
                if deadline_wall <= start + 0.5:
                    slot += 1
                    deadline_wall = (slot + 1) * c.slot_seconds
                ts_offset = max(0.0, time.monotonic() - conn_start + 1.5)
                cmd = ffmpeg_command(c, tiles, ts_offset)
                print(
                    f"rtsp-grid slot {slot}: "
                    + ", ".join(tile_label(t) for t in tiles),
                    file=sys.stderr,
                    flush=True,
                )
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=None,
                    bufsize=0,
                )
                got_any = False
                try:
                    fd = proc.stdout.fileno()
                    while True:
                        remaining = deadline_wall - time.time()
                        if remaining <= 0:
                            break
                        r, _, _ = select.select([fd], [], [], min(0.5, remaining))
                        if not r:
                            if proc.poll() is not None:
                                break
                            continue
                        try:
                            chunk = os.read(fd, 188 * 64)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            break
                        got_any = True
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return
                finally:
                    try:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=3)
                    except OSError:
                        pass
                    try:
                        proc.stdout.close()
                    except OSError:
                        pass
                if not got_any:
                    print(
                        f"rtsp-grid slot {slot}: ffmpeg produced no output",
                        file=sys.stderr,
                        flush=True,
                    )
                    time.sleep(1)
                slot += 1
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--csv", required=True, help="playable streams CSV")
    ap.add_argument("--listen", default="127.0.0.1:8746")
    ap.add_argument("--base", default=None, help="URL Jellyfin uses to reach this server")
    ap.add_argument("--slot-seconds", type=int, default=60)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    args = ap.parse_args()
    if args.slot_seconds < 10:
        ap.error("--slot-seconds must be at least 10")
    host, port = args.listen.rsplit(":", 1)
    args.base = args.base or f"http://{args.listen}"
    Handler.cfg = args
    srv = ThreadingHTTPServer((host, int(port)), Handler)
    srv.daemon_threads = True
    print(f"RTSP Grid TV on http://{args.listen}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
