# Project: Merge two Ableton Live 11 sets along the arrangement timeline

## Goal

Combine two Ableton Live 11 projects into one `.als` so that **Project B's
arrangement is appended after Project A's** on the timeline, while preserving
the things Ableton's own "merge sets" (browser drag) drops on the floor:

- **Tempo automation** (lives on the Main/Master track, not on regular tracks)
- **Locators** (global to the arrangement, not attached to any track)
- **Time-signature change markers** (also global)

Per-track automation (volume, pan, device params) already travels with tracks,
so it is not the problem — only the global/Main-track data is.

## Why a script (not the UI)

A `.als` file is gzip-compressed XML. All of the data above is stored in there
as plain time values (in beats), so concatenating two sets is conceptually just
"offset everything in B by A's length and graft it in." Ableton has no native
command to do this, the browser merge doesn't carry the Main-track tempo
automation or global locators, and Live's clipboard does not work between two
separately open instances — which is why this has to be done at the file level.

## Environment / file layout

> **Confirm these before doing anything — fill in the real paths.**

- Working folder (clean slate, both projects already copied here, "Collect All
  and Save" run on each, samples verified to map correctly):
  `<PATH TO MERGED-PROJECTS FOLDER>`
- Project A (goes **first** on the timeline): `<A>.als`
- Project B (goes **second**, appended after A): `<B>.als`
- The two original project folders must stay in place on disk — the merged
  `.als` will reference their existing samples until we finalize (see Assets).

## Live version — LOCKED

- Target version: **Live 11.3.4** (re-locked from 11.3.3 — Project B was
  updated/saved in 11.3.4). Both builds share the **same schema**
  (`MinorVersion="11.0_11300"`), so they are format-compatible.
- Project A is currently still 11.3.3. **Ideally re-save A in 11.3.4** so both
  inputs and the merged output share one build. Until then, treating them as
  compatible is acceptable because the schema version is identical.
- Validation accepts Creator prefix `Ableton Live 11.3` (matches .3 and .4).
- Both input `.als` files and the merged output must stay within the 11.3.x /
  `11.0_11300` schema. Do not jump to Live 12 (different format) unless
  committing the whole pipeline to 12.

## Approach (what the script does)

1. **Decompress** both `.als` (they are gzip; `gunzip`/Python `gzip` → XML).
2. **Compute A's arrangement length** in beats: the max end position across A's
   arrangement clips, automation events, and locators. Round **up to a bar**
   boundary so B starts on a clean downbeat. Call this `OFFSET`.
3. **Shift all of B's time values** by `OFFSET`: arrangement clip positions,
   automation event times, locator times, and time-signature change positions.
4. **Remap B's internal IDs** so they don't collide with A's. Find A's max ID,
   renumber B's ID space above it, and keep every cross-reference consistent
   (track `Id`, device/parameter IDs, `PointeeId` / `AutomationTarget` /
   `ModulationTarget` links, `TrackGroupId`, take-lane IDs, MIDI/key mappings).
   **This is the make-or-break step** — a single missed reference silently
   detaches automation or makes Live refuse to load the file.
5. **Graft B into A**: append B's tracks to A's track list; concatenate B's
   tempo envelope onto A's Main-track tempo automation; append B's locators and
   time-signature changes.
6. **Normalize returns/sends**: if A and B have different numbers of return
   tracks, resize EVERY track's send list (from both sets) to the merged return
   count, or loading breaks.
7. **Re-gzip** to a NEW `.als`. Never overwrite an input.

## Assets (samples)

Do not hand-merge the two `Samples` folders — filename collisions (e.g. two
different `Recorded 0001.wav`) will bite. Instead:

- The script leaves B's clips pointing at B's existing sample locations.
- After opening the merged set in Live, locate any files Live asks about, then
  run **Collect All and Save on the merged set**. Ableton gathers samples from
  both source locations into one new `Samples` folder and renames collisions
  automatically.

## Verify after opening in Live (assume nothing)

- Tempo curve at the A→B junction — may need a breakpoint inserted at the seam
  so A's final tempo doesn't bleed into B's start.
- Time-signature changes landed at the right bars.
- Locators are present and correctly offset.
- B's track automation is still attached to its parameters (ID remap sanity).
- Any VST/AU/M4L plugins are installed locally (saved state copies fine; the
  plugins themselves must be present).

## Validation strategy (run on the output XML BEFORE opening in Live)

Live silently detaches automation — or refuses to load — on a single bad
reference, so the output `.als` must pass an automated validator before it is
ever opened. Implement these as functions in `validate.py` and run the full
suite at the end of every merge; a clean pass is the green light to open in
Live. Split into three tiers.

### Tier 1 — structural / load-safety (catch "Live won't open it")

1. **Re-parses after gzip round-trip** — output decompresses and parses as
   well-formed XML.
2. **Version unchanged** — output is still `MinorVersion="11.0_11300"`,
   Creator prefixed `Ableton Live 11.3`.
3. **No duplicate `Id`s** within each ID namespace (the classic collision bug).
4. **No dangling references** — build the set of defined IDs, then assert every
   referenced `PointeeId`, `AutomationTarget Id`, `ModulationTarget`,
   `TrackGroupId`, take-lane id, and send target resolves to a definition.
5. **`NextPointeeId` watermark** is strictly greater than every used ID.
6. **Send-list uniformity** — every non-return track has exactly `len(returns)`
   `TrackSendHolder`s, in the same return order.

### Tier 2 — semantic / "the merge did its job" (catch "loads but wrong")

7. **Track count** matches the chosen merge rule (A_tracks + B_tracks, with
   returns appended → 4 returns).
8. **Offset monotonicity** — every B-origin time value increased by exactly
   `OFFSET`; A's values untouched; `-63072000` sentinels stay put.
9. **Envelope continuity** — merged tempo/time-sig envelope events are
   time-sorted and the B portion starts at/after `OFFSET`.
10. **Locator preservation** — output locator count = A + B; B's all shifted by
    `OFFSET`.
11. **No clip overlap at the seam** — A's max clip end ≤ `OFFSET` ≤ B's min
    shifted start.

### Tier 3 — differential (strongest: proves faithfulness)

12. Given inputs A, B, and the output, assert the output is exactly A unchanged
    **plus** B transformed: walk B's elements and confirm each appears in the
    output with the expected `OFFSET` and remapped IDs. If this passes, the
    merge is provably faithful.

Build tiers 1 first (they gate "will it load at all"), then 2, then 3.

## Schema rules learned (Live 11.3.x) — confirmed, not assumed

Full detail in `README.md`. The load-or-break essentials:

- **Global data**: tempo = Master envelope `PointeeId=8` (FloatEvent BPM);
  time-sig = Master envelope `PointeeId=10` (EnumEvent; `num=v%99+1`,
  `den=2**(v//99)`); locators = global `Locators/Locator`. `-63072000` is the
  "before-start" sentinel — never shift it.
- **Shift only arrangement-timeline times** (clip `@Time`, `CurrentStart/End`,
  arrangement — not clip-internal — `Float/Enum/BoolEvent @Time`, locator
  `Time`, transport `LoopStart`). Verified to exactly match Ableton's own
  "Insert Silence" via the `alsdiff` oracle. Leave clip-internal events, warp
  markers, MIDI notes, IDs, view state, and sample paths alone.
- **`@Id` is NOT globally unique.** Remap only the two overlapping namespaces:
  pointee/automation (`AutomationTarget`/`ModulationTarget`/`*ModulationTarget`/
  `Pointee`/`ControllerTargets.*`, ref by `PointeeId`/`@TargetId`, watermark
  `NextPointeeId`) and track (`@Id`, ref by `TrackGroupId`). Per **tag**, not
  per value. Do not touch `LomId`(=0), `GrooveId`(=-1), `TimeSignatureId`(enum),
  `ParameterId`(plugin index), or clip/event/warp/take ids.
- **Two Live load-rejections to prevent** (each cost a real error):
  1. *"non unique list ids"* — child `@Id`s must be unique within a list;
     renumber appended locators.
  2. *"slot count mismatch"* — every per-scene slot list (MainSequencer +
     FreezeSequencer + each rack-chain `ClipSlotList`, and group
     `Slots/GroupTrackSlot`) must hold **0 or exactly #scenes** entries; pad
     every non-empty one to the merged scene count.
- **Returns/sends**: sends were unused, so keep A's 2 returns, drop B's, skip
  send normalization.
- **Method that caught two false positives**: run every Tier-1 check against the
  **input** files too — they're known-good, so anything that flags them is a
  wrong assumption.

## Working method

1. **First step before writing merge logic**: unzip ONE `.als` and read its
   actual XML structure. Do not assume the schema — confirm how this Live build
   stores tracks, the Main-track tempo envelope, locators, time-sig changes,
   sends, and file references.
2. Build the script incrementally; keep it in version control so it's reusable.
3. Always write to a new output file; the inputs and originals are never
   modified.
4. Dry-run / inspect output XML before opening in Live; keep backups.

## Project Locations

Primary project:

```txt
/Users/tomatron/__music/_Collabs/AtomicPines/__MergeArrangements/AtomicPines_Arrangements Project/AtomicPines_Arrangements.als
```

Secondary project, to be copied at the 'end' of the primary project:

```txt
/Users/tomatron/__music/_Collabs/AtomicPines/__MergeArrangements/AtomicPines_EP_UpdatedToMerge Project/AtomicPines_EP_UpdatedToMerge.als
```

Secondary project with 16 bars added, as a reference to understand the offsets required.

```txt
/Users/tomatron/__music/_Collabs/AtomicPines/__MergeArrangements/AtomicPines_EP_UpdatedToMerge Project/AtomicPines_EP_UpdatedToMerge_WithSilence.als
```
