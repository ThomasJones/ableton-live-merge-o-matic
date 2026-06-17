# Ableton Live Merge-O-Matic

Merge two Ableton Live 11 sets along the arrangement timeline: append Project
**B**'s arrangement after Project **A**'s, preserving the global data Ableton's
own "merge sets" drops on the floor — **tempo automation**, **locators**, and
**time-signature changes** (all of which live on the Main track or globally, not
on regular tracks).

A `.als` is gzip-compressed XML storing time values in beats, so the merge is
conceptually "offset everything in B by A's length and graft it in." This tool
does that at the file level, then validates the result before you open it.

See [`CLAUDE.md`](CLAUDE.md) for the full project brief and rationale.

## Status

Complete and proven on the AtomicPines projects (Live 11.3.4): the merged set
opens in Live and passes all Tier-1 load-safety checks. The shift step is
verified to exactly reproduce Ableton's own "Insert Silence" behavior.

## Setup

- Python is pinned via `.tool-versions` (asdf): **3.13.2**. No third-party deps
  — standard library only (`gzip`, `xml.etree`).
- Run scripts with that interpreter, e.g. `asdf shell python 3.13.2 && python3 merge.py ...`

## Scripts

| File | Purpose |
|------|---------|
| `als.py` | Core: load/save `.als` (gzip↔XML), version assert, `out_path_for`. Never overwrites an input. |
| `merge.py` | The pipeline: `arrangement_length`→`shift_times`→`remap_ids`→`graft`→`merge`. |
| `validate.py` | Tier-1 load-safety checks (run on output BEFORE opening in Live). |
| `inspect_als.py` | Read-only diagnostics (schema probes). |
| `alsdiff.py` | Structural diff between two `.als` trees (the Insert-Silence oracle / Tier-3 seed). |

### Common commands

```sh
# Inspect a set's structure / version / tracks / tempo / locators
python3 inspect_als.py "<file>.als"

# Compute A's end + OFFSET (with beats<->bars, tempo/timesig map)
python3 merge.py "<A>.als"

# Run the full merge (paths currently hardcoded in merge.py __main__)
python3 merge.py --merge

# Validate the output (run this BEFORE opening in Live)
python3 validate.py --tier1 "<MERGED>.als"

# Diagnostics used while building/debugging the merge
python3 inspect_als.py --probe-ids      "<file>.als"   # ID namespaces
python3 inspect_als.py --probe-time     "<file>.als"   # arrangement vs clip-internal times
python3 inspect_als.py --probe-duplist  "<file>.als"   # duplicate list ids
python3 inspect_als.py --probe-csl      "<file>.als"   # ClipSlotList contexts
python3 inspect_als.py --find-path Tag  "<file>.als"   # where a tag lives
python3 inspect_als.py --show "XPath" "<file>.als" 3   # dump a subtree
python3 alsdiff.py "<a>.als" "<b>.als"                 # what changed between two sets
```

## How the merge works (pipeline)

1. **OFFSET** = A's arrangement end (max of clip ends, automation event times,
   locator times) rounded **up to the next bar downbeat**, honoring A's
   time-signature map. B starts here.
2. **shift_times(B, OFFSET)** — add OFFSET to every arrangement-timeline
   position in B (see rules below).
3. **remap_ids(B)** — lift B's two overlapping ID namespaces (pointee + track)
   above A's, keeping every cross-reference intact.
4. **graft(A, B)** — append B's non-return tracks before A's returns, pad B's
   session slots to A's scene count, splice B's tempo + time-sig envelopes onto
   A's Main track (with a seam breakpoint), append B's locators, bump the
   `NextPointeeId` watermark. B's return tracks are dropped (sends verified
   unused).
5. **save** — re-gzip to a NEW `.als` (`_MERGED` suffix). Inputs never modified.

After opening in Live: relink B's offline samples (point Locate at B's
`Samples/` folder — Live auto-resolves the rest), then **Collect All and Save**
into a new project so the merged set is self-contained.

## Schema rules we learned (Live 11.3.x, `MinorVersion="11.0_11300"`)

These are the non-obvious facts that make or break the merge. Confirmed by
reading the real files, not assumed.

### Where global data lives
- **Tempo** = `MasterTrack` automation envelope, `PointeeId=8` (FloatEvent BPM).
- **Time-signature changes** = ALSO a Master envelope, `PointeeId=10`
  (EnumEvent). Decode: `numerator = v%99+1`, `denominator = 2**(v//99)`
  (201→4/4, 303→7/8). Grafts together with tempo.
- **Locators** = global `Locators/Locator`, `Time` in beats.
- `-63072000` is Live's "before-the-start" sentinel — never shift or treat as a
  real time.

### Which time fields to shift (verified vs Ableton's own Insert Silence)
SHIFT (arrangement-timeline): `AudioClip/@Time`, `MidiClip/@Time`,
`CurrentStart/@Value`, `CurrentEnd/@Value`, **arrangement-level** (not inside a
clip) `FloatEvent`/`EnumEvent`/`BoolEvent` `@Time`, locator `Time/@Value`,
transport `LoopStart/@Value`.
DO NOT shift: clip-internal envelope events, warp markers, MIDI note times, IDs,
view/UI state, sample paths.

### ID namespaces — `@Id` is NOT globally unique
Only two namespaces overlap between sets and must be remapped:
- **Pointee/automation** (governed by `NextPointeeId`): `AutomationTarget`,
  `ModulationTarget`, `*ModulationTarget`, `Pointee`, `ControllerTargets.*`;
  referenced by `PointeeId/@Value` (and `@TargetId`).
- **Track**: track `@Id`; referenced by `TrackGroupId`/`LinkedTrackGroupId`.
Leave alone (local/non-unique or not ids): `LomId`=0, `GrooveId`=-1,
`TimeSignatureId`=enum, `ParameterId`=plugin index, and clip/event/warp/take ids.
The same integer can appear in both namespaces, so remap **per tag**, not per
value.

### Live load-rejection rules (each cost us an error + fix)
- **"non unique list ids"** — within any list, child `@Id`s must be unique.
  Renumber appended locators (A's 0..12 + B's 0..10 collided).
- **"slot count mismatch"** — every per-scene slot list must hold **0 or exactly
  #scenes** entries (never partial). A track has MANY: `MainSequencer` and
  `FreezeSequencer` ClipSlotLists, one per device-rack chain, plus group
  tracks' `Slots/GroupTrackSlot`. Pad every non-empty one up to A's scene count.

### Returns / sends
Both sets had 2 returns; sends verified unused (silent, unautomated). So: keep
A's 2 returns, drop B's, no send-list resizing. B's tracks keep their 2 (silent)
send holders, matching A's 2 returns positionally.

## Validation (run on output before opening in Live)

Tier 1 (`validate.py --tier1`) — load-safety: reparse, version, no duplicate
ids (per namespace), no duplicate list ids, no dangling references, watermark,
send uniformity, clipslot/scene consistency. **Always validate against the
input files too** — they're known-good, so anything that flags them is a wrong
assumption (this caught two false positives).

Tier 2/3 (semantic + differential) are specified in `CLAUDE.md` but not
implemented — the merge was proven by opening in Live, so they remain optional.

## Important: outputs and re-runs

`merge.py --merge` always overwrites `AtomicPines_MERGED.als`. Save any work you
do in Live (sample relinking, edits) to a **separate** project so a re-run can't
clobber it.
