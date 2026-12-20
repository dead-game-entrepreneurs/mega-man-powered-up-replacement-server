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

"""Walk through the whole online flow the way the game does, against an imported data folder.

    python tests/flow_test.py [DATA_DIR]

The database is the one in MMPU_DATABASE_URL, filled by the importer (`--limit 300` is enough).
Use a scratch database: the test registers consoles and uploads a level.

The requests copy what the decrypted game code sends (see "EBOOT Network Analysis.md"):
the first page is a GET with koide=0, the console ID arrives renamed as `kode`, and uploads
use the game's own multipart format (LF line endings, no closing boundary).
"""

import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from mmpu_server.app import build_app, event_loop_factory  # noqa: E402
from mmpu_server.config import Config  # noqa: E402
from mmpu_server.gamerequest import decode_console_id, encode_console_id, parse_multipart  # noqa: E402
from mmpu_server.leveldata import map_key_for  # noqa: E402
from mmpu_server.util import sum16  # noqa: E402

BASE_PATH = "/psp/ROCKPSP/"
GAME_BOUNDARY = "---------------------------7d48a3d229ea"
GAME_USER_AGENT = "Capcom Portable Browser v1.1 for RockmanRockman"
NEW_CONSOLE_PSID = bytes(range(16))            # a made-up console that never used the service


def game_multipart_body(text_fields: dict[str, str], level_file: bytes) -> bytes:
    """Build an upload body exactly the way the game does: bare LF line endings, the file as
    the last part, and no closing boundary."""
    body = b""
    for name, value in text_fields.items():
        body += (f"--{GAME_BOUNDARY}\nContent-Disposition: form-data; name=\"{name}\"\n\n{value}\n").encode()
    body += (f"--{GAME_BOUNDARY}\nContent-Disposition: form-data; name=\"UserFile\"; filename=\"data.bin\"\n"
             "Content-Type: application/octet-stream\n\n").encode()
    return body + level_file


def archived_creator(database_url: str) -> tuple[bytes, int]:
    """An archived creator to play as: (their OpenPSID, i.e. creator hash, and their creator id)."""
    with psycopg.connect(database_url) as connection:
        creator_hash, creator_id = connection.execute(
            "SELECT creator_hash, creator_id FROM creators ORDER BY next_no DESC LIMIT 1").fetchone()
    return bytes(creator_hash), creator_id


def rating_count(database_url: str, level_id: int) -> int:
    """How many ratings a level has, read straight from the database."""
    with psycopg.connect(database_url) as connection:
        return connection.execute("SELECT rating_count FROM levels WHERE id = %s", (level_id,)).fetchone()[0]


def unit_checks(check) -> None:
    """Checks of the request parsing helpers that need no server."""
    console_id = encode_console_id(NEW_CONSOLE_PSID)
    check(len(console_id) == 28 and decode_console_id(console_id) == NEW_CONSOLE_PSID, "console ID round trip")
    check(decode_console_id("0") is None and decode_console_id("VGVzdA==") is None, "invalid console IDs rejected")
    level_bytes = b"\x00\n\n--x\r\n" * 10
    fields, files = parse_multipart(game_multipart_body({"u1": "1", "stage_name": "Ab"}, level_bytes),
                                    GAME_BOUNDARY.encode())
    check(fields == [("u1", "1"), ("stage_name", "Ab")] and files["UserFile"] == level_bytes,
          "game-style multipart parsed byte for byte")
    standard = (f"--{GAME_BOUNDARY}\r\nContent-Disposition: form-data; name=\"a\"\r\n\r\nb\r\n"
                f"--{GAME_BOUNDARY}\r\nContent-Disposition: form-data; name=\"UserFile\"; filename=\"f\"\r\n\r\n").encode()
    standard += level_bytes + f"\r\n--{GAME_BOUNDARY}--\r\n".encode()
    fields, files = parse_multipart(standard, GAME_BOUNDARY.encode())
    check(fields == [("a", "b")] and files["UserFile"] == level_bytes, "standard multipart parsed too")


