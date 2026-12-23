"""Agent Studio timeline (stages A1 and A2): one clip's edits as a versioned document of typed operations. No AI.

The timeline is the shared editing state that agents (and the owner) change. They change it only through the
operations below; every batch is checked before anything is applied, a refused operation is reported with its
reason and nothing in that batch is applied, and every applied batch is a revision that can be undone and redone.

The renderer never reads the agents: `to_layer` turns the timeline into the clip's existing edit layer and
segments, so a timeline renders through exactly the same cut, music, framing, caption, render and quality-check
code as a clip made today. The source video is never written to.

Pieces play in track order, which need not be the video's order, and the same footage may play twice (a teaser).
A piece can have its own camera, and its own transition from the piece before it; otherwise the track's apply.

Limits (lifted in later stages, see docs/AGENT_STUDIO_ARCHITECTURE.md):
- one video track; push-in is for the whole clip, not one piece;
- no text, effect, colour or keyframe operations yet.
There is no operation that changes a caption word: captions show what was heard.
"""

from __future__ import annotations

import copy
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from . import clip_edits as ed

VERSION = 1
MIN_PIECE = 0.3  # seconds: a shorter piece is a flash, not a shot
JOIN = 0.005  # pieces this close together play as one range


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- the document ---------------------------------------------------------------------------------------------

class Piece(Strict):
    id: str = Field(min_length=1, max_length=20)
    src_in: float = Field(ge=0)
    src_out: float = Field(gt=0)
    camera: ed.Camera | None = None  # None: the track's camera
    transition_in: str | None = None  # how this piece starts after the one before it; None: the track's transition

    @field_validator("transition_in")
    @classmethod
    def _known(cls, v: str | None) -> str | None:
        if v is not None and v not in ed.TRANSITIONS:
            raise ValueError(f"The transition must be one of: {', '.join(ed.TRANSITIONS)}")
        return v


class VideoTrack(Strict):
    id: Literal["v1"] = "v1"
    kind: Literal["video"] = "video"
    items: list[Piece] = Field(default_factory=list)
    camera: ed.Camera | None = None  # the whole clip, as in the manual editor
    transition: str = "cut"

    @field_validator("transition")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in ed.TRANSITIONS:
            raise ValueError(f"The transition must be one of: {', '.join(ed.TRANSITIONS)}")
        return v


class Timeline(Strict):
    version: int = VERSION
    format: dict[str, int] = Field(default_factory=lambda: {"w": 1080, "h": 1920})
    video: VideoTrack = Field(default_factory=VideoTrack)
    caption_style: dict[str, Any] | None = None  # None: the project's style
    music_gap_db: int | None = Field(default=None, ge=6, le=30)  # None: the project's level
    next_id: int = 1

    @field_validator("caption_style")
    @classmethod
    def _a_real_style(cls, v):
        from .captions import CaptionStyle

        return None if v is None else CaptionStyle(**v).model_dump()

    @field_validator("format")
    @classmethod
    def _shorts_only(cls, v):
        if v != {"w": 1080, "h": 1920}:
            raise ValueError("Agent Studio makes YouTube Shorts only: 1080x1920")
        return v


# ---- operations -----------------------------------------------------------------------------------------------

class AddClip(Strict):
    op: Literal["ADD_CLIP"]
    src_in: float = Field(ge=0)
    src_out: float = Field(gt=0)
    at: int | None = Field(default=None, ge=0)  # position on the track; None: at the end


class TrimClip(Strict):
    op: Literal["TRIM_CLIP"]
    id: str
    src_in: float | None = Field(default=None, ge=0)
    src_out: float | None = Field(default=None, gt=0)


class SplitClip(Strict):
    op: Literal["SPLIT_CLIP"]
    id: str
    at: float = Field(gt=0)  # source seconds


class RemoveClip(Strict):
    op: Literal["REMOVE_CLIP"]
    id: str


class MoveClip(Strict):
    op: Literal["MOVE_CLIP"]
    id: str
    to: int = Field(ge=0)  # new position on the track


class SetCamera(Strict):
    op: Literal["SET_CAMERA"]
    camera: ed.Camera | None  # None: the planned camera (or, for one piece, the track's)
    id: str | None = None  # one piece; None: the whole clip


