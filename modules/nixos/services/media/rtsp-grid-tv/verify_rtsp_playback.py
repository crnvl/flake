#!/usr/bin/env python3
"""Verify that RTSP streams actually deliver media (SETUP + PLAY + RTP).

A DESCRIBE-only check can show a 200 OK SDP even when the camera cannot
actually start streaming. This verifier performs a real unauthenticated RTSP
session:

    DESCRIBE -> SETUP (video track) -> PLAY -> wait for an RTP packet -> TEARDOWN

It tests both RTP-over-TCP (interleaved) and RTP-over-UDP. Outputs a CSV with
play_tcp / play_udp / vlc_playable columns. No credentials are guessed.

Usage:
    verify_rtsp_playback.py rtsp_available_streams.csv \
        -o rtsp_streams_verified.csv --concurrency 8
"""

import argparse
import csv
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

FIELDS = [
    "ip",
    "port",
    "stream_url",
    "device_type",
    "country_code",
    "city",
    "manufacturer",
    "model",
    "codecs",
    "resolutions",
    "play_tcp",
    "play_udp",
    "vlc_playable",
    "rtp_codec",
    "rtp_resolution",
    "tcp_error",
    "udp_error",
    "verified_at",
]


def join_rtsp(base, control):
    if control.startswith("rtsp://"):
        return control
    if control in ("", "*"):
        return base
    parts = urlsplit(base)
    path = parts.path.rstrip("/") + "/" + control.lstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def sanitize_content_base(content_base, target_url):
    """Ignore a Content-Base that points at the camera's private LAN address."""
    if not content_base:
        return None
    cb = urlsplit(content_base)
    tgt = urlsplit(target_url)
    if not cb.scheme or not cb.netloc:
        return None
    cb_host = cb.hostname or ""
    tgt_host = tgt.hostname or ""
    cb_port = cb.port or 554
    tgt_port = tgt.port or 554
    if cb_host != tgt_host or cb_port != tgt_port:
        return urlunsplit(
            (tgt.scheme, tgt.netloc, cb.path, cb.query, cb.fragment)
        )
    return content_base


def parse_sdp(body, base_url, content_base=None):
    tracks = []
    current = None
    session = ""
    origin = ""
    root = content_base or base_url
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith("s="):
            session = line[2:]
        elif line.startswith("o="):
            origin = line[2:]
        elif line.startswith("m="):
            parts = line[2:].split()
            current = {
                "type": parts[0] if parts else "unknown",
                "codec": None,
                "pt": parts[3] if len(parts) >= 4 else None,
                "resolution": None,
                "control": None,
            }
            tracks.append(current)
        elif current is not None:
            if line.startswith("a=rtpmap:"):
                rest = line[len("a=rtpmap:") :].strip()
                fields = rest.split()
                if len(fields) >= 2:
                    current["codec"] = fields[1].split("/")[0]
                    current["pt"] = fields[0]
            elif line.startswith("a=framesize:") or line.startswith("a=x-dimensions:"):
                fields = line.split()
                if len(fields) >= 2:
                    if len(fields) == 2 and "-" in fields[1]:
                        current["resolution"] = fields[1].replace("-", "x")
                    elif len(fields) == 3:
                        current["resolution"] = fields[1] + "x" + fields[2]
                    else:
                        current["resolution"] = fields[1]
            elif line.startswith("a=control:"):
                current["control"] = line[len("a=control:") :].strip()
    for t in tracks:
        ctrl = t.get("control")
        if ctrl is None or ctrl in ("", "*"):
            t["uri"] = base_url
        else:
            t["uri"] = join_rtsp(root, ctrl)
        # Alternate candidate when the base URL contains a query string
        # (e.g. Dahua /cam/realmonitor?channel=1&subtype=0).
        t["alt_uris"] = []
        if ctrl and not ctrl.startswith("rtsp://") and "?" in root:
            parts = urlsplit(root)
            alt_path = parts.path.rstrip("/") + "/" + ctrl.lstrip("/")
            alt = urlunsplit((parts.scheme, parts.netloc, alt_path, parts.query, ""))
            if alt != t["uri"]:
                t["alt_uris"].append(alt)
        if "?" in base_url and t["uri"] != base_url:
            pass
    return tracks, session, origin


