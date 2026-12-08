"""Scene understanding (11.2): faces followed across samples (also when two cross), people over time,
fades and sudden camera moves measured on generated videos, and the scene read through the app. No AI."""

from __future__ import annotations

import subprocess

from clipforge import scene
from clipforge.analysis.video_signals import analyse_video, find_fades
from clipforge.framing import Box, Sample

from .test_qc_export import client, wait_ready  # noqa: F401  (fixture)


def crossing(n: int = 12) -> list[Sample]:
    """Two faces walking past each other: one left to right, one right to left, crossing halfway."""
    out = []
    for i in range(n):
        a = Box(100 + i * 80, 300, 120, 120)
        b = Box(1000 - i * 80, 330, 110, 110)
        faces = [b, a] if i % 2 else [a, b]  # the detector's order says nothing about who is who
        out.append(Sample(i * 0.5, faces))
    return out


def test_crossing_faces_keep_their_tracks():
    tracks = scene.track_faces(crossing())
    assert len(tracks) == 2
    for t in tracks:
        assert t["samples"] == 12 and t["start"] == 0.0 and t["end"] == 5.5
        xs = [p[1] for p in t["path"]]
        steps = {round(b - a) for a, b in zip(xs, xs[1:])}
        assert len(steps) == 1 and abs(next(iter(steps))) == 80, steps  # one steady walk each, never swapped


def test_a_missed_sample_does_not_split_a_track_and_a_flash_is_dropped():
    samples = [Sample(i * 0.5, [Box(400 + i * 10, 300, 100, 100)]) for i in range(8)]
    samples[3] = Sample(1.5, [])  # the detector missed one sample
    samples[5] = Sample(2.5, [samples[5].faces[0], Box(50, 50, 60, 60)])  # something seen once
    tracks = scene.track_faces(samples)
    assert len(tracks) == 1 and tracks[0]["samples"] == 7
    people = scene.people_over_time(samples)
    assert people == [{"start": 0.0, "end": 3.5, "people": 1}]  # the one-sample changes are smoothed away
    two = [Sample(i * 0.5, [Box(100, 100, 80, 80)] + ([Box(600, 100, 80, 80)] if i >= 4 else [])) for i in range(8)]
    assert [p["people"] for p in scene.people_over_time(two)] == [1, 2]


def test_fades_from_brightness():
    fps = 4
    luma = [120.0] * 8 + [100.0, 75.0, 50.0, 25.0, 10.0] + [5.0] * 6 + [30.0, 60.0, 90.0, 120.0] + [120.0] * 4
    fades = find_fades(luma, fps)
    assert [f["kind"] for f in fades] == ["fade_out", "fade_in"]
    out, inn = fades
    assert out["start"] == 1.75 and out["end"] == 3.0 and out["source"] == "measured" and out["confidence"] >= 0.7
    assert inn["start"] == 4.5 and inn["end"] == 5.5
    cut = [120.0] * 8 + [5.0] * 4 + [120.0] * 4  # straight to black and back: cuts, not fades
    assert find_fades(cut, fps) == []


def _make(settings, path, vf: str, seconds: int = 8) -> None:
    subprocess.run([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc2=s=1280x720:r=30:d={seconds}", "-vf", vf, "-an", "-c:v", "libx264", "-preset",
                    "ultrafast", str(path)], check=True)


def _faded(settings, path) -> None:
    """Picture, a 1 s fade to black at 2 s, black, a 1 s fade up at 4 s, picture."""
    graph = ("[0:v]trim=0:3.5,setpts=PTS-STARTPTS,fade=t=out:st=2:d=1[a];"
             "[0:v]trim=3.5:8,setpts=PTS-STARTPTS,fade=t=in:st=0.5:d=1[b];[a][b]concat=n=2:v=1,scale=640:360[v]")
    subprocess.run([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=1280x720:r=30:d=8", "-filter_complex", graph, "-map", "[v]", "-an", "-c:v", "libx264",
                    "-preset", "ultrafast", str(path)], check=True)


def test_generated_fades_and_a_whip_pan(settings, tmp_path):
    faded = tmp_path / "faded.mp4"
    _faded(settings, faded)
    data = analyse_video(settings, faded, 8.0)
    kinds = [(f["kind"], f["start"], f["end"]) for f in data["fades"]]
    assert [k for k, _, _ in kinds] == ["fade_out", "fade_in"], kinds
    (_, a0, a1), (_, b0, b1) = kinds
    assert 1.75 <= a0 <= 2.25 and 2.75 <= a1 <= 3.25 and 3.75 <= b0 <= 4.25 and 4.75 <= b1 <= 5.25, kinds
    assert len(data["luma"]) == data["frames"] and data["fps"] == 4

    panned = tmp_path / "panned.mp4"  # still, then the picture slides fast for half a second, then still
    _make(settings, panned, "trim=end_frame=1,loop=loop=-1:size=1,setpts=N/30/TB,trim=duration=8,crop=640:720:x='if(lt(t,3),0,if(lt(t,5),(t-3)*300,600))':y=0,scale=320:360")
    moves = analyse_video(settings, panned, 8.0)["camera_moves"]
    assert len(moves) == 1, moves
    m = moves[0]
    assert 2.75 <= m["start"] <= 3.25 and 4.75 <= m["end"] <= 5.25 and m["picture_moves"] == "left", m
    assert m["source"] == "measured" and 0 < m["confidence"] <= 1
    assert analyse_video(settings, faded, 8.0)["camera_moves"] == []  # the fades are not camera moves
    busy = tmp_path / "busy.mp4"  # a still shot with things moving inside it is not a camera move
    _make(settings, busy, "scale=640:360")
    assert analyse_video(settings, busy, 8.0)["camera_moves"] == []


def test_the_scene_through_the_app(client, sample_video):  # noqa: F811
    project = client.post("/api/projects", json={"source": "local", "path": str(sample_video),
                                                  "rights_status": "own", "options": {"min_score": 0}}).json()
    wait_ready(client, project["id"])
    r = client.get(f"/api/projects/{project['id']}/scene")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "measured" and body["video"]["available"] and body["video"]["measured"]
    assert "never by the AI" in body["note"]
    for c in body["clips"]:
        assert c["people"] is None or c["people"]["seen_in"] == "sampled frames"
        assert c["transitions"] is None or set(c["transitions"]) == {"cuts", "fades", "camera_moves"}
    p = client.get(f"/api/projects/{project['id']}").json()
    assert p["analysis"]["scene"]["source"] == "measured"
    assert client.get("/api/projects/99999/scene").status_code == 404
