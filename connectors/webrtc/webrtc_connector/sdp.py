"""SDP (RFC 8866) for a receive-only WebRTC offer (BUNDLE, rtcp-mux, ICE, DTLS fingerprint) and for reading the
answer: ICE credentials and candidates, the DTLS fingerprint and role, and each media section's codecs.
Opcare's own code, standard library only."""
from __future__ import annotations

import os
import re

VIDEO_CODECS = [(96, "H264", 90000, None, "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f"),
                (97, "H264", 90000, None, "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=640c1f"),
                (98, "VP8", 90000, None, None), (99, "VP9", 90000, None, "profile-id=0"),
                (100, "H265", 90000, None, None), (101, "AV1", 90000, None, None)]
AUDIO_CODECS = [(111, "opus", 48000, 2, "minptime=10;useinbandfec=1"), (9, "G722", 8000, None, None), (0, "PCMU", 8000, None, None),
                (8, "PCMA", 8000, None, None)]


class SdpError(Exception):
    pass


def build_offer(ufrag: str, pwd: str, fp: str, candidates: list[str], video: bool = True, audio: bool = True,
                video_codecs: list[str] | None = None) -> str:
    """video_codecs: the video codecs to offer, in order of preference (default all, H.264 first)."""
    sid = int.from_bytes(os.urandom(6), "big")
    mids = [m for m, on in (("0", video), ("1", audio)) if on]
    lines = ["v=0", f"o=- {sid} 2 IN IP4 127.0.0.1", "s=-", "t=0 0", f"a=group:BUNDLE {' '.join(mids)}", "a=extmap-allow-mixed",
             "a=msid-semantic: WMS"]
    first = True
    vc = VIDEO_CODECS
    if video_codecs:
        rank = {c.upper(): i for i, c in enumerate(video_codecs)}
        vc = sorted([c for c in VIDEO_CODECS if c[1].upper() in rank], key=lambda c: rank[c[1].upper()])
    for kind, codecs, mid, on in (("video", vc, "0", video), ("audio", AUDIO_CODECS, "1", audio)):
        if not on:
            continue
        lines += [f"m={kind} 9 UDP/TLS/RTP/SAVPF {' '.join(str(c[0]) for c in codecs)}", "c=IN IP4 0.0.0.0", "a=rtcp:9 IN IP4 0.0.0.0",
                  f"a=ice-ufrag:{ufrag}", f"a=ice-pwd:{pwd}", "a=ice-options:trickle", f"a=fingerprint:sha-256 {fp}", "a=setup:actpass",
                  f"a=mid:{mid}", "a=recvonly", "a=rtcp-mux", "a=rtcp-rsize"]
        for pt, name, clock, ch, fmtp in codecs:
            lines.append(f"a=rtpmap:{pt} {name}/{clock}" + (f"/{ch}" if ch else ""))
            if fmtp:
                lines.append(f"a=fmtp:{pt} {fmtp}")
            if kind == "video":
                lines += [f"a=rtcp-fb:{pt} nack", f"a=rtcp-fb:{pt} nack pli"]
        if first:
            lines += candidates
            lines.append("a=end-of-candidates")
            first = False
    return "\r\n".join(lines) + "\r\n"


def parse_candidate(line: str) -> dict | None:
    """'candidate:1 1 udp 2130706431 10.0.0.5 8189 typ host ...' -> {ip, port, protocol, type, priority}"""
    m = re.match(r"(?:a=)?candidate:(\S+) (\d+) (\S+) (\d+) (\S+) (\d+) typ (\S+)", line.strip())
    if not m:
        return None
    return {"foundation": m.group(1), "component": int(m.group(2)), "protocol": m.group(3).lower(), "priority": int(m.group(4)),
            "ip": m.group(5), "port": int(m.group(6)), "type": m.group(7)}


def parse(sdp: str) -> dict:
    out = {"ice_ufrag": None, "ice_pwd": None, "fingerprint": None, "setup": None, "candidates": [], "media": [], "ice_lite": False}
    cur = None
    for raw in sdp.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if line.startswith("m="):
            parts = line[2:].split()
            cur = {"kind": parts[0], "port": int(parts[1]) if parts[1].isdigit() else 0, "payloads": {}, "direction": "sendrecv", "mid": None,
                   "pts": [int(p) for p in parts[3:] if p.isdigit()]}
            out["media"].append(cur)
            continue
        if not line.startswith("a="):
            continue
        key, _, val = line[2:].partition(":")
        if key == "ice-ufrag":
            out["ice_ufrag"] = out["ice_ufrag"] or val
        elif key == "ice-pwd":
            out["ice_pwd"] = out["ice_pwd"] or val
        elif key == "ice-lite":
            out["ice_lite"] = True
        elif key == "fingerprint":
            algo, _, fp = val.partition(" ")
            if algo.lower() == "sha-256":
                out["fingerprint"] = fp.strip().upper()
        elif key == "setup":
            out["setup"] = out["setup"] or val
        elif key == "candidate":
            c = parse_candidate(line)
            if c:
                out["candidates"].append(c)
        elif cur is not None:
            if key == "mid":
                cur["mid"] = val
            elif key in ("sendrecv", "sendonly", "recvonly", "inactive"):
                cur["direction"] = key
            elif key == "rtpmap":
                pt, _, enc = val.partition(" ")
                bits = enc.split("/")
                cur["payloads"][int(pt)] = {"codec": bits[0], "clock": int(bits[1]) if len(bits) > 1 and bits[1].isdigit() else 90000,
                                            "channels": int(bits[2]) if len(bits) > 2 and bits[2].isdigit() else None, "fmtp": ""}
            elif key == "fmtp":
                pt, _, f = val.partition(" ")
                if pt.isdigit() and int(pt) in cur["payloads"]:
                    cur["payloads"][int(pt)]["fmtp"] = f
    if not out["ice_ufrag"] or not out["ice_pwd"] or not out["fingerprint"]:
        raise SdpError("the answer has no ICE credentials or DTLS fingerprint")
    return out
