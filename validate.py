"""
validate.py — checks run on `.als` trees before opening in Live.

Tiered per CLAUDE.md: Tier 1 structural/load-safety, Tier 2 semantic, Tier 3
differential. Built incrementally alongside the merge.

This first check supports a simplifying decision: if neither set actually uses
its sends, we can keep A's 2 returns, drop B's returns, and skip send-list
normalization entirely (B's tracks already carry exactly 2 send holders).
"""

from __future__ import annotations

import sys

import als

# Live's minimum send/gain "Manual" value — effectively -inf dB (silent).
SEND_MIN = 0.0003162277571
EPS = 1e-9


def check_sends_unused(doc: als.AlsDoc) -> dict:
    """Report whether any send is audible.

    A send counts as 'used' if its Manual level is above the silent minimum,
    OR if an automation envelope targets that send's AutomationTarget id.
    Returns counts plus a few example offenders.
    """
    # Collect send AutomationTarget ids so we can see if any envelope drives one.
    send_auto_ids: set[int] = set()
    manual_used: list[tuple[str, str]] = []  # (track name, manual value)
    n_sends = 0

    for track in doc.tracks:
        tname_el = track.find("Name/EffectiveName")
        tname = tname_el.get("Value") if tname_el is not None else "?"
        for holder in track.findall("DeviceChain/Mixer/Sends/TrackSendHolder"):
            n_sends += 1
            send = holder.find("Send")
            if send is None:
                continue
            manual = send.find("Manual")
            if manual is not None:
                try:
                    v = float(manual.get("Value"))
                except (TypeError, ValueError):
                    v = SEND_MIN
                if v > SEND_MIN + EPS:
                    manual_used.append((tname, manual.get("Value")))
            at = send.find("AutomationTarget")
            if at is not None and at.get("Id"):
                send_auto_ids.add(int(at.get("Id")))

    # Are any of those send AutomationTargets actually automated? Look for an
    # envelope whose EnvelopeTarget/PointeeId points at a send target.
    automated: list[int] = []
    for pid in doc.root.iter("PointeeId"):
        try:
            v = int(pid.get("Value"))
        except (TypeError, ValueError):
            continue
        if v in send_auto_ids:
            automated.append(v)

    return {
        "n_sends": n_sends,
        "manual_above_min": len(manual_used),
        "manual_examples": manual_used[:5],
        "send_targets": len(send_auto_ids),
        "automated_sends": len(automated),
        "unused": not manual_used and not automated,
    }


# --- Tier 1: structural / load-safety ------------------------------------

def check_reparse(path: str) -> tuple[bool, str]:
    """Output decompresses + parses as well-formed XML."""
    try:
        als.load(path, check_version=False)
        return True, "re-parses after gzip round-trip"
    except Exception as e:  # noqa: BLE001
        return False, f"re-parse failed: {e}"


def check_version(doc: als.AlsDoc) -> tuple[bool, str]:
    try:
        als.assert_version(doc)
        return True, f"version OK ({doc.creator})"
    except ValueError as e:
        return False, str(e)


def check_no_dup_ids(doc: als.AlsDoc) -> tuple[bool, str]:
    """No duplicate Ids within either real namespace (pointee, track).

    Other @Id (clips, events, warp markers) are intentionally non-unique and
    are not checked."""
    import merge
    msgs = []
    ok = True
    for name, getter in (("pointee", merge.pointee_def_ids),
                         ("track", merge.track_def_ids)):
        # getter returns a set, so re-collect with duplicates to detect them.
        ids: list[int] = []
        for el in doc.root.iter():
            if name == "pointee" and merge.is_pointee_def_tag(el.tag) \
                    and "Id" in el.attrib:
                ids.append(int(el.attrib["Id"]))
            elif name == "track" and el.tag in merge.TRACK_DEF_TAGS \
                    and "Id" in el.attrib:
                ids.append(int(el.attrib["Id"]))
        dups = {i for i in ids if ids.count(i) > 1} if len(ids) < 50000 else \
            _dups_fast(ids)
        if dups:
            ok = False
            msgs.append(f"{name}: {len(dups)} duplicate ids e.g. {sorted(dups)[:5]}")
        else:
            msgs.append(f"{name}: {len(ids)} ids unique")
    return ok, "; ".join(msgs)


def _dups_fast(ids: list[int]) -> set[int]:
    seen: set[int] = set()
    dups: set[int] = set()
    for i in ids:
        if i in seen:
            dups.add(i)
        seen.add(i)
    return dups


def check_no_dangling(doc: als.AlsDoc) -> tuple[bool, str]:
    """Every pointee/track reference resolves to a definition."""
    import merge
    bad_p = merge.unresolved_pointee_refs(doc)
    bad_t = merge.unresolved_track_refs(doc)
    if bad_p or bad_t:
        return False, f"dangling pointee={bad_p[:5]} track={bad_t[:5]}"
    return True, "all pointee + track references resolve"


