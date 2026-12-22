"""Small voice effects for the mascot: anime pitch shift, gain and tremolo.

Edge TTS supports a native ``pitch`` parameter, but the offline engines (Piper,
SAPI) do not.  For them the voice is resampled to a higher pitch; it also gets a
little faster, which reads as "cute" rather than broken for short phrases.

Мия 3.6: ``pitch_shift`` умеет и понижать тон (отрицательные полутона —
обида, усталость, ночь), ``apply_gain`` меняет громкость относительно
нейтральной, ``tremolo`` добавляет лёгкую дрожь в голос обиженной Мии.
"""
from __future__ import annotations

import numpy as np


def _sinc_read(pcm: np.ndarray, count: int, step: float, taps: int = 32) -> np.ndarray:
    """Прочитать запись с шагом ``step`` без потери верхов.

    Линейная интерполяция то глушит, то пропускает высокие частоты, и при малом
    сдвиге тона это слышно как «сгибание листа».
    """
    half = taps // 2
    cutoff = min(1.0, 1.0 / step) * 0.97
    offsets = np.arange(-half + 1, half + 1)
    padded = np.concatenate((np.zeros(half, np.float32), pcm, np.zeros(half + 1, np.float32)))
    out = np.empty(count, dtype=np.float32)
    for start in range(0, count, 32768):
        position = np.arange(start, min(count, start + 32768)) * step
        base = position.astype(np.int64)
        distance = offsets[None, :] - (position - base)[:, None]
        kernel = cutoff * np.sinc(cutoff * distance)
        kernel *= 0.5 + 0.5 * np.cos(np.pi * np.clip(distance / half, -1.0, 1.0))
        kernel /= kernel.sum(axis=1, keepdims=True)
        samples = padded[np.minimum(base[:, None] + offsets[None, :] + half, padded.size - 1)]
        out[start : start + base.size] = np.einsum("ij,ij->i", samples, kernel)
    return out


def pitch_shift(pcm: np.ndarray, semitones: float) -> np.ndarray:
    """Shift pitch by ``semitones`` by resampling (also changes duration).

    Positive values raise pitch and shorten audio; negative values lower pitch
    and lengthen it.  Zero shift/empty audio returns the input unchanged.
    """
    pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if pcm.size == 0 or not semitones:
        return pcm
    factor = 2.0 ** (float(semitones) / 12.0)
    if not np.isfinite(factor) or factor <= 0.0 or factor == 1.0:
        return pcm
    n = max(1, int(round(pcm.size / factor)))
    return _sinc_read(pcm, n, pcm.size / n)


def pitch_up(pcm: np.ndarray, semitones: float) -> np.ndarray:
    """Raise the pitch by ``semitones`` (chipmunk style, slightly faster).

    Returns the input unchanged for zero shift or empty audio.
    """
    pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if pcm.size == 0 or not semitones:
        return pcm
    factor = 2.0 ** (float(semitones) / 12.0)
    if factor <= 1.0:
        return pcm
    return pitch_shift(pcm, semitones)


def time_stretch(pcm: np.ndarray, pace: float, sr: int = 24000) -> np.ndarray:
    """Изменить темп без изменения высоты (WSOLA); ``pace`` > 1 — быстрее."""
    pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
    pace = float(pace)
    if not np.isfinite(pace) or pace <= 0.0 or abs(pace - 1.0) < 0.01:
        return pcm
    pace = max(0.5, min(2.0, pace))
    hop = int(sr * 0.012)
    frame = hop * 2
    search = int(sr * 0.007)
    if pcm.size < frame * 3:
        return pcm
    window = np.hanning(frame + 1)[:-1].astype(np.float32)
    src = np.concatenate((np.zeros(search, np.float32), pcm, np.zeros(frame * 2 + search, np.float32)))
    count = max(1, int(pcm.size / (hop * pace)))
    out = np.zeros(count * hop + frame, dtype=np.float32)
    norm = np.zeros_like(out)
    position = search
    for i in range(count):
        if i:
            target = src[position + hop : position + hop + frame]
            centre = search + int(round(i * hop * pace))
            region = src[centre - search : centre + search + frame]
            if target.size < frame or region.size < frame + 2 * search:
                break
            corr = np.correlate(region, target, "valid")
            power = np.cumsum(np.concatenate(([0.0], region.astype(np.float64) ** 2)))
            energy = power[frame:] - power[:-frame]
            position = centre - search + int(np.argmax(corr / np.sqrt(energy + 1e-6)))
        start = i * hop
        out[start : start + frame] += src[position : position + frame] * window
        norm[start : start + frame] += window
    return (out / np.maximum(norm, 0.05))[: int(round(pcm.size / pace))].astype(np.float32)


def fade_edges(pcm: np.ndarray, ms: float = 6.0, sr: int = 24000) -> np.ndarray:
    """Мягкие края, чтобы на стыке с паузой не было щелчка."""
    pcm = np.array(pcm, dtype=np.float32).reshape(-1)
    n = min(int(sr * ms / 1000.0), pcm.size // 2)
    if n > 0:
        ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
        pcm[:n] *= ramp
        pcm[-n:] *= ramp[::-1]
    return pcm


def apply_gain(pcm: np.ndarray, gain: float) -> np.ndarray:
    """Relative volume change; ``1.0`` leaves audio untouched."""
    pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if pcm.size == 0:
        return pcm
    gain = float(gain)
    if not np.isfinite(gain) or gain <= 0.0:
        gain = 1.0
    if gain == 1.0:
        return pcm
    return (pcm * gain).astype(np.float32)


def tremolo(
    pcm: np.ndarray, rate_hz: float = 4.6, depth: float = 0.06, sr: int = 24000
) -> np.ndarray:
    """Лёгкая амплитудная дрожь: ``1 - depth/2 + depth/2 * sin(2πft)``.

    Модуляция не опускается ниже ``1 - depth`` и не превышает 1.0, поэтому
    не клиппирует и звучит как дрогнувший от обиды голос, а не как вибрато
    робота.  При ``depth <= 0``/пустом входе возвращает аудио без изменений.
    """
    pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if pcm.size == 0:
        return pcm
    try:
        rate = float(rate_hz)
        d = max(0.0, min(0.5, float(depth)))
    except (TypeError, ValueError):
        return pcm
    if d <= 0.0 or not np.isfinite(rate) or rate <= 0.0 or sr <= 0:
        return pcm
    t = np.arange(pcm.size, dtype=np.float64) / float(sr)
    envelope = 1.0 - d / 2.0 + (d / 2.0) * np.sin(2.0 * np.pi * rate * t)
    return (pcm * envelope.astype(np.float32)).astype(np.float32)


def soft_limit(pcm: np.ndarray, peak: float = 0.85) -> np.ndarray:
    """Keep the voice gentle and avoid clipping when the pitch shift overshoots."""
    pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if pcm.size == 0:
        return pcm
    maximum = float(np.max(np.abs(pcm)))
    if maximum > peak:
        pcm = pcm * (peak / maximum)
    return pcm
