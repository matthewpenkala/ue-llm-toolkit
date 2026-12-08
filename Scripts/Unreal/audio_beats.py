"""Find onsets, tempo and named beats in a reference WAV on the sequence display clock.

The brief's named beats are the authority. Given hints (beat name -> display
frame), each hint is snapped to the strongest onset within
+-min(0.35 s, 0.45 beat) and refined in the time domain on 1 ms energy, so the
receipt says where the hit actually lies relative to the frame the brief named.
Unassisted first-downbeat detection is reported too, but it is advisory: it is
right for most cues with a quiet intro and one hard arrival, not for all music.
Every disagreement of more than half a display frame between a hint and the
detected onset is listed for a person to resolve by listening.

The receipt keeps the onset envelope, every onset and the method, so a wrong
guess can be seen and overridden with an explicit frame in the brief.

Standard library only (Python 3.11+, including Unreal's bundled Python). When
NumPy is importable it accelerates decoding and the band energies; both paths
run the same algorithm, and the envelope is quantised to 1e-9 before any
decision so they produce the same onsets, beats and snapped times.
"""

import argparse
import array
import hashlib
import json
import math
import operator
import re
import sys
from bisect import bisect_left, insort
from fractions import Fraction
from pathlib import Path

SCHEMA = "ue-llm-toolkit.audio-beats.v1"

LF_DECIMATION_HZ = 1500.0    # box decimation rate of the low band (~ kick and bass energy)
GROUPS_PER_HOP = 8           # hop = 8 decimation groups (~5.3 ms at 48 kHz)
EPSILON_PER_SAMPLE = 1e-9    # -90 dBFS energy floor per sample
FLOOR_DB = 50.0              # per-band floor below the band's loudest hop
ENVELOPE_DECIMALS = 9        # quantisation that makes the NumPy and standard-library paths decide identically
DETREND_SECONDS = 0.5
PEAK = {"pre_max": 0.03, "post_max": 0.03, "pre_avg": 0.10, "post_avg": 0.07, "delta": 0.07, "wait": 0.03}
TEMPO_RANGE = (60.0, 180.0)
TEMPO_PRIOR_BPM = 120.0
SNAP_SECONDS = 0.35
SNAP_BEAT_FRACTION = 0.45
REFINE = {"before": 0.045, "after": 0.030, "window": 0.001, "rise_fraction": 0.5}
DISAGREEMENT_FRAMES = 0.5
MIN_BARS = 4                 # bars after the music start needed before a bar phase may move the downbeat
MIN_RATE, MAX_RATE = 8000, 384000
MAX_CHANNELS = 64

_KS_GUID_TAIL = b"\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"
_SUPPORTED = {(1, 8), (1, 16), (1, 24), (1, 32), (3, 32), (3, 64)}
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

_dot = getattr(math, "sumprod", None) or (lambda a, b: sum(map(operator.mul, a, b)))


class WavError(ValueError):
    """The reference audio cannot be read as an uncompressed RIFF/WAVE file."""


# --------------------------------------------------------------------------- RIFF / WAVE


