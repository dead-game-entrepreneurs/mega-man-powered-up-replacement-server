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

"""Fill the PostgreSQL database and data/static from the archived service.

    python -m mmpu_server import [--archive PATH] [--data PATH] [--database URL] [--limit N]

It reads:
  <archive>/Database/levelData.db                     level metadata as each region showed it
  <archive>/Raw Data/User Levels/US/<id>/data.bin     level files (identical in every region)
  <archive>/Raw Data/User Levels/US/<id>/rating.html  rating bar widths, turned back into vote counts
  <archive>/Raw Data/User Levels/<region>/ROCKPSP/    captured pages, news posts and images
  <archive>/Raw Data/Special/<region>/<id>/           Capcom content

A full import takes a few minutes. Running it again updates the archived rows in place and
leaves players' own uploads, users and ratings alone.
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from .config import Config
from .db import connect_for_import
from .leveldata import CREATOR_HASH_RANGE, map_key_for
from .util import sum16

REGION_CODES = ["JP", "US", "EU", "AS"]
BAR_COLOURS = ["momo", "blue", "green", "yellow", "red"]  # 1 point .. 5 points
BAR_TOTAL_WIDTH = 250
LEVEL_BATCH_SIZE = 2000

# The `levels` columns the importer fills, in the order level_row() builds them.
LEVEL_COLUMNS = ("id, home_region, name, creator_id, creation_no, player_en, player_jp, boss_en, boss_jp,"
                 " scenery_en, scenery_jp, enemy_en, enemy_jp, downloads, uploaded_at, date_jp, date_us,"
                 " date_eu, date_as, size_kb, data_size, crc, creator_hash, rating_count, sum_difficulty,"
                 " sum_uniqueness, sum_size, sum_overall, hist, map_key, hidden")

# Page key used by the server -> captured file(s) to take it from, first one found wins.
CAPTURED_PAGE_FILES = {
    "ROCKMAN-TOP": ["ROCKMAN-TOP.html", "ROCKMAN-TOP (Japanese).html"],
    "ROCKMAN-TOP.en": ["ROCKMAN-TOP (English).html"],
    "ROCKMAN-TOP2": ["ROCKMAN-TOP2.html"],
    "SCR_KIYAKU2": ["SCR_KIYAKU2.html", "SCR_KIYAKU2 (Japanese).html"],
    "SCR_KIYAKU2.en": ["SCR_KIYAKU2 (English).html"],
    "KIYAKU_VIEW": ["KIYAKU_VIEW.html", "KIYAKU_VIEW (Japanese).html"],
    "KIYAKU_VIEW.en": ["KIYAKU_VIEW (English).html"],
    "error-checksum": ["error (Checksum).html"],
    "error-generic": ["error (Generic).html"],
    "src/ONLINE-MAIN": ["src/ONLINE-MAIN.html"],
    "src/DNTOP": ["src/DNTOP.html"],
    "src/DOWNLOAD-search": ["src/DOWNLOAD (ID Search).html"],
    "src/upload-complete": ["src/upload_file (Upload Complete).html"],
    "src/upload-duplicate": ["src/upload_file (Already Uploaded).html"],
}

# Image folders to copy, preferred source first; later sources only add files that are missing.
IMAGE_SOURCES = [("img", "JP"), ("img", "AS"), ("img", "US"), ("img_us", "US"), ("img_us", "JP"), ("img_eu", "EU")]


def progress(message: str) -> None:
    """Print a timestamped progress line."""
    print(time.strftime("%H:%M:%S"), message, flush=True)


def read_text(path: Path) -> str:
    """Read a captured page (they are all UTF-8)."""
    return path.read_text(encoding="utf-8", errors="replace")


def page_number(path: Path) -> int:
    """The N of a capture named "... (Page N).html", for sorting."""
    return int(re.search(r"Page (\d+)", path.name).group(1))


def fix_browser_saved_forms(html: str) -> str:
    """Two JP captures were saved through a desktop browser, which closed every <form> straight
    away (`<form ...></form>`). Move each `</form>` back to just after the form's submit image."""
    pieces, position = [], 0
    for match in re.finditer(r"(<form[^>]*>)</form>", html, re.I):
        pieces.append(html[position:match.start()])
        pieces.append(match.group(1))
        after_form_tag = match.end()
        submit = re.search(r"<input[^>]*type=\"?image\"?[^>]*>", html[after_form_tag:], re.I)
        if submit:
            submit_end = after_form_tag + submit.end()
            pieces.append(html[after_form_tag:submit_end] + "</form>")
            position = submit_end
        else:
            position = after_form_tag
    pieces.append(html[position:])
    return "".join(pieces)


