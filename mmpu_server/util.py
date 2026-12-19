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

"""Small helpers shared by the importer and the web server: regions, text and date formatting."""

from __future__ import annotations

import datetime
import html
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Regions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Region:
    """One of the four regional versions of the service."""
    code: str             # JP / US / EU / AS
    area: int             # value of the `area` / `areav` form fields for this region
    image_folder: str     # folder its pages load images from (img, img_us, img_eu)
    japanese: bool        # True when its pages are written in Japanese
    utc_offset_hours: int  # used to print upload dates the way this region's server did


REGIONS = {
    "JP": Region("JP", 0, "img", True, 9),
    "US": Region("US", 1, "img_us", False, -8),
    "EU": Region("EU", 2, "img_eu", False, 0),
    "AS": Region("AS", 3, "img", True, 9),
}
REGION_BY_AREA = {region.area: region for region in REGIONS.values()}

# rom_type sent by the game to ROCKMAN-TOP.php (values from the ROCKMAN-TOP2 debug page):
# 0 JP, 1 US, 2 EU, 10 "VEGAS" (US build), 11 CHJ (Asia), 12 CHU, 13 EUB.
REGION_CODE_BY_ROM_TYPE = {0: "JP", 1: "US", 2: "EU", 3: "AS", 10: "US", 11: "AS", 12: "US", 13: "EU"}


def region_for_area(area_value, default_code: str = "US") -> Region:
    """Map an `area`/`areav` form value to a Region; unknown values give the default region."""
    try:
        area_number = int(area_value)
    except (TypeError, ValueError):
        return REGIONS[default_code]
    return REGION_BY_AREA.get(area_number, REGIONS[default_code])


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

_ASCII_ALPHANUMERIC = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_FULLWIDTH_BY_ASCII = {character: chr(ord(character) + 0xFEE0) for character in _ASCII_ALPHANUMERIC}


def fullwidth(text) -> str:
    """Convert ASCII digits and letters to their full-width forms, which is how the Japanese
    pages print numbers ("128KB" -> "１２８ＫＢ"). Punctuation such as . / - is left alone."""
    return "".join(_FULLWIDTH_BY_ASCII.get(character, character) for character in str(text))


def html_name(text: str) -> str:
    """HTML-escape a level name and turn spaces into &nbsp;, as the original lists did."""
    return html.escape(text or "", quote=False).replace(" ", "&nbsp;")


def sum16(data: bytes) -> int:
    """The download checksum the game verifies: the 16-bit sum of every byte
    (the same value HxD calls "Checksum-16")."""
    return sum(data) & 0xFFFF


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------


def local_date(utc_time: datetime.datetime, region: Region) -> datetime.date:
    """The calendar date a UTC moment fell on for that region's server."""
    return (utc_time + datetime.timedelta(hours=region.utc_offset_hours)).date()


def format_list_date(date: datetime.date | None, region: Region) -> str:
    """A date as the DOWNLOAD and STATUS lists print it: M/D/YYYY in the US, D/M/YYYY in Europe,
    YYYY/M/D in Japan and Asia."""
    if date is None:
        return "--/--/----"
    if region.japanese:
        return f"{date.year}/{date.month}/{date.day}"
    if region.code == "EU":
        return f"{date.day}/{date.month}/{date.year}"
    return f"{date.month}/{date.day}/{date.year}"


def format_detail_date(date: datetime.date | None, region: Region) -> str:
    """A date as a DOWN2 detail page prints it (full-width digits on Japanese pages)."""
    text = format_list_date(date, region)
    return fullwidth(text) if region.japanese else text


def parse_date(value) -> datetime.date | None:
    """Read a stored YYYY-MM-DD date, or return None if there is none."""
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def current_timestamp() -> int:
    """Value for the `t=` cache-buster the original pages put on every link."""
    return int(datetime.datetime.now(datetime.timezone.utc).timestamp())
