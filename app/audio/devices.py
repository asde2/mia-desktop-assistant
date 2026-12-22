"""Pick a microphone that actually returns audio.

Many USB interfaces (the fifine here) expose an MME capture endpoint that
returns digital silence while WASAPI/WDM-KS work fine - Discord uses the latter,
which is why "the microphone works in Discord" and not in this app.

We probe the default input first, then the remaining candidates, and keep the
backend with the highest measured noise floor.
"""
from __future__ import annotations

import logging

import numpy as np
import sounddevice as sd

log = logging.getLogger("audio.devices")

TARGET_RATE = 16000
_PROBE_SECONDS = 0.35
# Комната не бывает громче: такой «шум» значит, что драйвер отдаёт мусор.
_MAX_SANE_LEVEL = 0.35
# Эти входы записывают звук компьютера, а не голос.
_NOT_A_MIC = ("стерео микшер", "stereo mix", "stereo input", "what u hear", "loopback",
              "лин. вход", "линейный вход", "line in", "line input")


def is_microphone(name: str) -> bool:
    low = str(name or "").lower()
    return not any(word in low for word in _NOT_A_MIC)


def _device_name(device: int) -> str:
    try:
        return str(sd.query_devices(device).get("name") or "")
    except Exception:
        return ""


def _hostapi_rank(host: str) -> int:
    host = host.lower()
    if "wasapi" in host:
        return 0
    if "wdm-ks" in host:
        return 1
    if "directsound" in host:
        return 2
    return 3


def _measure(device: int, rate: int, seconds: float = _PROBE_SECONDS) -> float:
    try:
        data = sd.rec(
            int(rate * seconds),
            samplerate=rate,
            channels=1,
            dtype="int16",  # float32 на части драйверов приходит мусором
            device=device,
            blocking=True,
        )
        flat = np.asarray(data).reshape(-1).astype(np.float32) / 32768.0
        if flat.size == 0:
            return 0.0
        level = float(np.sqrt(np.mean(flat * flat)))
        return level if np.isfinite(level) and level <= _MAX_SANE_LEVEL else 0.0
    except Exception:
        return 0.0


def candidate_rates(device: int) -> list[int]:
    try:
        info = sd.query_devices(device)
        default_rate = int(round(float(info.get("default_samplerate") or 48000)))
    except Exception:
        default_rate = 48000
    rates = [default_rate, 48000, 44100, 16000]
    seen: list[int] = []
    for rate in rates:
        if rate not in seen:
            seen.append(rate)
    return seen


def probe_device(device: int) -> tuple[float, int]:
    """Return (noise floor, working sample rate) for one device."""
    best = (0.0, 48000)
    for rate in candidate_rates(device):
        level = _measure(device, rate)
        if level > best[0]:
            best = (level, rate)
        if level > 5e-4:  # good enough, stop probing this device
            break
    return best


def pick_input(preferred: int | None = None) -> tuple[int | None, int, float]:
    """Choose (device, sample_rate, measured_floor). None = let PortAudio decide."""
    if preferred is not None and is_microphone(_device_name(preferred)):
        level, rate = probe_device(preferred)
        log.info("input device %s: floor %.5f @ %d Hz", preferred, level, rate)
        if level > 2e-4:
            return preferred, rate, level
        log.warning(
            "device %s looks silent (floor %.5f) - scanning for a working microphone",
            preferred,
            level,
        )

    hosts = {i: h["name"] for i, h in enumerate(sd.query_hostapis())}
    devices = sd.query_devices()

    default_in = sd.default.device[0]
    candidates: list[tuple[int, int, str]] = []
    if isinstance(default_in, int) and default_in >= 0 and is_microphone(_device_name(default_in)):
        level, rate = probe_device(default_in)
        if level > 2e-4:
            log.info("default microphone %s works (floor %.5f @ %d Hz)", default_in, level, rate)
            return default_in, rate, level
        log.info("default microphone %s is silent (floor %.5f)", default_in, level)

    for index, dev in enumerate(devices):
        if dev["max_input_channels"] < 1:
            continue
        name = dev["name"].lower()
        if not is_microphone(name):
            continue
        if not any(word in name for word in ("микрофон", "microphone", "mic", "input")):
            continue
        host = hosts.get(dev["hostapi"], "")
        candidates.append((index, _hostapi_rank(host), dev["name"]))

    candidates.sort(key=lambda c: c[1])
    best: tuple[int, int, float] | None = None
    for index, rank, name in candidates:
        level, rate = probe_device(index)
        if level <= 5e-5:
            continue
        log.info("candidate %s (%s): floor %.5f @ %d Hz", index, name, level, rate)
        if best is None or level > best[2]:
            best = (index, rate, level)
        # WASAPI is shared-mode and never fights other apps for the device, so a
        # clearly live WASAPI microphone wins immediately.
        if rank == 0 and level > 3e-3:
            break

    if best is None:
        log.warning("no microphone returned any signal; using system default")
        return None, 48000, 0.0
    return best


def resample(pcm: np.ndarray, src_rate: int, dst_rate: int = TARGET_RATE) -> np.ndarray:
    if src_rate == dst_rate or pcm.size == 0:
        return pcm.astype(np.float32)
    n = max(1, int(round(pcm.size * dst_rate / src_rate)))
    x_old = np.linspace(0.0, 1.0, pcm.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n, endpoint=False)
    return np.interp(x_new, x_old, pcm).astype(np.float32)
