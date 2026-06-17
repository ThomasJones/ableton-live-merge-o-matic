"""
inspect_als.py — print a structural report for an `.als` file.

Usage:
    python3 inspect_als.py "<path to .als>"

This is the "confirm the schema, assume nothing" tool from the working method.
It reports: Live version, track inventory, the Main-track tempo envelope
(target + first/last events), locators, time-signature changes, return/send
counts, and the document's ID watermarks. Read-only.
"""

from __future__ import annotations

import sys
from collections import Counter
from xml.etree import ElementTree as ET

import als


def _txt(el: ET.Element | None, default: str = "?") -> str:
    return el.get("Value") if el is not None else default


def _name_of(track: ET.Element) -> str:
    n = track.find("Name/EffectiveName")
    return _txt(n, "(unnamed)")


def report(path: str) -> None:
    doc = als.load(path, check_version=False)
    print(f"# {path}")
    print(f"  Creator       : {doc.creator}")
    print(f"  MajorVersion  : {doc.major_version}")
    print(f"  MinorVersion  : {doc.minor_version}")
    try:
        als.assert_version(doc)
        print("  Version check : OK (Live 11.3.x)")
    except ValueError as e:
        print(f"  Version check : MISMATCH -> {e}")

    ls = doc.liveset
    print(f"  NextPointeeId : {_txt(ls.find('NextPointeeId'))}")

    # --- tracks -----------------------------------------------------------
    tracks = list(doc.tracks)
    kinds = Counter(t.tag for t in tracks)
    print("\n## Tracks")
    for kind, n in kinds.most_common():
        print(f"  {n:3d}x {kind}")
    returns = [t for t in tracks if t.tag == "ReturnTrack"]
    print(f"  Return tracks : {len(returns)}")
    for t in returns:
        print(f"    - Id={t.get('Id')} {_name_of(t)!r}")

    # --- tempo envelope (Main track) -------------------------------------
    print("\n## Main-track tempo automation")
    master = doc.master_track
    envs = master.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope")
    print(f"  AutomationEnvelope count on MasterTrack: {len(envs)}")
    for env in envs:
        pointee = _txt(env.find("EnvelopeTarget/PointeeId"))
        events = env.findall("Automation/Events/*")
        print(f"  - Envelope Id={env.get('Id')} -> PointeeId={pointee}, "
              f"{len(events)} events")
        for e in events[:3]:
            print(f"      {e.tag} Time={e.get('Time')} Value={e.get('Value')}")
        if len(events) > 6:
            print("      ...")
        for e in events[-3:] if len(events) > 3 else []:
            print(f"      {e.tag} Time={e.get('Time')} Value={e.get('Value')}")

    # Also show where tempo's PointeeId is defined (the Tempo param)
    tempo = master.find("DeviceChain/Mixer/Tempo")
    if tempo is not None:
        man = _txt(tempo.find("Manual"))
        amid = _txt(tempo.find("AutomationTarget"), "?")
        at_id = tempo.find("AutomationTarget")
        print(f"  Mixer/Tempo Manual={man} "
              f"AutomationTarget Id={at_id.get('Id') if at_id is not None else '?'}")

    # --- locators ---------------------------------------------------------
    print("\n## Locators")
    locs = doc.locators.findall("Locators/Locator")
    print(f"  count: {len(locs)}")
    for loc in locs[:20]:
        print(f"    Id={loc.get('Id')} Time={_txt(loc.find('Time'))} "
              f"Name={_txt(loc.find('Name'))!r}")

    # --- time signatures --------------------------------------------------
    # Live stores arrangement time-sig changes on the Main track's
    # automation as a RemoteableTimeSignature, OR per-clip. Probe both.
    print("\n## Time-signature data (probe)")
    tsig_nodes = master.findall(".//RemoteableTimeSignature")
    print(f"  RemoteableTimeSignature nodes under MasterTrack: {len(tsig_nodes)}")
    # global automation envelope whose target is the time-sig
    all_tsig = doc.root.findall(".//RemoteableTimeSignature")
    print(f"  RemoteableTimeSignature nodes total: {len(all_tsig)}")

    # --- sends ------------------------------------------------------------
    print("\n## Sends (per-track send list length)")
    send_counts = Counter()
    for t in tracks:
        if t.tag == "ReturnTrack":
            continue
        sends = t.findall("DeviceChain/Mixer/Sends/TrackSendHolder")
        send_counts[len(sends)] += 1
    for length, n in sorted(send_counts.items()):
        print(f"  {n:3d} tracks have {length} sends")


