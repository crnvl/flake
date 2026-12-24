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

Each of the four tiles is decoded by its own ffmpeg process and composited in
Python, so one dead camera leaves a black tile instead of breaking the whole
grid. A single encoder ffmpeg turns the composited frames into one continuous
MPEG-TS stream across slot changes.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHANNEL_ID = "rtsp-grid"
CHANNEL_NAME = "RTSP Grid"

TILE_W = 640
TILE_H = 360
FULL_W = TILE_W * 2
FULL_H = TILE_H * 2
FPS = 10
TILE_BYTES = TILE_W * TILE_H * 3
FULL_BYTES = FULL_W * FULL_H * 3
BLACK_TILE = bytes(TILE_BYTES)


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


def tile_place(row):
    """Human-readable place label drawn over a tile."""
    if row is None:
        return ""
    place = ", ".join(x for x in (row["city"], row["country"]) if x)
    return place or row["ip"]


def tile_label(row):
    if row is None:
        return "offline"
    place = tile_place(row)
    return f'{row["ip"]} ({place})' if place != row["ip"] else row["ip"]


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


def escape_filter_path(path):
    """Escape a path used as an ffmpeg filter option value."""
    for ch in ("\\", ":", "'", ",", "[", "]"):
        path = path.replace(ch, "\\" + ch)
    return path


def drawtext_filter(cfg, label_file):
    return (
        f"drawtext=fontfile={escape_filter_path(cfg.font)}:"
        f"textfile={escape_filter_path(label_file)}:"
        "fontcolor=white:fontsize=22:"
        "box=1:boxcolor=black@0.6:boxborderw=8:"
        "x=12:y=h-th-12"
    )


def tile_command(cfg, tile, label_file=None):
    vf = [
        f"fps={FPS}",
        f"scale={TILE_W}:{TILE_H}:"
        "force_original_aspect_ratio=decrease:force_divisible_by=2",
        f"pad={TILE_W}:{TILE_H}:(ow-iw)/2:(oh-ih)/2:color=black",
        "setsar=1",
    ]
    if cfg.font and label_file:
        vf.append(drawtext_filter(cfg, label_file))
    vf.append("format=rgb24")
    return [
        cfg.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin",
        "-rtsp_transport", tile["transport"],
        "-timeout", "5000000",
        "-analyzeduration", "5000000",
        "-probesize", "5000000",
        "-allowed_media_types", "video",
        "-i", tile["url"],
        "-an",
        "-vf", ",".join(vf),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]


def fallback_tile_command(cfg, label_file):
    """A black tile carrying just the camera label, shown before/without video."""
    return [
        cfg.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c=black:s={TILE_W}x{TILE_H}:r=1:d=1",
        "-vf", f"{drawtext_filter(cfg, label_file)},format=rgb24",
        "-frames:v", "1",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]


