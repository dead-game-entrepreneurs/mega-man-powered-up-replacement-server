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

"""The HTTP server: one handler per .php page of phantom.capcom.co.jp/psp/ROCKPSP/.

Flow of a visit (see README.md for more):
    ROCKMAN-TOP.php      first page the game opens (GET, ?rom_type&lang_type&eval&koide=0)
    src/ONLINE-MAIN.php  "I accept" sends the console ID (as kode); main menu; hands out the
                         u1/u2 numbers every later page carries
    src/DNTOP.php        download menu -> src/DOWNLOAD.php lists -> src/DOWN2.php -> src/binary.php
    src/upload_file.php  upload a level
    src/STATUS.php       the player's own uploads -> src/STATUS2.php rating breakdown
    src/INFORMATION.php  news -> src/INFO00.php

All data lives in PostgreSQL (see db.py). Every database call is awaited, so one slow query
never holds up the other players.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import random
import sys
from pathlib import Path

from aiohttp import web

from . import pages
from .config import Config
from .db import Database
from .gamerequest import (CONSOLE_ID_FIELD_NAMES, boundary_from_content_type, decode_console_id,
                          parse_multipart, parse_urlencoded)
from .leveldata import USER_LEVEL_SIZE, map_key_for, parse_header
from .pages import ListRow, Session
from .util import (REGION_CODE_BY_ROM_TYPE, REGIONS, format_detail_date, format_list_date, local_date,
                   parse_date, region_for_area, sum16)

log = logging.getLogger("mmpu")

HTML_CONTENT_TYPE = "text/html; charset=UTF-8"
MAX_USER_LEVELS_LIST_LOOKAHEAD = 1   # fetch one extra row to know whether a next page exists
# The game reads every response into a 0x18000-byte buffer; anything longer is cut off.
GAME_RESPONSE_BUFFER_BYTES = 0x18000
# The game keeps at most 30 ratings on the memory card until it can send them.
MAX_RATINGS_PER_REQUEST = 30
RATING_CRITERIA = 4          # difficulty, uniqueness, size, overall

# Which uploads appear in each region's list. The captures show the "Japanese list" held
# levels uploaded from both Japanese and Asian consoles.
LIST_MEMBER_REGIONS = {"JP": ["JP", "AS"], "AS": ["JP", "AS"], "US": ["US"], "EU": ["EU"]}

# ORDER BY clause for each list. Tie-breaks match the captured lists (equal download counts:
# older level first).
LIST_ORDER = {
    pages.SORT_RELEASE: "id DESC",
    pages.SORT_DOWNLOADS: "downloads DESC, id ASC",
    pages.SORT_RATING: "(sum_overall / rating_count) DESC, rating_count DESC, id DESC",
}


class FormFields:
    """Every value the game sent with a request (query string and body together)."""

    def __init__(self, values: dict[str, list[str]], files: dict[str, bytes]):
        """Wrap the parsed values: `values` maps a field name to every value sent for it."""
        self.values = values
        self.files = files

    def text(self, name: str, default: str = "") -> str:
        """The first value of a field, or `default` if the field was not sent."""
        found = self.values.get(name)
        return found[0] if found else default

    def number(self, name: str, default: int = 0) -> int:
        """A field read as an integer, or `default` if missing or not a number."""
        try:
            return int(self.text(name, str(default)) or default)
        except ValueError:
            return default

    def console_id(self) -> str:
        """The console ID, under whichever of its names it was sent ("" if none).
        The game's first request carries a literal koide=0, which is not an ID."""
        for name in CONSOLE_ID_FIELD_NAMES:
            value = self.text(name)
            if value and value != "0":
                return value
        return ""

    def all_values(self, *names: str) -> list[str]:
        """Every value of the first of `names` that was sent (for repeated fields like m[])."""
        for name in names:
            if name in self.values:
                return self.values[name]
        return []