def probe_time_fields(path: str) -> None:
    """Map where time-bearing nodes live: arrangement-timeline vs clip-internal.

    Critical for shift_times: arrangement automation event Times must be
    shifted by OFFSET, but clip-INTERNAL envelope event Times are clip-relative
    and must NOT be. This walks the tree tracking whether each automation
    Events container is inside a Clip or not.
    """
    doc = als.load(path, check_version=False)
    print(f"# time-field probe: {path}\n")

    # Classify every automation Events container by whether a Clip is an
    # ancestor. ElementTree has no parent pointers, so build a child->parent map.
    parent = {child: p for p in doc.root.iter() for child in p}

    def has_clip_ancestor(el: ET.Element) -> bool:
        cur = parent.get(el)
        while cur is not None:
            if cur.tag in ("MidiClip", "AudioClip"):
                return True
            cur = parent.get(cur)
        return False

    arr_events = clip_events = 0
    arr_max = clip_max = 0.0
    SENT = -63072000.0
    for ev in doc.root.iter():
        if ev.tag not in ("FloatEvent", "EnumEvent", "BoolEvent"):
            continue
        t = ev.get("Time")
        if t is None:
            continue
        tv = float(t)
        if has_clip_ancestor(ev):
            clip_events += 1
            if tv != SENT:
                clip_max = max(clip_max, tv)
        else:
            arr_events += 1
            if tv != SENT:
                arr_max = max(arr_max, tv)

    print("## Automation event Times")
    print(f"  ARRANGEMENT-level (SHIFT these): {arr_events} events, "
          f"max non-sentinel Time = {arr_max}")
    print(f"  clip-internal (DO NOT shift)   : {clip_events} events, "
          f"max non-sentinel Time = {clip_max}")

    # Clip position fields
    clips = [e for e in doc.root.iter() if e.tag in ("MidiClip", "AudioClip")]
    print(f"\n## Arrangement clips: {len(clips)} (shift CurrentStart/CurrentEnd)")
    starts = [float(c.find('CurrentStart').get('Value')) for c in clips
              if c.find('CurrentStart') is not None]
    if starts:
        print(f"  CurrentStart range: {min(starts)} .. {max(starts)}")

    # Locators
    locs = doc.locators.findall("Locators/Locator")
    print(f"\n## Locators: {len(locs)} (shift Time)")

    # Other suspicious arrangement-time fields to be aware of
    print("\n## Other time-ish fields present (review, mostly clip-internal):")
    interesting = ["LoopStart", "LoopEnd", "StartRelative", "HiddenLoopStart",
                   "HiddenLoopEnd", "OutMarker", "WarpMarker"]
    from collections import Counter
    seen = Counter(e.tag for e in doc.root.iter() if e.tag in interesting)
    for tag, n in seen.most_common():
        print(f"  {tag}: {n}")


def probe_dup_list_ids(path: str) -> None:
    """Find every parent container holding child elements with duplicate @Id.

    This is exactly what Live's 'non unique list ids' load error flags: within
    a given list, each item's Id must be unique. Reports each offending parent,
    the child tag, and the colliding ids.
    """
    from collections import defaultdict
    doc = als.load(path, check_version=False)
    parent = {c: p for p in doc.root.iter() for c in p}

    # group (parent, child-tag) -> list of ids
    buckets: dict[tuple[int, str], list[int]] = defaultdict(list)
    holder: dict[tuple[int, str], ET.Element] = {}
    for el in doc.root.iter():
        if "Id" not in el.attrib:
            continue
        p = parent.get(el)
        if p is None:
            continue
        try:
            i = int(el.attrib["Id"])
        except ValueError:
            continue
        key = (id(p), el.tag)
        buckets[key].append(i)
        holder[key] = p

    print(f"# duplicate list-id scan: {path}\n")
    found = False
    for key, ids in buckets.items():
        seen, dups = set(), set()
        for i in ids:
            if i in seen:
                dups.add(i)
            seen.add(i)
        if dups:
            found = True
            p = holder[key]
            ptag = p.tag
            child_tag = key[1]
            print(f"  parent <{ptag}> child <{child_tag}>: {len(ids)} items, "
                  f"{len(dups)} duplicated id(s) e.g. {sorted(dups)[:8]}")
    if not found:
        print("  no duplicate list ids found")


