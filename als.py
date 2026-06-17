"""
als.py — core helpers for reading/writing Ableton Live 11 `.als` files.

An `.als` is gzip-compressed XML. This module keeps the low-level concerns
(decompress, parse, re-gzip, locate key sections) in one place so the
inspection and merge logic can build on top of it without re-deriving the
schema each time.

Target Live build: 11.3.3 (MinorVersion="11.0_11300"). The functions here
assert the version so we fail loudly if handed a file from another build.

Nothing in here mutates the input files. Loading returns an in-memory
ElementTree; writing always goes to a new path.
"""

from __future__ import annotations

import gzip
from dataclasses import dataclass
from xml.etree import ElementTree as ET

EXPECTED_MINOR_VERSION = "11.0_11300"
EXPECTED_CREATOR_PREFIX = "Ableton Live 11.3"


@dataclass
class AlsDoc:
    """A loaded `.als`: the parsed tree plus convenient handles."""

    path: str
    tree: ET.ElementTree

    @property
    def root(self) -> ET.Element:  # <Ableton>
        return self.tree.getroot()

    @property
    def liveset(self) -> ET.Element:
        return self.root.find("LiveSet")

    @property
    def major_version(self) -> str:
        return self.root.get("MajorVersion", "")

    @property
    def minor_version(self) -> str:
        return self.root.get("MinorVersion", "")

    @property
    def creator(self) -> str:
        return self.root.get("Creator", "")

    # --- key sections -----------------------------------------------------

    @property
    def tracks(self) -> ET.Element:
        """The <Tracks> container (regular/group/return tracks)."""
        return self.liveset.find("Tracks")

    @property
    def master_track(self) -> ET.Element:
        """The Main/Master track — holds the tempo automation envelope."""
        return self.liveset.find("MasterTrack")

    @property
    def locators(self) -> ET.Element:
        """The global <Locators> container."""
        return self.liveset.find("Locators")

    @property
    def transport(self) -> ET.Element:
        return self.liveset.find("Transport")


def load(path: str, *, check_version: bool = True) -> AlsDoc:
    """Decompress and parse an `.als` into an AlsDoc."""
    with gzip.open(path, "rb") as f:
        tree = ET.parse(f)
    doc = AlsDoc(path=path, tree=tree)
    if check_version:
        assert_version(doc)
    return doc


def assert_version(doc: AlsDoc) -> None:
    """Fail loudly unless this is the locked Live 11.3.x build."""
    if doc.minor_version != EXPECTED_MINOR_VERSION:
        raise ValueError(
            f"{doc.path}: MinorVersion={doc.minor_version!r}, "
            f"expected {EXPECTED_MINOR_VERSION!r} (Live 11.3.3)"
        )
    if not doc.creator.startswith(EXPECTED_CREATOR_PREFIX):
        raise ValueError(
            f"{doc.path}: Creator={doc.creator!r}, "
            f"expected prefix {EXPECTED_CREATOR_PREFIX!r}"
        )


def save(doc: AlsDoc, out_path: str) -> None:
    """Re-gzip the tree to a NEW `.als`. Refuses to overwrite the source."""
    if out_path == doc.path:
        raise ValueError("refusing to overwrite the input file")
    xml_bytes = ET.tostring(doc.root, encoding="utf-8", xml_declaration=True)
    with gzip.open(out_path, "wb") as f:
        f.write(xml_bytes)


def out_path_for(input_path: str, suffix: str = "_MERGED") -> str:
    """Build a sibling output path with a consistent suffix.

    e.g. ".../Foo.als" + "_MERGED" -> ".../Foo_MERGED.als". Never returns the
    input path; `save` additionally refuses to overwrite an input.
    """
    if input_path.endswith(".als"):
        stem = input_path[: -len(".als")]
    else:
        stem = input_path
    return f"{stem}{suffix}.als"
