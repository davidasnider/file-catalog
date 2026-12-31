"""Read the text of OneNote sections (.one), following Microsoft's MS-ONESTORE layout."""

import re
import struct
from pathlib import Path

ONENOTE_MIME = "application/onenote"
SECTION_SIGNATURE = bytes.fromhex("e4525c7b")
# Rich text, plain text in two versions of the format, link, and page title
TEXT_PROPERTIES = {
    0x1C001C22: "utf-16-le",
    0x1C003498: "cp1252",
    0x1C001C40: "cp1252",
    0x1C001E20: "utf-16-le",
    0x1C001CF3: "utf-16-le",
}
OBJECT_NODES = {0x2D, 0x2E, 0x41, 0x42, 0xA4, 0xA5, 0xC4, 0xC5}
ENCRYPTION_NODE = 0x7C
# Some properties that usually hold text can hold binary data instead.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0e-\x1f\ufffd]")


class _Section:
    def __init__(self, data: bytes):
        self.data = data
        self.texts: dict[str, None] = {}
        self.visited: set[int] = set()

    def number(self, code: str, at: int) -> int:
        return struct.unpack_from("<" + code, self.data, at)[0]

    def reference(self, at: int, head: int) -> tuple[int, int]:
        """Return the place and size that a node points to, stored in one of several widths."""
        code, scale = (("Q", 1), ("I", 1), ("H", 8), ("I", 8))[head >> 23 & 3]
        place = self.number(code, at) * scale
        at += struct.calcsize(code)
        code, scale = (("I", 1), ("Q", 1), ("B", 8), ("H", 8))[head >> 25 & 3]
        return place, self.number(code, at) * scale

    def read_properties(self, at: int) -> int:
        """Collect the text of a property set, and return where the set ends."""
        count = self.number("H", at)
        properties = struct.unpack_from(f"<{count}I", self.data, at + 2)
        at += 2 + 4 * count
        for prop in properties:
            kind = prop >> 26 & 31
            if 3 <= kind <= 6:  # A number of 1, 2, 4 or 8 bytes
                at += 1 << (kind - 3)
            elif kind == 7:  # A length and data
                size = self.number("I", at)
                if codec := TEXT_PROPERTIES.get(prop & 0x7FFFFFFF):
                    value = self.data[at + 4 : at + 4 + size]
                    text = value.decode(codec, errors="replace").strip("\0")
                    if not CONTROL_CHARACTERS.search(text):
                        self.texts.setdefault(re.sub(r"[\r\x0b]", "\n", text).strip())
                at += 4 + size
            elif kind in (9, 11, 13):  # A count of references
                at += 4
            elif kind == 16:  # A list of property sets
                sets = self.number("I", at)
                at += 8 if sets else 4
                for _ in range(sets):
                    at = self.read_properties(at)
            elif kind == 17:
                at = self.read_properties(at)
        return at

    def read_object(self, at: int) -> None:
        """Skip the lists of references before an object's properties, then read those."""
        head = self.number("I", at)
        at += 4 + 4 * (head & 0xFFFFFF)
        if not head >> 31:
            head = self.number("I", at)
            at += 4 + 4 * (head & 0xFFFFFF)
            if head >> 30 & 1:
                at += 4 + 4 * (self.number("I", at) & 0xFFFFFF)
        self.read_properties(at)

    def read_nodes(self, at: int, size: int) -> None:
        """Follow a list of nodes through its fragments, and the lists it points to."""
        while size and at not in self.visited and at + size <= len(self.data):
            self.visited.add(at)
            node, end = at + 16, at + size - 20
            while node + 4 <= end:
                head = self.number("I", node)
                kind, length, points_to = head & 0x3FF, head >> 10 & 0x1FFF, head >> 27 & 15  # fmt: skip
                if kind in (0, 0xFF) or length < 4:
                    break
                if kind == ENCRYPTION_NODE:
                    raise ValueError("a OneNote section with a password")
                if points_to == 2:
                    self.read_nodes(*self.reference(node + 4, head))
                elif points_to == 1 and kind in OBJECT_NODES:
                    try:
                        self.read_object(self.reference(node + 4, head)[0])
                    except (struct.error, RecursionError):
                        pass  # Damaged, or an object without properties
                node += length
            at, size = self.number("Q", end), self.number("I", end + 8)


def read_onenote(file_path: str) -> str:
    """Return each different text once. This includes text from older versions of a page."""
    data = Path(file_path).read_bytes()
    if not data.startswith(SECTION_SIGNATURE) or len(data) < 1024:
        return ""  # Damaged, or the index of a notebook, which holds no notes
    section = _Section(data)
    try:
        section.read_nodes(section.number("Q", 172), section.number("I", 180))
    except (struct.error, RecursionError):
        pass  # Keep the text found before a damaged list
    return "\n".join(filter(None, section.texts))