async def run(data_dir: Path) -> None:
    """Start the server in-process and go through every page, printing PASS/FAIL per step."""
    config = Config()
    config.data_dir = data_dir
    config.log_requests = False
    client = TestClient(TestServer(build_app(config)), headers={"User-Agent": GAME_USER_AGENT})
    await client.start_server()
    failures = []

    def check(condition: bool, label: str) -> None:
        """Print one result and remember failures."""
        print(("PASS " if condition else "FAIL ") + label)
        if not condition:
            failures.append(label)

    unit_checks(check)
    creator_psid, creator_id = archived_creator(config.database_url)
    console_id = encode_console_id(creator_psid)

    # 1. The game's first request: GET with koide=0. The console is not known yet.
    response = await client.get(BASE_PATH + "ROCKMAN-TOP.php?rom_type=1&lang_type=1&eval=0&koide=0")
    html = await response.text()
    check(response.status == 200 and "S_slect_Y.gif" in html, "first GET shows the accept screen")
    check("charset=UTF-8" in response.headers.get("Content-Type", ""), "charset is in the Content-Type header")

    # Region and language come from the first GET: rom_type picks the home region (0 JP, 1 US,
    # 2 EU) and lang_type, the PSP system language, picks Japanese or English for JP consoles.
    def has_japanese(text: str) -> bool:
        """True when `text` has Japanese body text (every captured page carries one short
        Japanese HTML comment, so a handful of kana or kanji is not enough)."""
        return sum("\u3040" <= character <= "\u9fff" for character in text) > 10

    first_pages = {}
    for rom_type, lang_type in ((0, 0), (0, 1), (0, 4), (2, 4)):
        response = await client.get(BASE_PATH + f"ROCKMAN-TOP.php?rom_type={rom_type}&lang_type={lang_type}&eval=0&koide=0")
        first_pages[rom_type, lang_type] = await response.text()
    check(has_japanese(first_pages[0, 0]), "JP console with a Japanese PSP gets the Japanese page")
    check(not has_japanese(first_pages[0, 1]), "JP console with an English PSP gets the English page")
    check(not has_japanese(first_pages[0, 4]), "JP console with a German PSP gets the English page")
    check(not has_japanese(first_pages[2, 4]) and "img_eu" in first_pages[2, 4], "EU console gets the EU page")

    # 2. "I accept": the browser sends the console ID as `kode`. ONLINE-MAIN hands out u1/u2.
    response = await client.post(BASE_PATH + "src/ONLINE-MAIN.php", data={"kode": console_id, "area": "10", "lang_type": "1"})
    html = await response.text()
    u1 = re.search(r"name=u1\s+value=(\d+)", html).group(1)
    u2 = re.search(r"name=u2\s+value=(\d+)", html).group(1)
    check("DNTOP.php" in html and "upload_file.php" in html, f"ONLINE-MAIN served (u1={u1} u2={u2})")
    session = {"u1": u1, "u2": u2, "area": "1", "lang_type": "1"}

    # 3. A request that does carry a valid ID of a console that never accepted gets the agreement.
    html = await (await client.get(BASE_PATH + "ROCKMAN-TOP.php?rom_type=1&lang_type=1&eval=0&koke="
                                   + encode_console_id(NEW_CONSOLE_PSID).replace("+", "%2B").replace("/", "%2F")
                                   .replace("=", "%3D"))).text()
    check("LICENSE AGREEMENT" in html, "new console with an ID gets the scrolling agreement")

    # 4. STATUS already lists the archived levels of this console, before it uploads anything.
    html = await (await client.post(BASE_PATH + "src/STATUS.php", data={**session, "SORT_TYPE": "0", "PAGE": "0"})).text()
    check(len(re.findall(r"STATUS2\.php", html)) > 0, f"STATUS shows archived levels of creator {creator_id}")

    # 5. Download menu and every list.
    html = await (await client.post(BASE_PATH + "src/DNTOP.php", data={**session, "areav": "1"})).text()
    check("American list" in html and f"value={u1}" in html, "DNTOP")
    for sort in range(6):
        html = await (await client.post(BASE_PATH + "src/DOWNLOAD.php",
                                        data={**session, "areav": "1", "SORT_TYPE": str(sort), "PAGE": "0", "SEARCH": "0"})).text()
        row_count = len(re.findall(r"DOWN2\.php", html))
        check("GAME-STYLE" in html, f"DOWNLOAD sort {sort}: {row_count} rows")
    html = await (await client.post(BASE_PATH + "src/DOWNLOAD.php",
                                    data={**session, "areav": "1", "SORT_TYPE": "0", "PAGE": "0"})).text()
    newest_level = int(re.search(r"mi=(\d+)", html).group(1))

    # 6. Level detail and download: DOWN_SIZE and DOWN_CRC must match the bytes exactly.
    html = await (await client.get(BASE_PATH + f"src/DOWN2.php?u1={u1}&u2={u2}&tp=0&pg=0&mi={newest_level}"
                                   "&am=2&area=1&langt=1&areav=1")).text()
    expected_checksum = int(re.search(r"DOWN_CRC=(\d+)", html).group(1))
    expected_size = int(re.search(r"DOWN_SIZE=(\d+)", html).group(1))
    check("FRONT_LABEL=ON:4" in html and "binary.php" in html, f"DOWN2 for level {newest_level}")
    response = await client.post(BASE_PATH + "src/binary.php", data={**session, "tp": "0", "pg": "0", "mi": str(newest_level),
                                                                     "am": "2", "areav": "1", "langt": "1", "DL_TYPE": "0"})
    level_file = await response.read()
    check(len(level_file) == expected_size and sum16(level_file) == expected_checksum,
          f"binary.php returns {len(level_file)} bytes matching DOWN_CRC")
    check(len(level_file) < 0x18000, "download fits the game's buffer")

    # 7. Capcom content (SPECIAL tab).
    html = await (await client.post(BASE_PATH + "src/DOWNLOAD.php", data={**session, "areav": "1", "SORT_TYPE": "3", "PAGE": "0"})).text()
    special = int(re.search(r"mi=(\d+)", html).group(1))
    check(not re.search(r"mi=18&", html), "empty special item 18 is not listed")
    html = await (await client.get(BASE_PATH + f"src/DOWN2.php?u1={u1}&u2={u2}&tp=3&pg=0&mi={special}&am=2&area=1&langt=1&areav=1")).text()
    expected_checksum = int(re.search(r"DOWN_CRC=(\d+)", html).group(1))
    special_file = await (await client.post(BASE_PATH + "src/binary.php", data={**session, "tp": "3", "mi": str(special), "no": "1"})).read()
    check(sum16(special_file) == expected_checksum, f"special {special} downloads with matching checksum")

    # 8. Upload in the game's multipart format: a changed copy of the downloaded level, made by
    #    this console (its OpenPSID at 0x53).
    changed_level = bytearray(level_file)
    changed_level[0x30] ^= 0x01
    changed_level[0x53:0x63] = creator_psid
    changed_level = bytes(changed_level)
    def upload_fields_for(level: bytes) -> dict[str, str]:
        """The fields the game sends with an upload of `level`."""
        return {**session, "ar": "1", "lng": "1", "stage_name": "Test", "employ_player": "1", "boss": "0",
                "scroll_pack": "0", "enemy_pack": "0", "map_key": map_key_for(level),
                "MAP_SIZE": str(len(level)), "MAP_CRC": str(sum16(level))}

    upload_fields = upload_fields_for(changed_level)

    async def upload(fields: dict[str, str], level: bytes = changed_level) -> str:
        """Send an upload the way the game does and return the result page."""
        response = await client.post(BASE_PATH + "src/upload_file.php", data=game_multipart_body(fields, level),
                                     headers={"Content-Type": f"multipart/form-data; boundary={GAME_BOUNDARY}"})
        return await response.text()

    html = await upload(upload_fields)
    level_code = re.search(r"<B>([0-9-]+)</B>", html)
    check(level_code is not None and level_code.group(1).startswith(f"{creator_id:08d}-"),
          f"upload accepted under the player's old creator id: {level_code.group(1) if level_code else '?'}")
    html = await upload(upload_fields)
    check("already been uploaded" in html, "duplicate map_key rejected")
    html = await upload({**upload_fields, "MAP_CRC": "1"})
    check("Check Sum Error" in html, "bad checksum rejected")
    html = await upload({**upload_fields, "map_key": "hhE/Q1dwNW5OacTzccUoKQ==091F4CBB4AF72E00"})
    check("error" in html.lower() and "<B>" not in html, "map_key that does not match the file rejected")
    html = await upload(upload_fields_for(level_file), level_file)
    check("already been uploaded" in html, "re-upload of an archived level recognised by its map_key")

    # 9. STATUS2 for the new upload.
    html = await (await client.post(BASE_PATH + "src/STATUS.php", data={**session, "SORT_TYPE": "0", "PAGE": "0"})).text()
    own_level = re.search(r"STATUS2\.php\?[^\"]*mi=(\d+)", html)
    check(own_level is not None, "STATUS lists the upload")
    if own_level:
        html = await (await client.get(BASE_PATH + f"src/STATUS2.php?u1={u1}&u2={u2}&pg=0&mi={own_level.group(1)}"
                                       "&am=2&area=1&lang_type=1")).text()
        check("DIFFICULTY" in html, "STATUS2")

    # 10. Search by ID.
    if level_code:
        creator_part, number_part = level_code.group(1).split("-")
        html = await (await client.post(BASE_PATH + "src/DOWNLOAD.php", data={**session, "areav": "1", "SORT_TYPE": "5",
                                                                              "map_id1": creator_part, "map_id2": number_part})).text()
        check(html.count("DOWN2.php") == 1, "ID search finds the uploaded level")

    # 11. News.
    html = await (await client.post(BASE_PATH + "src/INFORMATION.php", data={**session, "SORT_TYPE": "0", "PAGE": "0"})).text()
    news = re.search(r"INFO00\.php\?[^\"]*ID=(\d+)", html)
    check(news is not None, "INFORMATION list")
    html = await (await client.get(BASE_PATH + f"src/INFO00.php?u1={u1}&u2={u2}&PAGE=0&ID={news.group(1)}&area=1&lang_type=1")).text()
    check("インフォメーション" in html, "INFO00 news post")

    # 12. Ratings: sent with the Accept form, m[] = the rated level's map_key, then four v[]
    #     scores (0..4). One archived level and one map_key the server does not know.
    ratings_before = rating_count(config.database_url, newest_level)
    response = await client.post(BASE_PATH + "src/ONLINE-MAIN.php", data=[
        ("kode", console_id), ("area", "10"), ("lang_type", "1"),
        ("m[]", map_key_for(level_file)), ("v[]", "4"), ("v[]", "3"), ("v[]", "2"), ("v[]", "4"),
        ("m[]", "AAAAAAAAAAAAAAAAAAAAAA==0000000000000000"), ("v[]", "0"), ("v[]", "0"), ("v[]", "0"), ("v[]", "0")])
    check(response.status == 200 and "DNTOP.php" in await response.text(), "ratings accepted with the Accept form")
    check(rating_count(config.database_url, newest_level) == ratings_before + 1,
          f"rating added to archived level {newest_level}")

    # 13. Images, unknown pages (status must stay 200), Japanese pages.
    response = await client.get(BASE_PATH + "img_us/kabe.gif")
    check(response.status == 200, "images served")
    response = await client.get(BASE_PATH + "src/NO-SUCH-PAGE.php")
    check(response.status == 200 and "error" in (await response.text()).lower(), "unknown page answers 200 with an error page")
    japanese_console = encode_console_id(bytes(range(100, 116)))
    html = await (await client.post(BASE_PATH + "src/ONLINE-MAIN.php", data={"kode": japanese_console, "area": "0"})).text()
    japanese_u1 = re.search(r"name=u1\s+value=(\d+)", html).group(1)
    japanese_u2 = re.search(r"name=u2\s+value=(\d+)", html).group(1)
    html = await (await client.get(BASE_PATH + f"src/DOWN2.php?u1={japanese_u1}&u2={japanese_u2}&tp=0&pg=0&mi={newest_level}"
                                   "&area=0&langt=0&areav=0")).text()
    check("../img/" in html and "ＫＢ" in html, "Japanese DOWN2")

    await client.close()
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1]) if len(sys.argv) > 1 else Config().data_dir), loop_factory=event_loop_factory)
