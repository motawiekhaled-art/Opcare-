# Copy of connectors/camera/camera_connector/h26x.py (Opcare's own code), so the WebRTC image needs no camera package.
"""Reads picture size, profile and level from H.264 (ITU-T H.264 7.3.2.1.1) and H.265 (ITU-T H.265 7.3.2.2)
sequence parameter sets, as carried in SDP (sprop-parameter-sets / sprop-sps) or in the RTP stream. No decoding.
"""
from __future__ import annotations

H264_HIGH_PROFILES = {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}
H264_PROFILES = {66: "Baseline", 77: "Main", 88: "Extended", 100: "High", 110: "High 10", 122: "High 4:2:2",
                 244: "High 4:4:4"}
H265_PROFILES = {1: "Main", 2: "Main 10", 3: "Main Still Picture", 4: "Range extensions"}


class SpsError(ValueError):
    pass


def unescape(nal: bytes) -> bytes:
    """Removes emulation prevention bytes (00 00 03 -> 00 00)."""
    out, zeros = bytearray(), 0
    for b in nal:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


class Bits:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def u(self, n: int) -> int:
        v = 0
        for _ in range(n):
            if self.pos >= len(self.data) * 8:
                raise SpsError("parameter set ends early")
            v = (v << 1) | ((self.data[self.pos >> 3] >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return v

    def ue(self) -> int:
        zeros = 0
        while self.u(1) == 0:
            zeros += 1
            if zeros > 31:
                raise SpsError("bad Exp-Golomb code")
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k % 2 else -(k // 2)


def _scaling_list(b: Bits, size: int) -> None:
    last = nxt = 8
    for _ in range(size):
        if nxt:
            nxt = (last + b.se() + 256) % 256
        last = nxt or last


def h264_sps(nal: bytes) -> dict:
    """nal: the SPS NAL unit with its one-octet header."""
    if not nal or nal[0] & 0x1F != 7:
        raise SpsError("not an H.264 SPS")
    b = Bits(unescape(nal[1:]))
    profile, _constraints, level = b.u(8), b.u(8), b.u(8)
    b.ue()                                                   # seq_parameter_set_id
    chroma = 1
    if profile in H264_HIGH_PROFILES:
        chroma = b.ue()
        if chroma == 3:
            b.u(1)                                           # separate_colour_plane_flag
        b.ue(), b.ue(), b.u(1)                               # bit depths, qpprime_y_zero_transform_bypass
        if b.u(1):                                           # seq_scaling_matrix_present_flag
            for i in range(8 if chroma != 3 else 12):
                if b.u(1):
                    _scaling_list(b, 16 if i < 6 else 64)
    b.ue()                                                   # log2_max_frame_num_minus4
    poc = b.ue()
    if poc == 0:
        b.ue()
    elif poc == 1:
        b.u(1), b.se(), b.se()
        for _ in range(b.ue()):
            b.se()
    b.ue(), b.u(1)                                           # max_num_ref_frames, gaps_in_frame_num_allowed
    w_mbs, h_units = b.ue() + 1, b.ue() + 1
    frame_mbs_only = b.u(1)
    if not frame_mbs_only:
        b.u(1)                                               # mb_adaptive_frame_field_flag
    b.u(1)                                                   # direct_8x8_inference_flag
    width, height = w_mbs * 16, (2 - frame_mbs_only) * h_units * 16
    if b.u(1):                                               # frame_cropping_flag
        left, right, top, bottom = b.ue(), b.ue(), b.ue(), b.ue()
        cx = 1 if chroma == 0 else 2 if chroma in (1, 2) else 1
        cy = (1 if chroma in (0, 2, 3) else 2) * (2 - frame_mbs_only)
        width -= cx * (left + right)
        height -= cy * (top + bottom)
    return {"codec": "H.264", "width": width, "height": height, "profile": H264_PROFILES.get(profile, str(profile)),
            "level": f"{level / 10:g}"}


def h265_sps(nal: bytes) -> dict:
    """nal: the SPS NAL unit with its two-octet header."""
    if len(nal) < 3 or (nal[0] >> 1) & 0x3F != 33:
        raise SpsError("not an H.265 SPS")
    b = Bits(unescape(nal[2:]))
    b.u(4)                                                   # sps_video_parameter_set_id
    sub_layers = b.u(3)
    b.u(1)                                                   # temporal_id_nesting
    b.u(2), b.u(1)                                           # general profile space, tier
    profile = b.u(5)
    b.u(32), b.u(48)                                         # compatibility flags, constraint flags
    level = b.u(8)
    present = [(b.u(1), b.u(1)) for _ in range(sub_layers)]
    if sub_layers:
        for _ in range(sub_layers, 8):
            b.u(2)
    for profile_present, level_present in present:
        if profile_present:
            b.u(32), b.u(32), b.u(24)                        # 88 bits of sub-layer profile
        if level_present:
            b.u(8)
    b.ue()                                                   # sps_seq_parameter_set_id
    chroma = b.ue()
    if chroma == 3:
        b.u(1)
    width, height = b.ue(), b.ue()
    if b.u(1):                                               # conformance_window_flag
        left, right, top, bottom = b.ue(), b.ue(), b.ue(), b.ue()
        sx = 2 if chroma in (1, 2) else 1
        sy = 2 if chroma == 1 else 1
        width -= sx * (left + right)
        height -= sy * (top + bottom)
    return {"codec": "H.265", "width": width, "height": height, "profile": H265_PROFILES.get(profile, str(profile)),
            "level": f"{level / 30:g}"}
