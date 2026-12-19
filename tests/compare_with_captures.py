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

"""Render pages with the real imported data and compare them with the pages captured from the
original service before it closed. Prints a diff for every page that differs.

    python tests/compare_with_captures.py [ARCHIVE_DIR]

The database is the one in MMPU_DATABASE_URL, filled by a full import.
"""

import asyncio
import difflib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mmpu_server import pages  # noqa: E402
from mmpu_server.app import MegaManService, event_loop_factory  # noqa: E402
from mmpu_server.config import Config  # noqa: E402
from mmpu_server.pages import Session  # noqa: E402
from mmpu_server.util import REGIONS, format_detail_date, parse_date  # noqa: E402


def normalise(html: str) -> list[str]:
    """Strip what legitimately differs (session numbers, timestamps, whitespace, tbody)."""
    html = re.sub(r"u1=\d+", "u1=X", html)
    html = re.sub(r"u2=\d+", "u2=X", html)
    html = re.sub(r"(name=u[12]\s+value=)\d+", r"\1X", html)
    html = re.sub(r"t=\d{10}", "t=T", html)
    html = html.replace('"', "")
    return [line.strip() for line in html.splitlines() if line.strip()]


def compare(label: str, ours: str, captured: str) -> bool:
    """Print a short diff and return True when the pages match."""
    diff = list(difflib.unified_diff(normalise(captured), normalise(ours), "captured", "ours", lineterm="", n=0))
    print(("SAME " if not diff else "DIFF ") + label)
    for line in diff[:24]:
        print("    " + line)
    return not diff


async def compare_all(config: Config) -> bool:
    """Compare a set of representative pages in every region; True when all of them match."""
    service = MegaManService(config)
    await service.database.open()
    raw = config.archive_dir / "Raw Data" / "User Levels"
    all_same = True
    for region_code in ("US", "JP", "EU"):
        region = REGIONS[region_code]
        captured_folder = raw / region_code / "ROCKPSP" / "src"
        captured_list = (captured_folder / "DOWNLOAD (In Order of Release).html").read_text(encoding="utf-8")
        captured_ids = [int(found) for found in re.findall(r"mi=(\d+)", captured_list)]
        session = Session(1, 1, region)

        # The release list: same levels in the same order? (newest levels only, so ignore the
        # few uploaded after the capture was taken)
        rows, _more = await service.list_rows(pages.SORT_RELEASE, region, region, 0)
        our_ids = [row.level_id for row in rows]
        same_order = our_ids[:len(captured_ids)] == captured_ids
        print(("SAME " if same_order else "DIFF ") + f"{region_code} release list ids  captured={captured_ids[:8]}... ours={our_ids[:8]}...")
        all_same &= same_order

        rows, _more = await service.list_rows(pages.SORT_DOWNLOADS, region, region, 0)
        captured_download_list = (captured_folder / "DOWNLOAD (In Order of Download).html").read_text(encoding="utf-8")
        captured_ids = [int(found) for found in re.findall(r"mi=(\d+)", captured_download_list)]
        same_order = [row.level_id for row in rows] == captured_ids
        print(("SAME " if same_order else "DIFF ") + f"{region_code} most-downloaded list ids")
        all_same &= same_order

        # A level detail page and its rating page.
        for level_id in (1, 2, 500):
            level = await service.database.one("SELECT * FROM levels WHERE id = %s", (level_id,))
            captured_detail = (raw / region_code / str(level_id) / "info.html").read_text(encoding="utf-8")
            back = re.search(r"SORT_TYPE=(\d+)&PAGE=(\d+)", captured_detail)
            date_text = format_detail_date(parse_date(level[f"date_{region_code.lower()}"]), region)
            ours = pages.level_detail(session, level, date_text, int(back.group(1)), int(back.group(2)), region.area)
            all_same &= compare(f"{region_code} DOWN2 level {level_id}", ours, captured_detail)
            captured_rating = (raw / region_code / str(level_id) / "rating.html").read_text(encoding="utf-8")
            ours = pages.status_detail(session, level, 0)
            all_same &= compare(f"{region_code} STATUS2 level {level_id}", ours, captured_rating)
    await service.database.close()
    return all_same


def main() -> None:
    """Run the comparison and print the overall result."""
    config = Config()
    if len(sys.argv) > 1:
        config.archive_dir = Path(sys.argv[1])
    config.log_requests = False
    all_same = asyncio.run(compare_all(config), loop_factory=event_loop_factory)
    print("\nall pages match" if all_same else "\nsome pages differ (see above)")
    sys.exit(0 if all_same else 1)


if __name__ == "__main__":
    main()
