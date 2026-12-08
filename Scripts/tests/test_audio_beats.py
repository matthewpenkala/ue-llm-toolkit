import math
import struct
import sys
import tempfile
import unittest
import wave
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Unreal"))
import audio_beats  # noqa: E402

RATE = 48000


def cue(path, *, hit=2.0, bpm=120, seconds=4.0, width=2):
    """Quiet pad, a loud hit at `hit` seconds, then a pulse: a minimal 'restrained until the downbeat' cue."""
    n = int(seconds * RATE)
    samples = [0.01 * math.sin(2 * math.pi * 110 * i / RATE) for i in range(n)]
    beat = 60 / bpm
    k = 0
    while hit + k * beat < seconds - 0.1:
        start = int((hit + k * beat) * RATE)
        gain = 0.9 if k == 0 else 0.45
        for j in range(int(0.08 * RATE)):
            if start + j < n:
                samples[start + j] += gain * math.exp(-j / 900) * math.sin(2 * math.pi * 70 * j / RATE)
        k += 1
    peak = max(abs(s) for s in samples)
    scale = 2 ** (8 * width - 1) - 1
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(width)
        stream.setframerate(RATE)
        if width == 2:
            stream.writeframes(struct.pack(f"<{n}h", *(int(s / peak * 0.9 * scale) for s in samples)))
        else:
            stream.writeframes(b"".join(int(s / peak * 0.9 * scale).to_bytes(3, "little", signed=True)
                                        for s in samples))


class AudioBeatsTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_hinted_downbeat_snaps_to_the_hit_within_a_frame(self):
        wav = self.root / "cue.wav"
        cue(wav)
        for use_numpy in (True, False):
            with self.subTest(numpy=use_numpy):
                result = audio_beats.analyse(wav, Fraction(24), 0, hints={"downbeat": 47}, use_numpy=use_numpy)
                snapped = result["snapped"]["downbeat"]
                self.assertEqual(snapped["frame"], 48)
                self.assertLess(abs(snapped["seconds"] - 2.0), 0.012)
                self.assertEqual(result["schema"], audio_beats.SCHEMA)

    def test_origin_frame_moves_every_frame_number(self):
        wav = self.root / "cue.wav"
        cue(wav)
        shifted = audio_beats.analyse(wav, Fraction(24), 10, hints={"downbeat": 58})
        self.assertEqual(shifted["snapped"]["downbeat"]["frame"], 58)

    def test_twenty_four_bit_pcm_is_read(self):
        wav = self.root / "cue24.wav"
        cue(wav, width=3)
        result = audio_beats.analyse(wav, Fraction(24), 0, hints={"downbeat": 48})
        self.assertEqual(result["wav"]["sample_rate"], RATE)
        self.assertEqual(result["snapped"]["downbeat"]["frame"], 48)

    def test_compressed_or_missing_audio_is_refused(self):
        bad = self.root / "bad.wav"
        bad.write_bytes(b"RIFF\x04\x00\x00\x00WAVE")
        with self.assertRaises((ValueError, OSError, EOFError, wave.Error)):
            audio_beats.analyse(bad, Fraction(24), 0)


if __name__ == "__main__":
    unittest.main()
