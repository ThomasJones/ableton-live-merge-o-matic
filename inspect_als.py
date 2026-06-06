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


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    for p in sys.argv[1:]:
        report(p)
        print()