class RtspConn:
    def __init__(self, ip, port, connect_timeout):
        self.sock = socket.create_connection((ip, port), timeout=connect_timeout)
        self.buf = b""
        self.media = []
        self.cseq = 0
        self.timeout = connect_timeout

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _recv(self, timeout):
        self.sock.settimeout(timeout)
        chunk = self.sock.recv(4096)
        if chunk:
            self.buf += chunk
        return chunk

    def _drain_interleaved(self):
        """Move complete interleaved RTP/RTCP frames into self.media.

        Returns True if self.buf starts with an incomplete interleaved frame.
        """
        while self.buf.startswith(b"$"):
            if len(self.buf) < 4:
                return True
            length = int.from_bytes(self.buf[2:4], "big")
            if len(self.buf) < 4 + length:
                return True
            channel = self.buf[1]
            payload = self.buf[4 : 4 + length]
            self.media.append((channel, payload))
            self.buf = self.buf[4 + length :]
        return False

    def read_message(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            pending = self._drain_interleaved()
            if not pending and b"\r\n\r\n" in self.buf:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                if not self._recv(min(remaining, 1.0)):
                    return None
            except socket.timeout:
                continue
            except OSError:
                return None
        head, rest = self.buf.split(b"\r\n\r\n", 1)
        headers = {}
        lines = head.decode("latin1", "replace").split("\r\n")
        first = lines[0] if lines else ""
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        try:
            cl = int(headers.get("content-length", "0") or 0)
        except ValueError:
            cl = 0
        while len(rest) < cl:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                if not self._recv(min(remaining, 1.0)):
                    break
            except (socket.timeout, OSError):
                break
            rest = self.buf.split(b"\r\n\r\n", 1)[1]
        body = rest[:cl]
        self.buf = rest[cl:]
        status = None
        if parts := first.split():
            if len(parts) >= 2 and parts[1].isdigit():
                status = int(parts[1])
        return status, headers, body, first

    def request(self, method, url, headers=None, timeout=4.0):
        self.cseq += 1
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}"]
        if headers:
            lines.extend(f"{k}: {v}" for k, v in headers.items())
        lines.append("User-Agent: opr-rtsp-verify/0.1")
        req = ("\r\n".join(lines) + "\r\n\r\n").encode("latin1", "replace")
        self.sock.settimeout(self.timeout)
        self.sock.sendall(req)
        return self.read_message(timeout)

    def wait_rtp_tcp(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            pending = self._drain_interleaved()
            while self.media:
                channel, payload = self.media.pop(0)
                if channel % 2 == 0 and len(payload) >= 12:
                    if (payload[0] >> 6) == 2:
                        return payload
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if not pending and self.buf and not self.buf.startswith(b"RTSP/"):
                idx = self.buf.find(b"$")
                self.buf = self.buf[idx:] if idx >= 0 else b""
            if self.buf.startswith(b"RTSP/"):
                msg = self.read_message(min(remaining, 1.0))
                if msg is None:
                    return None
                continue
            try:
                self.sock.settimeout(min(remaining, 1.0))
                chunk = self.sock.recv(8192)
            except socket.timeout:
                continue
            except OSError:
                return None
            if not chunk:
                return None
            self.buf += chunk


def bind_udp_pair(port_range=None):
    if port_range:
        lo, hi = port_range
        candidates = range(lo, hi)
    else:
        candidates = [0] * 50
    for candidate in candidates:
        s1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s1.bind(("0.0.0.0", candidate))
            port = s1.getsockname()[1] if candidate == 0 else candidate
            s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s2.bind(("0.0.0.0", port + 1))
                return s1, s2, port
            except OSError:
                s2.close()
                s1.close()
        except OSError:
            s1.close()
    raise OSError("could not bind consecutive UDP ports")


def parse_session(headers):
    return headers.get("session", "").split(";")[0].strip()


def attempt(ip, port, url, transport, connect_timeout, phase_timeout, media_timeout, udp_port_range=None):
    """Run DESCRIBE/SETUP/PLAY and detect RTP. Returns (ok, error, codec, resolution)."""
    conn = None
    udp_socks = []
    session = ""
    aggregate = url
    try:
        conn = RtspConn(ip, port, connect_timeout)
        msg = conn.request(
            "DESCRIBE",
            url,
            {"Accept": "application/sdp"},
            timeout=phase_timeout,
        )
        if msg is None:
            return False, "DESCRIBE no response", "", ""
        status, headers, body, _ = msg
        if status in (401, 403):
            return False, f"DESCRIBE auth {status}", "", ""
        if status != 200:
            return False, f"DESCRIBE {status}", "", ""
        content_base = sanitize_content_base(headers.get("content-base"), url)
        if content_base:
            aggregate = content_base
        tracks, _, _ = parse_sdp(body.decode("latin1", "replace"), url, content_base)
        video = [t for t in tracks if t["type"] == "video"]
        if not video:
            return False, "no video track in SDP", "", ""
        track = video[0]
        codec = track.get("codec") or ""
        resolution = track.get("resolution") or ""

        setup_uris = [track["uri"]] + track.get("alt_uris", [])
        setup_headers = {"Session": session} if session else None
        if transport == "tcp":
            setup_headers = {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"}
        else:
            try:
                s1, s2, cport = bind_udp_pair(udp_port_range)
                udp_socks = [s1, s2]
            except OSError as exc:
                return False, f"udp bind: {exc}", codec, resolution
            setup_headers = {
                "Transport": f"RTP/AVP;unicast;client_port={cport}-{cport + 1}"
            }

        setup_ok = False
        last_status = None
        for suri in setup_uris:
            msg = conn.request("SETUP", suri, dict(setup_headers), timeout=phase_timeout)
            if msg is None:
                last_status = None
                continue
            status, headers, _, _ = msg
            last_status = status
            if status == 200:
                setup_ok = True
                session = parse_session(headers)
                if transport == "udp":
                    # Send a small RTP/RTCP NAT punch from the client ports so
                    # stateful firewalls (including this server's UFW) accept
                    # the camera's inbound RTP. ffmpeg does the same.
                    import re

                    m_sp = re.search(
                        r"server_port=(\d+)(?:-(\d+))?", headers.get("transport", "")
                    )
                    if m_sp:
                        s_port = int(m_sp.group(1))
                        try:
                            udp_socks[0].sendto(b"\x80\x00\x00\x01" + b"\x00" * 8, (ip, s_port))
                            udp_socks[1].sendto(b"\x80\xc9\x00\x01" + b"\x00" * 4, (ip, s_port + 1))
                        except OSError:
                            pass
                break
        if not setup_ok:
            return False, f"SETUP {last_status or 'no response'}", codec, resolution

        play_headers = {"Range": "npt=0.000-"}
        if session:
            play_headers["Session"] = session
        play_urls = [aggregate]
        if url.rstrip("/") != aggregate.rstrip("/"):
            play_urls.append(url)
        msg = None
        for play_url in play_urls:
            msg = conn.request("PLAY", play_url, play_headers, timeout=phase_timeout)
            if msg is not None and msg[0] == 200:
                aggregate = play_url
                break
        if msg is None:
            err = "PLAY no response"
        else:
            status, _, _, _ = msg
            if status != 200:
                err = f"PLAY {status}"
            elif transport == "tcp":
                packet = conn.wait_rtp_tcp(media_timeout)
                if packet is not None:
                    err = None
                else:
                    err = "no RTP over TCP"
            else:
                # Wait for RTP on the first UDP socket.
                deadline = time.monotonic() + media_timeout
                err = "no RTP over UDP"
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    for sock in udp_socks:
                        sock.settimeout(min(remaining, 0.5))
                        try:
                            data, _ = sock.recvfrom(4096)
                        except socket.timeout:
                            continue
                        except OSError:
                            break
                        if len(data) >= 12 and (data[0] >> 6) == 2:
                            err = None
                            break
                    if err is None:
                        break
        # Best-effort TEARDOWN (both on success and failure).
        try:
            td_headers = {"Session": session} if session else None
            conn.request("TEARDOWN", aggregate, td_headers, timeout=1.0)
        except Exception:
            pass
        if err is None:
            return True, "", codec, resolution
        return False, err, codec, resolution
    except OSError as exc:
        return False, f"connect/io: {exc}", "", ""
    finally:
        if conn:
            conn.close()
        for s in udp_socks:
            try:
                s.close()
            except OSError:
                pass


def verify_row(row, args):
    ip = row.get("ip", "").strip()
    port = int(row.get("port", 554) or 554)
    url = (row.get("stream_url") or f"rtsp://{ip}:{port}").strip()
    if not url.startswith("rtsp://"):
        url = f"rtsp://{ip}:{port}"
    tcp_ok, tcp_err, codec, resolution = attempt(
        ip, port, url, "tcp", args.connect_timeout, args.phase_timeout, args.media_timeout
    )
    udp_ok, udp_err, ucodec, ures = attempt(
        ip, port, url, "udp", args.connect_timeout, args.phase_timeout, args.media_timeout,
        udp_port_range=args.udp_client_range,
    )
    out = dict(row)
    out["play_tcp"] = "yes" if tcp_ok else "no"
    out["play_udp"] = "yes" if udp_ok else "no"
    out["vlc_playable"] = "yes" if (tcp_ok or udp_ok) else "no"
    out["rtp_codec"] = codec or ucodec
    out["rtp_resolution"] = resolution or ures
    out["tcp_error"] = tcp_err
    out["udp_error"] = udp_err
    out["verified_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", help="CSV from probe_rtsp_streams.py")
    ap.add_argument("-o", "--output", default="rtsp_streams_verified.csv")
    ap.add_argument(
        "--playable-output",
        default=None,
        help="optional CSV containing only verified playable rows",
    )
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--connect-timeout", type=float, default=3.0)
    ap.add_argument("--phase-timeout", type=float, default=4.0)
    ap.add_argument("--media-timeout", type=float, default=5.0)
    ap.add_argument(
        "--udp-client-range",
        default=None,
        help="lo-hi UDP client port range to bind (e.g. firewall-allowed 7777-7827)",
    )
    args = ap.parse_args()
    if args.udp_client_range:
        lo, hi = args.udp_client_range.split("-", 1)
        args.udp_client_range = (int(lo), int(hi))

    with open(args.input, "r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    print(
        f"[*] verifying {len(rows)} streams (SETUP/PLAY/RTP, no credentials)",
        file=sys.stderr,
    )

    results = []
    done = 0
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {pool.submit(verify_row, row, args): row for row in rows}
        for fut in as_completed(futures):
            row = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:
                res = dict(row)
                res.update(
                    play_tcp="no",
                    play_udp="no",
                    vlc_playable="no",
                    tcp_error=f"verify error: {exc}",
                    udp_error=f"verify error: {exc}",
                )
            results.append(res)
            done += 1
            print(
                f"[*] {done}/{len(rows)} {res.get('ip')}:{res.get('port')} "
                f"tcp={res.get('play_tcp')} udp={res.get('play_udp')} "
                f"playable={res.get('vlc_playable')} "
                f"tcp_err={res.get('tcp_error')!r} udp_err={res.get('udp_error')!r}",
                file=sys.stderr,
            )

    def sort_key(r):
        try:
            p = int(r.get("port", 554) or 554)
        except ValueError:
            p = 554
        return (r.get("ip", ""), p)

    results.sort(key=sort_key)
    with open(args.output, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for r in results:
            writer.writerow({k: r.get(k, "") for k in FIELDS})

    playable = [r for r in results if r.get("vlc_playable") == "yes"]
    if args.playable_output:
        with open(args.playable_output, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
            writer.writeheader()
            for r in playable:
                writer.writerow({k: r.get(k, "") for k in FIELDS})
    print(
        f"[*] {len(playable)}/{len(results)} streams actually deliver RTP; "
        f"wrote {args.output}"
        + (f" and {args.playable_output}" if args.playable_output else ""),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
