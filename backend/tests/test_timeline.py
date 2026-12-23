"""Agent Studio timeline (A1): every operation, every refusal, undo and redo, and the gate: a hand-written
timeline renders frame for frame the same as the same clip made by the manual editor today."""

from __future__ import annotations

import subprocess

import pytest

from clipforge import timeline as tlm
from clipforge.models import Clip, ClipRevision, TranscriptSegment

from .test_clip_edits import W, _done, _video
from .test_qc_export import client, wait_ready  # noqa: F401  (fixture)


def _tl(*ranges) -> tlm.Timeline:
    return tlm.from_clip([list(r) for r in ranges], None)


def _ok(tl, ops, total=60.0, words=None):
    r = tlm.apply_batch(tl, ops, total, words)
    assert r["ok"], r["refused"]
    return tlm.Timeline(**r["timeline"]), r


def _refused(tl, ops, total=60.0) -> str:
    r = tlm.apply_batch(tl, ops, total)
    assert not r["ok"] and r["timeline"] is None
    return " | ".join(x["reason"] for x in r["refused"])


# ---- operations ---------------------------------------------------------------------------------------------

def test_from_clip_and_back_keeps_the_cut_and_the_editor_settings():
    edits = {"start": 1.0, "end": 9.0, "words": {"4.300": "CHAT!"}, "transition": "dip",
             "camera": {"x": 0.1, "y": 0.0, "zoom": 1.4, "push_in": False}, "music_gap_db": 12}
    tl = tlm.from_clip([[1.0, 4.0], [6.0, 9.0]], edits)
    assert [(p.src_in, p.src_out) for p in tl.video.items] == [(1.0, 4.0), (6.0, 9.0)]
    assert tl.video.transition == "dip" and tl.video.camera.zoom == 1.4 and tl.music_gap_db == 12
    layer, segs = tlm.to_layer(tl, edits, {"segments": [[1.0, 9.0]]})
    assert segs == [[1.0, 4.0], [6.0, 9.0]] and layer["timeline"] is True
    assert layer["words"] == {"4.300": "CHAT!"}, "the owner's caption word fixes are kept"
    assert layer["transition"] == "dip" and layer["camera"]["zoom"] == 1.4 and layer["music_gap_db"] == 12


def test_add_trim_split_remove():
    tl, _ = _ok(_tl((10.0, 20.0)), [{"op": "ADD_CLIP", "src_in": 30.0, "src_out": 34.0}])
    assert tlm.segments(tl) == [[10.0, 20.0], [30.0, 34.0]]
    tl, _ = _ok(tl, [{"op": "TRIM_CLIP", "id": "p2", "src_out": 33.0}, {"op": "TRIM_CLIP", "id": "p1", "src_in": 12.0}])
    assert tlm.segments(tl) == [[12.0, 20.0], [30.0, 33.0]]
    tl, _ = _ok(tl, [{"op": "SPLIT_CLIP", "id": "p1", "at": 15.0}])
    assert [p.id for p in tl.video.items] == ["p1", "p3", "p2"]
    assert tlm.segments(tl) == [[12.0, 20.0], [30.0, 33.0]], "a split alone plays the same: touching pieces join"
    tl, _ = _ok(tl, [{"op": "REMOVE_CLIP", "id": "p1"}])
    assert tlm.segments(tl) == [[15.0, 20.0], [30.0, 33.0]]


def test_settings_operations():
    tl, _ = _ok(_tl((0.0, 10.0)), [
        {"op": "SET_TRANSITION", "kind": "crossfade"},
        {"op": "SET_CAMERA", "camera": {"x": -0.2, "y": 0.1, "zoom": 2.0, "push_in": True}},
        {"op": "SET_MUSIC_LEVEL", "gap_db": 20},
        {"op": "SET_CAPTION_STYLE", "style": {"preset": "bold"}}])
    assert tl.video.transition == "crossfade" and tl.video.camera.zoom == 2.0 and tl.music_gap_db == 20
    assert tl.caption_style["preset"] == "bold"
    tl, _ = _ok(tl, [{"op": "SET_CAMERA", "camera": None}, {"op": "SET_CAPTION_STYLE", "style": None},
                     {"op": "SET_MUSIC_LEVEL", "gap_db": None}])
    assert tl.video.camera is None and tl.caption_style is None and tl.music_gap_db is None


