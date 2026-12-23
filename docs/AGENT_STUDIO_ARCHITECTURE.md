# Agent Studio: architecture and stages

Status: **D1 approved 2026-12-23; stages A1 and A2 built (section 10).** D2–D5 are still open.
Originally written as a proposal on 2026-12-23, from an audit of the code at commit 34c2002 plus the Gemini API
changes of 2026-12-09.

The request: a separate module where a set of named "agents" take one video and one instruction,
build a shared, versioned timeline of edits, render it with the existing FFmpeg path, run the
quality checks and hand the result to the owner for approval. The reference was a short screen
recording of a multi-agent editor; its internals could not be seen, so this design is our own.

---

## 1. What already exists (the audit)

Most of the "20 agents" are already working stages of ClipForge. They're deterministic code, and by the
project's rules they're not allowed to call the AI.

| Proposed agent | What exists today | Where | AI? |
| --- | --- | --- | --- |
| Video Analysis | scene changes, fades, camera moves, motion | `analysis/`, `_video_signals` | no |
| Audio Analysis | loud moments, silence, loudness | `analysis/`, `_audio_signals` | no |
| Scene Detection | cuts, fades, scene grouping | `scene.py`, `analysis/` | no |
| Face Tracking | YuNet faces, facecam, mouth motion, speaker guess | `framing.py`, `scene.py` | no |
| (speech) | word-timed transcript, unsure words flagged | `_transcript`, `analysis/transcript` | no |
| Director / Storytelling | moment picking and the 10-part Moment Score | `moments.py` | **yes** (only at "Pick moments") |
| Cutting | exact clip edges, part splitting, pause handling | `duration.py`, `_clips` | no |
| Shot Planning / camera | layouts, camera path, follow speaker, zoom, push-in, manual x/y/zoom | `framing.py` | no |
| Transition | cut, crossfade, dip to black at joins | `clip_edits.py`, `_render_clip` | no |
| Caption and Typography | word-synced captions, styles, safe area, emoji above the line | `captions.py`, `caption_emoji.py` | no |
| Motion Graphics (partial) | title overlay, logo, watermark | `title_overlay.py`, `_overlays` | no |
| Music | licensed tracks only, mood match, beat alignment, ducking | `music.py` | no |
| Sound (partial) | one-gain loudness levelling, peak limiter, Story-mode ducking | `pipelines.py`, `story.py` | no |
| Quality Assurance | checks on the rendered file, quality score, export block | `qc.py` | no |
| Rendering | FFmpeg render 1080x1920 H.264/AAC, frame drawer chain | `_render_clip`, `_final` | no |
| Optimization / text | titles, descriptions, hashtags, hook suggestions | `metadata.py`, `_suggest_hooks` | **yes** |

What was already built for the "shared editing state":

- **A versioned edit layer per clip.** `clips.edits` (JSON) holds the AI's original version and the owner's edits:
  segments (in/out points), caption word fixes, caption style, music level, camera (x, y, zoom, push-in) and
  transition. Every change writes a `clip_revisions` row (`ai | edit | restore`), and any revision can be restored.
  This is a small, working edit decision list.
- **A resumable job engine.** SQLite-backed, with per-stage results saved and retries. It runs **one worker
  thread** on purpose, because memory on this PC is scarce.
- **Live progress.** A WebSocket already sends real stage progress to the dashboard.

What was missing:

- A timeline that spans several source ranges on several tracks.
- An operation vocabulary that agents can emit.
- A planner that turns a sentence into operations.
- A timeline view in the UI.

## 2. Rules from CLAUDE.md that this request runs into

These rules are the owner's. The design keeps every one of them unless the owner changes it (section 8).

