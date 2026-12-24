#!/usr/bin/env python3
"""Probe discovered RTSP endpoints for unauthenticated, available streams.

Input: JSON array exported from the Opr database (fields: ip, port, optional
device metadata) or a CSV with at least ip,port columns.

The probe only performs unauthenticated RTSP DESCRIBE requests. It does not
guess or try credentials. A row is written to the output CSV only when a
DESCRIBE returns 200 OK with a parseable SDP body containing media tracks.

Usage:
    probe_rtsp_streams.py rtsp_devices.json -o rtsp_available_streams.csv
    probe_rtsp_streams.py devices.csv -o rtsp_available_streams.csv -j 64
"""

import argparse
import csv
import json
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

# Common unauthenticated RTSP paths. The empty path (server root) is tried
# first; if it returns an available SDP we stop and do not duplicate the same
# camera under every path.
DEFAULT_PATHS = [
    "",
    "/",
    "/live",
    "/video",
    "/stream1",
    "/stream2",
    "/h264",
    "/mpeg4",
    "/1",
    "/11",
    "/12",
    "/onvif1",
    "/onvif2",
    "/media/video1",
    "/rtpvideo",
    "/Streaming/Channels/101",
    "/Streaming/Channels/102",
    "/ISAPI/Streaming/channels/101",
    "/cam/realmonitor?channel=1&subtype=0",
]

CSV_FIELDS = [
    "ip",
    "port",
    "stream_url",
    "device_type",
    "country_code",
    "city",
    "manufacturer",
    "model",
    "status_code",
    "video_tracks",
    "audio_tracks",
    "codecs",
    "resolutions",
    "track_uris",
    "sdp_session",
    "sdp_origin",
    "probed_at",
]


class ProbeResult:
    __slots__ = (
        "ip",
        "port",
        "path",
        "status",
        "auth_required",
        "reachable",
        "error",
        "media",
        "sdp_session",
        "sdp_origin",
    )

    def __init__(self, ip, port):
        self.ip = ip
        self.port = port
        self.path = None
        self.status = None
        self.auth_required = False
        self.reachable = False
        self.error = None
        self.media = []
        self.sdp_session = ""
        self.sdp_origin = ""


def recv_response(sock, deadline):
    """Read an RTSP response, honoring Content-Length when present."""
    buf = b""
    header_end = -1
    content_length = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock.settimeout(min(remaining, 2.5))
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            break
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        if len(buf) > 65536:
            buf = buf[:65536]
            break
        if header_end < 0 and b"\r\n\r\n" in buf:
            header_end = buf.index(b"\r\n\r\n") + 4
            headers = buf[:header_end].decode("latin1", "replace")
            m = re.search(r"(?im)^content-length:\s*(\d+)", headers)
            if m:
                content_length = int(m.group(1))
            else:
                # No Content-Length: take what we have after a short grace read.
                deadline = min(deadline, time.monotonic() + 0.4)
        if header_end >= 0 and content_length is not None:
            if len(buf) >= header_end + content_length:
                break
        if header_end >= 0 and content_length is None and b"\r\n\r\n" in buf:
            # Wait for the short grace window to collect the SDP body.
            pass
    return buf