# ---- refusals -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ops, reason", [
    ([{"op": "BLUR_EVERYTHING"}], "Unknown operation"),
    (["cut"], "must be an object"),
    ([{"src_in": 1}], "needs an “op”"),
    ([{"op": "ADD_CLIP", "src_in": 30, "src_out": 34, "words": ["hi"]}], "not part of this operation"),
    ([{"op": "TRIM_CLIP", "id": "p9", "src_out": 5}], "no piece “p9”"),
    ([{"op": "TRIM_CLIP", "id": "p1"}], "needs a new src_in"),
    ([{"op": "TRIM_CLIP", "id": "p1", "src_in": 15, "src_out": 12}], "ends before it starts"),
    ([{"op": "ADD_CLIP", "src_in": 30, "src_out": 30.1}], "shorter than"),
    ([{"op": "ADD_CLIP", "src_in": 55, "src_out": 70}], "past the end of the video"),
    ([{"op": "ADD_CLIP", "src_in": 15, "src_out": 25}], "overlap"),
    ([{"op": "SPLIT_CLIP", "id": "p1", "at": 10.1}], "must be inside piece"),
    ([{"op": "ADD_CLIP", "src_in": 30, "src_out": 34}, {"op": "MOVE_CLIP", "id": "p2", "to": 0}], "later stage (A2)"),
    ([{"op": "MOVE_CLIP", "id": "p1", "to": 5}], "past the end of the track"),
    ([{"op": "SET_TRANSITION", "kind": "spin"}], "cut, crossfade, dip"),
    ([{"op": "SET_CAMERA", "camera": {"zoom": 9}}], "zoom"),
    ([{"op": "SET_CAPTION_STYLE", "style": {"preset": "nope"}}], "caption style cannot be used"),
    ([{"op": "SET_MUSIC_LEVEL", "gap_db": 99}], "gap_db"),
    ([{"op": "REMOVE_CLIP", "id": "p1"}], "would be empty"),
    ([{"op": "TRIM_CLIP", "id": "p1", "src_out": 11.5}], "at least 3 s"),
    ([{"op": "ADD_CLIP", "src_in": 20, "src_out": 200}], "at most 180 s"),
    ([], "at least one operation"),
])
def test_refusals(ops, reason):
    assert reason in _refused(_tl((10.0, 20.0)), ops, total=300.0 if "180" in reason else 60.0)


def test_one_refused_operation_refuses_the_whole_batch():
    tl = _tl((10.0, 20.0))
    r = tlm.apply_batch(tl, [{"op": "SET_TRANSITION", "kind": "dip"}, {"op": "SET_TRANSITION", "kind": "spin"}], 60.0)
    assert not r["ok"] and [x["index"] for x in r["refused"]] == [1]
    assert tl.video.transition == "cut", "the timeline it was given is never changed"


def test_there_is_no_way_to_change_a_caption_word():
    assert not any("WORD" in n or "CAPTION_TEXT" in n for n in tlm.OP_NAMES)
    assert "Unknown operation" in _refused(_tl((10.0, 20.0)), [{"op": "FIX_WORD", "t": 12.0, "text": "x"}])


def test_only_shorts():
    with pytest.raises(ValueError, match="1080x1920"):
        tlm.Timeline(format={"w": 1920, "h": 1080})


def test_a_piece_edge_inside_a_word_is_a_soft_problem():
    words = [{"s": 4.3, "e": 4.7, "w": "chat"}]
    _tl2, r = _ok(_tl((1.0, 9.0)), [{"op": "TRIM_CLIP", "id": "p1", "src_in": 4.5}], words=words)
    assert r["problems"] and "chat" in r["problems"][0]


def test_history_drops_what_was_undone_when_a_new_batch_is_applied():
    st = tlm.pushed(None, {"a": 1}, 10)
    st = tlm.pushed(st, {"a": 2}, 11)
    st = tlm.pushed(st, {"a": 3}, 12)
    assert tlm.can_undo(st) and not tlm.can_redo(st)
    st = {**st, "pos": 0}
    assert tlm.can_redo(st) and not tlm.can_undo(st)
    st = tlm.pushed(st, {"a": 4}, 13)
    assert st["history"] == [10, 13] and st["pos"] == 1


# ---- through the app, and the gate -------------------------------------------------------------------------

def _frames(settings, path) -> list[str]:
    out = subprocess.run([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path),
                          "-f", "framemd5", "-"], capture_output=True, text=True, check=True).stdout
    return [ln.split(",")[-1].strip() for ln in out.splitlines() if ln and not ln.startswith("#")]


