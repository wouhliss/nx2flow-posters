"""Builders for small synthetic game files and pictures used by the tests."""

from __future__ import annotations

import io
import struct
import zipfile
import zlib
from pathlib import Path

from PIL import Image


def image_bytes(width: int, height: int, colour=(200, 30, 30), *, fmt: str = "PNG", alpha: int | None = None) -> bytes:
    mode = "RGBA" if alpha is not None else "RGB"
    fill = (*colour, alpha) if alpha is not None else colour
    image = Image.new(mode, (width, height), fill)
    # Add a contrasting stripe so crops/compositions are distinguishable.
    for x in range(width // 2, width):
        image.putpixel((x, height // 2), (30, 30, 220, 255) if mode == "RGBA" else (30, 30, 220))
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


def make_nacp(title: str, publisher: str, version: str = "1.0.0", *, compressed: bool = False) -> bytes:
    if len(version.encode()) > 15:
        raise ValueError("version is at most 15 bytes")
    data = bytearray(0x4000)
    count = 32 if compressed else 16
    entries = bytearray(count * 0x300)
    title_b = title.encode("utf-8")[:0x1FF]
    pub_b = publisher.encode("utf-8")[:0xFF]
    entries[0 : len(title_b)] = title_b
    entries[0x200 : 0x200 + len(pub_b)] = pub_b
    if compressed:
        compressor = zlib.compressobj(level=9, wbits=-15)
        packed = compressor.compress(bytes(entries)) + compressor.flush()
        data[0:2] = struct.pack("<H", len(packed))
        data[2 : 2 + len(packed)] = packed
        data[0x3215] = 1
    else:
        data[0 : len(entries)] = entries
    ver_b = version.encode()[:15]
    data[0x3060 : 0x3060 + len(ver_b)] = ver_b
    return bytes(data)


def make_npdm(title_id_hex: str, *, extra: int = 0) -> bytes:
    size = 0x100 + extra
    data = bytearray(size)
    data[0:4] = b"META"
    struct.pack_into("<I", data, 0x70, 0x80)
    struct.pack_into("<I", data, 0x74, 0x18)
    data[0x80:0x84] = b"ACI0"
    struct.pack_into("<Q", data, 0x80 + 0x10, int(title_id_hex, 16))
    return bytes(data)


def make_nup(
    title_id_hex: str,
    title: str,
    publisher: str,
    *,
    version: str = "1.0.0",
    icon: bytes | None = None,
    update_title_id_hex: str | None = None,
    update_version: int = 1,
    with_nacp: bool = False,
    with_facts: bool = True,
) -> bytes:
    """A minimal NUP container the tool and nx2-flow's menu can read."""
    packages: list[dict] = []

    def block(title_value: int, pkg_version: int, kind: int, facts: list[tuple[int, bytes]]) -> dict:
        encoded = b"".join(struct.pack("<HHI", fact_kind, 0, len(payload)) + payload for fact_kind, payload in facts)
        return {"title": title_value, "version": pkg_version, "kind": kind, "block": encoded}

    if with_facts:
        facts = [
            (0, make_npdm(title_id_hex)),  # NPDM starts with META
            (3, version.encode()),
            (4, title.encode()),
            (5, publisher.encode()),
        ]
        if with_nacp:
            facts.insert(1, (1, make_nacp(title, publisher, version)))
        if icon:
            facts.insert(2, (2, icon))
    else:
        facts = []
    packages.append(block(int(title_id_hex, 16), 0, 0, facts))
    if update_title_id_hex:
        update_bits = (int(title_id_hex, 16) | 0x800) if update_title_id_hex == "auto" else int(update_title_id_hex, 16)
        packages.append(block(update_bits, update_version, 1, [
            (0, make_npdm(title_id_hex)),
            (3, f"{version}.{update_version}".encode()),
        ]))

    toc_at = 0x80
    toc_size = 0x30 + len(packages) * 0x40
    meta_at = toc_at + toc_size
    toc = bytearray(toc_size)
    toc[0:4] = b"TOC\x01"
    blocks = bytearray()
    for index, pkg in enumerate(packages):
        pos = 0x30 + index * 0x40
        struct.pack_into("<Q", toc, pos, pkg["title"])
        struct.pack_into("<I", toc, pos + 0x14, pkg["version"])
        toc[pos + 0x18] = pkg["kind"]
        struct.pack_into("<Q", toc, pos + 0x20, meta_at + len(blocks))
        struct.pack_into("<I", toc, pos + 0x28, len(pkg["block"]))
        blocks += pkg["block"]
    head = bytearray(0x80)
    head[0:4] = b"NUP\x01"
    struct.pack_into("<Q", head, 8, toc_at)
    struct.pack_into("<Q", head, 16, toc_size)
    struct.pack_into("<I", head, 0x48, len(packages))
    return bytes(head) + bytes(toc) + bytes(blocks)


def make_nsp(title_id_hex: str) -> bytes:
    """A minimal PFS0 whose ticket name carries title_id_hex."""
    ticket = (title_id_hex + "0" * 16 + ".tik").encode("ascii")
    assert len(ticket) == 36
    names = ticket + b"\x00"
    header = bytearray(16)
    header[0:4] = b"PFS0"
    struct.pack_into("<I", header, 4, 1)
    struct.pack_into("<I", header, 8, len(names))
    entry = struct.pack("<QQII", 0, 0, 0, 0)
    return bytes(header) + entry + names


def make_game_folder(
    path: Path,
    title_id_hex: str,
    title: str,
    publisher: str,
    *,
    info: bool = True,
    nacp: bool = False,
    icon: bytes | None = None,
    compressed_nacp: bool = False,
) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "exefs").mkdir(exist_ok=True)
    (path / "exefs" / "main").write_bytes(b"dummy program")
    (path / "exefs" / "main.npdm").write_bytes(make_npdm(title_id_hex))
    (path / "romfs.bin").write_bytes(b"fake romfs")
    if info:
        (path / "info.txt").write_text(
            f"title_id={title_id_hex}\ntitle={title}\npublisher={publisher}\nversion=1.0.0\n",
            encoding="utf-8",
        )
    if nacp:
        (path / "control.nacp").write_bytes(make_nacp(title, publisher, "2.0.0", compressed=compressed_nacp))
    if icon is not None:
        (path / "icon.jpg").write_bytes(icon)
    return path


def make_tdb_xml(entries: list[dict]) -> bytes:
    """Build a GameTDB-like XML document from dictionaries."""
    parts = ['<?xml version="1.0" encoding="UTF-8"?>', '<datafile>', '<SwitchTDB version="20260101000000" filter="EN" games="%d"/>' % len(entries)]
    for entry in entries:
        code = entry["code"]
        name = entry.get("name", entry.get("title", code))
        attrs = f' name="{_xml_escape(name)}"'
        parts.append(f"<game{attrs}>")
        parts.append(f"<id>{code}</id>")
        parts.append("<type>Switch</type>")
        parts.append(f"<region>{entry.get('region', 'USA')}</region>")
        parts.append(f"<languages>{entry.get('languages', 'EN')}</languages>")
        locales = entry.get("locales") or {"EN": {"title": entry.get("title", name), "synopsis": entry.get("synopsis", "")}}
        for lang, loc in locales.items():
            synopsis = loc.get("synopsis", "")
            syn_xml = f"<synopsis>{_xml_escape(synopsis)}</synopsis>" if synopsis else "<synopsis/>"
            parts.append(f'<locale lang="{lang}"><title>{_xml_escape(loc.get("title", ""))}</title>{syn_xml}</locale>')
        if entry.get("developer"):
            parts.append(f"<developer>{_xml_escape(entry['developer'])}</developer>")
        if entry.get("publisher"):
            parts.append(f"<publisher>{_xml_escape(entry['publisher'])}</publisher>")
        date = entry.get("date", {"year": "2020", "month": "1", "day": "2"})
        attrs_date = " ".join(f'{k}="{v}"' for k, v in date.items())
        parts.append(f"<date {attrs_date}/>")
        if entry.get("genres"):
            parts.append(f"<genre>{','.join(entry['genres'])}</genre>")
        parts.append(f'<input players="{entry.get("players", "1")}"/>')
        parts.append(f'<wi-fi players="{entry.get("wifi", "0")}"/>')
        parts.append('<mode tv="true" handheld="true" tabletop="false"/>')
        for key, value in entry.get("ratings", {}).items():
            parts.append(f'<rating_{key} value="{_xml_escape(value)}"/>')
        for key, value in entry.get("descriptors", {}).items():
            parts.append(f'<descriptor_{key} value="{_xml_escape(value)}"/>')
        parts.append("</game>")
    parts.append("</datafile>")
    return "\n".join(parts).encode("utf-8")


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def make_tdb_zip(entries: list[dict]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("switchtdb.xml", make_tdb_xml(entries))
    return buffer.getvalue()


def write_tdb_cache(cache_dir: Path, entries: list[dict]) -> Path:
    path = cache_dir / "gametdb" / "switchtdb.zip"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(make_tdb_zip(entries))
    return path


def disc_header(code: str, title: bytes, *, wii: bool) -> bytes:
    head = bytearray(0x440)
    head[:6] = code.encode()
    if wii:
        head[0x18:0x1C] = b"\x5d\x1c\x9e\xa3"
    else:
        head[0x1C:0x20] = b"\xc2\x33\x9f\x3d"
    head[0x20 : 0x20 + len(title)] = title
    return bytes(head)


def make_wbfs(header: bytes) -> bytes:
    return (b"WBFS" + bytes(4) + bytes([9, 21])).ljust(512, b"\0") + header


def make_rvz(header: bytes, *, wii: bool) -> bytes:
    return b"RVZ\x01" + bytes(0x44) + struct.pack(">IIII", 2 if wii else 1, 5, 5, 0) + header[:0x80] + bytes(0x40)


def make_gcz(header: bytes, *, packed: bool = True) -> bytes:
    block = header.ljust(0x8000, b"\0")
    data = zlib.compress(block) if packed else block
    return struct.pack("<IIQQIIQI", 0xB10BC001, 0, len(data), len(block), len(block), 1, 0 if packed else 1 << 63, 0) + data


def make_tgc(header: bytes) -> bytes:
    return struct.pack(">III", 0xAE0F38A2, 0, 0x8000).ljust(0x8000, b"\0") + header


def make_wad(code: str) -> bytes:
    head = struct.pack(">I4sIIII", 0x20, b"Is\0\0", 0xA00, 0, 0x2A4, 0x208).ljust(0x40, b"\0")
    return head + bytes(0xA00) + bytes(0x2C0) + (bytes(0x18C) + bytes.fromhex("00010001") + code.encode()).ljust(0x208, b"\0")