class SetTransition(Strict):
    op: Literal["SET_TRANSITION"]
    kind: str | None  # None (one piece only): the track's transition
    id: str | None = None  # the join before this piece; None: every join without its own


class SetCaptionStyle(Strict):
    op: Literal["SET_CAPTION_STYLE"]
    style: dict[str, Any] | None  # None: the project's style


class SetMusicLevel(Strict):
    op: Literal["SET_MUSIC_LEVEL"]
    gap_db: int | None = Field(default=None, ge=6, le=30)


Op = Annotated[Union[AddClip, TrimClip, SplitClip, RemoveClip, MoveClip, SetCamera, SetTransition,
                     SetCaptionStyle, SetMusicLevel], Field(discriminator="op")]
OP_NAMES = ("ADD_CLIP", "TRIM_CLIP", "SPLIT_CLIP", "REMOVE_CLIP", "MOVE_CLIP", "SET_CAMERA", "SET_TRANSITION",
            "SET_CAPTION_STYLE", "SET_MUSIC_LEVEL")
_OP = TypeAdapter(Op)


class Refused(Exception):
    """An operation that cannot be applied; the message says why, in the owner's words."""


def _first_error(e: ValidationError) -> str:
    err = e.errors()[0]
    where = ".".join(str(x) for x in err.get("loc", ()) if not isinstance(x, int))
    msg = str(err.get("msg", "invalid")).removeprefix("Value error, ")
    if err.get("type") == "extra_forbidden":
        return f"“{where.split('.')[-1]}” is not part of this operation"
    if err.get("type") == "union_tag_invalid":
        return f"Unknown operation; the known ones are {', '.join(OP_NAMES)}"
    return f"{where}: {msg}" if where else msg


def parse_op(raw: Any) -> Op:
    if not isinstance(raw, dict):
        raise Refused("An operation must be an object with an “op” field")
    if "op" not in raw:
        raise Refused("An operation needs an “op” field")
    try:
        return _OP.validate_python(raw)
    except ValidationError as e:
        raise Refused(_first_error(e)) from None


# ---- applying -------------------------------------------------------------------------------------------------

def _piece(tl: Timeline, piece_id: str) -> tuple[int, Piece]:
    for i, p in enumerate(tl.video.items):
        if p.id == piece_id:
            return i, p
    raise Refused(f"There is no piece “{piece_id}” on the video track")


def _new_id(tl: Timeline) -> str:
    pid = f"p{tl.next_id}"
    tl.next_id += 1
    return pid


def _check_piece(p: Piece, total: float | None) -> None:
    if p.src_out <= p.src_in:
        raise Refused(f"Piece {p.id} ends before it starts")
    if p.src_out - p.src_in < MIN_PIECE:
        raise Refused(f"Piece {p.id} would be shorter than {MIN_PIECE} s")
    if total and p.src_out > total + 0.05:
        raise Refused(f"Piece {p.id} goes past the end of the video ({total:.1f} s)")