def parse_sdp(body, base_url):
    """Extract media tracks from an SDP body."""
    media = []
    current = None
    session = ""
    origin = ""
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith("s="):
            session = line[2:]
        elif line.startswith("o="):
            origin = line[2:]
        elif line.startswith("m="):
            parts = line[2:].split()
            kind = parts[0] if parts else "unknown"
            current = {
                "type": kind,
                "codec": None,
                "resolution": None,
                "control": None,
            }
            media.append(current)
        elif current is not None:
            if line.startswith("a=rtpmap:"):
                # a=rtpmap:96 H264/90000
                rest = line[len("a=rtpmap:") :].strip()
                fields = rest.split()
                if len(fields) >= 2:
                    current["codec"] = fields[1].split("/")[0]
            elif line.startswith("a=framesize:") or line.startswith("a=x-dimensions:"):
                fields = line.split()
                if len(fields) >= 2:
                    sizes = fields[1:]
                    if len(sizes) == 1:
                        parts = re.split(r"[-x]", sizes[0])
                        if len(parts) == 2 and all(p.isdigit() for p in parts):
                            current["resolution"] = f"{parts[0]}x{parts[1]}"
                        else:
                            current["resolution"] = sizes[0]
                    else:
                        current["resolution"] = "x".join(
                            s.strip() for s in sizes if s.strip()
                        )
            elif line.startswith("a=control:"):
                current["control"] = line[len("a=control:") :].strip()
    # Fallback resolution values for cameras using "width=,height=" style.
    for track in media:
        if not track["resolution"]:
            for raw in body.splitlines():
                low = raw.strip().lower()
                m = re.search(r"width=(\d+).*?height=(\d+)", low)
                if m:
                    track["resolution"] = f"{m.group(1)}x{m.group(2)}"
                    break
        control = track.get("control")
        if control:
            if control.startswith("rtsp://"):
                track["uri"] = control
            elif control in ("*", ""):
                track["uri"] = base_url
            else:
                track["uri"] = base_url.rstrip("/") + "/" + control.lstrip("/")
        else:
            track["uri"] = base_url
    return media, session, origin


def describe(ip, port, path, host, connect_timeout, read_timeout):
    """Send one DESCRIBE for ip:port/path."""
    url = f"rtsp://{host}:{port}{path}"
    result = ProbeResult(ip, port)
    result.path = path
    deadline = time.monotonic() + connect_timeout + read_timeout
    try:
        sock = socket.create_connection((ip, port), timeout=connect_timeout)
    except OSError as exc:
        result.error = f"connect: {exc}"
        return result
    result.reachable = True
    try:
        req = (
            f"DESCRIBE {url} RTSP/1.0\r\n"
            "CSeq: 1\r\n"
            "Accept: application/sdp\r\n"
            "User-Agent: opr-rtsp-probe/0.1\r\n"
            "\r\n"
        )
        sock.settimeout(connect_timeout)
        sock.sendall(req.encode("ascii", "replace"))
        data = recv_response(sock, deadline)
    except OSError as exc:
        result.error = f"io: {exc}"
        return result
    finally:
        try:
            sock.close()
        except OSError:
            pass

    if not data:
        result.error = "empty response"
        return result
    text = data.decode("latin1", "replace")
    first = text.split("\r\n", 1)[0]
    m = re.match(r"RTSP/\d\.\d\s+(\d{3})", first)
    if not m:
        result.error = f"bad status line: {first[:80]}"
        return result
    result.status = int(m.group(1))
    if result.status == 401 or result.status == 403:
        result.auth_required = True
        return result
    if result.status != 200:
        return result
    sep = text.find("\r\n\r\n")
    body = text[sep + 4 :] if sep >= 0 else ""
    media, session, origin = parse_sdp(body, url)
    if not media:
        result.error = "200 without SDP media"
        return result
    result.media = media
    result.sdp_session = session
    result.sdp_origin = origin
    return result


def probe_device(device, paths, host, connect_timeout, read_timeout, deadline_s):
    ip = str(device.get("ip", "")).strip()
    port = int(device.get("port", 554) or 554)
    started = time.monotonic()
    outcome = ProbeResult(ip, port)
    outcome.error = "no response"
    for path in paths:
        if time.monotonic() - started > deadline_s:
            outcome.error = "device deadline exceeded"
            break
        res = describe(ip, port, path, host, connect_timeout, read_timeout)
        if res.status == 200 and res.media:
            return res
        if not res.reachable:
            # Host/port is down; do not retry the same socket for every path.
            return res
        outcome.status = res.status or outcome.status
        outcome.auth_required = outcome.auth_required or res.auth_required
        outcome.reachable = True
        outcome.error = res.error or outcome.error
    return outcome