def test_a_timeline_renders_the_same_as_the_manual_editor_and_undoes(client, settings, tmp_path):  # noqa: F811
    video = _video(settings, tmp_path)
    body = {"source": "local", "path": str(video), "rights_status": "own",
            "options": {"min_score": 0, "target_duration": 10, "duration_mode": "strict", "part_labels": False}}
    pid = wait_ready(client, client.post("/api/projects", json=body).json()["id"])["id"]
    [clip] = client.get(f"/api/projects/{pid}/clips").json()
    cid = clip["id"]
    with client.app.state.ctx.session() as s:
        for r in s.query(TranscriptSegment).filter_by(project_id=pid).all():
            s.delete(r)
        s.add(TranscriptSegment(project_id=pid, chunk=0, start=1.0, end=8.8, text="...", words=W))
        row = s.get(Clip, cid)
        row.segments, row.start, row.end, row.duration = [[0.5, 6.0]], 0.5, 6.0, 5.5
        s.commit()
    base = f"/api/projects/{pid}/clips/{cid}"

    # today's way: the manual editor, with a camera, a transition and a music level
    r = client.put(f"{base}/edits", json={"start": 0.5, "end": 6.0, "transition": "dip", "music_gap_db": 12,
                                          "camera": {"x": 0.1, "y": 0.0, "zoom": 1.3}})
    assert r.status_code == 200, r.text
    assert _done(client, r.json()["job"]["id"])["status"] == "done"
    with client.app.state.ctx.session() as s:
        before = _frames(settings, s.get(Clip, cid).vertical)
    assert len(before) > 100

    got = client.get(f"{base}/timeline").json()
    assert got["segments"] == [[0.5, 6.0]] and got["timeline"]["video"]["transition"] == "dip"
    assert got["can_undo"] is False and "ADD_CLIP" in got["operations"]

    # a refused batch changes nothing and starts no job
    r = client.post(f"{base}/timeline/ops", json={"ops": [{"op": "ADD_CLIP", "src_in": 3, "src_out": 5}]})
    assert r.status_code == 422 and "overlap" in r.json()["error"]
    with client.app.state.ctx.session() as s:
        assert s.get(Clip, cid).timeline is None
    # a piece edge inside a word needs the owner's override
    r = client.post(f"{base}/timeline/check", json={"ops": [{"op": "TRIM_CLIP", "id": "p1", "src_out": 4.5}]})
    assert r.json()["ok"] and r.json()["problems"]

    # the gate: the same clip written by hand as a timeline renders frame for frame the same
    hand = [{"op": "REMOVE_CLIP", "id": "p1"}, {"op": "ADD_CLIP", "src_in": 0.5, "src_out": 6.0},
            {"op": "SET_TRANSITION", "kind": "dip"}, {"op": "SET_MUSIC_LEVEL", "gap_db": 12},
            {"op": "SET_CAMERA", "camera": {"x": 0.1, "y": 0.0, "zoom": 1.3}}]
    r = client.post(f"{base}/timeline/ops", json={"ops": hand, "by": "test"})
    assert r.status_code == 200, r.text
    assert _done(client, r.json()["job"]["id"])["status"] == "done"
    with client.app.state.ctx.session() as s:
        same = _frames(settings, s.get(Clip, cid).vertical)
    assert same == before, "a timeline renders exactly like the same clip made by the manual editor"

    # a real change, then undo and redo
    r = client.post(f"{base}/timeline/ops", json={"ops": [{"op": "SPLIT_CLIP", "id": "p2", "at": 2.5},
                                                          {"op": "TRIM_CLIP", "id": "p3", "src_out": 5.6},
                                                          {"op": "ADD_CLIP", "src_in": 8.0, "src_out": 8.8}]})
    assert r.status_code == 200, r.text
    assert r.json()["segments"] == [[0.5, 5.6], [8.0, 8.8]] and r.json()["can_undo"]
    assert _done(client, r.json()["job"]["id"])["status"] == "done"
    [c] = client.get(f"/api/projects/{pid}/clips").json()
    assert c["segments"] == [[0.5, 5.6], [8.0, 8.8]] and c["has_vertical"]
    words = [w["w"] for ln in c["captions"]["lines"] for w in ln["words"]]
    assert "Okay" in words and "fine." in words and "wild." in words, "captions follow the pieces"

    r = client.post(f"{base}/timeline/undo")
    assert r.status_code == 200 and r.json()["segments"] == [[0.5, 6.0]] and r.json()["can_redo"]
    assert _done(client, r.json()["job"]["id"])["status"] == "done"
    r = client.post(f"{base}/timeline/redo")
    assert r.status_code == 200 and r.json()["segments"] == [[0.5, 5.6], [8.0, 8.8]]
    assert _done(client, r.json()["job"]["id"])["status"] == "done"
    assert client.post(f"{base}/timeline/redo").status_code == 409

    with client.app.state.ctx.session() as s:
        kinds = [r.kind for r in s.query(ClipRevision).filter_by(clip_id=cid).order_by(ClipRevision.id)]
    assert kinds == ["ai", "edit", "timeline", "timeline", "timeline"]

    # re-cutting the project keeps the timeline's exact pieces
    options = {**client.get(f"/api/projects/{pid}").json()["options"], "target_duration": 11}
    assert client.patch(f"/api/projects/{pid}/options", json=options).status_code == 200
    wait_ready(client, pid)
    [recut] = client.get(f"/api/projects/{pid}/clips").json()
    assert recut["segments"] == [[0.5, 5.6], [8.0, 8.8]]
    assert client.get(f"/api/projects/{pid}/clips/{recut['id']}/timeline").json()["can_undo"]

    # the manual editor's own save starts the timeline again from its cut
    r = client.put(f"/api/projects/{pid}/clips/{recut['id']}/edits", json={"start": 0.5, "end": 6.0})
    assert r.status_code == 200, r.text
    assert _done(client, r.json()["job"]["id"])["status"] == "done"
    t = client.get(f"/api/projects/{pid}/clips/{recut['id']}/timeline").json()
    assert t["can_undo"] is False and t["segments"] == [[0.5, 6.0]]
