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
    elif sys.argv[1] == "--probe-time":
        for p in sys.argv[2:]:
            probe_time_fields(p)
            print()
    else:
        for p in sys.argv[1:]:
            report(p)
            print()