def apply_op(tl: Timeline, op: Op, total: float | None) -> None:
    """Change `tl` in place, or raise Refused (the caller works on a copy)."""
    v = tl.video
    if isinstance(op, AddClip):
        p = Piece(id=_new_id(tl), src_in=round(op.src_in, 3), src_out=round(op.src_out, 3))
        _check_piece(p, total)
        if op.at is not None and op.at > len(v.items):
            raise Refused(f"Position {op.at} is past the end of the track ({len(v.items)} pieces)")
        v.items.insert(len(v.items) if op.at is None else op.at, p)
    elif isinstance(op, TrimClip):
        if op.src_in is None and op.src_out is None:
            raise Refused("TRIM_CLIP needs a new src_in, a new src_out, or both")
        _i, p = _piece(tl, op.id)
        if op.src_in is not None:
            p.src_in = round(op.src_in, 3)
        if op.src_out is not None:
            p.src_out = round(op.src_out, 3)
        _check_piece(p, total)
    elif isinstance(op, SplitClip):
        i, p = _piece(tl, op.id)
        if not p.src_in + MIN_PIECE <= op.at <= p.src_out - MIN_PIECE:
            raise Refused(f"The split at {op.at:.2f} s must be inside piece {p.id}, at least {MIN_PIECE} s from its ends")
        tail = Piece(id=_new_id(tl), src_in=round(op.at, 3), src_out=p.src_out, camera=p.camera)
        p.src_out = round(op.at, 3)
        v.items.insert(i + 1, tail)
    elif isinstance(op, RemoveClip):
        i, _p = _piece(tl, op.id)
        del v.items[i]
    elif isinstance(op, MoveClip):
        i, p = _piece(tl, op.id)
        if op.to >= len(v.items):
            raise Refused(f"Position {op.to} is past the end of the track ({len(v.items)} pieces)")
        del v.items[i]
        v.items.insert(op.to, p)
    elif isinstance(op, SetCamera):
        if op.id is None:
            v.camera = op.camera
        else:
            _i, p = _piece(tl, op.id)
            if op.camera is not None and op.camera.push_in is not None:
                raise Refused("The push-in is for the whole clip: set it with SET_CAMERA without an id")
            p.camera = op.camera
    elif isinstance(op, SetTransition):
        if op.kind is not None and op.kind not in ed.TRANSITIONS:
            raise Refused(f"The transition must be one of: {', '.join(ed.TRANSITIONS)}")
        if op.id is None:
            if op.kind is None:
                raise Refused("Say which transition: " + ", ".join(ed.TRANSITIONS))
            v.transition = op.kind
        else:
            i, p = _piece(tl, op.id)
            if i == 0 and op.kind is not None:
                raise Refused(f"Piece {p.id} opens the clip, so there is no join before it")
            p.transition_in = op.kind
    elif isinstance(op, SetCaptionStyle):
        from .captions import CaptionStyle

        try:
            tl.caption_style = None if op.style is None else CaptionStyle(**op.style).model_dump()
        except (ValidationError, TypeError) as e:
            raise Refused("That caption style cannot be used: "
                          + (_first_error(e) if isinstance(e, ValidationError) else str(e))) from None
    elif isinstance(op, SetMusicLevel):
        tl.music_gap_db = op.gap_db


def _ranges(tl: Timeline) -> list[dict]:
    """What the renderer plays, in order: source range, its own camera (or None), and the transition into it.

    Pieces that play straight on from the one before (touching, same camera, no transition of their own) are one
    range, so splitting a piece changes nothing until a piece is changed."""
    out: list[dict] = []
    for n, p in enumerate(tl.video.items):
        prev = out[-1] if out else None
        if prev is not None and abs(p.src_in - prev["b"]) <= JOIN and p.camera == prev["camera"] and p.transition_in is None:
            prev["b"] = p.src_out
            continue
        out.append({"a": p.src_in, "b": p.src_out, "camera": p.camera,
                    "join": (p.transition_in or tl.video.transition) if n else None})
    return out


def segments(tl: Timeline) -> list[list[float]]:
    """The source ranges the renderer plays, in order."""
    return [[round(r["a"], 3), round(r["b"], 3)] for r in _ranges(tl)]


def edge_problems(tl: Timeline, words: list[dict]) -> list[str]:
    """Pieces that start or end inside a spoken word (the Smart Duration rule). The owner may cut anyway."""
    problems = []
    segs = segments(tl)
    for n, (a, b) in enumerate(segs):
        edges = []  # where the sound plays straight on into the next piece, no word is cut
        if n == 0 or abs(segs[n - 1][1] - a) > JOIN:
            edges.append((a, "starts"))
        if n == len(segs) - 1 or abs(segs[n + 1][0] - b) > JOIN:
            edges.append((b, "ends"))
        for w in words:
            s, e = float(w["s"]), float(w["e"])
            for edge, name in edges:
                if s + ed.EDGE < edge < e - ed.EDGE:
                    problems.append(f"A piece {name} inside the word “{w['w']}” ({s:.2f}–{e:.2f} s).")
    return problems