def parse_list_rows(html: str) -> list[tuple[int, str, str]]:
    """The rows of a captured DOWNLOAD list page as (mi, title, right-hand column text)."""
    row_pattern = re.compile(
        r'HREF="DOWN2\.php\?[^"]*?mi=(\d+)[^"]*">\s*(.*?)</(?:td|a)>.*?<td width=\d+ align=left >：(.*?)</td>', re.S)
    rows = []
    for match in row_pattern.finditer(html):
        title = match.group(2).replace("&nbsp;", " ").strip()
        right_column = match.group(3).replace("&nbsp;", " ").strip()
        rows.append((int(match.group(1)), title, right_column))
    return rows


def parse_rating_histogram(html: str, rating_count: int) -> list[list[float]] | None:
    """STATUS2 draws each of the four criteria as five coloured bars whose widths add up to
    250 px. Turn the widths back into the number of votes for each score."""
    criteria_rows = re.findall(r'<td width=250 height=16 background="[^"]*line_null\.gif">(.*?)</td>', html, re.S)
    histogram = []
    for row_html in criteria_rows[:4]:
        width_by_colour = dict(re.findall(r'line_(\w+)\.gif" width=(\d+)', row_html))
        # Kept fractional so the server can redraw exactly the same bar widths.
        histogram.append([round(int(width_by_colour.get(colour, 0)) * rating_count / BAR_TOTAL_WIDTH, 4)
                          for colour in BAR_COLOURS])
    return histogram if len(histogram) == 4 else None