def parse_wav_header(data):
    """Return the format and data-chunk location of a little-endian RIFF/WAVE byte string.

    Supports PCM (8-bit unsigned, 16/24/32-bit signed), IEEE float (32/64-bit) and
    WAVE_FORMAT_EXTENSIBLE wrappers of either. Chunks after the RIFF container are ignored.
    """
    if len(data) < 12:
        raise WavError("Not a WAV file: shorter than a RIFF header")
    if data[:4] in (b"RF64", b"BW64"):
        raise WavError("RF64/BW64 WAV files are not supported; export a standard RIFF WAV")
    if data[:4] == b"RIFX":
        raise WavError("Big-endian RIFX WAV files are not supported")
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise WavError("Not a RIFF/WAVE file")
    end = 8 + int.from_bytes(data[4:8], "little")
    if end > len(data):
        raise WavError(f"Truncated WAV: the RIFF header declares {end} bytes, the file has {len(data)}")
    pos, fmt, chunk_data = 12, None, None
    while pos + 8 <= end:
        cid = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        body = pos + 8
        if body + size > end:
            raise WavError(f"WAV chunk {cid!r} overruns the RIFF container")
        if cid == b"fmt ":
            if fmt is not None:
                raise WavError("WAV has more than one fmt chunk")
            if chunk_data is not None:
                raise WavError("WAV fmt chunk must precede the data chunk")
            fmt = _parse_fmt(data[body:body + size])
        elif cid == b"data":
            if chunk_data is not None:
                raise WavError("WAV has more than one data chunk")
            if fmt is None:
                raise WavError("WAV data chunk precedes its fmt chunk")
            chunk_data = (body, size)
        pos = body + size + (size & 1)
    if fmt is None or chunk_data is None:
        raise WavError("WAV needs one fmt chunk and one data chunk")
    offset, length = chunk_data
    if length == 0:
        raise WavError("WAV data chunk holds no samples")
    if length % fmt["block_align"]:
        raise WavError("WAV data chunk ends part-way through a sample frame")
    return {**fmt, "data_offset": offset, "data_bytes": length, "frames": length // fmt["block_align"]}


def _parse_fmt(body):
    if len(body) < 16:
        raise WavError("WAV fmt chunk is shorter than 16 bytes")
    tag, channels, rate, _byte_rate, block_align, bits = (int.from_bytes(body[a:b], "little") for a, b in (
        (0, 2), (2, 4), (4, 8), (8, 12), (12, 14), (14, 16)))
    valid_bits = bits
    if tag == 0xFFFE:
        if len(body) < 40 or int.from_bytes(body[16:18], "little") < 22:
            raise WavError("WAVE_FORMAT_EXTENSIBLE fmt chunk is incomplete")
        valid_bits = int.from_bytes(body[18:20], "little") or bits
        guid = body[24:40]
        if guid[4:] != _KS_GUID_TAIL or guid[2:4] != b"\x00\x00":
            raise WavError("WAVE_FORMAT_EXTENSIBLE sub-format is not PCM or IEEE float")
        tag = int.from_bytes(guid[:2], "little")
        if valid_bits > bits:
            raise WavError("WAV valid bits exceed the sample container size")
    if (tag, bits) not in _SUPPORTED:
        kind = {1: "PCM", 3: "IEEE float"}.get(tag, f"format tag 0x{tag:04x}")
        raise WavError(f"Unsupported WAV encoding: {kind} {bits}-bit. Use PCM 8/16/24/32-bit or float 32/64-bit")
    if not 1 <= channels <= MAX_CHANNELS:
        raise WavError(f"WAV channel count must be 1 to {MAX_CHANNELS}")
    if not MIN_RATE <= rate <= MAX_RATE:
        raise WavError(f"WAV sample rate must be {MIN_RATE} to {MAX_RATE} Hz")
    if block_align != channels * bits // 8:
        raise WavError("WAV block alignment disagrees with its channels and sample size")
    return {"encoding": "float" if tag == 3 else "pcm", "bits_per_sample": bits, "valid_bits": valid_bits,
            "channels": channels, "sample_rate": rate, "block_align": block_align}


def _int_array(raw, typecode):
    values = array.array(typecode)
    values.frombytes(raw)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def _int32_code():
    return "i" if array.array("i").itemsize == 4 else "l"


def _decode_stdlib(raw, fmt):
    """Interleaved samples as floats (exact for integer PCM: the scale is a power of two)."""
    bits = fmt["bits_per_sample"]
    if fmt["encoding"] == "float":
        values = _int_array(raw, "f" if bits == 32 else "d")
        if not all(map(math.isfinite, values)):
            raise WavError("Float WAV contains NaN or infinite samples")
        return values, 1.0
    if bits == 8:
        return array.array("d", (b - 128 for b in raw)), 1.0 / 128
    if bits == 16:
        return _int_array(raw, "h"), 1.0 / 32768
    if bits == 24:
        wide = bytearray(len(raw) // 3 * 4)
        wide[1::4], wide[2::4], wide[3::4] = raw[0::3], raw[1::3], raw[2::3]
        return _int_array(bytes(wide), _int32_code()), 1.0 / 2**31
    return _int_array(raw, _int32_code()), 1.0 / 2**31


def _mono_stdlib(raw, fmt):
    values, scale = _decode_stdlib(raw, fmt)
    channels = fmt["channels"]
    if channels == 1:
        return array.array("d", (v * scale for v in values))
    total = array.array("d", (v * scale for v in values[0::channels]))
    for c in range(1, channels):
        total = array.array("d", map(operator.add, total, (v * scale for v in values[c::channels])))
    return array.array("d", (v / channels for v in total))


def _mono_numpy(np, raw, fmt):
    bits, channels = fmt["bits_per_sample"], fmt["channels"]
    if fmt["encoding"] == "float":
        values = np.frombuffer(raw, "<f4" if bits == 32 else "<f8").astype(np.float64)
        if not np.isfinite(values).all():
            raise WavError("Float WAV contains NaN or infinite samples")
    elif bits == 8:
        values = (np.frombuffer(raw, np.uint8).astype(np.float64) - 128.0) * (1.0 / 128)
    elif bits == 16:
        values = np.frombuffer(raw, "<i2").astype(np.float64) * (1.0 / 32768)
    elif bits == 24:
        wide = np.zeros((len(raw) // 3, 4), np.uint8)
        wide[:, 1:] = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        values = wide.view("<i4").reshape(-1).astype(np.float64) * (1.0 / 2**31)
    else:
        values = np.frombuffer(raw, "<i4").astype(np.float64) * (1.0 / 2**31)
    frames = values.reshape(-1, channels)
    if channels == 1:
        return np.ascontiguousarray(frames[:, 0])
    total = frames[:, 0].copy()
    for c in range(1, channels):       # sequential, like the standard-library path
        total += frames[:, c]
    return total / channels


def read_wav(path, *, np=None):
    """Read a WAV file. Returns (header, mono samples in [-1, 1], file identity)."""
    data = Path(path).read_bytes()
    header = parse_wav_header(data)
    raw = data[header["data_offset"]:header["data_offset"] + header["data_bytes"]]
    mono = _mono_numpy(np, raw, header) if np is not None else _mono_stdlib(raw, header)
    return header, mono, {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


# --------------------------------------------------------------------------- envelope


def hop_layout(sample_rate):
    """Low-band decimation factor and hop length in samples (a whole number of groups)."""
    dec = max(1, round(sample_rate / LF_DECIMATION_HZ))
    return dec, dec * GROUPS_PER_HOP


def band_energies_stdlib(mono, dec, hop):
    """Per hop energy of four bands: broadband, first difference (high), and two triangular
    (order-2 box) decimations: low (~< 0.6 kHz) and sub (~< 0.2 kHz)."""
    count = len(mono) // hop
    groups = hop // dec
    full, high = [], []
    previous = 0.0
    for i in range(count):
        block = mono[i * hop:(i + 1) * hop]
        full.append(_dot(block, block))
        diff = [block[0] - previous]
        diff.extend(map(operator.sub, block[1:], block[:-1]))
        high.append(_dot(diff, diff))
        previous = block[-1]
    s1 = [sum(mono[j:j + dec]) for j in range(0, count * hop, dec)]
    s2 = s1[:1] + list(map(operator.add, s1[1:], s1[:-1]))
    s3 = [sum(s2[j:j + 4]) for j in range(0, len(s2), 4)]
    s4 = s3[:1] + list(map(operator.add, s3[1:], s3[:-1]))
    quads = groups // 4
    low = [_dot(s2[i * groups:(i + 1) * groups], s2[i * groups:(i + 1) * groups]) / (4 * dec) for i in range(count)]
    sub = [_dot(s4[i * quads:(i + 1) * quads], s4[i * quads:(i + 1) * quads]) / (64 * dec) for i in range(count)]
    return full, high, low, sub


def band_energies_numpy(np, mono, dec, hop):
    count = len(mono) // hop
    flat = np.asarray(mono[:count * hop], dtype=np.float64)
    blocks = flat.reshape(count, hop)
    full = (blocks * blocks).sum(axis=1)
    diff = np.empty_like(flat)
    diff[0] = flat[0]
    diff[1:] = flat[1:] - flat[:-1]
    diff = diff.reshape(count, hop)
    high = (diff * diff).sum(axis=1)
    s1 = flat.reshape(-1, dec).sum(axis=1)
    s2 = s1.copy()
    s2[1:] += s1[:-1]
    s3 = s2.reshape(-1, 4).sum(axis=1)
    s4 = s3.copy()
    s4[1:] += s3[:-1]
    low = (s2.reshape(count, -1) ** 2).sum(axis=1) / (4 * dec)
    sub = (s4.reshape(count, -1) ** 2).sum(axis=1) / (64 * dec)
    return full.tolist(), high.tolist(), low.tolist(), sub.tolist()


def flux(bands, hop):
    """Mean positive dB rise per hop across the bands, quantised for backend parity.

    Each band is floored FLOOR_DB below its own loudest hop (and never below -90 dBFS), so
    level-independent dB wobble in a near-silent intro cannot pose as an onset.
    """
    logs = []
    for band in bands:
        eps = max(hop * EPSILON_PER_SAMPLE, max(band, default=0.0) * 10.0 ** (-FLOOR_DB / 10))
        logs.append([10.0 * math.log10(v + eps) for v in band])
    count = len(logs[0])
    env = [0.0] * count
    for i in range(1, count):
        rise = 0.0
        for band in logs:
            step = band[i] - band[i - 1]
            if step > 0:
                rise += step
        env[i] = round(rise / len(logs), ENVELOPE_DECIMALS)
    return env


def moving_median(values, window):
    """Centred running median (window forced odd), shrinking at the edges."""
    window |= 1
    half = window // 2
    count = len(values)
    ordered = sorted(values[:half + 1])
    out = []
    for i in range(count):
        size = len(ordered)
        out.append(ordered[size // 2] if size % 2 else 0.5 * (ordered[size // 2 - 1] + ordered[size // 2]))
        add, drop = i + half + 1, i - half
        if add < count:
            insort(ordered, values[add])
        if drop >= 0:
            del ordered[bisect_left(ordered, values[drop])]
    return out


def detrend(env, fps):
    baseline = moving_median(env, max(3, int(DETREND_SECONDS * fps)))
    return [round(max(0.0, v - b), ENVELOPE_DECIMALS) for v, b in zip(env, baseline)]


def pick_peaks(env, fps):
    """Local maxima above a running mean + delta on the max-normalised envelope (Boeck et al. 2012)."""
    top = max(env, default=0.0)
    if top <= 0:
        return []
    e = [v / top for v in env]
    pre_max, post_max, pre_avg, post_avg, wait = (max(1, int(round(PEAK[k] * fps)))
                                                  for k in ("pre_max", "post_max", "pre_avg", "post_avg", "wait"))
    peaks, last = [], -(10**9)
    for i, v in enumerate(e):
        if v <= 0 or v < max(e[max(0, i - pre_max):i + post_max + 1]):
            continue
        window = e[max(0, i - pre_avg):i + post_avg + 1]
        if v < sum(window) / len(window) + PEAK["delta"] or i - last <= wait:
            continue
        peaks.append(i)
        last = i
    return peaks


# --------------------------------------------------------------------------- tempo and downbeat


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    if not n:
        return 0.0
    return ordered[n // 2] if n % 2 else 0.5 * (ordered[n // 2 - 1] + ordered[n // 2])


def tempo_acf(env, fps):
    """Autocorrelation tempo with a log-normal prior (one octave) around 120 BPM."""
    n = len(env)
    lo = max(1, int(60 * fps / TEMPO_RANGE[1]))
    hi = int(60 * fps / TEMPO_RANGE[0])
    if n < 2 * hi + 2:
        return None
    mean = sum(env) / n
    z = [v - mean for v in env]
    energy = _dot(z, z)
    if energy <= 0:
        return None
    best, best_lag = -math.inf, None
    for lag in range(lo, hi + 1):
        bpm = 60 * fps / lag
        score = _dot(z[lag:], z[:n - lag]) / energy * math.exp(-0.5 * math.log2(bpm / TEMPO_PRIOR_BPM) ** 2)
        if score > best:
            best, best_lag = score, lag
    return 60 * fps / best_lag if best_lag and best > 0 else None


def refine_tempo(env, fps, bpm, span=0.04, step=0.0005):
    """Fold the envelope on candidate periods within +-span of bpm; keep the sharpest fold.

    Returns (bpm, phase seconds of the strongest fold bin)."""
    best = (-1.0, bpm, 0.0)
    steps = int(round(2 * span / step))
    for s in range(steps + 1):
        factor = 1 - span + s * step
        period = 60 * fps / (bpm * factor)
        bins = max(8, int(round(period * 4)))
        acc, cnt = [0.0] * bins, [0] * bins
        for i, v in enumerate(env):
            b = int((i % period) / period * bins) % bins
            acc[b] += v
            cnt[b] += 1
        profile = [acc[b] / cnt[b] if cnt[b] else 0.0 for b in range(bins)]
        smooth = [(profile[b - 1] + profile[b] + profile[(b + 1) % bins]) / 3 for b in range(bins)]
        k = max(range(bins), key=smooth.__getitem__)
        if smooth[k] > best[0]:
            best = (smooth[k], bpm * factor, (k + 0.5) / bins * period / fps)
    return best[1], best[2]


def detect_downbeat(env, fps, peaks, bpm, phase, *, bar=4, k=8.0, tol=0.03, span=8, beta=0.5, min_conf=1.15):
    """Advisory first downbeat: beat grid + largest step up in beat strength + bar phase.

    A grid beat starts the music when its strength is >= beta x the median beat strength after
    the largest step up and its MAD z-score against the preceding 1.5 s of envelope is >= k. The
    bar phase (beat index mod 4 with the strongest mean over 8 bars) picks the downbeat when it is
    clear (best/second >= min_conf); otherwise the music start is reported.
    """
    top = max(env, default=0.0)
    if top <= 0 or not bpm:
        return None
    e = [v / top for v in env]
    period = 60.0 / bpm
    t = phase - math.floor(phase / period) * period
    grid = []
    while t < len(e) / fps - tol:
        grid.append(t)
        t += period
    n = len(grid)
    if n < 3:
        return None
    r = int(round(tol * fps))

    def strength(g):
        c = int(round(g * fps))
        window = e[max(0, c - r):c + r + 1]
        return max(window) if window else 0.0

    s = [strength(g) for g in grid]
    width = min(span, max(2, n // 3))
    step_at = max(range(1, n - 1), key=lambda i: _median(s[i:i + width]) - _median(s[max(0, i - width):i]))
    level = _median(s[step_at:step_at + 2 * width])
    start = None
    for i, g in enumerate(grid):
        c = int(round(g * fps))
        before = e[max(0, c - int(1.5 * fps)):max(1, c - 3)]
        med = _median(before)
        mad = _median([abs(v - med) for v in before]) + 1e-6
        if s[i] >= beta * level and (s[i] - med) / mad >= k:
            start = i
            break
    if start is None:
        return None
    post = s[start:start + bar * 8]
    means = [sum(post[j::bar]) / max(1, len(post[j::bar])) for j in range(bar)]
    ranked = sorted(means, reverse=True)
    confidence = ranked[0] / (ranked[1] + 1e-9) if len(ranked) > 1 else 1.0
    # Too few bars cannot establish a bar phase; the music start is then the best estimate.
    offset = means.index(ranked[0]) if confidence >= min_conf and len(post) >= bar * MIN_BARS else 0
    index = min(n - 1, start + offset)
    coarse = grid[index]
    if peaks:
        nearest = min(peaks, key=lambda p: abs(p / fps - coarse))
        if abs(nearest / fps - coarse) <= 2 * tol:
            coarse = nearest / fps
    return {"coarse_seconds": coarse, "strength_index": int(round(coarse * fps)), "bar_confidence": confidence,
            "bar_offset_beats": offset, "music_start_seconds": grid[start]}


# --------------------------------------------------------------------------- time-domain refinement


def refine_onset(mono, sample_rate, coarse):
    """Locate the energy rise near a coarse onset on 1 ms windows (robust to pads and risers).

    Takes the steepest 3 ms rise of smoothed dB energy in [t-45 ms, t+30 ms] and walks back while
    the rise stays >= half its maximum; the onset is where that rise begins.
    """
    width = max(1, int(round(REFINE["window"] * sample_rate)))
    i0 = max(0, int((coarse - REFINE["before"]) * sample_rate) - 4 * width)
    i1 = min(len(mono), int((coarse + REFINE["after"]) * sample_rate))
    db = []
    for i in range(i0, i1 - width + 1, width):
        block = mono[i:i + width]
        db.append(10.0 * math.log10(_dot(block, block) / width + 1e-12))
    if len(db) < 6:
        return coarse
    smooth = [db[0]] + [(db[i] + db[i - 1]) / 2 for i in range(1, len(db))]
    slope = [0.0] * 3 + [smooth[i] - smooth[i - 3] for i in range(3, len(smooth))]
    k = max(range(4, len(slope)), key=slope.__getitem__)
    if slope[k] <= 0:
        return coarse
    threshold = REFINE["rise_fraction"] * slope[k]
    j = k
    while j > 4 and slope[j - 1] >= threshold:
        j -= 1
    return max(0, i0 + (j - 3) * width) / sample_rate


# --------------------------------------------------------------------------- analysis


def _rate(value):
    try:
        rate = Fraction(value)
    except (TypeError, ValueError, ZeroDivisionError) as error:
        raise ValueError(f"Invalid display rate {value!r}") from error
    if rate <= 0 or max(rate.numerator, rate.denominator) >= 2**31:
        raise ValueError("Display rate must be a positive rational within 32-bit range")
    return rate


def _hints(hints):
    if hints is None:
        return {}
    if not isinstance(hints, dict):
        raise ValueError("hints must map beat names to display frames")
    for name, frame in hints.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError(f"Hint names must be identifiers: {name!r}")
        if type(frame) is not int or not -(2**31) <= frame < 2**31:
            raise ValueError(f"Hint {name} must be an integer display frame")
    return dict(hints)


def _numpy(use_numpy):
    if not use_numpy:
        return None
    try:
        import numpy
    except ImportError:
        return None
    return numpy


def analyse(wav, display_rate, origin_frame=0, *, hints=None, use_numpy=True):
    """Analyse a reference WAV. hints maps beat names to display frames (the brief's beats)."""
    rate = _rate(display_rate)
    if type(origin_frame) is not int or not -(2**31) <= origin_frame < 2**31:
        raise ValueError("origin_frame must be an integer display frame")
    hints = _hints(hints)
    np = _numpy(use_numpy)
    header, mono, identity = read_wav(wav, np=np)
    sample_rate = header["sample_rate"]
    dec, hop = hop_layout(sample_rate)
    hop_seconds = hop / sample_rate
    fps = sample_rate / hop
    if np is not None:
        bands = band_energies_numpy(np, mono, dec, hop)
        mono = mono.tolist()
    else:
        bands = band_energies_stdlib(mono, dec, hop)
    env = detrend(flux(bands, hop), fps)
    peaks = pick_peaks(env, fps)

    def frame_of(seconds):
        # Sample zero of the WAV is at origin_frame on the display clock.
        exact = origin_frame + Fraction(seconds).limit_denominator(10**9) * rate
        return float(exact), round(exact)

    def timing(seconds):
        exact, frame = frame_of(seconds)
        return {"seconds": round(seconds, 6), "frame": frame, "frame_exact": round(exact, 4)}

    onsets = []
    for index in peaks:
        refined = refine_onset(mono, sample_rate, index * hop_seconds)
        onsets.append({**timing(refined), "strength": round(env[index], 4)})

    bpm = phase = None
    coarse_bpm = tempo_acf(env, fps)
    if coarse_bpm:
        bpm, phase = refine_tempo(env, fps, coarse_bpm)
    downbeat = None
    found = detect_downbeat(env, fps, peaks, bpm, phase) if bpm else None
    if found is not None:
        # The intro dilutes the comb fold; re-fold the music from its detected start.
        anchor = max(0, int((found["music_start_seconds"] - 0.05) * fps))
        if (len(env) - anchor) / fps >= 4 * 60.0 / bpm:
            bpm = refine_tempo(env[anchor:], fps, bpm)[0]
        refined = refine_onset(mono, sample_rate, found["coarse_seconds"])
        index = min(len(env) - 1, found["strength_index"])
        downbeat = {**timing(refined), "strength": round(env[index], 4),
                    "coarse_seconds": round(found["coarse_seconds"], 6),
                    "music_start_seconds": round(found["music_start_seconds"], 6),
                    "bar_confidence": round(found["bar_confidence"], 3),
                    "bar_offset_beats": found["bar_offset_beats"]}

    radius = SNAP_SECONDS if not bpm else min(SNAP_SECONDS, SNAP_BEAT_FRACTION * 60.0 / bpm)
    top = max((env[i] for i in peaks), default=0.0)
    duration = header["frames"] / sample_rate
    snapped, disagreements = {}, []
    for name, hint_frame in hints.items():
        hint_seconds = float(Fraction(hint_frame - origin_frame) / rate)
        entry = {"hint_frame": hint_frame, "seconds": None, "frame_exact": None, "frame": None,
                 "offset_ms": None, "strength": None, "confidence": 0.0, "window_ms": round(radius * 1000, 1)}
        near = [i for i in peaks if abs(i * hop_seconds - hint_seconds) <= radius]
        if near:
            best = max(near, key=lambda i: (env[i], -abs(i * hop_seconds - hint_seconds)))
            others = [env[i] for i in near if i != best]
            refined = refine_onset(mono, sample_rate, best * hop_seconds)
            uniqueness = 1.0 - (max(others) / env[best] if others else 0.0)
            salience = min(1.0, env[best] / (0.5 * top)) if top > 0 else 0.0
            exact, frame = frame_of(refined)
            entry.update(seconds=round(refined, 6), frame_exact=round(exact, 4), frame=frame,
                         offset_ms=round((refined - hint_seconds) * 1000, 2), strength=round(env[best], 4),
                         confidence=round(max(0.0, uniqueness) * salience, 3))
            if abs(exact - hint_frame) > DISAGREEMENT_FRAMES:
                disagreements.append({"beat": name, "source": "snapped_onset", "hint_frame": hint_frame,
                                      "detected_frame_exact": round(exact, 4),
                                      "difference_frames": round(exact - hint_frame, 4)})
        else:
            where = "outside the audio" if not 0 <= hint_seconds < duration else f"within +-{radius * 1000:.0f} ms"
            disagreements.append({"beat": name, "source": "snapped_onset", "hint_frame": hint_frame,
                                  "detected_frame_exact": None, "difference_frames": None,
                                  "reason": f"no onset {where} of the hint"})
        snapped[name] = entry
    if "downbeat" in hints:
        hint_frame = hints["downbeat"]
        if downbeat is None:
            disagreements.append({"beat": "downbeat", "source": "unassisted_downbeat", "hint_frame": hint_frame,
                                  "detected_frame_exact": None, "difference_frames": None,
                                  "reason": "unassisted detection found no first downbeat"})
        elif abs(downbeat["frame_exact"] - hint_frame) > DISAGREEMENT_FRAMES:
            disagreements.append({"beat": "downbeat", "source": "unassisted_downbeat", "hint_frame": hint_frame,
                                  "detected_frame_exact": downbeat["frame_exact"],
                                  "difference_frames": round(downbeat["frame_exact"] - hint_frame, 4)})

    return {
        "schema": SCHEMA,
        "wav": {"path": str(Path(wav)), "sha256": identity["sha256"], "size_bytes": identity["size_bytes"],
                "encoding": header["encoding"], "bits_per_sample": header["bits_per_sample"],
                "sample_rate": sample_rate, "channels": header["channels"], "samples": header["frames"],
                "seconds": duration},
        "display_rate": {"numerator": rate.numerator, "denominator": rate.denominator},
        "origin_frame": origin_frame,
        "method": {
            "backend": "numpy" if np is not None else "stdlib",
            "mixdown": "mean of channels, samples scaled to [-1, 1]",
            "envelope": "four-band log-energy flux: mean positive 10*log10 energy rise per hop of the broadband, "
                        "first-difference (high), triangular-decimated low (~<0.6 kHz) and sub (~<0.2 kHz) "
                        f"signals, each floored {FLOOR_DB:g} dB below its loudest hop, minus a {DETREND_SECONDS} s "
                        "moving median",
            "hop_samples": hop, "hop_seconds": hop_seconds, "low_band_decimation": dec,
            "onset_peaks": "local max over +-30 ms, >= mean over [-100, +70] ms + 0.07 x max, 30 ms minimum gap",
            "onset_time": "1 ms energy rise refined in [-45, +30] ms of the envelope peak",
            "tempo": "envelope autocorrelation 60-180 BPM with a one-octave log-normal prior at 120 BPM, "
                     "refined by comb folding +-4%, re-folded from the detected music start when one is found",
            "downbeat_rule": "advisory: first beat-grid beat >= 0.5 x the music level with MAD z >= 8 against the "
                             "preceding 1.5 s, moved to the strongest bar phase when clear (best/second >= 1.15)",
            "snap_rule": f"strongest onset within +-min({SNAP_SECONDS} s, {SNAP_BEAT_FRACTION} beat) of each hint, "
                         "then the 1 ms refinement; confidence = (1 - second/strongest onset in the window) x "
                         "min(1, strength / half the strongest onset in the file)",
            "disagreement": f"|detected - hint| > {DISAGREEMENT_FRAMES} display frame",
            "frame": "nearest display frame start (round half to even) of the onset time",
        },
        "hints": hints,
        "onsets": onsets,
        "downbeat": downbeat,
        "tempo_bpm": round(bpm, 2) if bpm else None,
        "snapped": snapped,
        "disagreements": disagreements,
        "envelope": {"hop_seconds": hop_seconds * 4,
                     "values": [round(max(env[i:i + 4]), 4) for i in range(0, len(env), 4)]},
        "scope": "Automatic onset evidence on the display clock. The brief's beats are authoritative; snapped "
                 "times show where the strongest nearby onset lies and unassisted downbeat detection is advisory. "
                 "Confirm by listening. Does not establish musical structure or perceptual sync.",
    }


def _hint_arg(text):
    name, sep, frame = text.partition("=")
    if not sep or not _NAME.fullmatch(name) or not re.fullmatch(r"-?[0-9]{1,10}", frame):
        raise argparse.ArgumentTypeError("Use --hint NAME=FRAME, e.g. downbeat=96")
    return name, int(frame)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--wav", required=True, type=Path)
    parser.add_argument("--rate", default="24/1", help="Sequence display rate N/D")
    parser.add_argument("--origin-frame", type=int, default=0, help="Display frame of WAV sample zero")
    parser.add_argument("--hint", action="append", default=[], type=_hint_arg, metavar="NAME=FRAME",
                        help="A named beat from the brief to snap (repeatable)")
    parser.add_argument("--output", type=Path, help="Write the receipt here (new file)")
    parser.add_argument("--no-numpy", action="store_true")
    args = parser.parse_args()
    hints = dict(args.hint)
    if len(hints) != len(args.hint):
        parser.error("Each --hint name may appear once")
    try:
        if not re.fullmatch(r"[1-9][0-9]{0,9}(?:/[1-9][0-9]{0,9})?", args.rate):
            raise ValueError("--rate must be a positive integer or N/D")
        result = analyse(args.wav, Fraction(args.rate), args.origin_frame, hints=hints or None,
                         use_numpy=not args.no_numpy)
        if args.output:
            from shot_revision import write_new_json
            destination = args.output.resolve()
            if destination.exists():
                raise FileExistsError(f"Choose a fresh output: {destination}")
            print(write_new_json(destination, result))
        else:
            print(json.dumps(result, indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