| Request in the spec | Rule it meets | Proposal |
| --- | --- | --- |
| AI Cutting, Caption, Effects agents | "Cutting, captioning, framing and rendering never call the AI" | AI **proposes** operations in one planning request; code validates and executes them. **Approved (D1), 2026-12-23.** |
| Caption agent "correct punctuation" | "Captions show what was heard. Never correct, add or drop a word" | Not done. Highlighting words is fine; changing them is not. |
| Audio agent "clean audio", "balance dialogue" | "The clip's own sound is never processed" | Not done. Fades, ducking of music and one-gain levelling stay as they are. |
| 1920x1080 and 1080x1080 output | "Phase 11 is YouTube Shorts only" | 1080x1920 only, unless the owner lifts the rule (D3). |
| 20 concurrent agents | Memory is scarce; one worker | Agents run as stages, in sequence. Only AI requests (network waits) could overlap. |
| "Select suitable licensed music" | No track without a complete licence record | Music agent = existing `music.py`; `licence_problems` stays the gate. |
| Moment Score changes | Never change weights without the owner | Agent Studio doesn't touch scoring. |
| Publishing, outreach, paid calls | Private uploads only; no automatic outreach | Agent Studio ends at "approved for export". Publishing stays on the YouTube page. |

## 3. Architecture

```
 instruction ──► Director (1 AI request) ──► edit plan = list of operations
                                                   │
                         validate (code): known op, inside source, rules above
                                                   │
                ┌──────────────────────────────────┼─────────────────────────────┐
                ▼                ▼                 ▼               ▼              ▼
           Cutting          Camera/Shot        Captions         Music       Transitions
       (duration.py)       (framing.py)     (captions.py)    (music.py)   (clip_edits)
                └───────── each writes ops into the timeline revision ─────────────┘
                                                   │
                                  Render (existing FFmpeg path)
                                                   │
                                   QA (qc.py on the rendered file)
                                                   │
                                     owner reviews / edits / approves
```

**An agent is a named role around existing code, not a separate AI.** Each has:

- an id;
- the inputs it reads (analysis results, the timeline);
- the operations it may emit;
- the stage it runs as.

Only the Director (and, optionally, a Story agent for titles) asks the AI. The other agents are deterministic.
This keeps the cost at one or two requests per edit instead of twenty, and keeps the AI out of cutting,
captioning, framing and rendering.

The UI shows an agent card's status straight from its job stage (queued, running, done, failed), with the stage's own
progress and result summary. There's no simulated activity and no invented percentages.

## 4. The timeline (shared editing state)

One JSON document per clip, versioned. The A1 shape, as built:

```json
{
  "version": 1,
  "format": {"w": 1080, "h": 1920},
  "video": {
    "id": "v1", "kind": "video",
    "items": [{"id": "p1", "src_in": 312.40, "src_out": 318.90},
              {"id": "p2", "src_in": 401.10, "src_out": 409.00}],
    "camera": {"x": 0.0, "y": 0.0, "zoom": 1.2, "push_in": true},
    "transition": "crossfade"
  },
  "caption_style": null,
  "music_gap_db": 14,
  "next_id": 3
}
```

Since A2, a piece may also hold its own `camera` and `transition_in` (the join before it), and pieces play in track
order. Later stages add text, music choice and other tracks.

- **Operations.** These are built in A1, and every one maps to something the renderer already does:
  - `ADD_CLIP`, `TRIM_CLIP`, `SPLIT_CLIP`, `REMOVE_CLIP` and `MOVE_CLIP`: source ranges on the video track.
    Captions follow automatically, because they come from the words inside each range.
  - `SET_CAMERA`: x/y, zoom, push-in (`framing.py`).
  - `SET_TRANSITION`: cut, crossfade or dip, the three that exist.
  - `SET_CAPTION_STYLE` and `SET_MUSIC_LEVEL`.
- **Next operations:** `ADD_TEXT` (title overlay at a time), `HIGHLIGHT_WORD` (emphasis on words really said) and
  `SET_MUSIC` (through the licence gate).
- **Later operations,** each needing renderer work first: `ADD_KEYFRAME`, `ADD_EFFECT`, `CHANGE_COLOUR` (picture
  only) and more text animations.
- **Validation** happens before an operation is applied:
  - the operation is known;
  - its ranges are inside the source (the same footage may play twice, as in a teaser);
  - its total length is within the Shorts limit;
  - it changes no caption words;
  - any track it uses passes `licence_problems`.

  A refused operation is shown to the owner with the reason. It's never applied silently.
- **Conflicts.** Each batch records who sent it. Agents run in a fixed order, so two agents never edit at the same
  time. A later agent that changes an item the owner edited by hand will need the owner's approval (from A3).
