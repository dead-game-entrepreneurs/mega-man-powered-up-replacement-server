# Mega Man Powered Up replacement server
# Copyright (C) 2026 Greg Maxwell
#
# This program is free software: you can redistribute it and/or modify it under the terms of
# the GNU General Public License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
# without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

"""Reading what the game's browser sends.

The "Capcom Portable Browser" built into the game is not a normal web browser, so a few things
are done by hand here instead of by aiohttp. All of it comes from the decrypted game code
(see "EBOOT Network Analysis.md" in the research folder):

* Uploads are multipart bodies with bare LF line endings and **no closing boundary**, which
  standard multipart parsers reject.
* Text that is not plain ASCII (a level name, for example) is sent as Shift-JIS, not UTF-8.
* The console ID field is renamed on the wire: a hidden input called `koide` is sent as `kode`
  and one called `koike` as `koke`. The value is an encoded copy of the console's OpenPSID.
"""

from __future__ import annotations

import base64
import binascii
from urllib.parse import unquote_to_bytes

from .util import sum16

# Every name the console ID can arrive under: the two the browser actually sends, and the two
# names used in the HTML (kept in case some build or tool sends them unchanged).
CONSOLE_ID_FIELD_NAMES = ("kode", "koke", "koide", "koike")

# XOR keys the game uses to hide the OpenPSID inside the console ID (EBOOT 0x25e0ad and 0x25e0bf).
CONSOLE_ID_KEY_INNER = bytes.fromhex("24f06a6149df45ae9e34696096352d6f138c")
CONSOLE_ID_KEY_OUTER = bytes.fromhex("11003f00d7b7c9e9fb3e107ec97e5d5a731b379a")

OPEN_PSID_LENGTH = 16


def decode_console_id(value: str) -> bytes | None:
    """Turn the console ID the game sends into the console's 16-byte OpenPSID.

    The game builds the ID as: OpenPSID + its 16-bit sum, XOR the inner key, + the 16-bit sum
    of that, XOR the outer key, then base64. The same 16 bytes are written at 0x53-0x62 of
    every level the console saves, so the result links a player to their archived levels.
    Returns None for anything that is not a valid ID (including the literal "0" the game sends
    on its very first request).
    """
    try:
        outer = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(outer) != len(CONSOLE_ID_KEY_OUTER):
        return None
    with_inner_checksum = bytes(byte ^ key for byte, key in zip(outer, CONSOLE_ID_KEY_OUTER))
    masked, outer_checksum = with_inner_checksum[:-2], int.from_bytes(with_inner_checksum[-2:], "big")
    if sum16(masked) != outer_checksum:
        return None
    unmasked = bytes(byte ^ key for byte, key in zip(masked, CONSOLE_ID_KEY_INNER))
    open_psid, inner_checksum = unmasked[:OPEN_PSID_LENGTH], int.from_bytes(unmasked[OPEN_PSID_LENGTH:], "big")
    if sum16(open_psid) != inner_checksum:
        return None
    return open_psid


def encode_console_id(open_psid: bytes) -> str:
    """The console ID a console with this OpenPSID sends (the reverse of decode_console_id).
    Used by the tests to act like a real console."""
    inner = open_psid + sum16(open_psid).to_bytes(2, "big")
    masked = bytes(byte ^ key for byte, key in zip(inner, CONSOLE_ID_KEY_INNER))
    outer = masked + sum16(masked).to_bytes(2, "big")
    return base64.b64encode(bytes(byte ^ key for byte, key in zip(outer, CONSOLE_ID_KEY_OUTER))).decode()


def decode_text(raw: bytes) -> str:
    """Bytes of a form value as text: UTF-8 if it is valid UTF-8, otherwise Shift-JIS
    (the browser converts non-ASCII text to Shift-JIS before sending it)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp932", errors="replace")


def parse_urlencoded(body: bytes) -> list[tuple[str, str]]:
    """Split `name=value&name=value` (a query string or a form POST body) into pairs.
    `+` means a space; %XX escapes are undone byte by byte and then decoded with decode_text."""
    pairs = []
    for field in body.split(b"&"):
        if not field:
            continue
        raw_name, _, raw_value = field.partition(b"=")
        name = decode_text(unquote_to_bytes(raw_name.replace(b"+", b" ")))
        value = decode_text(unquote_to_bytes(raw_value.replace(b"+", b" ")))
        pairs.append((name, value))
    return pairs


def boundary_from_content_type(content_type: str) -> bytes | None:
    """The `boundary=` parameter of a multipart Content-Type header, or None."""
    for parameter in content_type.split(";")[1:]:
        key, _, value = parameter.strip().partition("=")
        if key.lower() == "boundary" and value:
            return value.strip('"').encode("latin-1")
    return None


def strip_one_line_ending(data: bytes) -> bytes:
    """Remove a single trailing CRLF or LF."""
    if data.endswith(b"\r\n"):
        return data[:-2]
    if data.endswith(b"\n"):
        return data[:-1]
    return data


def parse_multipart(body: bytes, boundary: bytes) -> tuple[list[tuple[str, str]], dict[str, bytes]]:
    """Parse a multipart/form-data body the way the game writes it, and also the standard way.

    Returns (text fields as (name, value) pairs, {file field name: raw bytes}).
    The game's format: parts start with `--boundary`, lines end with LF, and the body stops
    right after the last byte of the file (no closing `--boundary--`). A part that is followed
    by another delimiter loses the one line ending before that delimiter; the game's final file
    part has none, so its bytes are kept exactly as sent.
    """
    delimiter = b"--" + boundary
    segments = body.split(delimiter)
    text_fields: list[tuple[str, str]] = []
    files: dict[str, bytes] = {}
    # segments[0] is whatever came before the first delimiter (normally nothing).
    for index, segment in enumerate(segments[1:], start=1):
        if segment.startswith(b"--"):
            break   # the standard closing delimiter "--boundary--"
        is_followed_by_delimiter = index < len(segments) - 1
        if segment.startswith(b"\r\n"):
            segment = segment[2:]
        elif segment.startswith(b"\n"):
            segment = segment[1:]
        header_end = segment.find(b"\r\n\r\n")
        separator_length = 4
        lf_header_end = segment.find(b"\n\n")
        if lf_header_end != -1 and (header_end == -1 or lf_header_end < header_end):
            header_end, separator_length = lf_header_end, 2
        if header_end == -1:
            continue
        headers = segment[:header_end].decode("latin-1")
        content = segment[header_end + separator_length:]
        if is_followed_by_delimiter:
            content = strip_one_line_ending(content)
        name, filename = disposition_names(headers)
        if name is None:
            continue
        if filename is not None or name == "UserFile":
            files[name] = content
        else:
            text_fields.append((name, decode_text(content)))
    return text_fields, files


def disposition_names(headers: str) -> tuple[str | None, str | None]:
    """The `name` and `filename` from a part's Content-Disposition header (None if absent)."""
    name = filename = None
    for line in headers.splitlines():
        if not line.lower().startswith("content-disposition:"):
            continue
        for parameter in line.split(";")[1:]:
            key, _, value = parameter.strip().partition("=")
            value = value.strip().strip('"')
            if key.lower() == "name":
                name = value
            elif key.lower() == "filename":
                filename = value
    return name, filename