def load_input(path):
    if path.lower().endswith(".json"):
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            data = data.get("devices", [])
        return data
    rows = []
    with open(path, "r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            rows.append(row)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", help="JSON or CSV list of devices (ip, port)")
    ap.add_argument("-o", "--output", default="rtsp_available_streams.csv")
    ap.add_argument("-j", "--concurrency", type=int, default=64)
    ap.add_argument("--connect-timeout", type=float, default=2.5)
    ap.add_argument("--read-timeout", type=float, default=2.5)
    ap.add_argument("--device-deadline", type=float, default=20.0)
    ap.add_argument(
        "--paths",
        default=None,
        help="Comma-separated RTSP paths (default: built-in common path list)",
    )
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    if args.paths is not None:
        paths = [p.strip() for p in args.paths.split(",")]
        paths = [("" if p in ("-", "(base)") else p) for p in paths]
    else:
        paths = DEFAULT_PATHS

    devices = load_input(args.input)
    # Deduplicate by ip:port, preserving input order.
    seen = set()
    unique = []
    for dev in devices:
        key = (str(dev.get("ip", "")).strip(), int(dev.get("port", 554) or 554))
        if key[0] and key not in seen:
            seen.add(key)
            unique.append(dev)
    print(f"[*] {len(unique)} unique RTSP endpoints ({len(devices)} input rows)", file=sys.stderr)

    found = []
    stats = {"available": 0, "auth": 0, "unreachable": 0, "other": 0}
    done = 0
    lock = threading.Lock()
    start = time.time()

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {
            pool.submit(
                probe_device,
                dev,
                paths,
                dev.get("ip"),
                args.connect_timeout,
                args.read_timeout,
                args.device_deadline,
            ): dev
            for dev in unique
        }
        for fut in as_completed(futures):
            dev = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:  # never let one endpoint abort the run
                print(f"[!] probe error for {dev.get('ip')}: {exc}", file=sys.stderr)
                continue
            done += 1
            if res.status == 200 and res.media:
                found.append((dev, res))
                stats["available"] += 1
                if args.verbose:
                    print(
                        f"[+] {res.ip}:{res.port}{res.path} -> {len(res.media)} track(s)",
                        file=sys.stderr,
                    )
            elif res.auth_required:
                stats["auth"] += 1
            elif not res.reachable:
                stats["unreachable"] += 1
            else:
                stats["other"] += 1
            if done % 100 == 0 or done == len(unique):
                elapsed = time.time() - start
                print(
                    f"[*] {done}/{len(unique)} probed, {stats['available']} available "
                    f"(auth={stats['auth']}, unreachable={stats['unreachable']}, "
                    f"other={stats['other']}) {elapsed:.0f}s",
                    file=sys.stderr,
                )

    found.sort(key=lambda pair: (pair[0].get("ip", ""), int(pair[0].get("port", 554) or 554)))
    probed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(args.output, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for dev, res in found:
            video = [t for t in res.media if t["type"] == "video"]
            audio = [t for t in res.media if t["type"] == "audio"]
            codecs = sorted({t["codec"] for t in res.media if t.get("codec")})
            resolutions = sorted(
                {t["resolution"] for t in res.media if t.get("resolution")}
            )
            track_uris = [t.get("uri", "") for t in res.media]
            writer.writerow(
                {
                    "ip": res.ip,
                    "port": res.port,
                    "stream_url": f"rtsp://{res.ip}:{res.port}{res.path}",
                    "device_type": dev.get("device_type", ""),
                    "country_code": (dev.get("country_code") or "").strip(),
                    "city": dev.get("city") or "",
                    "manufacturer": dev.get("manufacturer") or "",
                    "model": dev.get("model") or "",
                    "status_code": res.status,
                    "video_tracks": len(video),
                    "audio_tracks": len(audio),
                    "codecs": "; ".join(codecs),
                    "resolutions": "; ".join(resolutions),
                    "track_uris": "; ".join(track_uris),
                    "sdp_session": res.sdp_session,
                    "sdp_origin": res.sdp_origin,
                    "probed_at": probed_at,
                }
            )

    print(
        f"[*] wrote {len(found)} available streams to {args.output} "
        f"(auth={stats['auth']}, unreachable={stats['unreachable']}, other={stats['other']})",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
