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


if __name__ == "__main__":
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
