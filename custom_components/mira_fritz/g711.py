"""G.711 (A-law and µ-law) and the step between a call's 8 kHz and Assist's
16 kHz (docs/spec/line.md). Python 3.13 dropped audioop, so the codec is here,
as tables."""

from __future__ import annotations

from array import array
import sys

PCMU = 0
PCMA = 8


def _alaw_decode(byte: int) -> int:
    byte ^= 0x55
    exponent = (byte >> 4) & 0x07
    mantissa = byte & 0x0F
    sample = (mantissa << 4) + 8 if exponent == 0 else ((mantissa << 4) + 0x108) << (exponent - 1)
    return sample if byte & 0x80 else -sample


def _ulaw_decode(byte: int) -> int:
    byte = ~byte & 0xFF
    exponent = (byte >> 4) & 0x07
    mantissa = byte & 0x0F
    sample = (((mantissa << 3) + 0x84) << exponent) - 0x84
    return -sample if byte & 0x80 else sample


def _alaw_encode(sample: int) -> int:
    sign = 0x80 if sample >= 0 else 0x00
    if sample < 0:
        sample = -sample - 1
    sample = min(sample, 0x7FFF) >> 3
    if sample < 0x20:
        out = sample >> 1
    else:
        exponent = sample.bit_length() - 5
        out = (exponent << 4) | ((sample >> exponent) & 0x0F)
    return (out | sign) ^ 0x55


def _ulaw_encode(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0x00
    sample = min(abs(sample), 32635) + 0x84
    exponent = max(sample.bit_length() - 8, 0)
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


_DECODE = {
    PCMA: array("h", (_alaw_decode(b) for b in range(256))),
    PCMU: array("h", (_ulaw_decode(b) for b in range(256))),
}
# Indexed by the 16-bit sample as unsigned (sample & 0xFFFF).
_ENCODE = {
    PCMA: bytes(_alaw_encode(s - 65536 if s > 32767 else s) for s in range(65536)),
    PCMU: bytes(_ulaw_encode(s - 65536 if s > 32767 else s) for s in range(65536)),
}


def _samples(pcm: bytes) -> array:
    out = array("h", pcm[: len(pcm) - len(pcm) % 2])
    if sys.byteorder == "big":
        out.byteswap()
    return out


def _bytes(samples: array) -> bytes:
    if sys.byteorder == "big":
        samples = array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def decode_16k(payload: bytes, codec: int) -> bytes:
    """A packet's G.711 bytes to 16 kHz 16-bit mono PCM (each sample
    followed by the mean of it and the next)."""
    table = _DECODE[codec]
    narrow = [table[b] for b in payload]
    wide = array("h", bytes(4 * len(narrow)))
    for i, s in enumerate(narrow):
        nxt = narrow[i + 1] if i + 1 < len(narrow) else s
        wide[2 * i] = s
        wide[2 * i + 1] = (s + nxt) // 2
    return _bytes(wide)


def encode_8k(pcm16k: bytes, codec: int) -> bytes:
    """16 kHz 16-bit mono PCM to G.711 bytes at 8 kHz (the mean of each
    pair, a plain low-pass before dropping every second sample)."""
    table = _ENCODE[codec]
    wide = _samples(pcm16k)
    return bytes(table[((wide[i] + wide[i + 1]) // 2) & 0xFFFF] for i in range(0, len(wide) - 1, 2))