def check_watermark(doc: als.AlsDoc) -> tuple[bool, str]:
    """NextPointeeId strictly greater than every used pointee id."""
    import merge
    nxt = int(doc.liveset.find("NextPointeeId").get("Value"))
    pmax = max(merge.pointee_def_ids(doc))
    if nxt > pmax:
        return True, f"NextPointeeId={nxt} > max pointee id={pmax}"
    return False, f"NextPointeeId={nxt} NOT above max pointee id={pmax}"


def check_no_dup_list_ids(doc: als.AlsDoc) -> tuple[bool, str]:
    """No parent list holds two children sharing an @Id.

    This is the exact condition behind Live's 'non unique list ids' load error
    (e.g. appending B's locators onto A's without renumbering)."""
    from collections import defaultdict
    parent = {c: p for p in doc.root.iter() for c in p}
    buckets: dict[tuple[int, str], list[int]] = defaultdict(list)
    holder: dict[tuple[int, str], str] = {}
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
        holder[key] = p.tag
    offenders = []
    for key, ids in buckets.items():
        if len(ids) != len(set(ids)):
            offenders.append(f"<{holder[key]}>/<{key[1]}>")
    if offenders:
        return False, f"duplicate list ids in: {', '.join(offenders[:6])}"
    return True, "no duplicate ids within any list"


def check_clipslot_scene_consistency(doc: als.AlsDoc) -> tuple[bool, str]:
    """EVERY per-scene slot list must have exactly #scenes entries.

    Not just the track's top-level session list — each device-rack chain has
    its own ClipSlotList, and group tracks a GroupTrackSlot list, all sized to
    the scene count. A merge that appends B's tracks (built for fewer scenes)
    leaves these short and Live rejects with 'slot count mismatch'."""
    n_scenes = len(doc.liveset.findall("Scenes/Scene"))
    # A valid per-scene slot list is either EMPTY (0, e.g. an unfrozen track's
    # FreezeSequencer) or exactly #scenes. Partial counts are what Live rejects.
    bad = 0
    total = 0
    for csl in doc.root.iter("ClipSlotList"):
        n = len(csl.findall("ClipSlot"))
        total += 1
        if n not in (0, n_scenes):
            bad += 1
    for el in doc.root.iter():
        if el.tag == "Slots" and el.find("GroupTrackSlot") is not None:
            total += 1
            if len(el.findall("GroupTrackSlot")) not in (0, n_scenes):
                bad += 1
    if bad:
        return False, (f"{bad}/{total} slot lists are partial (not 0 or "
                       f"{n_scenes})")
    return True, f"all {total} slot lists are 0 or {n_scenes} (scenes)"


def check_send_uniformity(doc: als.AlsDoc) -> tuple[bool, str]:
    """Every non-return track has the same number of send holders = #returns."""
    returns = [t for t in doc.tracks if t.tag == "ReturnTrack"]
    n_ret = len(returns)
    bad = []
    for t in doc.tracks:
        if t.tag == "ReturnTrack":
            continue
        n = len(t.findall("DeviceChain/Mixer/Sends/TrackSendHolder"))
        if n != n_ret:
            bad.append(n)
    if bad:
        return False, f"{len(bad)} tracks have != {n_ret} sends"
    return True, f"all non-return tracks have {n_ret} sends (#returns={n_ret})"


def tier1(path: str) -> bool:
    print(f"# Tier 1 validation: {path}")
    ok, msg = check_reparse(path)
    print(f"  [{'PASS' if ok else 'FAIL'}] reparse: {msg}")
    if not ok:
        return False
    doc = als.load(path, check_version=False)
    all_ok = ok
    for fn in (check_version, check_no_dup_ids, check_no_dup_list_ids,
               check_no_dangling, check_watermark, check_send_uniformity,
               check_clipslot_scene_consistency):
        ok, msg = fn(doc)
        all_ok = all_ok and ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {fn.__name__}: {msg}")
    print(f"  => TIER 1 {'PASS' if all_ok else 'FAIL'}")
    return all_ok


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--tier1":
        ok = all(tier1(p) for p in sys.argv[2:])
        sys.exit(0 if ok else 1)
    for p in sys.argv[1:]:
        doc = als.load(p, check_version=False)
        r = check_sends_unused(doc)
        print(f"# {p}")
        print(f"  total send holders     : {r['n_sends']}")
        print(f"  sends above silent min : {r['manual_above_min']}")
        for name, val in r["manual_examples"]:
            print(f"      {name!r}: Manual={val}")
        print(f"  automated send levels  : {r['automated_sends']}")
        print(f"  => SENDS UNUSED        : {r['unused']}")
        print()