- **Undo, redo and history.** Every applied batch makes a revision. Undo restores the previous revision, and redo
  restores the next one.
- **Rendering.** The renderer reads the timeline, never the agents. In A1, the timeline becomes the clip's edit layer
  and segments, and the existing caption, overlay, music, loudness and QC chain runs unchanged. The source file is
  never written to.

## 5. Execution

- **One job per run** (`agent_edit`) on the existing engine. Its stages are the agents chosen for the run, so it
  resumes after a crash and can be cancelled like any other job.
- **The smallest team that fits.** The Director's plan lists which agents are needed, and the rest don't run.
- **Concurrency is limited on purpose.** CPU and memory heavy agents run one at a time. Running them concurrently
  is a measured improvement for later, not a starting point.
- **Analysis is reused.** Transcripts, signals and face scans already stored for the project are used. A new video
  goes through the normal ingest first.

## 6. Database

The existing rule is that schema changes are new nullable columns, so the changes are kept small:

- One new nullable JSON column, `clips.timeline`, holds the document and its history (A1). The output is a clip
  like any other, so review, export and the YouTube page work unchanged.
- Revisions use `clip_revisions` with a new kind, `timeline` (A1).
- Agent runs, steps, logs and timings are the existing `jobs` and `job_stages` rows.
- Approval is the existing clip `review` field.
- No new tables are needed so far. If agent definitions later need to be editable, that's one new table, which needs
  the owner's OK.
- Before any change: back up the real database, including the WAL file. Migrations are tested only on
  `D:\tmp\cf_dev_data`.

## 7. Security

- The instruction, the transcript and anything from the video are treated as data. The Director's answer is parsed
  against a JSON schema; anything outside the operation vocabulary is refused and reported.
- Agents have no shell, no file access beyond the project folder, no network except the existing AI layer, and no
  publishing, upload or outreach.
- The rights gate stays in place: a run on a project whose rights record doesn't allow use is refused.
- AI cost: one Director request per run plus one per "plan again". These go through the same AI provider and
  limits as today.

## 8. Decisions

1. **D1: AI that proposes edits.** **Approved 2026-12-23.** One Director request, started by the owner, returns
   operations, which code then validates and executes. Recorded in CLAUDE.md.
2. **D2: confirm the three refusals.** No punctuation fixes in captions, no cleaning of the clip's sound, and no
   20 separate AI agents. Open.
3. **D3: output formats.** Keep 1080x1920 only, or lift "Shorts only" for this module. Open; A1 allows only
   1080x1920.
4. **D4: new rendering work, and in what order.** Keyframes and effects, colour (picture only), kinetic text.
   Open.
5. **D5: where it lives.** A new nav item "Agent Studio" under Create, with the current Shorts flow untouched.
   Open; needed by A4.

## 9. Stages (each ends with a test on real output)

| Stage | Builds | Gate |
| --- | --- | --- |
| A1 | Timeline document, operations, validation, revisions, undo/redo; renderer reads a timeline with one video track | A hand-written timeline renders identically to the same clip made today; tests for every op and every refusal |
| A2 | Multi-range timeline: pieces in any order, cut, crossfade or dip per join, camera per piece | A 3-range Short renders, passes QC, and captions match the words in each range |
| A3 | Director: instruction → plan → operations, through the AI layer; presets (gaming, reaction, story, explainer) | Three real instructions on an authorised video give valid plans; refused ops are shown; the cost per run is recorded |
| A4 | Agent Studio page: agent cards from real job stages, preview, timeline with select, trim, split, move, undo/redo | Owner edits an agent's timeline by hand and re-renders without re-running the plan |
| A5 | Five working agents end to end: Director, Analysis, Cutting, Captions/Text, QA | One instruction → finished 1080x1920 Short → QC report → owner approval, on an authorised video |
| A6+ | Further agents, as decided in D4 | One milestone per capability |

Measured at A5: wall time per agent, AI requests, tokens where the provider reports them, peak memory, render time,
failures and retries.

## 10. Progress

### A1 — timeline, operations, checks, history (built 2026-12-23)