def apply_batch(doc: dict | Timeline, raw_ops: list, total: float | None,
                words: list[dict] | None = None) -> dict:
    """Check a batch of operations against a copy of the timeline.

    Returns {"ok", "timeline" (the new document, if ok), "refused" [{index, op, reason}], "problems" (soft)}.
    One refused operation refuses the batch: nothing in it is applied."""
    tl = doc.model_copy(deep=True) if isinstance(doc, Timeline) else Timeline(**copy.deepcopy(doc))
    refused: list[dict] = []
    if not isinstance(raw_ops, list) or not raw_ops:
        return {"ok": False, "timeline": None, "problems": [],
                "refused": [{"index": None, "op": None, "reason": "Send at least one operation"}]}
    for n, raw in enumerate(raw_ops):
        name = raw.get("op") if isinstance(raw, dict) else None
        try:
            apply_op(tl, parse_op(raw), total)
        except Refused as e:
            refused.append({"index": n, "op": name, "reason": str(e)})
    if not refused:
        length = ed.length(segments(tl))
        if not tl.video.items:
            refused.append({"index": None, "op": None, "reason": "The video track would be empty"})
        elif length < ed.MIN_SECONDS:
            refused.append({"index": None, "op": None, "reason": f"A Short must be at least {ed.MIN_SECONDS:.0f} s (this would be {length:.1f} s)"})
        elif length > ed.MAX_SECONDS:
            refused.append({"index": None, "op": None, "reason": f"A Short can be at most {ed.MAX_SECONDS:.0f} s (this would be {length:.1f} s)"})
    if refused:
        return {"ok": False, "timeline": None, "refused": refused, "problems": []}
    return {"ok": True, "timeline": tl.model_dump(), "refused": [],
            "problems": edge_problems(tl, words or []), "duration": ed.length(segments(tl))}


# ---- to and from the clip ---------------------------------------------------------------------------------------

def from_clip(clip_segments: list, edits: dict | None) -> Timeline:
    """The timeline of a clip as it is now: its kept ranges and the manual editor's settings."""
    layer, _bad = ed.parse(edits)
    tl = Timeline()
    for a, b in clip_segments or []:
        tl.video.items.append(Piece(id=_new_id(tl), src_in=round(float(a), 3), src_out=round(float(b), 3)))
    if layer is not None:
        tl.video.camera, tl.video.transition = layer.camera, layer.transition
        tl.caption_style, tl.music_gap_db = layer.caption_style, layer.music_gap_db
        n = len(tl.video.items)
        if layer.range_cameras and len(layer.range_cameras) == n:
            for p, cam in zip(tl.video.items, layer.range_cameras):
                p.camera = cam
        if layer.joins and len(layer.joins) == n - 1:
            for p, kind in zip(tl.video.items[1:], layer.joins):
                p.transition_in = None if kind == layer.transition else kind
    return tl


def to_layer(doc: dict | Timeline, edits: dict | None, ai: dict) -> tuple[dict, list[list[float]]]:
    """(the clip's edit layer, its segments) for this timeline. The owner's caption word fixes are kept."""
    tl = doc if isinstance(doc, Timeline) else Timeline(**doc)
    ranges = _ranges(tl)
    segs = [[round(r["a"], 3), round(r["b"], 3)] for r in ranges]
    joins = [r["join"] for r in ranges[1:]]
    cameras = [r["camera"] for r in ranges]
    old, _bad = ed.parse(edits)
    layer = ed.EditLayer(start=min(a for a, _ in segs), end=max(b for _, b in segs), words=old.words if old else {},
                         cut_anyway=old.cut_anyway if old else [], ai=ai,
                         caption_style=tl.caption_style, music_gap_db=tl.music_gap_db,
                         camera=tl.video.camera, transition=tl.video.transition,
                         joins=joins if any(j != tl.video.transition for j in joins) else None,
                         range_cameras=cameras if any(c is not None for c in cameras) else None)
    return {**layer.model_dump(), "timeline": True}, segs


# ---- history (undo / redo) --------------------------------------------------------------------------------------

def state(stored: dict | None) -> dict:
    """The clip's stored timeline state: {"doc", "history": [revision ids], "pos"}."""
    if not isinstance(stored, dict) or not isinstance(stored.get("history"), list):
        return {"doc": None, "history": [], "pos": -1}
    return {"doc": stored.get("doc"), "history": [int(x) for x in stored["history"]], "pos": int(stored.get("pos", -1))}


def pushed(stored: dict | None, doc: dict, revision_id: int) -> dict:
    """The state after applying a batch: later history (what was undone) is dropped, as in any editor."""
    st = state(stored)
    history = st["history"][: st["pos"] + 1] + [revision_id]
    return {"doc": doc, "history": history, "pos": len(history) - 1}


def can_undo(stored: dict | None) -> bool:
    return state(stored)["pos"] > 0


def can_redo(stored: dict | None) -> bool:
    st = state(stored)
    return st["pos"] < len(st["history"]) - 1
