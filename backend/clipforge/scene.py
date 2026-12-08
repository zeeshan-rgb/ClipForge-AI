"""Scene understanding (11.2), from local signals only: no AI is asked.

- People: faces in each sampled frame (the framing scan, YuNet), followed from sample to sample as tracks, and
  how many people are on screen over time.
- Transitions: hard cuts, fades to and from black, and sudden camera moves (`analysis/video_signals.py`).

Everything here is "seen in sampled frames": a face that turns away, or something that happens between two
samples, is missed. Every event carries its source and a confidence. Nothing here claims to understand what the
video is about.
"""

from __future__ import annotations

import math
from typing import Any

from .framing import Box, Sample

MATCH = 0.9  # a face is the same person if it is within this many face widths of where the track was heading
SIZE_RATIO = 1.8  # ... and no more than this many times bigger or smaller
GAP = 2  # samples a track may miss (a blink of the detector) before it ends
MIN_SAMPLES = 2  # a track seen once is not reported


def _predict(track: dict, ahead: int) -> Box:
    """Where the track's face should be `ahead` samples after its last one: moving as it last moved."""
    last = track["boxes"][-1]
    if len(track["boxes"]) < 2:
        return last
    prev = track["boxes"][-2]
    steps = max(1, track["idx"][-1] - track["idx"][-2])
    vx, vy = (last.x - prev.x) / steps, (last.y - prev.y) / steps
    return Box(last.x + vx * ahead, last.y + vy * ahead, last.w, last.h)


def _cost(track: dict, face: Box, ahead: int) -> float | None:
    """How far a face is from where the track was heading, in face widths; None if it cannot be the same person."""
    guess = _predict(track, ahead)
    if max(face.w, guess.w) / max(1e-6, min(face.w, guess.w)) > SIZE_RATIO:
        return None
    dist = math.hypot(face.cx - guess.cx, face.cy - guess.cy) / max(guess.w, face.w, 1e-6)
    return dist if dist <= MATCH * ahead else None


def track_faces(samples: list[Sample]) -> list[dict[str, Any]]:
    """Follow faces across samples. Each face goes to the track whose predicted position it is closest to, the
    closest pairs first, so two faces that cross keep their own tracks while they move steadily."""
    tracks: list[dict] = []
    for i, sample in enumerate(samples):
        live = [t for t in tracks if i - t["idx"][-1] <= GAP + 1]
        pairs = []
        for ti, t in enumerate(live):
            for fi, face in enumerate(sample.faces):
                c = _cost(t, face, i - t["idx"][-1])
                if c is not None:
                    pairs.append((c, ti, fi))
        used_t: set[int] = set()
        used_f: set[int] = set()
        for _c, ti, fi in sorted(pairs):
            if ti in used_t or fi in used_f:
                continue
            used_t.add(ti)
            used_f.add(fi)
            live[ti]["idx"].append(i)
            live[ti]["boxes"].append(sample.faces[fi])
            live[ti]["t"].append(sample.t)
        for fi, face in enumerate(sample.faces):
            if fi not in used_f:
                tracks.append({"idx": [i], "boxes": [face], "t": [sample.t]})
    out = []
    for t in tracks:
        if len(t["idx"]) < MIN_SAMPLES:
            continue
        n = len(t["boxes"])
        mean = Box(sum(b.x for b in t["boxes"]) / n, sum(b.y for b in t["boxes"]) / n,
                   sum(b.w for b in t["boxes"]) / n, sum(b.h for b in t["boxes"]) / n)
        out.append({"start": round(t["t"][0], 2), "end": round(t["t"][-1], 2), "samples": n,
                    "box": mean.to_list(), "path": [[round(tt, 2), *b.to_list()] for tt, b in zip(t["t"], t["boxes"])]})
    out.sort(key=lambda t: (t["start"], t["box"][0]))
    for n, t in enumerate(out, 1):
        t["id"] = n
    return out


def people_over_time(samples: list[Sample]) -> list[dict[str, Any]]:
    """How many faces are on screen, as stretches of the same count. A one-sample change is smoothed away
    (the middle of three samples), since a missed detection is likelier than someone popping in for a moment."""
    counts = [len(s.faces) for s in samples]
    smooth = [sorted(counts[max(0, i - 1):i + 2])[len(counts[max(0, i - 1):i + 2]) // 2] for i in range(len(counts))]
    out: list[dict[str, Any]] = []
    for s, c in zip(samples, smooth):
        if out and out[-1]["people"] == c:
            out[-1]["end"] = round(s.t, 2)
        else:
            out.append({"start": round(s.t, 2), "end": round(s.t, 2), "people": c})
    return out


def clip_scene(samples: list[Sample]) -> dict[str, Any]:
    """A clip's people: tracks and counts from its face scan."""
    tracks = track_faces(samples)
    counts = [len(s.faces) for s in samples]
    people = people_over_time(samples)
    typical = max(set(counts), key=counts.count) if counts else 0
    return {"tracks": tracks, "people": people, "most_people": max(counts, default=0), "usual_people": typical,
            "samples": len(samples), "source": "measured", "seen_in": "sampled frames"}


def in_range(events: list[dict], start: float, end: float) -> list[dict]:
    return [e for e in events if e["end"] >= start and e["start"] <= end]


def transitions(signals: dict) -> dict[str, Any]:
    """The video's cuts, fades and camera moves, as stored by the video-signals stage."""
    cuts = [{"kind": "cut", "start": c, "end": c, "source": "measured", "confidence": None} for c in signals.get("cuts") or []]
    measured = "fades" in signals
    return {
        "measured": measured,
        "note": None if measured else "Fades and camera moves were not measured for this video (analysed before they "
                                      "were added). “Run analysis again” on the project page measures them; it also "
                                      "asks the AI to pick moments again.",
        "cuts": cuts, "fades": list(signals.get("fades") or []), "camera_moves": list(signals.get("camera_moves") or []),
    }
