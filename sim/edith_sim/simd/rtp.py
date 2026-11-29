"""H.264 encoding (PyAV/libx264, zerolatency, no B-frames, repeat-headers) and RFC 6184 RTP
packetisation with an SEI ``frame_id`` before every access unit (sim spec §4, C60).

Wire contract (``companion/.../perception/frame_source.py``, which the sim test checks byte for byte):
- SEI ``user_data_unregistered`` (payloadType 5), UUID ``b"EDITH-FRAMEID-v1"`` + uint64 BE
  frame_id, placed after SPS/PPS and before the first VCL NAL of the AU.
- RTP PT 96, 90 kHz, ``rtp_ts = ts0 + frame_id·90000/fps`` (the pts-anchor fallback), single NAL
  or FU-A, marker on the last packet of each AU.
"""

from __future__ import annotations

import random
import socket
import struct
from fractions import Fraction
from pathlib import Path

import numpy as np

SEI_UUID = b"EDITH-FRAMEID-v1"
RTP_PT = 96
MTU = 1200


def _rbsp_to_ebsp(b: bytes) -> bytes:
    out = bytearray()
    zeros = 0
    for x in b:
        if zeros >= 2 and x <= 3:
            out.append(3)
            zeros = 0
        out.append(x)
        zeros = zeros + 1 if x == 0 else 0
    return bytes(out)


def build_sei_nal(frame_id: int) -> bytes:
    """SEI NAL (no start code) carrying frame_id; byte-identical to the companion's helper."""
    payload = SEI_UUID + struct.pack(">Q", frame_id)
    body = bytearray([5, len(payload)]) + payload + b"\x80"
    return b"\x06" + _rbsp_to_ebsp(bytes(body))


def split_annexb(buf: bytes) -> list[bytes]:
    out, i, n = [], 0, len(buf)
    starts = []
    while True:
        j = buf.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else n
        nal = buf[s:e]
        while nal.endswith(b"\x00") and k + 1 < len(starts):
            nal = nal[:-1]   # 4-byte start code of the next NAL
        if nal:
            out.append(bytes(nal))
    return out


def with_sei(nals: list[bytes], frame_id: int) -> list[bytes]:
    """Insert the frame_id SEI just before the first VCL NAL (types 1–5)."""
    sei = build_sei_nal(frame_id)
    for i, n in enumerate(nals):
        if 1 <= (n[0] & 0x1F) <= 5:
            return nals[:i] + [sei] + nals[i:]
    return [sei, *nals]


class H264Encoder:
    def __init__(self, w: int, h: int, fps: float, keyint: int, crf: int = 26, threads: int = 1):
        import av

        self._av = av
        ctx = av.CodecContext.create("libx264", "w")
        ctx.width, ctx.height, ctx.pix_fmt = w, h, "yuv420p"
        ctx.time_base = Fraction(1, 90000)
        ctx.framerate = Fraction(fps).limit_denominator(1000)
        ctx.gop_size = keyint
        ctx.max_b_frames = 0
        ctx.thread_count = threads
        ctx.options = {"preset": "ultrafast", "tune": "zerolatency", "crf": str(crf),
                       "x264-params": f"repeat-headers=1:bframes=0:keyint={keyint}:"
                                      f"min-keyint={keyint}:scenecut=0:sliced-threads=0"}
        self.ctx = ctx

    def encode(self, img_bgr: np.ndarray, pts90k: int) -> list[tuple[int, bytes]]:
        f = self._av.VideoFrame.from_ndarray(img_bgr, format="bgr24").reformat(format="yuv420p")
        f.pts = pts90k
        f.time_base = self.ctx.time_base
        return [(int(p.pts), bytes(p)) for p in self.ctx.encode(f)]


class RtpPacketizer:
    def __init__(self, fps: float, ssrc: int | None = None, ts0: int | None = None,
                 seq0: int | None = None, mtu: int = MTU):
        rnd = random.Random()
        self.fps, self.mtu = fps, mtu
        self.ssrc = rnd.getrandbits(32) if ssrc is None else ssrc
        self.ts0 = rnd.getrandbits(31) if ts0 is None else ts0
        self.seq = rnd.getrandbits(16) if seq0 is None else seq0

    def rtp_ts(self, frame_id: int) -> int:
        return (self.ts0 + round(frame_id * 90000 / self.fps)) & 0xFFFFFFFF

    def _pkt(self, payload: bytes, ts: int, marker: bool) -> bytes:
        hdr = struct.pack(">BBHII", 0x80, (0x80 if marker else 0) | RTP_PT, self.seq, ts, self.ssrc)
        self.seq = (self.seq + 1) & 0xFFFF
        return hdr + payload

    def packetize(self, nals: list[bytes], frame_id: int) -> list[bytes]:
        ts = self.rtp_ts(frame_id)
        out: list[bytes] = []
        for k, nal in enumerate(nals):
            last = k == len(nals) - 1
            if len(nal) <= self.mtu:
                out.append(self._pkt(nal, ts, last))
                continue
            ind = (nal[0] & 0xE0) | 28
            typ = nal[0] & 0x1F
            body = nal[1:]
            chunks = [body[i:i + self.mtu - 2] for i in range(0, len(body), self.mtu - 2)]
            for j, ch in enumerate(chunks):
                fu = typ | (0x80 if j == 0 else 0) | (0x40 if j == len(chunks) - 1 else 0)
                out.append(self._pkt(bytes([ind, fu]) + ch, ts, last and j == len(chunks) - 1))
        return out


class VideoStream:
    """Encoder + SEI + RTP for one camera; ``send`` defaults to UDP to (host, port)."""

    def __init__(self, w: int, h: int, fps: float, enc_fps: float, dest: tuple[str, int] | None,
                 keyint_s: float = 1.0, crf: int = 26):
        self.fps = fps
        self.enc = H264Encoder(w, h, enc_fps, max(1, round(enc_fps * keyint_s)), crf)
        self.rtp = RtpPacketizer(fps)
        self.dest = dest
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if dest else None
        self.sent_aus = 0
        self.sink: list[bytes] | None = None if dest else []

    def push(self, img: np.ndarray, frame_id: int, drop: bool = False) -> int:
        """Encode one frame; returns the number of RTP packets emitted (0 when dropped)."""
        n = 0
        for pts, data in self.enc.encode(img, round(frame_id * 90000 / self.fps)):
            fid = round(pts * self.fps / 90000)
            pkts = self.rtp.packetize(with_sei(split_annexb(data), fid), fid)
            self.sent_aus += 1
            if drop:
                continue
            for p in pkts:
                if self.sock is not None:
                    self.sock.sendto(p, self.dest)
                else:
                    self.sink.append(p)
            n += len(pkts)
        return n

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()


def sdp_text(name: str, port: int, fps: float, host: str = "127.0.0.1") -> str:
    return "\n".join([
        "v=0", f"o=- 0 0 IN IP4 {host}", f"s=EDITH {name}", f"c=IN IP4 {host}", "t=0 0",
        f"m=video {port} RTP/AVP {RTP_PT}", f"a=rtpmap:{RTP_PT} H264/90000",
        f"a=fmtp:{RTP_PT} packetization-mode=1", f"a=framerate:{fps:g}", "a=recvonly", ""])


def write_sdp(run_dir: Path, instance: int, port: int, fps: float, host: str = "127.0.0.1") -> Path:
    p = Path(run_dir) / "sdp" / f"drone{instance}.sdp"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(sdp_text(f"drone{instance}", port, fps, host))
    return p