class ArchiveImporter:
    """Copies everything the server needs out of the archive into one database."""

    def __init__(self, config: Config, newest_levels_only: int | None = None):
        """`newest_levels_only` imports just the newest N levels (handy for quick tests)."""
        self.config = config
        self.newest_levels_only = newest_levels_only
        self.raw_data = config.archive_dir / "Raw Data"
        self.connection = connect_for_import(config.database_url)

    def run(self) -> None:
        """Import everything, in an order where each step only needs the ones before it."""
        if not (self.config.archive_dir / "Database" / "levelData.db").exists():
            sys.exit(f"Archive not found at {self.config.archive_dir} (use --archive or MMPU_ARCHIVE_DIR)")
        started = time.time()
        self.import_pages()
        self.import_images()
        self.import_news()
        self.import_specials()
        self.import_levels()
        self.import_hall_of_fame()
        self.set_meta("imported_at", datetime.datetime.now(datetime.timezone.utc).isoformat())
        self.connection.execute("ANALYZE")
        self.connection.commit()
        progress(f"Done in {time.time() - started:.0f}s")

    def captured_pages_folder(self, region_code: str) -> Path:
        """Folder holding a region's captured ROCKPSP pages."""
        return self.raw_data / "User Levels" / region_code / "ROCKPSP"

    def insert_many(self, sql: str, rows, clear_table: str | None = None) -> None:
        """Run one statement for many rows in a single transaction, optionally emptying a table first."""
        with self.connection.cursor() as cursor:
            if clear_table:
                cursor.execute(f"DELETE FROM {clear_table}")
            cursor.executemany(sql, list(rows))
        self.connection.commit()

    def set_meta(self, key: str, value) -> None:
        """Write a value to the small key/value `meta` table."""
        self.connection.execute("INSERT INTO meta(key, value) VALUES (%s, %s)"
                                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, str(value)))
        self.connection.commit()

    # -- pages, images and news ---------------------------------------------
    def import_pages(self) -> None:
        """Store each region's captured fixed pages (agreement, menus, errors, ...)."""
        rows = []
        for region_code in REGION_CODES:
            folder = self.captured_pages_folder(region_code)
            for page_key, candidate_files in CAPTURED_PAGE_FILES.items():
                for file_name in candidate_files:
                    path = folder / file_name
                    if path.exists():
                        rows.append((region_code, page_key, fix_browser_saved_forms(read_text(path))))
                        break
        self.insert_many("INSERT INTO pages(region, name, html) VALUES (%s, %s, %s)"
                         " ON CONFLICT (region, name) DO UPDATE SET html = EXCLUDED.html", rows)
        progress(f"Stored {len(rows)} captured pages")

    def import_images(self) -> None:
        """Copy the GIFs the pages use into data/static/<img|img_us|img_eu>/."""
        destination = self.config.static_dir
        destination.mkdir(parents=True, exist_ok=True)
        copied = 0
        for folder_name, region_code in IMAGE_SOURCES:
            for source in (self.captured_pages_folder(region_code) / folder_name,
                           self.raw_data / "Special" / region_code / folder_name):
                if not source.is_dir():
                    continue
                (destination / folder_name).mkdir(exist_ok=True)
                for image in source.iterdir():
                    target = destination / folder_name / image.name
                    if image.is_file() and not target.exists():
                        shutil.copy2(image, target)
                        copied += 1
        progress(f"Copied {copied} images into {destination}")

    def import_news(self) -> None:
        """Store each region's news posts in the order its INFORMATION pages listed them."""
        rows = []
        for region_code in REGION_CODES:
            folder = self.captured_pages_folder(region_code)
            post_files = {}
            for path in (folder / "INFO00").glob("*.html"):
                number = re.match(r"(\d+) - ", path.name)
                if number:
                    post_files[int(number.group(1))] = path
            position = 0
            for list_page in sorted((folder / "src").glob("INFORMATION (Page *).html"), key=page_number):
                for match in re.finditer(r'HREF="INFO00\.php\?[^"]*?ID=(\d+)[^"]*">([^<]*)</td>', read_text(list_page)):
                    news_id, title = int(match.group(1)), match.group(2).strip()
                    if news_id in post_files:
                        rows.append((region_code, position, news_id, title, read_text(post_files[news_id])))
                        position += 1
        self.insert_many("INSERT INTO news VALUES (%s, %s, %s, %s, %s)", rows, clear_table="news")
        progress(f"Stored {len(rows)} news posts")

    # -- Capcom content -----------------------------------------------------
    def import_specials(self) -> None:
        """Store the Capcom content files, their per-region detail pages and the SPECIAL lists."""
        special_rows, page_rows, list_rows = [], [], []
        us_folder = self.raw_data / "Special" / "US"
        for folder in sorted((path for path in us_folder.iterdir() if path.name.isdigit()), key=lambda path: int(path.name)):
            data = (folder / "data.bin").read_bytes()
            map_type = re.search(r"MAP_TYPE=(\d+)", read_text(folder / "info.html"))
            special_rows.append((int(folder.name), len(data), sum16(data),
                                 int(map_type.group(1)) if map_type else 3, data))
                # (An empty file, like item 18, is a placeholder: list_rows leaves it out.)
        for region_code in REGION_CODES:
            for folder in (self.raw_data / "Special" / region_code).iterdir():
                if folder.name.isdigit() and (folder / "info.html").exists():
                    page_rows.append((region_code, f"special/{folder.name}", read_text(folder / "info.html")))
            position = 0
            list_pages = sorted((self.captured_pages_folder(region_code) / "src").glob("DOWNLOAD (Special - Page *).html"),
                                key=page_number)
            for list_page in list_pages:
                for special_id, title, list_date in parse_list_rows(read_text(list_page)):
                    list_rows.append((region_code, position, special_id, title, list_date))
                    position += 1
        self.insert_many("INSERT INTO specials(id, data_size, crc, map_type, data) VALUES (%s, %s, %s, %s, %s)"
                         " ON CONFLICT (id) DO UPDATE SET data_size = EXCLUDED.data_size, crc = EXCLUDED.crc,"
                         " map_type = EXCLUDED.map_type, data = EXCLUDED.data", special_rows)
        self.insert_many("INSERT INTO pages(region, name, html) VALUES (%s, %s, %s)"
                         " ON CONFLICT (region, name) DO UPDATE SET html = EXCLUDED.html", page_rows)
        self.insert_many("INSERT INTO special_lists VALUES (%s, %s, %s, %s, %s)", list_rows, clear_table="special_lists")
        progress(f"Stored {len(special_rows)} specials, {len(list_rows)} special list rows")

    def import_hall_of_fame(self) -> None:
        """Store each region's Hall of Fame list."""
        rows = []
        for region_code in REGION_CODES:
            path = self.captured_pages_folder(region_code) / "src" / "DOWNLOAD (Hall of Fame).html"
            if path.exists():
                for position, (level_id, _title, list_date) in enumerate(parse_list_rows(read_text(path))):
                    rows.append((region_code, position, level_id, list_date))
        self.insert_many("INSERT INTO hall_of_fame VALUES (%s, %s, %s, %s)", rows, clear_table="hall_of_fame")
        progress(f"Stored {len(rows)} hall of fame rows")

    # -- user levels ----------------------------------------------------------
    def import_levels(self) -> None:
        """Store every user level: metadata from levelData.db, the file, and rating histograms.
        Also learns EN->JP display strings and the creator hash of every creator id."""
        archive = sqlite3.connect(str(self.config.archive_dir / "Database" / "levelData.db"))
        archive.row_factory = sqlite3.Row
        columns = ("Download_ID, Region, Name, Player_Character, Boss_Character, Scenery_Pack, Enemy_Pack, "
                   "Downloads, Upload_Date, Creator_ID, Creator_Creation_Number, Save_Size_KB, Ratings_Count, "
                   "Difficulty, Uniqueness, Size, Overall, Internal_Last_Save_UTC_Timestamp")
        levels_by_region = {
            region_code: {row["Download_ID"]: row for row in archive.execute(f"SELECT {columns} FROM Levels_{region_code}")}
            for region_code in REGION_CODES}
        translations = self.collect_translations(levels_by_region)

        level_ids = sorted(levels_by_region["US"])
        if self.newest_levels_only:
            level_ids = level_ids[-self.newest_levels_only:]
        level_rows, file_rows = [], []
        # creator hash (console OpenPSID) -> {creator id: number of levels it made}
        creators: dict[bytes, dict[int, int]] = {}
        highest_number_by_creator: dict[int, int] = {}
        missing_files = 0
        for count, level_id in enumerate(level_ids, 1):
            row = self.level_row(level_id, levels_by_region, creators, highest_number_by_creator)
            if row is None:
                missing_files += 1
                continue
            level_rows.append(row[0])
            file_rows.append(row[1])
            if len(level_rows) >= LEVEL_BATCH_SIZE:
                self.save_level_batch(level_rows, file_rows)
                progress(f"  levels: {count}/{len(level_ids)}")
        self.save_level_batch(level_rows, file_rows)

        self.insert_many("INSERT INTO translations(en, jp) VALUES (%s, %s)"
                         " ON CONFLICT (en) DO UPDATE SET jp = EXCLUDED.jp", translations.items())
        # Console -> creator id. The archive maps consoles to creator ids almost one to one; where a
        # console made levels under several ids (a replaced memory card, a shared emulator ID), the
        # id with the most levels wins. A creator who already uploaded to this server keeps the
        # numbering they have now.
        creator_rows = []
        for creator_hash, level_count_by_creator in creators.items():
            creator_id = max(level_count_by_creator, key=level_count_by_creator.get)
            creator_rows.append((creator_hash, creator_id, highest_number_by_creator[creator_id] + 1))
        self.insert_many("INSERT INTO creators(creator_hash, creator_id, next_no) VALUES (%s, %s, %s)"
                         " ON CONFLICT (creator_hash) DO NOTHING", creator_rows)
        highest_id = self.connection.execute("SELECT MAX(id) AS highest FROM levels").fetchone()["highest"] or 0
        # New uploads are numbered after the highest level id stored so far.
        self.connection.execute("SELECT setval(pg_get_serial_sequence('levels', 'id'), %s)", (max(highest_id, 1),))
        self.connection.commit()
        self.set_meta("archive_max_level_id", highest_id)
        progress(f"Stored {len(level_ids) - missing_files} levels ({missing_files} missing files), "
                 f"{len(translations)} translations, {len(creators)} creator hashes")

    @staticmethod
    def collect_translations(levels_by_region: dict) -> dict[str, str]:
        """EN -> JP names of players, bosses and packs, learnt by comparing the US and JP tables."""
        translations: dict[str, str] = {}
        for level_id, us_level in levels_by_region["US"].items():
            jp_level = levels_by_region["JP"].get(level_id)
            if not jp_level:
                continue
            for column in ("Player_Character", "Boss_Character", "Scenery_Pack", "Enemy_Pack"):
                if us_level[column] and jp_level[column]:
                    translations.setdefault(us_level[column], jp_level[column])
        # "MEGA MAN etc" -> "ロックマン他" also gives "MEGA MAN" -> "ロックマン".
        for english in list(translations):
            if english.endswith(" etc"):
                japanese = translations[english]
                translations.setdefault(english[:-4], japanese[:-1] if japanese.endswith("他") else japanese)
        return translations

    def level_row(self, level_id: int, levels_by_region: dict, creators: dict, highest_number_by_creator: dict):
        """Build the (levels row, level_data row) for one level, or None if its file is missing.
        Also counts the level towards its console's creator ids (see import_levels)."""
        us_level = levels_by_region["US"][level_id]

        def in_region(region_code: str):
            """This level's row in another region's table (falls back to the US row)."""
            return levels_by_region[region_code].get(level_id) or us_level

        folder = self.raw_data / "User Levels" / "US" / str(level_id)
        try:
            data = (folder / "data.bin").read_bytes()
        except FileNotFoundError:
            return None

        rating_count = us_level["Ratings_Count"] or 0
        averages = [us_level["Difficulty"] or 0, us_level["Uniqueness"] or 0,
                    us_level["Size"] or 0, us_level["Overall"] or 0]
        histogram = None
        rating_page = folder / "rating.html"
        if rating_count and rating_page.exists():
            histogram = parse_rating_histogram(read_text(rating_page), rating_count)

        creator_hash = bytes(data[CREATOR_HASH_RANGE]) if len(data) >= CREATOR_HASH_RANGE.stop else None
        creator_id = us_level["Creator_ID"] or 0
        creation_number = us_level["Creator_Creation_Number"] or 0
        if creator_id and creator_hash:
            level_count_by_creator = creators.setdefault(creator_hash, {})
            level_count_by_creator[creator_id] = level_count_by_creator.get(creator_id, 0) + 1
            highest_number_by_creator[creator_id] = max(highest_number_by_creator.get(creator_id, 0), creation_number)
        # A few archived files are empty (level 18): kept for the record, but never listed.
        is_empty = len(data) == 0

        saved_at = us_level["Internal_Last_Save_UTC_Timestamp"]
        jp_level = in_region("JP")
        level = (
            level_id, us_level["Region"] or "US", us_level["Name"] or "", creator_id, creation_number,
            us_level["Player_Character"], jp_level["Player_Character"],
            us_level["Boss_Character"], jp_level["Boss_Character"],
            us_level["Scenery_Pack"], jp_level["Scenery_Pack"],
            us_level["Enemy_Pack"], jp_level["Enemy_Pack"],
            us_level["Downloads"] or 0, str(saved_at) if saved_at else None,
            jp_level["Upload_Date"], us_level["Upload_Date"], in_region("EU")["Upload_Date"], in_region("AS")["Upload_Date"],
            us_level["Save_Size_KB"] or 128, len(data), sum16(data), creator_hash,
            rating_count, *(average * rating_count for average in averages),
            json.dumps(histogram) if histogram else None,
            map_key_for(data), is_empty,
        )
        return level, (level_id, data)

    def save_level_batch(self, level_rows: list, file_rows: list) -> None:
        """Write a batch of levels and their files, then empty the batch lists."""
        if not level_rows:
            return
        columns = LEVEL_COLUMNS.split(", ")
        self.insert_many(
            f"INSERT INTO levels({LEVEL_COLUMNS}) VALUES ({', '.join(['%s'] * len(columns))})"
            " ON CONFLICT (id) DO UPDATE SET "
            + ", ".join(f"{column} = EXCLUDED.{column}" for column in columns if column != "id"), level_rows)
        self.insert_many("INSERT INTO level_data(id, data) VALUES (%s, %s)"
                         " ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data", file_rows)
        level_rows.clear()
        file_rows.clear()


def main(arguments: list[str]) -> None:
    """`python -m mmpu_server import`: build the data directory from the archive."""
    import argparse
    parser = argparse.ArgumentParser(prog="mmpu_server import")
    parser.add_argument("--archive", help="path to the 'Mega Man Powered Up Raw Data' folder")
    parser.add_argument("--data", help="folder for the images (default ./data)")
    parser.add_argument("--database", help="PostgreSQL URL (default: MMPU_DATABASE_URL)")
    parser.add_argument("--limit", type=int, help="only import the newest N levels (for quick tests)")
    options = parser.parse_args(arguments)
    config = Config()
    if options.archive:
        config.archive_dir = Path(options.archive)
    if options.data:
        config.data_dir = Path(options.data)
    if options.database:
        config.database_url = options.database
    ArchiveImporter(config, options.limit).run()