class MegaManService:
    """Holds the database and implements every page of the service."""

    def __init__(self, config: Config):
        """Prepare the database pool and the uploads and log folders. The pool connects when
        the web application starts (see build_app)."""
        self.config = config
        self.database = Database(config.database_url)
        (config.data_dir / "uploads").mkdir(parents=True, exist_ok=True)
        config.log_dir.mkdir(parents=True, exist_ok=True)
        self.request_log = None
        self.request_log_path = config.log_dir / "requests.log"
        if config.log_requests:
            self.request_log = self.request_log_path.open("a", encoding="utf-8")
        # Upload counts per client address for the current UTC day (see upload_allowed).
        self.upload_counts_day = None
        self.upload_counts: dict[str, int] = {}

    # ------------------------------------------------------------------
    # Request helpers
    # ------------------------------------------------------------------
    async def read_form(self, request: web.Request) -> FormFields:
        """Collect the query string and the POST body and log the request.

        Parsing is done by gamerequest.py rather than aiohttp, because the game's uploads are not
        standard multipart and its non-ASCII text is Shift-JIS (see that module)."""
        values: dict[str, list[str]] = {}
        files: dict[str, bytes] = {}
        pairs = parse_urlencoded(request.query_string.encode("latin-1", errors="replace"))
        if request.method == "POST":
            body = await request.read()
            boundary = boundary_from_content_type(request.headers.get("Content-Type", ""))
            if request.content_type.startswith("multipart/") and boundary:
                text_fields, files = parse_multipart(body, boundary)
                pairs += text_fields
            else:
                pairs += parse_urlencoded(body)
        for name, value in pairs:
            values.setdefault(name, []).append(value)
        logged_values = {name: list(found) for name, found in values.items()}
        for name, content in files.items():
            if len(content) > self.config.max_upload_bytes:
                log.warning("dropped a %d-byte upload (limit %d)", len(content), self.config.max_upload_bytes)
                files = {}
                break
            logged_values.setdefault(name, []).append(f"<{len(content)} bytes>")
        self.log_request(request, logged_values)
        return FormFields(values, files)

    def log_request(self, request: web.Request, values: dict) -> None:
        """Append one JSON line per request to data/logs/requests.log (when enabled)."""
        if not self.request_log:
            return
        interesting_headers = ("host", "user-agent", "content-type", "content-length", "cookie", "referer")
        entry = {"time": datetime.datetime.now(datetime.timezone.utc).isoformat(), "ip": request.remote,
                 "method": request.method, "path": request.path, "fields": values,
                 "headers": {name: value for name, value in request.headers.items()
                             if name.lower() in interesting_headers}}
        self.request_log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.request_log.flush()
        if self.request_log.tell() >= self.config.log_max_bytes:
            self.rotate_request_log()

    def rotate_request_log(self) -> None:
        """Move a full requests.log to requests.log.1 (replacing the older copy) and start a new
        one, so the log can't fill the disk."""
        self.request_log.close()
        self.request_log_path.replace(self.request_log_path.with_name("requests.log.1"))
        self.request_log = self.request_log_path.open("a", encoding="utf-8")

    def upload_allowed(self, address: str) -> bool:
        """Count one upload attempt from `address`; False once it is over MMPU_UPLOADS_PER_DAY
        for today. The counts live in memory and start over each UTC day or on restart."""
        if self.config.uploads_per_day <= 0:
            return True
        today = datetime.datetime.now(datetime.timezone.utc).date()
        if today != self.upload_counts_day:
            self.upload_counts_day = today
            self.upload_counts.clear()
        count = self.upload_counts.get(address, 0) + 1
        self.upload_counts[address] = count
        return count <= self.config.uploads_per_day

    @staticmethod
    def html_response(body: str) -> web.Response:
        """Send a page as UTF-8 HTML, the encoding the original pages declared. The charset must
        be in the Content-Type header: without it the game's browser assumes Shift-JIS.
        The status is always 200, the only status the game accepts."""
        encoded = body.encode("utf-8")
        if len(encoded) > GAME_RESPONSE_BUFFER_BYTES:
            log.warning("page of %d bytes is larger than the game's %d-byte buffer",
                        len(encoded), GAME_RESPONSE_BUFFER_BYTES)
        return web.Response(body=encoded, headers={"Content-Type": HTML_CONTENT_TYPE, "Cache-Control": "no-cache"})

    async def error_response(self, region_code: str = "US", checksum_error: bool = False) -> web.Response:
        """The captured error page: "Check Sum Error 01" or the generic "-3:error occurred.:-3"."""
        page_name = "error-checksum" if checksum_error else "error-generic"
        captured = await self.database.page(region_code, page_name) or "<html>error</html>"
        return self.html_response(pages.error_page(captured))

    async def captured_page_response(self, region_code: str, page_name: str, session: Session | None,
                                     **replacements) -> web.Response:
        """Send a captured page with this session's numbers filled in."""
        captured = await self.database.page(region_code, page_name)
        return self.html_response(pages.fill_capture(captured, session, **replacements))

    # ------------------------------------------------------------------
    # Users and sessions
    # ------------------------------------------------------------------
    @staticmethod
    def wants_english_pages(form: FormFields, region_code: str, switch_field: str) -> bool:
        """Whether a Japanese console should get the English version of a login or agreement
        page. The page's own language switch (`switch_field`, 1 = English) wins when it was
        sent; otherwise the PSP's system language decides: lang_type 0 is Japanese and every
        other value (English, French, German, ...) gets English. Non-Japanese regions only
        have English pages."""
        if not REGIONS[region_code].japanese:
            return False
        switch_value = form.text(switch_field)
        if switch_value in ("0", "1"):
            return switch_value == "1"
        return form.number("lang_type", form.number("langt", form.number("lng", 0))) != 0

    async def find_or_create_user(self, koike: str, region_code: str, lang_type: int) -> dict:
        """Look up a console by its console ID, registering it with fresh u1/u2 numbers if new.

        When the ID decodes to an OpenPSID, that is stored as the user's creator hash: it is the
        same 16 bytes the console wrote into every level it made, so the player gets back their
        old creator ID and sees their archived uploads under STATUS straight away."""
        open_psid = decode_console_id(koike)
        user = await self.database.one(
            "UPDATE users SET region = %s, lang_type = %s, last_seen = now(),"
            " creator_hash = COALESCE(%s, creator_hash) WHERE koike = %s RETURNING *",
            (region_code, lang_type, open_psid, koike))
        if user:
            return user
        while True:
            u1, u2 = random.randint(10_000_000, 99_999_999), random.randint(10_000_000, 99_999_999)
            # ON CONFLICT DO NOTHING returns no row when another request registered the same
            # console (or drew the same u1/u2) at the same moment; then look again.
            user = await self.database.one(
                "INSERT INTO users(koike, u1, u2, region, lang_type, creator_hash, last_seen)"
                " VALUES (%s, %s, %s, %s, %s, %s, now()) ON CONFLICT DO NOTHING RETURNING *",
                (koike, u1, u2, region_code, lang_type, open_psid))
            if user is None:
                user = await self.database.one("SELECT * FROM users WHERE koike = %s", (koike,))
            if user is not None:
                return user

    async def user_by_console_id(self, koike: str) -> dict | None:
        """The registered user for a console ID, or None."""
        return await self.database.one("SELECT * FROM users WHERE koike = %s", (koike,)) if koike else None

    async def session_for(self, form: FormFields) -> tuple[dict | None, Session]:
        """Find the console from the u1/u2 it sent and build the Session used to render links.
        Returns (user row or None, Session)."""
        u1, u2 = form.number("u1"), form.number("u2")
        user = await self.database.one("SELECT * FROM users WHERE u1 = %s AND u2 = %s", (u1, u2))
        area_text = form.text("area", form.text("ar", ""))
        region = REGIONS.get(user["region"], REGIONS["US"]) if user else region_for_area(area_text)
        if area_text.isdigit() and int(area_text) in (0, 1, 2, 3):
            region = region_for_area(area_text)
        lang_type = form.number("lang_type", form.number("langt", form.number("lng", 0)))
        session = Session(u1=u1, u2=u2, region=region, lang_type=lang_type, koike=user["koike"] if user else "")
        return user, session

    # ------------------------------------------------------------------
    # Login and agreement
    # ------------------------------------------------------------------
    async def login_page(self, request: web.Request) -> web.Response:
        """ROCKMAN-TOP.php, the first page the game opens.

        The game opens it as a GET with a literal koide=0, so normally the console is not known
        yet and gets the accept/decline screen (which links to the agreement text). The console
        ID arrives with the next form the player submits. If a request does carry a valid ID, a
        console that never accepted the agreement gets the scrolling agreement instead, and any
        offline ratings (m[] and v[]) are stored."""
        form = await self.read_form(request)
        koike = form.console_id()
        region_code = REGION_CODE_BY_ROM_TYPE.get(form.number("rom_type", 1), "US")
        wants_english = self.wants_english_pages(form, region_code, "areav")
        user = await self.find_or_create_user(koike, region_code, form.number("lang_type")) if koike else None
        if user is not None:
            await self.store_ratings(form, user)
        page_name = "SCR_KIYAKU2" if user is not None and not user["accepted"] else "ROCKMAN-TOP"
        if wants_english and await self.database.page(region_code, page_name + ".en"):
            page_name += ".en"
        return await self.captured_page_response(region_code, page_name, None, koike=koike)

    async def agreement_view_page(self, request: web.Request) -> web.Response:
        """KIYAKU_VIEW.php: the agreement text reached from the accept screen."""
        form = await self.read_form(request)
        koike = form.console_id()
        user = await self.user_by_console_id(koike)
        region_code = user["region"] if user else region_for_area(form.text("ara", "1")).code
        wants_english = self.wants_english_pages(form, region_code, "arv")
        captured = (await self.database.page(region_code, "KIYAKU_VIEW.en" if wants_english else "KIYAKU_VIEW")
                    or await self.database.page(region_code, "KIYAKU_VIEW"))
        return self.html_response(pages.fill_capture(captured, None, koike=koike))

    async def first_agreement_page(self, request: web.Request) -> web.Response:
        """SCR_KIYAKU2.php posted to itself: the language switch on the Japanese agreement."""
        form = await self.read_form(request)
        page_name = "SCR_KIYAKU2.en" if self.wants_english_pages(form, "JP", "arv") else "SCR_KIYAKU2"
        return await self.captured_page_response("JP", page_name, None)

    async def debug_login_page(self, request: web.Request) -> web.Response:
        """ROCKMAN-TOP2.php: the hidden developer login page, served as captured."""
        await self.read_form(request)
        return await self.captured_page_response("US", "ROCKMAN-TOP2", None)

    # ------------------------------------------------------------------
    # Menus
    # ------------------------------------------------------------------
    async def main_menu_page(self, request: web.Request) -> web.Response:
        """src/ONLINE-MAIN.php. Reached by "I accept" (console ID + area) or by Back from a
        menu (u1/u2)."""
        form = await self.read_form(request)
        koide = form.console_id()
        if koide:
            user = await self.user_by_console_id(koide)
            if user is None:
                area = form.number("area", 1)
                region_code = region_for_area(area).code if area in (0, 1, 2, 3) else "US"
                user = await self.find_or_create_user(koide, region_code, form.number("lang_type"))
            await self.database.execute("UPDATE users SET accepted = true, last_seen = now() WHERE id = %s",
                                        (user["id"],))
            await self.store_ratings(form, user)
            # From here on the console is identified by u1/u2, as on every other page. The area
            # sent with the agreement uses other numbers (8, 10, ...), so drop it.
            form.values["u1"], form.values["u2"] = [str(user["u1"])], [str(user["u2"])]
            form.values.pop("area", None)
        user, session = await self.session_for(form)
        if user is None:
            return await self.error_response()
        return await self.captured_page_response(session.region.code, "src/ONLINE-MAIN", session)

    async def download_menu_page(self, request: web.Request) -> web.Response:
        """src/DNTOP.php: sort buttons and the Japanese / American / EU list flags."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        if user is None:
            return await self.error_response()
        return await self.captured_page_response(session.region.code, "src/DNTOP", session)

    # ------------------------------------------------------------------
    # Download lists and details
    # ------------------------------------------------------------------
    @staticmethod
    def upload_date_for(level: dict, region) -> str | None:
        """The upload date of a level as `region`'s server recorded it."""
        return level[f"date_{region.code.lower()}"]

    async def download_list_page(self, request: web.Request) -> web.Response:
        """src/DOWNLOAD.php: a page of levels in the chosen order (SORT_TYPE) for one region's
        list (areav), starting at row PAGE."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        if user is None:
            return await self.error_response()
        sort = form.number("SORT_TYPE", pages.SORT_RELEASE)
        offset = max(0, form.number("PAGE", 0))
        list_area = form.number("areav", session.area)
        if sort == pages.SORT_ID_SEARCH:
            return await self.id_search_page(form, session, list_area)
        list_region = region_for_area(list_area, session.region.code)
        rows, has_next_page = await self.list_rows(sort, list_region, session.region, offset)
        return self.html_response(pages.download_list(session, sort, list_area, offset, rows, has_next_page))

    async def list_rows(self, sort: int, list_region, viewer_region, offset: int) -> tuple[list[ListRow], bool]:
        """The rows of one DOWNLOAD page and whether another page follows."""
        page_size = pages.LEVELS_PER_LIST_PAGE
        fetch_count = page_size + MAX_USER_LEVELS_LIST_LOOKAHEAD
        if sort == pages.SORT_SPECIAL:
            # Items with an empty file (item 18) were placeholders for withdrawn content.
            found = await self.database.all(
                "SELECT entry.special_id, entry.title, entry.list_date FROM special_lists entry"
                " JOIN specials special ON special.id = entry.special_id"
                " WHERE entry.region = %s AND special.data_size > 0"
                " ORDER BY entry.position LIMIT %s OFFSET %s", (viewer_region.code, fetch_count, offset))
            rows = [ListRow(row["special_id"], row["title"], row["list_date"]) for row in found]
        elif sort == pages.SORT_HALL_OF_FAME:
            found = await self.database.all(
                "SELECT fame.level_id, level.name, fame.list_date FROM hall_of_fame fame"
                " JOIN levels level ON level.id = fame.level_id WHERE fame.region = %s"
                " ORDER BY fame.position LIMIT %s OFFSET %s", (viewer_region.code, fetch_count, offset))
            rows = [ListRow(row["level_id"], row["name"], row["list_date"]) for row in found]
        else:
            order_by = LIST_ORDER.get(sort, LIST_ORDER[pages.SORT_RELEASE])
            condition = "home_region = ANY(%s) AND NOT hidden"
            if sort == pages.SORT_RATING:
                condition += " AND rating_count > 0"
            if sort in (pages.SORT_DOWNLOADS, pages.SORT_RATING):
                # Hall of Fame levels have their own tab and were left out of these rankings.
                condition += " AND id NOT IN (SELECT level_id FROM hall_of_fame)"
            found = await self.database.all(
                f"SELECT * FROM levels WHERE {condition} ORDER BY {order_by} LIMIT %s OFFSET %s",
                (LIST_MEMBER_REGIONS[list_region.code], fetch_count, offset))
            rows = [ListRow(level["id"], level["name"], self.right_column_text(sort, level, viewer_region))
                    for level in found]
        return rows[:page_size], len(rows) > page_size

    def right_column_text(self, sort: int, level: dict, viewer_region) -> str:
        """What the right-hand column of a list shows: downloads, ratings or the upload date."""
        if sort == pages.SORT_DOWNLOADS:
            return f"&nbsp;{level['downloads']}"
        if sort == pages.SORT_RATING:
            averages = pages.rating_averages(level)
            return "/".join(f"{average:.1f}" for average in averages) + f":&nbsp;&nbsp;{level['rating_count']}"
        return format_list_date(parse_date(self.upload_date_for(level, viewer_region)), viewer_region)

    async def id_search_page(self, form: FormFields, session: Session, list_area: int) -> web.Response:
        """SORT_TYPE=5: the ID entry box, or a one-row list with the level whose ID was typed."""
        creator_id, creation_number = form.number("map_id1"), form.number("map_id2")
        if not creator_id:
            return await self.captured_page_response(session.region.code, "src/DOWNLOAD-search", session)
        level = await self.database.one(
            "SELECT * FROM levels WHERE creator_id = %s AND creation_no = %s AND NOT hidden",
            (creator_id, creation_number))
        rows = []
        if level:
            date_text = format_list_date(parse_date(self.upload_date_for(level, session.region)), session.region)
            rows = [ListRow(level["id"], level["name"], date_text)]
        return self.html_response(pages.download_list(session, pages.SORT_ID_SEARCH, list_area, 0, rows, False))

    async def level_detail_page(self, request: web.Request) -> web.Response:
        """src/DOWN2.php: details of a level (mi) or of Capcom content when opened from SPECIAL."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        if user is None:
            return await self.error_response()
        level_id, sort, position = form.number("mi"), form.number("tp"), form.number("pg")
        list_area = form.number("areav", session.area)
        if sort == pages.SORT_SPECIAL:
            captured = await self.database.page(session.region.code, f"special/{level_id}")
            if captured is None:
                return await self.error_response(session.region.code)
            return self.html_response(pages.special_detail(session, captured, sort, position, list_area))
        level = await self.database.one("SELECT * FROM levels WHERE id = %s AND NOT hidden", (level_id,))
        if level is None:
            return await self.error_response(session.region.code)
        date_text = format_detail_date(parse_date(self.upload_date_for(level, session.region)), session.region)
        return self.html_response(pages.level_detail(session, level, date_text, sort, position, list_area))

    async def file_download(self, request: web.Request) -> web.Response:
        """src/binary.php: the raw level file. no=1 (or tp=3) means Capcom content."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        level_id = form.number("mi")
        is_special = form.text("no") == "1" or form.number("tp", -1) == pages.SORT_SPECIAL
        if is_special:
            stored = await self.database.one("SELECT data FROM specials WHERE id = %s", (level_id,))
            counter_update = "UPDATE specials SET downloads = downloads + 1 WHERE id = %s"
        else:
            stored = await self.database.one("SELECT data FROM level_data WHERE id = %s", (level_id,))
            counter_update = "UPDATE levels SET downloads = downloads + 1 WHERE id = %s"
        if stored is None:
            return await self.error_response(session.region.code)
        await self.database.execute(counter_update, (level_id,))
        if user:
            # Remembered so a later rating from this console can be matched to the level.
            await self.database.execute(
                "INSERT INTO user_downloads(user_id, level_id, special) VALUES (%s, %s, %s)"
                " ON CONFLICT (user_id, level_id, special) DO UPDATE SET downloaded_at = now()",
                (user["id"], level_id, is_special))
        data = bytes(stored["data"])
        return web.Response(body=data, headers={"Content-Type": "application/octet-stream",
                                                 "Content-Length": str(len(data))})

    # ------------------------------------------------------------------
    # Upload
    # ------------------------------------------------------------------
    async def upload_page(self, request: web.Request) -> web.Response:
        """src/upload_file.php: store a level the game sent (UserFile + MAP_SIZE, MAP_CRC, map_key).

        With MMPU_STRICT_CHECKSUM=1 (the default) the file must be exactly 32,768 bytes, MAP_CRC
        must match its bytes, and the map_key the game sent must be the one the file gives
        (see leveldata.map_key_for). A map_key that is already stored means the same level
        save was uploaded before: the player gets the "already uploaded" page."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        if user is None:
            return await self.error_response()
        region_code = session.region.code
        level_file = form.files.get("UserFile")
        if not level_file:
            return await self.error_response(region_code)

        # The checksum the game sends must match the file (allowing for the 0x1E0 padding the
        # game adds after the 32,288-byte save).
        claimed_size = form.number("MAP_SIZE", len(level_file))
        claimed_checksum = form.number("MAP_CRC", -1)
        checksum = sum16(level_file)
        map_key = map_key_for(level_file)
        if map_key is None:
            return await self.error_response(region_code)
        if self.config.strict_checksum:
            if claimed_checksum not in (checksum, sum16(level_file[:claimed_size])):
                return await self.error_response(region_code, checksum_error=True)
            if len(level_file) != USER_LEVEL_SIZE or form.text("map_key", map_key) != map_key:
                log.warning("rejected upload: %d bytes, map_key sent %r, file gives %r",
                            len(level_file), form.text("map_key"), map_key)
                return await self.error_response(region_code)
        try:
            header = parse_header(level_file)
        except ValueError:
            return await self.error_response(region_code)
        level_name = header.name or form.text("stage_name")

        if await self.database.one("SELECT 1 FROM levels WHERE map_key = %s", (map_key,)):
            captured = await self.database.page(region_code, "src/upload-duplicate")
            return self.html_response(pages.upload_result(session, captured, level_name, None))
        if not self.upload_allowed(request.remote or ""):
            log.warning("rejected upload from %s: over %d uploads today", request.remote,
                        self.config.uploads_per_day)
            return await self.error_response(region_code)

        new_level_id, code = await self.save_upload(user, session, level_file, header, level_name, checksum, map_key)
        log.info("upload %s '%s' -> level %s by user %s", code, level_name, new_level_id, user["id"])
        captured = await self.database.page(region_code, "src/upload-complete")
        return self.html_response(pages.upload_result(session, captured, level_name, code))

    async def save_upload(self, user: dict, session: Session, level_file: bytes, header, level_name: str,
                          checksum: int, map_key: str) -> tuple[int, str]:
        """Insert an uploaded level and return (its new id, its shareable ID like 12345678-001).
        The level number, the level row and the file are written in one transaction."""
        now = datetime.datetime.now(datetime.timezone.utc)
        dates = {code: local_date(now, region).isoformat() for code, region in REGIONS.items()}
        translate = self.database.translate
        player_jp = None
        if header.players:
            player_jp = await translate(header.players[0]) + ("他" if len(header.players) > 1 else "")
        boss_jp, scenery_jp, enemy_jp = (await translate(header.boss), await translate(header.scenery_pack),
                                         await translate(header.enemy_pack))
        async with self.database.transaction() as connection:
            creator_id, creation_number = await self.next_level_number(connection, user, header.creator_hash)
            cursor = await connection.execute(
                "INSERT INTO levels(home_region, name, creator_id, creation_no, player_en, player_jp,"
                " boss_en, boss_jp, scenery_en, scenery_jp, enemy_en, enemy_jp, uploaded_at,"
                " date_jp, date_us, date_eu, date_as, data_size, crc, map_key, creator_hash, uploader_user)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " RETURNING id",
                (session.region.code, level_name, creator_id, creation_number,
                 header.player_label, player_jp, header.boss, boss_jp,
                 header.scenery_pack, scenery_jp, header.enemy_pack, enemy_jp,
                 now.isoformat(), dates["JP"], dates["US"], dates["EU"], dates["AS"], len(level_file), checksum,
                 map_key, header.creator_hash, user["id"]))
            new_level_id = (await cursor.fetchone())["id"]
            await connection.execute("INSERT INTO level_data(id, data) VALUES (%s, %s)", (new_level_id, level_file))
        # A plain copy of every upload, so nothing is lost even if the database is replaced.
        (self.config.data_dir / "uploads" / f"{new_level_id}.bin").write_bytes(level_file)
        return new_level_id, f"{creator_id:08d}-{creation_number:03d}"

    @staticmethod
    async def next_level_number(connection, user: dict, creator_hash: bytes) -> tuple[int, int]:
        """The creator id and level number for a new upload, inside the upload's transaction.
        A save that already uploaded levels to the original service keeps its old creator id
        and carries on its numbering. The creators row is locked (FOR UPDATE) so two uploads
        at once never get the same number."""
        cursor = await connection.execute("SELECT * FROM creators WHERE creator_hash = %s FOR UPDATE",
                                          (creator_hash,))
        creator = await cursor.fetchone()
        if creator is None:
            while True:
                new_creator_id = random.randint(10_000_000, 99_999_999)
                cursor = await connection.execute(
                    "SELECT 1 FROM levels WHERE creator_id = %s UNION SELECT 1 FROM creators WHERE creator_id = %s",
                    (new_creator_id, new_creator_id))
                if await cursor.fetchone() is None:
                    break
            await connection.execute("INSERT INTO creators(creator_hash, creator_id, next_no) VALUES (%s, %s, 1)",
                                     (creator_hash, new_creator_id))
            creator = {"creator_id": new_creator_id, "next_no": 1}
        await connection.execute("UPDATE creators SET next_no = %s WHERE creator_hash = %s",
                                 (creator["next_no"] + 1, creator_hash))
        await connection.execute("UPDATE users SET creator_hash = %s WHERE id = %s", (creator_hash, user["id"]))
        return creator["creator_id"], creator["next_no"]

    # ------------------------------------------------------------------
    # Status and ratings
    # ------------------------------------------------------------------
    async def status_list_page(self, request: web.Request) -> web.Response:
        """src/STATUS.php: levels this console uploaded, including archived ones from the same save."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        if user is None:
            return await self.error_response()
        offset = max(0, form.number("PAGE"))
        page_size = pages.LEVELS_PER_STATUS_PAGE
        creator = None
        if user["creator_hash"]:
            creator = await self.database.one("SELECT creator_id FROM creators WHERE creator_hash = %s",
                                              (user["creator_hash"],))
        found = await self.database.all(
            "SELECT * FROM levels WHERE uploader_user = %s OR creator_id = %s ORDER BY id DESC LIMIT %s OFFSET %s",
            (user["id"], creator["creator_id"] if creator else -1, page_size + 1, offset))
        rows = [ListRow(level["id"], level["name"],
                        format_list_date(parse_date(self.upload_date_for(level, session.region)), session.region))
                for level in found]
        return self.html_response(pages.status_list(session, offset, rows[:page_size], len(rows) > page_size))

    async def status_detail_page(self, request: web.Request) -> web.Response:
        """src/STATUS2.php: the rating breakdown of one level."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        level = await self.database.one("SELECT * FROM levels WHERE id = %s", (form.number("mi"),))
        if user is None or level is None:
            return await self.error_response(session.region.code)
        position = form.number("pg")
        back_offset = (position // pages.LEVELS_PER_STATUS_PAGE) * pages.LEVELS_PER_STATUS_PAGE
        return self.html_response(pages.status_detail(session, level, back_offset))

    async def store_ratings(self, form: FormFields, user: dict) -> None:
        """Save the ratings the game sends with the Accept form (up to 30 saved on the memory card).

        Each m[] value is the map_key of a rated level; the four v[] values at the same position
        are its scores for difficulty, uniqueness, size and overall, each 0..4 (shown as 1..5).
        Value i of m[] goes with values 4i..4i+3 of v[]. Every rating is kept in the ratings
        table; it is added to the level's totals when the map_key matches a stored level."""
        map_keys = form.all_values("m[]", "m")[:MAX_RATINGS_PER_REQUEST]
        scores = form.all_values("v[]", "v")
        for level_index, map_key in enumerate(map_keys):
            criteria_scores = []
            for criterion in range(RATING_CRITERIA):
                try:
                    criteria_scores.append(min(5, max(1, int(scores[level_index * RATING_CRITERIA + criterion]) + 1)))
                except (IndexError, ValueError):
                    criteria_scores.append(None)
            level = await self.database.one(
                "SELECT * FROM levels WHERE map_key = %s ORDER BY id LIMIT 1", (map_key,))
            await self.database.execute(
                "INSERT INTO ratings(user_id, level_id, signature, difficulty, uniqueness, size, overall)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (user["id"], level["id"] if level else None, map_key, *criteria_scores))
            if level and None not in criteria_scores:
                await self.add_rating(level, criteria_scores)
            elif level is None:
                log.warning("rating for unknown map_key %r", map_key)

    async def add_rating(self, level: dict, criteria_scores: list[int]) -> None:
        """Add one set of scores (1..5 per criterion) to a level's totals and histogram.
        The row is locked while it is updated so ratings arriving together are all counted."""
        async with self.database.transaction() as connection:
            cursor = await connection.execute("SELECT hist FROM levels WHERE id = %s FOR UPDATE", (level["id"],))
            stored = await cursor.fetchone()
            histogram = json.loads(stored["hist"]) if stored["hist"] else [[0] * 5 for _ in range(4)]
            for criterion, score in enumerate(criteria_scores):
                histogram[criterion][score - 1] += 1
            await connection.execute(
                "UPDATE levels SET rating_count = rating_count + 1, sum_difficulty = sum_difficulty + %s,"
                " sum_uniqueness = sum_uniqueness + %s, sum_size = sum_size + %s, sum_overall = sum_overall + %s,"
                " hist = %s WHERE id = %s", (*criteria_scores, json.dumps(histogram), level["id"]))

    # ------------------------------------------------------------------
    # Information
    # ------------------------------------------------------------------
    async def news_list_page(self, request: web.Request) -> web.Response:
        """src/INFORMATION.php: news titles for the console's region."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        if user is None:
            return await self.error_response()
        offset = max(0, form.number("PAGE"))
        page_size = pages.POSTS_PER_INFORMATION_PAGE
        found = await self.database.all(
            "SELECT news_id, title FROM news WHERE region = %s ORDER BY position LIMIT %s OFFSET %s",
            (session.region.code, page_size + 1, offset))
        posts = [(post["news_id"], post["title"]) for post in found]
        return self.html_response(pages.information_list(session, offset, posts[:page_size], len(posts) > page_size))

    async def news_post_page(self, request: web.Request) -> web.Response:
        """src/INFO00.php: one news post."""
        form = await self.read_form(request)
        user, session = await self.session_for(form)
        post = await self.database.one("SELECT html FROM news WHERE region = %s AND news_id = %s",
                                       (session.region.code, form.number("ID")))
        if user is None or post is None:
            return await self.error_response(session.region.code)
        return self.html_response(pages.news_post(session, post["html"], form.number("PAGE")))

    # ------------------------------------------------------------------
    async def unknown_page(self, request: web.Request) -> web.Response:
        """Anything else: logged (so we learn about pages we don't know yet) and answered with
        the generic error page. The status stays 200 because the game treats any other status
        as a failed connection rather than showing the page."""
        await self.read_form(request)
        log.warning("unhandled %s %s", request.method, request.path)
        return await self.error_response()


# Page path (under /psp/ROCKPSP/) -> MegaManService method.
ROUTES = {
    "ROCKMAN-TOP.php": "login_page",
    "ROCKMAN-TOP2.php": "debug_login_page",
    "KIYAKU_VIEW.php": "agreement_view_page",
    "SCR_KIYAKU2.php": "first_agreement_page",
    "src/ONLINE-MAIN.php": "main_menu_page",
    "src/DNTOP.php": "download_menu_page",
    "src/DOWNLOAD.php": "download_list_page",
    "src/DOWN2.php": "level_detail_page",
    "src/binary.php": "file_download",
    "src/upload_file.php": "upload_page",
    "src/STATUS.php": "status_list_page",
    "src/STATUS2.php": "status_detail_page",
    "src/INFORMATION.php": "news_list_page",
    "src/INFO00.php": "news_post_page",
}


def build_app(config: Config) -> web.Application:
    """Create the aiohttp application with every page and the image folders. The database
    pool opens when the application starts and closes when it stops."""
    service = MegaManService(config)
    app = web.Application(client_max_size=config.max_upload_bytes * 2)
    app["service"] = service

    async def database_lifetime(application: web.Application):
        """Open the database pool before the first request and close it on shutdown."""
        await service.database.open()
        yield
        await service.database.close()

    app.cleanup_ctx.append(database_lifetime)
    for base_path in ("/psp/ROCKPSP/", "/psp/ROCKDEV/"):
        for page_path, method_name in ROUTES.items():
            app.router.add_route("*", base_path + page_path, getattr(service, method_name))
        if config.static_dir.is_dir():
            for image_folder in config.static_dir.iterdir():
                if image_folder.is_dir():
                    app.router.add_static(base_path + image_folder.name, image_folder)
    app.router.add_get("/", health_check)
    app.router.add_route("*", "/{tail:.*}", service.unknown_page)
    return app


async def health_check(request: web.Request) -> web.Response:
    """GET / answers with a short line so you can check the server is up."""
    return web.Response(text="Mega Man Powered Up replacement server is running.\n")


def event_loop_factory():
    """The asyncio loop to run on. psycopg's async mode needs the selector loop, which is not
    the default on Windows; elsewhere the default loop is used."""
    return asyncio.SelectorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()


async def check_imported(config: Config) -> None:
    """Stop with a helpful message if the database has not been filled by the importer yet."""
    database = Database(config.database_url)
    try:
        await database.open()
        page_count = await database.count("pages")
    except Exception as error:   # connection refused, wrong password, ...
        raise SystemExit(f"Cannot use the database at MMPU_DATABASE_URL: {error}")
    finally:
        await database.close()
    if page_count == 0:
        raise SystemExit("The database is empty. Run: python -m mmpu_server import")


def main(arguments: list[str]) -> None:
    """`python -m mmpu_server serve`: run the HTTP server (and optionally the DNS helper)."""
    import argparse
    parser = argparse.ArgumentParser(prog="mmpu_server serve")
    parser.add_argument("--host", help="address to listen on (default 0.0.0.0)")
    parser.add_argument("--port", type=int, help="HTTP port (default 80)")
    parser.add_argument("--data", help="folder with the images, uploads and logs")
    parser.add_argument("--database", help="PostgreSQL URL (default: MMPU_DATABASE_URL)")
    parser.add_argument("--dns", action="store_true", help="also run the DNS helper")
    options = parser.parse_args(arguments)
    config = Config()
    if options.host:
        config.http_host = options.host
    if options.port:
        config.http_port = options.port
    if options.data:
        config.data_dir = Path(options.data)
    if options.database:
        config.database_url = options.database
    if options.dns:
        config.dns_enabled = True
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    async def run_forever():
        """Start the listeners and wait until the process is stopped."""
        await check_imported(config)
        runner = web.AppRunner(build_app(config), access_log_format='%a "%r" %s %b')
        await runner.setup()
        await web.TCPSite(runner, config.http_host, config.http_port).start()
        log.info("HTTP listening on %s:%s", config.http_host, config.http_port)
        if config.dns_enabled:
            from .dnsserver import start_dns
            await start_dns(config)
        await asyncio.Event().wait()

    asyncio.run(run_forever(), loop_factory=event_loop_factory)
