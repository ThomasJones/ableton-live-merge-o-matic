"""
alsdiff.py — structural diff between two `.als` trees.

Primary use: hand it the original B and an Insert-Silence-shifted B (same
project, only the timeline moved) and read off, as ground truth, exactly which
fields Ableton shifts and by how much. This is the oracle that defines the
spec for shift_times, and the seed of the Tier-3 differential validator.

Assumes the two trees have the SAME structure (Insert Silence does not add or
remove elements or change IDs). If structure diverges, it reports that too.

Usage:
    python3 alsdiff.py <a.als> <b.als>
        --> summary of changed (tag, attribute) pairs with delta stats
"""

from __future__ import annotations

import sys
from collections import defaultdict
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

import als


def _as_float(s: str) -> float | None:
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


@dataclass
class AttrChange:
    count: int = 0
    deltas: set[float] = field(default_factory=set)   # numeric deltas seen
    nonnum: int = 0                                    # non-numeric changes
    examples: list[tuple[str, str]] = field(default_factory=list)  # (old,new)


def diff(path_a: str, path_b: str) -> None:
    doc_a = als.load(path_a, check_version=False)
    doc_b = als.load(path_b, check_version=False)

    a_elems = list(doc_a.root.iter())
    b_elems = list(doc_b.root.iter())

    print(f"# alsdiff")
    print(f"  A: {path_a}")
    print(f"  B: {path_b}")
    print(f"  element count A={len(a_elems)} B={len(b_elems)}")
    if len(a_elems) != len(b_elems):
        print("  !! element counts differ — structure changed, parallel walk "
              "may misalign. Showing what aligns until first divergence.")

    # (tag, attr) -> AttrChange
    changes: dict[tuple[str, str], AttrChange] = defaultdict(AttrChange)
    tag_mismatch = 0

    for ea, eb in zip(a_elems, b_elems):
        if ea.tag != eb.tag:
            tag_mismatch += 1
            continue
        keys = set(ea.attrib) | set(eb.attrib)
        for k in keys:
            va = ea.attrib.get(k)
            vb = eb.attrib.get(k)
            if va == vb:
                continue
            ch = changes[(ea.tag, k)]
            ch.count += 1
            fa, fb = _as_float(va), _as_float(vb)
            if fa is not None and fb is not None:
                ch.deltas.add(round(fb - fa, 6))
            else:
                ch.nonnum += 1
            if len(ch.examples) < 3:
                ch.examples.append((va, vb))

    if tag_mismatch:
        print(f"  !! {tag_mismatch} tag mismatches during parallel walk")

    print(f"\n## Changed (tag, attribute) pairs: {len(changes)}\n")
    # Sort: numeric-shift fields first, by count desc
    def sortkey(item):
        (tag, attr), ch = item
        return (-ch.count, tag, attr)

    for (tag, attr), ch in sorted(changes.items(), key=sortkey):
        deltas = sorted(ch.deltas)
        if len(deltas) <= 4:
            dstr = ", ".join(str(d) for d in deltas)
        else:
            dstr = f"{deltas[0]} .. {deltas[-1]} ({len(deltas)} distinct)"
        note = f"  [{ch.nonnum} non-numeric]" if ch.nonnum else ""
        print(f"  {tag}/@{attr:14s} x{ch.count:<6d} delta(s): {dstr}{note}")
        if ch.nonnum:
            for old, new in ch.examples:
                print(f"        e.g. {old!r} -> {new!r}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    diff(sys.argv[1], sys.argv[2])