- `backend/clipforge/timeline.py`: the timeline document and the nine operations in section 4.
- **Checks on every operation:**
  - unknown operations and unknown fields are refused;
  - pieces must be inside the video, at least 0.3 s long, without overlaps and in source order (`MOVE_CLIP` out of
    source order is refused until A2);
  - the clip's total is 3–180 s and 1080x1920 only;
  - transition, camera, style and music level must be valid values.

  One refused operation refuses the whole batch, with the reason for each. A piece edge inside a spoken word is a
  soft problem that needs "cut here anyway". No operation can change a caption word.
- **Rendering.** `to_layer` turns the timeline into the clip's existing edit layer and segments. The clip then goes
  through the usual "edit" job: cut, music, framing, captions, render and checks. The owner's caption word fixes
  are kept.
- **History.** Each applied batch is a `clip_revisions` row of kind `timeline`, holding the document, the operations
  and who sent them. Undo and redo move along that history, and a new batch after an undo drops what was undone.
- **Storage.** A new nullable column, `clips.timeline`, holds the document and its history. Re-cutting the project
  keeps a timeline's exact pieces. A save or restore in the manual editor starts the timeline again from that cut.
- **API:**
  - `GET /api/projects/{p}/clips/{c}/timeline`;
  - `POST …/timeline/check`, which tests a batch without applying it;
  - `POST …/timeline/ops`;
  - `POST …/timeline/undo` and `POST …/timeline/redo`.

  There's no page yet; the page comes in A4.
- **Gate (passed).** In `tests/test_timeline.py`, a clip made by the manual editor (with a camera, a dip transition
  and a music level) and the same clip written by hand as timeline operations rendered **frame for frame the same**
  (identical framemd5 of every frame). The same test checks:
  - a split, trim and added piece renders, and the captions follow the pieces;
  - undo, redo and their limits;
  - the revision kinds recorded;
  - the timeline survives a re-cut;
  - the manual editor resets it.

  30 tests, covering every operation and every refusal. The neighbouring clip editor, clip and database upgrade
  tests pass (24).
  Full suite: 732 passed, 2 failed with out-of-memory errors in framing (this PC), and both passed on rerun;
  734 tests in all.
- **Not done in A1, by design:** pieces out of source order and settings per piece (both came in A2); text,
  effects, colour and keyframes; the Director (A3) and the page (A4).

### A2 — pieces in any order, a transition per join, a camera per piece (built 2026-12-23)

- **Order.** `ADD_CLIP` takes a position (`at`), and `MOVE_CLIP` works in any order. The same footage may play twice.
  The overlap and order refusals of A1 are gone. The cut and render already played ranges in any order (cold opens
  use this).
- **Transition per join.** `SET_TRANSITION` with an `id` sets the join before that piece. `render_framed` takes one
  transition per join.
- **Camera per piece.** `SET_CAMERA` with an `id` sets x, y and zoom for that piece only (`FramePlan.manual_spans`).
  The push-in stays for the whole clip.
- **Storage.** The clip's edit layer gained `joins` and `range_cameras`, inside the existing JSON. No new column.
- **Fixed on the way:**
  - without captions, title and hook text used every word between the clip's first and last second; it now uses only
    the words in the pieces;
  - restoring a revision with pieces out of order set the start after the end;
  - a save in the manual editor that moves no edge now keeps the pieces' own cameras and transitions.
- **Gate (passed).** In `tests/test_timeline.py`, a Short of three pieces out of order (dip, then crossfade, one
  piece with its own camera) passed QC, and its captions matched the words of each piece, timed inside it. Colour
  blocks measured the play order and each join.
- **Real footage.** Tears of Steel, three pieces (392–400 s, 358–361 s, 376–382 s): QC passed at 76, all 10 caption
  words matched, and the dip and the crossfade were checked by eye on the frames. The camera per piece was **not**
  visible there, because the clip uses the stacked layout.
- **Full suite:** 743 passed, none failed.
- **Known limits:**
  - a moved or zoomed camera works only in the full and reaction layouts, as in the manual editor; the API now says
    so in `notes`;
  - moving an edge in the manual editor starts the timeline again;
  - "Suggest hooks" still sees the words around the whole stretch from first to last piece when it proposes edges.
