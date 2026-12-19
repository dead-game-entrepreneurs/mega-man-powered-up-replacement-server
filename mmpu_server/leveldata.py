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

"""Reading the header of a level file (see Documentation/Level Data Structure.txt)."""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass

# Bit N of the little-endian 32-bit value at offset 0x00 means player N is allowed.
PLAYER_NAMES = [
    "MEGA MAN", "CUTMAN", "GUTSMAN", "ICEMAN", "BOMBMAN", "FIREMAN", "ELECMAN", "TIMEMAN",
    "OILMAN", "MEGA MAN S", "MEGA MAN C", "MEGA", "ROLL", "PROTOMAN", "NINJA ROLL", "VALENTINE ROLL",
    "MEGA MAN 8 ROLL", "SPORTS ROLL", "KNIGHT ROLL", "RAINY DAY ROLL", "STRAW ROLL", "VACATION ROLL",
    "SUMMER ROLL", "HALLOWEEN ROLL", "ALLEY CAT ROLL", "ROLL CLAUSE",
]
# Byte at offset 0x04.
BOSS_NAMES = {0: "CUTMAN", 1: "GUTSMAN", 2: "ICEMAN", 3: "BOMBMAN", 4: "FIREMAN", 5: "ELECMAN",
              6: "TIMEMAN", 7: "OILMAN", 0x80: "PARTY BALL"}
# Byte at offset 0x05 (0x20..0x3F are the "SPECIAL" variants).
SCENERY_PACK_NAMES = [
    "CUT STARTER", "GUTS STARTER", "ICE STARTER", "BOMB STARTER", "FIRE STARTER", "ELEC STARTER",
    "TIME STARTER", "OIL STARTER", "CUT EXTRA", "GUTS EXTRA", "ICE EXTRA", "BOMB EXTRA", "FIRE EXTRA",
    "ELEC EXTRA", "TIME EXTRA", "OIL EXTRA", "ELEMENTAL SPECIAL", "TRANS SPECIAL", "GROUND SPECIAL",
    "ACTION SPECIAL", "OLD CUT", "OLD GUTS", "OLD ICE", "OLD BOMB", "OLD FIRE", "OLD ELEC", "OLD TIME",
    "OLD OIL", "HALLOWEEN SPECIAL", "CHRISTMAS SPECIAL", "GHOSTS N' GOBLINS SPECIAL", "WEIRD JAPAN SPECIAL",
]
# Byte at offset 0x06.
ENEMY_PACK_NAMES = ([f"BASIC PACK {number}" for number in range(1, 9)]
                    + [f"COMMON PACK {number}" for number in range(1, 9)]
                    + [f"FINE PACK {number}" for number in range(1, 17)])

LEVEL_NAME_START, LEVEL_NAME_END = 0x22, 0x53
# 16 bytes that stay the same for every level saved by one player: used to recognise creators.
# The game writes the console's OpenPSID here, the same value its console ID decodes to.
CREATOR_HASH_RANGE = slice(0x53, 0x63)
# The sceRtc tick (64-bit little-endian) of the moment the level was created.
CREATION_TICK_OFFSET = 0x18
# A user level as the game uploads it: 32,288 bytes of stage data + 0x1E0 bytes of padding.
USER_LEVEL_SIZE = 32768
HEX_DIGITS = "0123456789ABCDEF"


def map_key_for(data: bytes) -> str | None:
    """The map_key the game sends with an upload, worked out from the level file itself.

    It is base64 of the creator's OpenPSID (0x53..0x62, 24 characters ending "==") followed by
    the 16 hex digits of the creation tick at 0x18, uppercase and least significant digit
    first. The game also sends it as the m[] value of a rating, so it identifies a level save:
    the same key means the same level, uploaded twice. None if the file is too short.
    """
    if len(data) < CREATOR_HASH_RANGE.stop:
        return None
    tick = struct.unpack_from("<Q", data, CREATION_TICK_OFFSET)[0]
    reversed_hex = "".join(HEX_DIGITS[(tick >> (4 * digit)) & 0xF] for digit in range(16))
    return base64.b64encode(data[CREATOR_HASH_RANGE]).decode() + reversed_hex


@dataclass
class LevelHeader:
    """The fields of a level file the server needs for its lists."""
    players: list[str]
    player_label: str        # "MEGA MAN S", or "MEGA MAN etc" when several players are allowed
    boss: str
    scenery_pack: str
    enemy_pack: str
    name: str
    creator_hash: bytes


def parse_header(data: bytes) -> LevelHeader:
    """Decode the players, boss, packs, name and creator hash from a level file."""
    if len(data) < CREATOR_HASH_RANGE.stop:
        raise ValueError("level file too short")

    player_bits = int.from_bytes(data[0:4], "little")
    players = [name for bit, name in enumerate(PLAYER_NAMES) if player_bits >> bit & 1]
    if players:
        player_label = players[0] + (" etc" if len(players) > 1 else "")
    else:
        player_label = PLAYER_NAMES[0]

    boss = BOSS_NAMES.get(data[4], BOSS_NAMES.get(data[4] & 0x87, "CUTMAN"))

    scenery_byte = data[5]
    scenery_pack = SCENERY_PACK_NAMES[scenery_byte & 0x1F]
    if 0x20 <= scenery_byte < 0x40:
        scenery_pack = "SPECIAL " + scenery_pack

    enemy_byte = data[6]
    enemy_pack = ENEMY_PACK_NAMES[enemy_byte] if enemy_byte < len(ENEMY_PACK_NAMES) else ENEMY_PACK_NAMES[0]

    raw_name = data[LEVEL_NAME_START:LEVEL_NAME_END].split(b"\0", 1)[0]
    try:
        name = raw_name.decode("utf-8")
    except UnicodeDecodeError:
        name = raw_name.decode("shift_jis", errors="replace")

    return LevelHeader(players, player_label, boss, scenery_pack, enemy_pack, name,
                       bytes(data[CREATOR_HASH_RANGE]))