def probe_ids(path: str) -> None:
    """Inventory every ID-bearing field so we can design remap_ids safely.

    Two shapes carry IDs in a Live set:
      (a) DEFINITIONS — an `Id` attribute on an element, e.g. <MidiTrack Id="167">,
          <AutomationTarget Id="8">, <FloatEvent Id="...">. The element's identity.
      (b) REFERENCES — a `Value` attribute on an element whose tag ends in "Id",
          e.g. <PointeeId Value="10"/>, <TrackGroupId Value="167"/>, plus a few
          named-attribute refs. These point AT a definition.

    Live largely uses ONE integer id space governed by NextPointeeId, so a
    faithful remap adds a constant offset to BOTH (a) and (b). This report lists
    every tag/attr combo and its value range so nothing is missed.
    """
    from collections import defaultdict
    doc = als.load(path, check_version=False)
    print(f"# id inventory: {path}")
    print(f"  NextPointeeId = {_txt(doc.liveset.find('NextPointeeId'))}\n")

    def_holders: dict[str, list[int]] = defaultdict(list)   # tag -> [Id ints]
    ref_value: dict[str, list[int]] = defaultdict(list)     # tag -> [Value ints]
    ref_named: dict[str, list[int]] = defaultdict(list)     # tag/@attr -> ints
    other_id_attrs: dict[str, list[int]] = defaultdict(list)

    # Known reference attributes that are named (not the <FooId Value> shape).
    NAMED_REF_ATTRS = {"Id"}  # only when on a *Target element; handled below

    for el in doc.root.iter():
        # (a) definitions: any element carrying its own Id
        if "Id" in el.attrib:
            try:
                def_holders[el.tag].append(int(el.attrib["Id"]))
            except ValueError:
                pass
        # (b) references stored as <SomethingId Value="N"/>
        if el.tag.endswith("Id") and "Value" in el.attrib:
            try:
                ref_value[el.tag].append(int(el.attrib["Value"]))
            except ValueError:
                pass
        # other attributes that end in Id (e.g. @TrackGroupId, @SomeId)
        for k, v in el.attrib.items():
            if k != "Id" and k.endswith("Id"):
                try:
                    other_id_attrs[f"{el.tag}/@{k}"].append(int(v))
                except ValueError:
                    pass

    def summarize(title: str, d: dict[str, list[int]]) -> None:
        print(f"## {title}: {len(d)} distinct tag(s)")
        allv: list[int] = []
        for tag, vals in sorted(d.items(), key=lambda kv: -len(kv[1])):
            nums = [v for v in vals if v >= 0]
            allv.extend(nums)
            lo = min(vals) if vals else None
            hi = max(vals) if vals else None
            print(f"  {tag:34s} x{len(vals):<6d} range [{lo} .. {hi}]")
        if allv:
            print(f"  --> max (non-negative): {max(allv)}")
        print()

    summarize("DEFINITIONS (@Id on element)", def_holders)
    summarize("REFERENCES (<XxxId Value=>)", ref_value)
    if other_id_attrs:
        summarize("OTHER @*Id attributes", other_id_attrs)

    # Global watermark facts.
    all_def = [v for vs in def_holders.values() for v in vs if v >= 0]
    all_ref = [v for vs in ref_value.values() for v in vs if v >= 0]
    print("## summary")
    print(f"  max defined Id   : {max(all_def) if all_def else None}")
    print(f"  max referenced Id: {max(all_ref) if all_ref else None}")


def probe_clipslotlists(path: str) -> None:
    """For a VALID set (e.g. A), learn which ClipSlotLists equal the scene count
    and which don't, grouped by their parent/grandparent context. Tells us the
    real rule for which slot lists must be padded on merge."""
    from collections import Counter
    doc = als.load(path, check_version=False)
    parent = {c: p for p in doc.root.iter() for c in p}
    n_scenes = len(doc.liveset.findall("Scenes/Scene"))
    print(f"# ClipSlotList contexts: {path}  (scenes={n_scenes})\n")

    ctx = Counter()       # (grandparent/parent, ==scenes?) -> n
    exceptions = Counter()  # context -> count value, for non-scene lists
    for csl in doc.root.iter("ClipSlotList"):
        n = len(csl.findall("ClipSlot"))
        p = parent.get(csl)
        gp = parent.get(p) if p is not None else None
        key = f"{gp.tag if gp is not None else '?'}/{p.tag if p is not None else '?'}"
        ctx[(key, n == n_scenes)] += 1
        if n != n_scenes:
            exceptions[(key, n)] += 1

    print("## by context (matches scene count?)")
    for (key, matches), n in sorted(ctx.items()):
        print(f"  {key:48s} ==scenes={matches}  x{n}")
    if exceptions:
        print("\n## non-scene ClipSlotLists (context -> their count)")
        for (key, val), n in sorted(exceptions.items()):
            print(f"  {key:48s} count={val}  x{n}")