def render_fallback_tile(cfg, label_file):
    try:
        out = subprocess.run(
            fallback_tile_command(cfg, label_file),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out if len(out) == TILE_BYTES else None


def encoder_command(cfg):
    return [
        cfg.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{FULL_W}x{FULL_H}", "-r", str(FPS), "-i", "pipe:0",
        "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
        "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-g", str(FPS * 2), "-keyint_min", str(FPS), "-sc_threshold", "0",
        "-b:v", "2500k", "-maxrate", "3000k", "-bufsize", "6000k",
        "-muxdelay", "0", "-muxpreload", "0",
        "-f", "mpegts", "pipe:1",
    ]


class GridSlot:
    """Four independent tile decoders for one slot."""

    def __init__(self, cfg, tiles):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.frames = [None, None, None, None]
        self.stop_event = threading.Event()
        self.procs = []
        self.threads = []
        self.tmpdir = tempfile.TemporaryDirectory(prefix="rtsp-grid-tv-")
        label_files = [None, None, None, None]
        if cfg.font:
            for i, tile in enumerate(tiles):
                if tile is None:
                    continue
                path = os.path.join(self.tmpdir.name, f"label-{i}.txt")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(tile_place(tile).replace("\n", " ").strip()[:64])
                label_files[i] = path
        for i, tile in enumerate(tiles):
            t = threading.Thread(
                target=self._run_tile,
                args=(i, tile, label_files[i]),
                daemon=True,
            )
            t.start()
            self.threads.append(t)

    @staticmethod
    def _kill(proc):
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except OSError:
            return
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def _run_tile(self, index, tile, label_file):
        if tile is None:
            return
        if self.cfg.font and label_file:
            fallback = render_fallback_tile(self.cfg, label_file)
            if fallback is not None:
                with self.lock:
                    self.frames[index] = fallback
        while not self.stop_event.is_set():
            try:
                proc = subprocess.Popen(
                    tile_command(self.cfg, tile, label_file),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=TILE_BYTES,
                )
            except OSError:
                break
            self.procs.append(proc)
            if self.stop_event.is_set():
                self._kill(proc)
                break
            try:
                while not self.stop_event.is_set():
                    buf = proc.stdout.read(TILE_BYTES)
                    if not buf or len(buf) < TILE_BYTES:
                        break
                    with self.lock:
                        self.frames[index] = buf
            except (OSError, ValueError):
                pass
            finally:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
                self._kill(proc)
            if not self.stop_event.is_set():
                self.stop_event.wait(1.0)

    def snapshot(self):
        with self.lock:
            return list(self.frames)

    def close(self):
        self.stop_event.set()
        procs = list(self.procs)
        for p in procs:
            if p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass
        deadline = time.monotonic() + 1.5
        for p in procs:
            try:
                p.wait(timeout=max(0.05, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    p.kill()
                except OSError:
                    pass
        for t in self.threads:
            t.join(timeout=0.5)
        try:
            self.tmpdir.cleanup()
        except OSError:
            pass


def compose_into(out, frames):
    row_bytes = TILE_W * 3
    full_stride = FULL_W * 3
    for i in range(4):
        frame = frames[i]
        if frame is None or len(frame) != TILE_BYTES:
            frame = BLACK_TILE
        xoff = (i % 2) * row_bytes
        y0 = (i // 2) * TILE_H
        for y in range(TILE_H):
            src = y * row_bytes
            dst = (y0 + y) * full_stride + xoff
            out[dst : dst + row_bytes] = frame[src : src + row_bytes]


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
        try:
            encoder = subprocess.Popen(
                encoder_command(c),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            self.send_error(500)
            return

        stop = threading.Event()

        def pump_output():
            try:
                while not stop.is_set():
                    chunk = encoder.stdout.read(188 * 64)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
                pass
            finally:
                stop.set()

        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        writer = threading.Thread(target=pump_output, daemon=True)
        writer.start()

        now = time.time()
        slot = int(now // c.slot_seconds)
        if (slot + 1) * c.slot_seconds - now < 2:
            slot += 1
        current_id = None
        current = None
        out = bytearray(FULL_BYTES)
        next_tick = time.monotonic()

        try:
            while not stop.is_set():
                target = slot if current_id is None else max(
                    int(time.time() // c.slot_seconds), current_id
                )
                if target != current_id:
                    if current is not None:
                        current.close()
                        current = None
                    rows = load_streams(c.csv)
                    if not rows:
                        break
                    tiles = group_for_slot(rows, target)
                    current = GridSlot(c, tiles)
                    current_id = target
                    print(
                        f"rtsp-grid slot {target}: "
                        + ", ".join(tile_label(t) for t in tiles),
                        file=sys.stderr,
                        flush=True,
                    )
                compose_into(out, current.snapshot())
                try:
                    encoder.stdin.write(out)
                    encoder.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    break
                next_tick += 1.0 / FPS
                delay = next_tick - time.monotonic()
                if delay > 0:
                    stop.wait(delay)
                elif delay < -1.0:
                    next_tick = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass
        finally:
            stop.set()
            if current is not None:
                current.close()
            try:
                encoder.stdin.close()
            except OSError:
                pass
            try:
                encoder.terminate()
                encoder.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    encoder.kill()
                except OSError:
                    pass
            writer.join(timeout=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--csv", required=True, help="playable streams CSV")
    ap.add_argument("--listen", default="127.0.0.1:8746")
    ap.add_argument("--base", default=None, help="URL Jellyfin uses to reach this server")
    ap.add_argument("--slot-seconds", type=int, default=60)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--font", default=None, help="TrueType font for camera labels")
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
