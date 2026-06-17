"""
merge.py — merge two Live 11.3.4 sets along the arrangement timeline.

Built incrementally. Functions land here in dependency order:

    arrangement_length(doc) -> OFFSET     [this step]
    shift_times(doc_b, offset)            [next]
    remap_ids(doc_b, base)
    graft(doc_a, doc_b)
    merge(path_a, path_b, out_path)

Everything operates on als.AlsDoc trees. Nothing writes to disk except the
final merge(), which always writes a NEW file.

Time model: arrangement positions are in *beats* (quarter-note beats), the
same unit used by clip CurrentStart/CurrentEnd, automation event Time, and
locator Time. The `-63072000` sentinel ("before the start") is NOT a real
time and must never be treated as one.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from xml.etree import ElementTree as ET

import als

SENTINEL_TIME = -63072000.0

# The Main-track automation envelope whose target is the global time signature.
TIME_SIG_POINTEE_ID = 10
TEMPO_POINTEE_ID = 8


# --- time-signature helpers ----------------------------------------------

def decode_time_sig(enum_value: int) -> tuple[int, int]:
    """Decode Live's time-signature enum into (numerator, denominator).

    Live encodes a time signature as a single integer:
        numerator   = value % 99 + 1
        denominator = 2 ** (value // 99)
    Verified against this project: 201 -> 4/4, 303 -> 7/8.
    """
    numerator = enum_value % 99 + 1
    denominator = 2 ** (enum_value // 99)
    return numerator, denominator


def bar_length_beats(enum_value: int) -> float:
    """Length of one bar, in quarter-note beats, for a time-sig enum value.

    e.g. 4/4 -> 4.0 beats, 7/8 -> 3.5 beats, 6/8 -> 3.0 beats.
    """
    num, den = decode_time_sig(enum_value)
    return num * 4.0 / den


def time_sig_events(doc: als.AlsDoc) -> list[tuple[float, int]]:
    """Return (time, enum_value) for the Main-track time-sig envelope.

    Sorted by time, sentinel excluded. Empty if no such envelope.
    """
    out: list[tuple[float, int]] = []
    for env in doc.master_track.findall(
        "AutomationEnvelopes/Envelopes/AutomationEnvelope"
    ):
        pointee = env.find("EnvelopeTarget/PointeeId")
        if pointee is None or pointee.get("Value") != str(TIME_SIG_POINTEE_ID):
            continue
        for ev in env.findall("Automation/Events/*"):
            t = float(ev.get("Time"))
            if t == SENTINEL_TIME:
                continue
            out.append((t, int(float(ev.get("Value")))))
    out.sort(key=lambda x: x[0])
    return out


def bar_at_beat(doc: als.AlsDoc, beat: float) -> float:
    """Convert a beat position to a Live bar number (1-based downbeat count).

    Walks the time-sig map so meter changes are honored: stretches of shorter
    bars (e.g. 7/8) accumulate more bars per beat than 4/4 does. This is why a
    naive `beat/4 + 1` undercounts when the song uses odd meters.

    Returns a float; an exact downbeat lands on a whole number.
    """
    events = time_sig_events(doc)
    if not events:
        return beat / 4.0 + 1.0
    bars = 0.0
    prev_t = 0.0
    prev_meter = events[0][1]
    for t, val in events:
        if t >= beat:
            break
        seg = t - prev_t
        if seg > 0:
            bars += seg / bar_length_beats(prev_meter)
        prev_t = t
        prev_meter = val
    if beat > prev_t:
        bars += (beat - prev_t) / bar_length_beats(prev_meter)
    return bars + 1.0


def clip_ends(doc: als.AlsDoc) -> list[tuple[float, str, str]]:
    """All arrangement clip ends as (CurrentEnd_beats, tag, name), desc sorted."""
    out: list[tuple[float, str, str]] = []
    for clip in doc.root.iter():
        if clip.tag in ("MidiClip", "AudioClip"):
            ce = clip.find("CurrentEnd")
            if ce is None:
                continue
            nm = clip.find("Name")
            name = nm.get("Value", "") if nm is not None else ""
            out.append((float(ce.get("Value")), clip.tag, name))
    out.sort(reverse=True)
    return out


def time_sig_at(doc: als.AlsDoc, beat: float) -> int:
    """The time-sig enum value in effect at `beat` (last change at/before it).

    Falls back to 201 (4/4) if there are no time-sig events at all.
    """
    events = time_sig_events(doc)
    current = 201
    for t, val in events:
        if t <= beat:
            current = val
        else:
            break
    return current


# --- raw end / OFFSET -----------------------------------------------------

def max_clip_end(doc: als.AlsDoc) -> float:
    """Largest CurrentEnd across all arrangement clips (Midi + Audio)."""
    best = 0.0
    for clip in doc.root.iter():
        if clip.tag in ("MidiClip", "AudioClip"):
            ce = clip.find("CurrentEnd")
            if ce is not None:
                best = max(best, float(ce.get("Value")))
    return best


def max_automation_time(doc: als.AlsDoc) -> float:
    """Largest non-sentinel automation event Time anywhere in the doc."""
    best = 0.0
    for ev in doc.root.iter():
        if ev.tag in ("FloatEvent", "EnumEvent", "BoolEvent"):
            t = ev.get("Time")
            if t is None:
                continue
            tv = float(t)
            if tv != SENTINEL_TIME:
                best = max(best, tv)
    return best


def max_locator_time(doc: als.AlsDoc) -> float:
    """Largest locator Time."""
    best = 0.0
    for loc in doc.locators.findall("Locators/Locator"):
        t = loc.find("Time")
        if t is not None:
            best = max(best, float(t.get("Value")))
    return best


@dataclass
class LengthReport:
    raw_end: float          # max across clips/automation/locators
    driver: str             # which source produced raw_end
    last_tsig_change: float  # beat of last time-sig change at/before raw_end
    bar_beats: float        # bar length at the end (beats)
    offset: float           # raw_end rounded UP to a bar boundary


def arrangement_length(doc: als.AlsDoc) -> LengthReport:
    """Compute OFFSET = A's end rounded up to the next bar downbeat.

    raw_end = max(clip ends, automation times, locator times). The bar grid is
    measured from the last time-sig change at/before raw_end, so rounding lands
    on a true downbeat even when the meter changes late in the song.
    """
    clip_end = max_clip_end(doc)
    auto_end = max_automation_time(doc)
    loc_end = max_locator_time(doc)
    raw_end = max(clip_end, auto_end, loc_end)
    driver = {clip_end: "clip", auto_end: "automation", loc_end: "locator"}[raw_end]

    tsig_val = time_sig_at(doc, raw_end)
    bar_beats = bar_length_beats(tsig_val)

    # Bars are counted from the last time-sig change at/before raw_end.
    events = time_sig_events(doc)
    last_change = 0.0
    for t, _ in events:
        if t <= raw_end:
            last_change = t
        else:
            break

    bars_past = (raw_end - last_change) / bar_beats
    offset = last_change + math.ceil(bars_past) * bar_beats
    # If raw_end already sits exactly on a downbeat, math.ceil keeps it; but if
    # it equals last_change (zero-length), still give B a clean start bar.
    if offset <= raw_end:
        offset = last_change + (math.floor(bars_past) + 1) * bar_beats

    return LengthReport(
        raw_end=raw_end,
        driver=driver,
        last_tsig_change=last_change,
        bar_beats=bar_beats,
        offset=offset,
    )


# --- ID namespaces --------------------------------------------------------

TRACK_DEF_TAGS = {"AudioTrack", "MidiTrack", "GroupTrack", "ReturnTrack"}


def is_pointee_def_tag(tag: str) -> bool:
    """True if an element with this tag carries a pointee-space @Id.

    Pointee space (governed by NextPointeeId) = automation/modulation targets.
    A param defines an AutomationTarget Id AND a consecutive ModulationTarget
    Id; macros use ControllerTargets.N; some refs resolve to Pointee elements.
    """
    return (
        tag in ("AutomationTarget", "ModulationTarget", "Pointee")
        or tag.endswith("ModulationTarget")
        or tag.startswith("ControllerTargets.")
    )


def pointee_def_ids(doc: als.AlsDoc) -> set[int]:
    out: set[int] = set()
    for el in doc.root.iter():
        if is_pointee_def_tag(el.tag) and "Id" in el.attrib:
            try:
                out.add(int(el.attrib["Id"]))
            except ValueError:
                pass
    return out


def pointee_ref_elems(doc: als.AlsDoc) -> list[tuple[ET.Element, str]]:
    """Every pointee REFERENCE as (element, attr). PointeeId/@Value plus any
    @TargetId attribute. Values < 0 are 'none' and should be left alone."""
    out: list[tuple[ET.Element, str]] = []
    for el in doc.root.iter():
        if el.tag == "PointeeId" and "Value" in el.attrib:
            out.append((el, "Value"))
        if "TargetId" in el.attrib:
            out.append((el, "TargetId"))
    return out


def track_def_ids(doc: als.AlsDoc) -> set[int]:
    out: set[int] = set()
    for el in doc.root.iter():
        if el.tag in TRACK_DEF_TAGS and "Id" in el.attrib:
            out.add(int(el.attrib["Id"]))
    return out


def track_ref_elems(doc: als.AlsDoc) -> list[ET.Element]:
    """TrackGroupId / LinkedTrackGroupId reference elements (@Value)."""
    return [el for el in doc.root.iter()
            if el.tag in ("TrackGroupId", "LinkedTrackGroupId")
            and "Value" in el.attrib]


def unresolved_pointee_refs(doc: als.AlsDoc) -> list[int]:
    """Pointee ref values (>=0) that don't resolve to a pointee def — i.e.
    dangling automation/modulation links. Empty list = clean."""
    defs = pointee_def_ids(doc)
    bad: list[int] = []
    for el, attr in pointee_ref_elems(doc):
        try:
            v = int(el.get(attr))
        except (TypeError, ValueError):
            continue
        if v >= 0 and v not in defs:
            bad.append(v)
    return bad


def unresolved_track_refs(doc: als.AlsDoc) -> list[int]:
    defs = track_def_ids(doc)
    bad: list[int] = []
    for el in track_ref_elems(doc):
        try:
            v = int(el.get("Value"))
        except (TypeError, ValueError):
            continue
        if v >= 0 and v not in defs:
            bad.append(v)
    return bad


def remap_ids(doc: als.AlsDoc, pointee_offset: int, track_offset: int) -> dict:
    """Lift B's two overlapping ID namespaces above A's, keeping refs intact.

    pointee_offset added to every pointee DEF @Id and every pointee REF
    (PointeeId/@Value, @TargetId). track_offset added to every track DEF @Id and
    every TrackGroupId/LinkedTrackGroupId ref. Negative ('none') refs untouched.

    Pre-asserts B's own refs all resolve (so we never start from a broken set),
    and that defs and offset won't alias. Returns per-category counts.
    """
    # Safety: B must be internally consistent BEFORE we touch it.
    bad_p = unresolved_pointee_refs(doc)
    bad_t = unresolved_track_refs(doc)
    if bad_p or bad_t:
        raise ValueError(
            f"input has dangling refs before remap: pointee={bad_p[:5]} "
            f"track={bad_t[:5]} — predicate likely missing a tag")

    counts = {"pointee_def": 0, "pointee_ref": 0,
              "track_def": 0, "track_ref": 0}

    for el in doc.root.iter():
        if is_pointee_def_tag(el.tag) and "Id" in el.attrib:
            try:
                el.set("Id", str(int(el.attrib["Id"]) + pointee_offset))
                counts["pointee_def"] += 1
            except ValueError:
                pass
        elif el.tag in TRACK_DEF_TAGS and "Id" in el.attrib:
            el.set("Id", str(int(el.attrib["Id"]) + track_offset))
            counts["track_def"] += 1

    for el, attr in pointee_ref_elems(doc):
        try:
            v = int(el.get(attr))
        except (TypeError, ValueError):
            continue
        if v >= 0:
            el.set(attr, str(v + pointee_offset))
            counts["pointee_ref"] += 1

    for el in track_ref_elems(doc):
        try:
            v = int(el.get("Value"))
        except (TypeError, ValueError):
            continue
        if v >= 0:
            el.set("Value", str(v + track_offset))
            counts["track_ref"] += 1

    # Post-assert: still consistent after remap.
    bad_p = unresolved_pointee_refs(doc)
    bad_t = unresolved_track_refs(doc)
    if bad_p or bad_t:
        raise ValueError(
            f"remap produced dangling refs: pointee={bad_p[:5]} track={bad_t[:5]}")

    return counts


# --- shift B onto the merged timeline ------------------------------------

def _shift_attr(el: ET.Element, attr: str, offset: float) -> int:
    """Add offset to a numeric attribute, preserving int-vs-float formatting.

    Skips the sentinel and any missing/non-numeric value. Returns 1 if shifted.
    """
    v = el.get(attr)
    if v is None:
        return 0
    try:
        fv = float(v)
    except ValueError:
        return 0
    if fv == SENTINEL_TIME:
        return 0
    nv = fv + offset
    el.set(attr, str(int(nv)) if nv == int(nv) else repr(nv))
    return 1


def shift_times(doc: als.AlsDoc, offset: float) -> dict[str, int]:
    """Shift every arrangement-timeline position in `doc` by `offset` beats.

    Mutates the tree in place. The exact field set is the one Ableton itself
    shifts on Insert Silence (derived via the alsdiff oracle):

      - clip position attribute: AudioClip/@Time, MidiClip/@Time
      - clip bounds: CurrentStart/@Value, CurrentEnd/@Value
      - ARRANGEMENT automation event Times (FloatEvent/EnumEvent/BoolEvent NOT
        inside a clip) — clip-internal envelopes are clip-relative, left alone
      - locator Time/@Value
      - the transport arrangement-loop LoopStart/@Value

    Never touches: clip-internal envelope events, warp markers, MIDI notes,
    IDs, view state, or sample paths. Returns a per-category count.
    """
    parent = {child: p for p in doc.root.iter() for child in p}

    def in_clip(el: ET.Element) -> bool:
        cur = parent.get(el)
        while cur is not None:
            if cur.tag in ("AudioClip", "MidiClip"):
                return True
            cur = parent.get(cur)
        return False

    counts = {"clip_pos": 0, "clip_bounds": 0, "automation": 0,
              "locators": 0, "loop": 0}

    for el in doc.root.iter():
        tag = el.tag
        if tag in ("AudioClip", "MidiClip"):
            counts["clip_pos"] += _shift_attr(el, "Time", offset)
        elif tag in ("CurrentStart", "CurrentEnd"):
            counts["clip_bounds"] += _shift_attr(el, "Value", offset)
        elif tag in ("FloatEvent", "EnumEvent", "BoolEvent"):
            if not in_clip(el):
                counts["automation"] += _shift_attr(el, "Time", offset)

    for loc in doc.locators.findall("Locators/Locator"):
        t = loc.find("Time")
        if t is not None:
            counts["locators"] += _shift_attr(t, "Value", offset)

    transport = doc.transport
    if transport is not None:
        ls = transport.find("LoopStart")
        if ls is not None:
            counts["loop"] += _shift_attr(ls, "Value", offset)

    return counts


def oracle_check(orig_b: str, silence_b: str, inserted_beats: float) -> bool:
    """Prove shift_times matches Live: shift orig_b by inserted_beats in memory
    and diff against the Insert-Silence file. Pass = no musical-field deltas.
    """
    import alsdiff

    doc = als.load(orig_b, check_version=False)
    oracle = als.load(silence_b, check_version=False)
    counts = shift_times(doc, inserted_beats)
    print(f"shift_times applied (+{inserted_beats}): {counts}  "
          f"total={sum(counts.values())}")

    changes, tag_mismatch, (na, nb) = alsdiff.diff_docs(
        doc, oracle, ignore=alsdiff.CHURN_ATTRS
    )
    print(f"element counts: ours={na} oracle={nb}, tag_mismatch={tag_mismatch}")

    # Ignore near-zero float deltas (formatting/precision noise).
    musical = {k: v for k, v in changes.items()
               if any(abs(d) > 1e-6 for d in v.deltas) or v.nonnum}
    if not musical and not tag_mismatch and na == nb:
        print("ORACLE PASS: our shift reproduces Ableton's Insert Silence "
              "(ignoring ID/view/path churn).")
        return True
    print("ORACLE FAIL: residual differences vs Ableton:")
    alsdiff.print_changes(musical or changes)
    return False


# --- graft B into A -------------------------------------------------------

def _master_envelopes(doc: als.AlsDoc) -> dict[str, ET.Element]:
    """Classify the Main-track envelopes by event type:
    'tempo' (FloatEvent) and 'timesig' (EnumEvent)."""
    out: dict[str, ET.Element] = {}
    for env in doc.master_track.findall(
        "AutomationEnvelopes/Envelopes/AutomationEnvelope"
    ):
        events = env.find("Automation/Events")
        if events is None:
            continue
        tags = {c.tag for c in events}
        if "FloatEvent" in tags:
            out["tempo"] = env
        elif "EnumEvent" in tags:
            out["timesig"] = env
    return out


def _initial_value(env: ET.Element) -> str | None:
    """The value an envelope holds at its start (its sentinel event, else the
    first real event)."""
    events = env.find("Automation/Events")
    if events is None:
        return None
    for e in events:
        if float(e.get("Time")) == SENTINEL_TIME:
            return e.get("Value")
    first = list(events)
    return first[0].get("Value") if first else None


def _splice_envelope(a_env: ET.Element, b_env: ET.Element,
                     seam_time: float) -> int:
    """Append B's (already time-shifted) envelope events onto A's, inserting a
    breakpoint at seam_time with B's initial value so A's last value does not
    bleed past the seam. Drops B's sentinel, keeps events time-sorted, and
    renumbers event Ids for uniqueness. Returns the appended count."""
    a_events = a_env.find("Automation/Events")
    b_events = b_env.find("Automation/Events")
    if a_events is None or b_events is None:
        return 0

    b_list = [e for e in b_events
              if float(e.get("Time")) != SENTINEL_TIME]
    if not b_list:
        return 0
    event_tag = b_list[0].tag

    # Seam breakpoint: B's starting value, placed exactly at the seam.
    b_initial = _initial_value(b_env)
    seam = ET.Element(event_tag, {"Time": _fmt_num(seam_time),
                                  "Value": b_initial})

    for e in [seam, *b_list]:
        a_events.append(e)

    # Re-sort by time (sentinel sorts first) and renumber Ids 0..n.
    ordered = sorted(a_events, key=lambda e: float(e.get("Time")))
    for child in list(a_events):
        a_events.remove(child)
    for i, e in enumerate(ordered):
        e.set("Id", str(i))
        a_events.append(e)
    return len(b_list) + 1


def _fmt_num(x: float) -> str:
    return str(int(x)) if x == int(x) else repr(x)


def _pad_slot_container(container: ET.Element, slot_tag: str,
                        n_scenes: int) -> int:
    """Pad one slot container up to n_scenes by cloning its last slot stub, then
    renumber the slot Ids 0..n-1. Returns slots added."""
    slots = container.findall(slot_tag)
    if not slots:
        return 0
    added = 0
    if len(slots) < n_scenes:
        template = slots[-1]
        for _ in range(n_scenes - len(slots)):
            container.append(copy.deepcopy(template))
            added += 1
    for i, s in enumerate(container.findall(slot_tag)):
        s.set("Id", str(i))
    return added


def _pad_track_slots(track: ET.Element, n_scenes: int) -> int:
    """Pad EVERY per-scene slot list in a track to n_scenes.

    Live requires one slot per Scene not just on the track's top-level session
    list but in every device-rack chain's ClipSlotList too (A's audio tracks
    carry several ClipSlotLists, each = scene count). Covers nested
    ClipSlotLists and GroupTrackSlot ('Slots') containers at any depth."""
    added = 0
    for csl in list(track.iter("ClipSlotList")):
        added += _pad_slot_container(csl, "ClipSlot", n_scenes)
    for el in list(track.iter()):
        if el.tag == "Slots" and el.find("GroupTrackSlot") is not None:
            added += _pad_slot_container(el, "GroupTrackSlot", n_scenes)
    return added


def graft(doc_a: als.AlsDoc, doc_b: als.AlsDoc, seam_time: float) -> dict:
    """Assemble the merged set into doc_a (mutated in place).

    Assumes doc_b has ALREADY been shifted (shift_times) and remapped
    (remap_ids). Steps:
      1. Append B's non-return tracks before A's first return track.
      2. Splice B's tempo + time-sig envelopes onto A's Main track (seam bp).
      3. Append B's locators to A's.
      4. Bump A's NextPointeeId above the merged max.
    B's return tracks are dropped (sends verified unused; B's tracks keep their
    2 send holders matching A's 2 returns).
    """
    counts = {"tracks_added": 0, "slots_padded": 0, "tempo_events": 0,
              "timesig_events": 0, "locators_added": 0}

    # 1. tracks — insert before A's first ReturnTrack (returns stay last).
    #    Pad each B track's session slots to A's scene count first (Live needs
    #    exactly one ClipSlot/GroupTrackSlot per Scene).
    n_scenes = len(doc_a.liveset.findall("Scenes/Scene"))
    a_tracks = doc_a.tracks
    children = list(a_tracks)
    insert_at = len(children)
    for i, t in enumerate(children):
        if t.tag == "ReturnTrack":
            insert_at = i
            break
    b_tracks = [t for t in doc_b.tracks if t.tag != "ReturnTrack"]
    for offset, t in enumerate(b_tracks):
        counts["slots_padded"] += _pad_track_slots(t, n_scenes)
        a_tracks.insert(insert_at + offset, t)
        counts["tracks_added"] += 1

    # 2. envelopes
    a_env = _master_envelopes(doc_a)
    b_env = _master_envelopes(doc_b)
    if "tempo" in a_env and "tempo" in b_env:
        counts["tempo_events"] = _splice_envelope(
            a_env["tempo"], b_env["tempo"], seam_time)
    if "timesig" in a_env and "timesig" in b_env:
        counts["timesig_events"] = _splice_envelope(
            a_env["timesig"], b_env["timesig"], seam_time)

    # 3. locators — append B's, then renumber the whole list so ids are unique
    #    within the Locators list (Live rejects "non unique list ids").
    a_loc = doc_a.locators.find("Locators")
    b_loc = doc_b.locators.find("Locators")
    if a_loc is not None and b_loc is not None:
        for loc in list(b_loc):
            a_loc.append(loc)
            counts["locators_added"] += 1
        for i, loc in enumerate(a_loc.findall("Locator")):
            loc.set("Id", str(i))

    # 4. watermark
    merged_pmax = max(pointee_def_ids(doc_a))
    doc_a.liveset.find("NextPointeeId").set("Value", str(merged_pmax + 1))

    return counts


def merge(path_a: str, path_b: str, out_path: str | None = None,
          *, verbose: bool = True) -> str:
    """Full pipeline: OFFSET from A, shift+remap B, graft into A, write a NEW
    `.als`. Returns the output path. Never modifies the inputs on disk."""
    doc_a = als.load(path_a, check_version=False)
    doc_b = als.load(path_b, check_version=False)

    length = arrangement_length(doc_a)
    offset = length.offset
    p_off = int(doc_a.liveset.find("NextPointeeId").get("Value"))
    t_off = max(track_def_ids(doc_a)) + 1

    shift = shift_times(doc_b, offset)
    remap = remap_ids(doc_b, p_off, t_off)
    grafted = graft(doc_a, doc_b, offset)

    if out_path is None:
        out_path = als.out_path_for(path_a, "_MERGED")
    als.save(doc_a, out_path)

    if verbose:
        print(f"OFFSET={offset} (A end {length.raw_end}, driver {length.driver})")
        print(f"shift={shift}")
        print(f"remap={remap}")
        print(f"graft={grafted}")
        print(f"wrote {out_path}")
    return out_path


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--merge":
        base = ("/Users/tomatron/__music/_Collabs/AtomicPines/"
                "__MergeArrangements/")
        a = base + "AtomicPines_Arrangements Project/AtomicPines_Arrangements.als"
        b = (base + "AtomicPines_EP_UpdatedToMerge Project/"
             "AtomicPines_EP_UpdatedToMerge.als")
        out = base + "AtomicPines_Arrangements Project/AtomicPines_MERGED.als"
        merge(a, b, out)
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "--remap-selftest":
        base = ("/Users/tomatron/__music/_Collabs/AtomicPines/"
                "__MergeArrangements/")
        a = als.load(base + "AtomicPines_Arrangements Project/"
                     "AtomicPines_Arrangements.als", check_version=False)
        b = als.load(base + "AtomicPines_EP_UpdatedToMerge Project/"
                     "AtomicPines_EP_UpdatedToMerge.als", check_version=False)

        a_pmax = max(pointee_def_ids(a))
        a_tmax = max(track_def_ids(a))
        p_off = int(a.liveset.find("NextPointeeId").get("Value"))  # ≥ a_pmax+1
        t_off = a_tmax + 1
        print(f"A pointee max={a_pmax}, NextPointeeId(p_off)={p_off}")
        print(f"A track max={a_tmax}, t_off={t_off}")
        print(f"B before: pointee refs unresolved={len(unresolved_pointee_refs(b))}, "
              f"track refs unresolved={len(unresolved_track_refs(b))}")

        counts = remap_ids(b, p_off, t_off)
        print(f"remap counts: {counts}")

        # Verify: every B pointee/track def now sits above A's, no collisions.
        b_pids = pointee_def_ids(b)
        b_tids = track_def_ids(b)
        a_pids = pointee_def_ids(a)
        a_tids = track_def_ids(a)
        print(f"B pointee ids now in [{min(b_pids)}..{max(b_pids)}]  "
              f"collisions with A: {len(b_pids & a_pids)}")
        print(f"B track ids now in [{min(b_tids)}..{max(b_tids)}]  "
              f"collisions with A: {len(b_tids & a_tids)}")
        print(f"B dangling after remap: pointee={len(unresolved_pointee_refs(b))}, "
              f"track={len(unresolved_track_refs(b))}")
        ok = (not (b_pids & a_pids) and not (b_tids & a_tids)
              and not unresolved_pointee_refs(b) and not unresolved_track_refs(b))
        print("REMAP SELFTEST:", "PASS" if ok else "FAIL")
        sys.exit(0 if ok else 1)
    if len(sys.argv) > 1 and sys.argv[1] == "--oracle":
        base = ("/Users/tomatron/__music/_Collabs/AtomicPines/"
                "__MergeArrangements/AtomicPines_EP_UpdatedToMerge Project/")
        ok = oracle_check(
            base + "AtomicPines_EP_UpdatedToMerge.als",
            base + "AtomicPines_EP_UpdatedToMerge_WithSilence.als",
            64.0,
        )
        sys.exit(0 if ok else 1)
    path = sys.argv[1] if len(sys.argv) > 1 else (
        "/Users/tomatron/__music/_Collabs/AtomicPines/__MergeArrangements/"
        "AtomicPines_Arrangements Project/AtomicPines_Arrangements.als"
    )
    doc = als.load(path, check_version=False)
    r = arrangement_length(doc)
    num, den = decode_time_sig(time_sig_at(doc, r.raw_end))
    print(f"File         : {path}")
    print(f"raw_end      : {r.raw_end}  (driven by: {r.driver})")
    print(f"  max clip end      : {max_clip_end(doc)}")
    print(f"  max automation    : {max_automation_time(doc)}")
    print(f"  max locator       : {max_locator_time(doc)}")
    print(f"end time-sig : {num}/{den}  (bar = {r.bar_beats} beats)")
    print(f"last tsig chg: beat {r.last_tsig_change}")
    print(f"OFFSET       : {r.offset}  (B will start here)")
    print()
    from collections import Counter
    events = time_sig_events(doc)
    meters = Counter(decode_time_sig(v) for _, v in events)
    print(f"time-sig changes: {len(events)}   meters used: "
          f"{ {f'{n}/{d}': c for (n, d), c in meters.items()} }")
    print(f"raw_end bar (naive beats/4) : {r.raw_end / 4 + 1:.1f}")
    print(f"raw_end bar (tsig-aware)    : {bar_at_beat(doc, r.raw_end):.1f}")
    print(f"OFFSET  bar (tsig-aware)    : {bar_at_beat(doc, r.offset):.1f}")
    print()
    print("top clip ends (beat / tsig-aware bar / type / name):")
    for end, tag, name in clip_ends(doc)[:8]:
        print(f"  {end:10.2f}  bar {bar_at_beat(doc, end):8.1f}  {tag:9s} {name[:30]!r}")