def probe_slots(path: str) -> None:
    """Per-track counts of every *Slot list, vs scene count. A merge must give
    each track the same per-scene slot counts a valid set (like A) has. Compare
    A and the merged output to find which slot list is still mismatched."""
    from collections import Counter, defaultdict
    doc = als.load(path, check_version=False)
    n_scenes = len(doc.liveset.findall("Scenes/Scene"))
    print(f"# slot probe: {path}")
    print(f"  scenes: {n_scenes}\n")

    # Find every tag ending in 'Slot' that appears under tracks, and count per
    # track, grouped by track tag.
    by_tracktag: dict[str, dict[str, list[int]]] = defaultdict(
        lambda: defaultdict(list))
    for t in doc.tracks:
        counts: Counter = Counter()
        for el in t.iter():
            if el.tag.endswith("Slot"):
                counts[el.tag] += 1
        for slot_tag in ("ClipSlot", "GroupTrackSlot", "Slot"):
            by_tracktag[t.tag][slot_tag].append(counts.get(slot_tag, 0))

    for ttag, slotmap in by_tracktag.items():
        print(f"  {ttag}:")
        for slot_tag, counts in slotmap.items():
            dist = dict(Counter(counts))
            flag = "" if all(c in (0, n_scenes) for c in counts) else "  <-- MISMATCH"
            print(f"    {slot_tag:16s} {dist}{flag}")
    print()


def find_path_to(path: str, tag: str) -> None:
    """Report the ancestry path of the first element with `tag`, and how many
    such elements sit under each enclosing top-level track. Used to locate the
    per-scene slot containers (ClipSlot, GroupTrackSlot) for padding."""
    doc = als.load(path, check_version=False)
    parent = {c: p for p in doc.root.iter() for c in p}

    first = next((e for e in doc.root.iter() if e.tag == tag), None)
    if first is None:
        print(f"# no <{tag}> found in {path}")
        return

    chain = []
    cur = first
    while cur is not None:
        chain.append(cur.tag)
        cur = parent.get(cur)
    print(f"# <{tag}> ancestry (leaf -> root):")
    print("  " + " <- ".join(chain))

    # Per-track counts of this tag, by track tag.
    from collections import defaultdict
    per = defaultdict(list)
    for t in doc.tracks:
        n = len(t.findall(f".//{tag}"))
        per[t.tag].append(n)
    print(f"\n# per-track <{tag}> counts:")
    for ttag, counts in per.items():
        from collections import Counter
        print(f"  {ttag}: {dict(Counter(counts))}")


def show_path(path: str, xpath: str, depth: int = 1) -> None:
    """Dump the element(s) at an ElementTree xpath (relative to LiveSet),
    listing each match's attributes and its children to `depth` levels.

    Handy for confirming exact schema paths, e.g.:
        show_path(p, "Transport")          # Transport's children
        show_path(p, "Transport/Loop", 2)  # the loop subtree
    """
    doc = als.load(path, check_version=False)
    matches = doc.liveset.findall(xpath)
    print(f"# show {xpath!r} -> {len(matches)} match(es) in {path}\n")

    def walk(el: ET.Element, d: int, indent: str) -> None:
        attrs = " ".join(f'{k}={v!r}' for k, v in el.attrib.items())
        print(f"{indent}<{el.tag}{(' ' + attrs) if attrs else ''}>")
        if d > 0:
            for c in el:
                walk(c, d - 1, indent + "  ")

    for m in matches:
        walk(m, depth, "  ")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    if sys.argv[1] == "--show":
        # --show <xpath> <file> [depth]
        xpath = sys.argv[2]
        depth = int(sys.argv[-1]) if sys.argv[-1].isdigit() else 1
        files = [a for a in sys.argv[3:] if not a.isdigit()]
        for p in files:
            show_path(p, xpath, depth)
            print()
    elif sys.argv[1] == "--probe-csl":
        for p in sys.argv[2:]:
            probe_clipslotlists(p)
    elif sys.argv[1] == "--probe-slots":
        for p in sys.argv[2:]:
            probe_slots(p)
    elif sys.argv[1] == "--find-path":
        # --find-path <tag> <file...>
        tag = sys.argv[2]
        for p in sys.argv[3:]:
            find_path_to(p, tag)
            print()
    elif sys.argv[1] == "--probe-duplist":
        for p in sys.argv[2:]:
            probe_dup_list_ids(p)
            print()
    elif sys.argv[1] == "--probe-ids":
        for p in sys.argv[2:]:
            probe_ids(p)
            print()
    elif sys.argv[1] == "--probe-time":
        for p in sys.argv[2:]:
            probe_time_fields(p)
            print()
    else:
        for p in sys.argv[1:]:
            report(p)
            print()
