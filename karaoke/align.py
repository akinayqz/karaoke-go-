"""Where the lyrics sit against the voice.

Lyrics are timed for one recording. A video of the same song may open with a
few seconds of its own, or be another take altogether. The separated vocal
track says which: the lines are slid along it to where singing and lines agree
best, and how well they agree there says whether these are the right lyrics.

Needs numpy, which is installed with the vocal separator; without it nothing is checked.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

RATE = 8000
HOP = 80  # 10 ms of sound per envelope value
TICK = HOP / RATE
COARSE = 5  # envelope values per 50 ms step of the first pass
REACH = 45.0  # how far the lyrics may be slid either way, in seconds
QUIET = 32768 * 10 ** (-46 / 20)  # below this the vocal track is only residue

AGREES = 0.3  # lines and singing plainly go together
HINTS = 0.2  # they go together faintly: enough only where nothing argues otherwise
CLEARLY = 0.05  # how much better a far-off place has to be before the lyrics are moved there
NEAR = 2.0  # seconds; a shift this small is taken from where the voice comes in
SLIP = 0.3  # seconds; the smallest shift worth making


def voice(path: Path):
    """The vocal track's loudness, 100 values a second; None when there is too little or too much singing to go by."""
    try:
        import numpy as np
    except ImportError:
        return None
    try:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
            capture_output=True, timeout=120,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    samples = np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16).astype(np.float32)
    frames = samples[: len(samples) // HOP * HOP].reshape(-1, HOP)
    if len(frames) < 30 / TICK:
        return None
    envelope = np.sqrt((frames ** 2).mean(axis=1))
    sung = (envelope > max(QUIET, 0.12 * np.percentile(envelope, 95))).mean()
    return envelope if 0.08 < sung < 0.92 else None


def fit(envelope, lines: list[list]) -> tuple[float, float, float]:
    """How far to move the lyrics (seconds, positive is later), how well they then agree with the
    voice (1 is perfectly), and how well they agree where they are."""
    import numpy as np

    # First pass, 50 ms steps: is someone singing, against is a line showing.
    steps = len(envelope) // COARSE
    loud = envelope[: steps * COARSE].reshape(-1, COARSE).mean(axis=1)
    singing = (loud > max(QUIET, 0.12 * np.percentile(loud, 95))).astype(np.float32)
    showing = np.zeros(steps, dtype=np.float32)
    step = TICK * COARSE
    for line in lines:
        showing[max(0, int(line[0] / step)): max(0, min(steps, int(line[1] / step)))] = 1
    singing -= singing.mean()
    showing -= showing.mean()
    scale = float(np.sqrt((singing ** 2).sum() * (showing ** 2).sum())) or 1.0
    span = min(int(REACH / step), steps - 1)

    def agreement(shift: int) -> float:
        if shift >= 0:
            return float(singing[shift:] @ showing[: steps - shift]) / scale
        return float(singing[: steps + shift] @ showing[-shift:]) / scale

    scores = [agreement(shift) for shift in range(-span, span + 1)]
    best = max(range(len(scores)), key=scores.__getitem__)
    moved, score, unmoved = (best - span) * step, scores[best], scores[span]

    # Second pass, 10 ms steps: a line that follows a pause should start exactly where the voice comes in.
    entries = [line[0] for index, line in enumerate(lines) if index == 0 or line[0] - lines[index - 1][1] >= 0.8]
    if len(entries) >= 4:
        level = np.concatenate(([0.0], np.cumsum(envelope / (np.percentile(envelope, 95) or 1.0))))
        window = int(0.25 / TICK)
        around = int(1.0 / TICK)
        centre = round(moved / TICK)

        def rise(shift: int) -> float:
            total = 0.0
            for entry in entries:
                at = round(entry / TICK) + shift
                if at - window >= 0 and at + window < len(level):
                    total += level[at + window] + level[at - window] - 2 * level[at]
            return total

        rises = [rise(centre + delta) for delta in range(-around, around + 1)]
        sharpest = max(range(len(rises)), key=rises.__getitem__)
        if rises[sharpest] > 0:
            moved = (centre + sharpest - around) * TICK
    return round(moved, 2), round(score, 3), round(unmoved, 3)


def place(moved: float, score: float, unmoved: float, sure: bool = True) -> float | None:
    """The shift to use, or None when these are not the lyrics of this recording.

    `sure` lyrics matched the video by title, singer and length, so faint agreement is enough to keep them.
    """
    if abs(moved) > NEAR and score - unmoved < CLEARLY:
        # No other place is clearly better than where they are.
        return 0.0 if unmoved >= AGREES or (sure and unmoved >= HINTS) else None
    if score >= AGREES or (score >= HINTS and abs(moved) <= 3.0):
        return moved if abs(moved) >= SLIP else 0.0
    return None


def choose(envelope, options: list[dict]) -> tuple[dict | None, float]:
    """Of several sets of lyrics, the one that sits best against the voice, and the shift it needs."""
    best = None
    for option in options:
        moved, score, unmoved = fit(envelope, option["lines"])
        shift = place(moved, score, unmoved, option.get("sure", True))
        if shift is None:
            continue
        # Word-timed lyrics are worth a little agreement: they fill in as they are sung.
        worth = (score if shift else unmoved) + (0.05 if any(len(line) > 3 for line in option["lines"]) else 0)
        if best is None or worth > best[0]:
            best = (worth, option, shift)
    return (best[1], best[2]) if best else (None, 0.0)
