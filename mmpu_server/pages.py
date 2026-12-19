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

"""HTML for every page of the service.

Pages with fixed content (agreement, login, menus, errors, news posts, Capcom content) are the
captured originals from the archive with the per-session values swapped in. Pages with live data
(lists, level details, status, upload results) are built here, copying the markup of the captures
so the game's browser sees the same structure it always did.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from .util import Region, current_timestamp, fullwidth, html_name

EMPTY_LEVEL_NAME = "－" * 15      # placeholder row in level lists
EMPTY_NEWS_TITLE = "－" * 23      # placeholder row in the INFORMATION list
ROWS_PER_SCREEN = 7               # every list screen shows seven rows

SORT_RELEASE, SORT_DOWNLOADS, SORT_RATING, SORT_SPECIAL, SORT_HALL_OF_FAME, SORT_ID_SEARCH = range(6)
LEVELS_PER_LIST_PAGE = 21         # DOWNLOAD: three screens
LEVELS_PER_STATUS_PAGE = 14       # STATUS: two screens
POSTS_PER_INFORMATION_PAGE = 35   # INFORMATION: five screens


@dataclass
class Session:
    """The values every page carries in its links and forms."""
    u1: int                 # two numbers that identify the console for the rest of the visit
    u2: int
    region: Region          # region of the console: decides the images and language
    lang_type: int = 0
    koike: str = ""         # the console's Capcom ID
    timestamp: int = 0      # value of the t= cache-buster on links

    def __post_init__(self):
        """Stamp the session with the current time if no timestamp was given."""
        if not self.timestamp:
            self.timestamp = current_timestamp()

    @property
    def area(self) -> int:
        """The `area` form value of the console's region."""
        return self.region.area

    @property
    def images(self) -> str:
        """The image folder pages for this console use (img, img_us or img_eu)."""
        return self.region.image_folder

    @property
    def japanese(self) -> bool:
        """True when pages for this console are in Japanese."""
        return self.region.japanese

    def ids(self) -> str:
        """The u1/u2 part of a link."""
        return f"u1={self.u1}&u2={self.u2}"


@dataclass
class ListRow:
    """One line of a list: which level it opens, its name and the text in the right column."""
    level_id: int
    name: str
    right_column: str


# ---------------------------------------------------------------------------
# Captured pages
# ---------------------------------------------------------------------------

def fill_capture(html: str, session: Session | None, koike: str = "", koide: str = "") -> str:
    """Swap this console's values into a page captured from another console: the t= timestamp,
    the koike/koide Capcom ID fields, u1/u2, and the language number."""
    timestamp = str(current_timestamp())
    html = re.sub(r"(?<![0-9])t=\d{10}(?![0-9])", "t=" + timestamp, html)
    html = re.sub(r'(name="?koike"?\s+value=)"[^"]*"', lambda match: f'{match.group(1)}"{koike}"', html)
    html = re.sub(r'(name="?koide"?\s+value=)"[^"]*"', lambda match: f'{match.group(1)}"{koide or koike}"', html)
    if session is not None:
        html = re.sub(r"u1=\d+(&(?:amp;)?)u2=\d+",
                      lambda match: f"u1={session.u1}{match.group(1)}u2={session.u2}", html)
        html = re.sub(r"(name=u1\s+value=)\d+", lambda match: f"{match.group(1)}{session.u1}", html)
        html = re.sub(r"(name=u2\s+value=)\d+", lambda match: f"{match.group(1)}{session.u2}", html)
        html = re.sub(r"<!-- u1 = \d+ -->", f"<!-- u1 = {session.u1} -->", html)
        html = re.sub(r"<!-- u2 = \d+ -->", f"<!-- u2 = {session.u2} -->", html)
        html = re.sub(r"(name=lang_type\s+value=)\d+", lambda match: f"{match.group(1)}{session.lang_type}", html)
        html = re.sub(r"(lang_?t(?:ype)?=)\d+", lambda match: f"{match.group(1)}{session.lang_type}", html)
    return html


def set_back_link(html: str, url: str) -> str:
    """Point the page's Back button (the BACK= line of its GAME-STYLE block) at `url`."""
    return re.sub(r'"BACK=ON:[^"]*"', f'"BACK=ON:{url}"', html, count=1)


# ---------------------------------------------------------------------------
# Building blocks copied from the captures
# ---------------------------------------------------------------------------

def page_head(title: str, game_style_items: list[str]) -> str:
    """<head>, the GAME-STYLE comment the game reads, and the opening <body>."""
    items = "".join(f'\t\t"{item}",\n' for item in game_style_items)
    return ("<html>\n <head>\n  <meta http-equiv='Content-Type' content='text/html; charset=UTF-8'>\n"
            f"  <title>{title}</title>\n </head>\n<!--\n\t<GAME-STYLE>\n{items}\t</GAME-STYLE>\n-->\n"
            "<body link=white vlink=white alink=white text=white>\n<basefont size=2>\n")


def game_style(back_url: str | None, after_back: list[str] = (), at_end: list[str] = ()) -> list[str]:
    """The GAME-STYLE settings every in-service page uses. `back_url` is where the Back button
    goes; `after_back` holds download details (DOWN_CRC, ...); `at_end` holds FRONT_LABEL."""
    items = ["MOUSE=OFF", "SCROLL=OFF", "TITLE=OFF", f"BACK=ON:{back_url}" if back_url else "BACK=OFF"]
    items += list(after_back)
    items += ["FORWARD=OFF", "CANCEL=OFF", "RELOAD=OFF", "CHOICE_MV=OFF", "LINK_U=OFF"]
    items += list(at_end)
    return items


def screen_open(images: str) -> str:
    """Start of one 480x272 screen: the wall background and the logo bar."""
    return (f' <table cellspacing=0 cellpadding=0 border=0 width=480 height=272 background="../{images}/kabe.gif">\n'
            "  <tr>\n   <td>\n"
            " <table cellspacing=0 cellpadding=0 border=0 width=480 height=37>\n  <tr>\n"
            f'   <td width=266 height=37 background="../{images}/rogo.gif"></td>\n   <td width=214></td>\n'
            "  </tr>\n</table>\n")


SCREEN_CLOSE = "   </td>\n  </tr>\n</table>\n"
PAGE_END = "</body>\n</html>\n"


def screen_footer(images: str, button_image: str = "botton.gif", left_width: int = 186,
                  right_width: int = 298, gap_height: int = 9) -> str:
    """The gap and the button-help strip at the bottom of a screen."""
    return (f" <table cellspacing=0 cellpadding=0 border=0 width=480 height={gap_height}>\n  <tr>\n"
            f"   <td width=480 height={gap_height}></td>\n  </tr>\n</table>\n"
            " <table cellspacing=0 cellpadding=0 border=0 width=480 height=24>\n  <tr>\n"
            f"   <td width={left_width} height=24></td>\n"
            f"   <td width={right_width} background=\"../{images}/{button_image}\"></td>\n"
            "  </tr>\n</table>\n")


def arrow_target(target: str | None) -> str:
    """The href of an up/down arrow: nothing, an anchor on this page, or another page."""
    if not target:
        return '""'
    if target.startswith("#"):
        return target
    return f'"{target}"'


def split_into_screens(items: list) -> list[list]:
    """Cut a page's rows into screens of seven; an empty page still gets one screen."""
    screen_count = max(1, math.ceil(len(items) / ROWS_PER_SCREEN))
    return [items[number * ROWS_PER_SCREEN:(number + 1) * ROWS_PER_SCREEN] for number in range(screen_count)]


def arrow_targets(screen_number: int, screen_count: int, previous_page_url: str | None,
                  next_page_url: str | None) -> tuple[str | None, str | None]:
    """Where the up and down arrows of a screen lead: the neighbouring screen's anchor, or the
    previous/next page from the first/last screen."""
    up = previous_page_url if screen_number == 0 else f"#{screen_number:03d}"
    down = next_page_url if screen_number == screen_count - 1 else f"#{screen_number + 2:03d}"
    return up, down


def down_arrow_bar(images: str, down_target: str | None) -> str:
    """The bar under a list holding the down arrow."""
    return (f' <table cellspacing=0 cellpadding=0 border=0 width=480 height=24 background="../{images}/DL_Dbar.gif">\n'
            "  <tr>\n   <td width=228 height=24></td>\n   <td width=24 valign=top>\n"
            f'<a href={arrow_target(down_target)}><img src="../{images}/DOWN.gif" width=24 height=24></a>\n'
            "   </td>\n   <td width=228 height=24></td>\n  </tr>\n</table>\n")


# ---------------------------------------------------------------------------
# DOWNLOAD lists
# ---------------------------------------------------------------------------

def sort_button(session: Session, list_area: int, sort: int, current_sort: int) -> str:
    """One of the six tabs at the top of a DOWNLOAD list: a plain image for the open tab,
    a form that opens the list in that order for the others."""
    images = session.images
    if sort == current_sort:
        return f'   <td width=71 valign=bottom><img src="../{images}/DL_b_0{sort + 1}.gif" width=71 height=39></td>\n'
    return ("  <form action=DOWNLOAD.php method=post>\n   <td width=71 valign=top>\n"
            f"     <input type=hidden name=u1          value={session.u1} >\n"
            f"     <input type=hidden name=u2          value={session.u2} >\n"
            f"     <input type=hidden name=SORT_TYPE   value={sort} >\n"
            "     <input type=hidden name=PAGE        value=0  >\n"
            f"     <input type=hidden name=SEARCH      value={1 if sort == SORT_ID_SEARCH else 0} >\n"
            f"     <input type=hidden name=area        value={session.area} >\n"
            f"     <input type=hidden name=areav       value={list_area} >\n"
            f"     <input type=hidden name=lang_type   value={session.lang_type} >\n"
            f'     <input type=image  name=submit src="../{images}/DL_b_s_0{sort + 1}.gif" width=71 height=39>\n'
            "   </td>\n  </form>\n")


def sort_tab_bar(session: Session, list_area: int, current_sort: int, up_target: str | None) -> str:
    """The row of six sort tabs with the up arrow in the middle."""
    images = session.images
    parts = [f' <table cellspacing=0 cellpadding=0 border=0 width=480 height=54 background="../{images}/DL_Ubar.gif">\n'
             "  <tr>\n   <td width=15 height=54></td>\n"]
    for sort in range(6):
        parts.append(sort_button(session, list_area, sort, current_sort))
        if sort == SORT_RATING:
            parts.append(f"   <td width=22 valign=bottom>\n\t<a href={arrow_target(up_target)}>"
                         f"<img src=\"../{images}/UP.gif\" width=24 height=24></a>\n   </td>\n")
    parts.append("   <td width=15></td>\n  </tr>\n</table>\n")
    return "".join(parts)


def download_list_url(session: Session, sort: int, offset: int, list_area: int) -> str:
    """Link to a DOWNLOAD list page starting at row `offset`."""
    return (f"DOWNLOAD.php?{session.ids()}&SORT_TYPE={sort}&PAGE={offset}&area={session.area}"
            f"&lang_type={session.lang_type}&areav={list_area}&t={session.timestamp}&map_id1=0&map_id2=0")


def download_list(session: Session, sort: int, list_area: int, offset: int, rows: list[ListRow],
                  has_next_page: bool) -> str:
    """DOWNLOAD.php: up to 21 levels (three screens of seven) in the chosen order."""
    images = session.images
    back_url = (f"DNTOP.php?{session.ids()}&area={session.area}&lang_type={session.lang_type}"
                f"&areav={list_area}&t={session.timestamp}")
    previous_page = download_list_url(session, sort, max(0, offset - ROWS_PER_SCREEN), list_area) if offset > 0 else None
    next_page = download_list_url(session, sort, offset + LEVELS_PER_LIST_PAGE, list_area) if has_next_page else None
    right_column_width = 196 if sort == SORT_RATING else 126

    parts = [page_head("ファクトリー協会", game_style(back_url, at_end=["FRONT_LABEL=ON:1"]))]
    screens = split_into_screens(rows)
    for screen_number, screen_rows in enumerate(screens):
        up_target, down_target = arrow_targets(screen_number, len(screens), previous_page, next_page)
        first_row_index = screen_number * ROWS_PER_SCREEN
        parts.append(f"<a name={screen_number + 1:03d}></a>\n")
        parts.append(screen_open(images))
        parts.append(sort_tab_bar(session, list_area, sort, up_target))
        if sort == SORT_SPECIAL:
            left_edge = f'   <td width=32 background="../{images}/DL_tate_new.gif" >\n   </td>\n'
        else:
            left_edge = f'   <td width=32><img src="../{images}/DL_tate_new.gif" width=32 height=124></td>\n'
        parts.append(" <table cellspacing=0 cellpadding=0 border=0 width=480 height=124>\n  <tr>\n"
                     "   <td width=26 height=124></td>\n" + left_edge +
                     "   <td width=385 bgcolor=#4264BA>\n"
                     f"<IMG SRC=\"\" WIDTH=0 HEIGHT=0 USEMAP=#LINK_BOX{first_row_index} BORDER=0>\n"
                     f"<MAP NAME=LINK_BOX{first_row_index}>\n"
                     " <table cellspacing=0 cellpadding=0 border=0 width=385>\n")
        for row_number in range(ROWS_PER_SCREEN):
            parts.append("  <tr>\n   <td width=1  height=16 align=right></td>\n")
            if row_number < len(screen_rows):
                row = screen_rows[row_number]
                position = offset + first_row_index + row_number
                detail_url = (f"DOWN2.php?{session.ids()}&tp={sort}&pg={position}&mi={row.level_id}&am=2"
                              f"&area={session.area}&langt={session.lang_type}&areav={list_area}"
                              f"&map_id1=0&map_id2=0&t={session.timestamp}")
                top = 16 * row_number
                parts.append(f'   <td width=258 align=left >\n    <AREA SHAPE=RECT COORDS="1,{top},371,{top + 16}" '
                             f'HREF="{detail_url}">\n{html_name(row.name)}</td>\n'
                             f"   <td width={right_column_width} align=left >：{row.right_column}</td>\n")
            else:
                parts.append(f"   <td width=258 align=left >{EMPTY_LEVEL_NAME}</td>\n"
                             f"   <td width={right_column_width} align=left >：--/--/----</td>\n")
            parts.append("  </tr>\n")
        parts.append(" </table>\n</MAP>\n   </td>\n"
                     f'   <td width=5  ><img src="../{images}/DL_tate.gif" width=5 height=124></td>\n'
                     "   <td width=32 ></td>\n  </tr>\n</table>\n")
        parts.append(down_arrow_bar(images, down_target))
        parts.append(screen_footer(images))
        parts.append(SCREEN_CLOSE)
    parts.append(PAGE_END)
    return "".join(parts)


# ---------------------------------------------------------------------------
# DOWN2 (level details)
# ---------------------------------------------------------------------------

def rating_averages(level) -> list[float]:
    """Average score (1..5) for difficulty, uniqueness, size and overall; zeros if unrated."""
    count = level["rating_count"]
    if not count:
        return [0.0] * 4
    return [level["sum_difficulty"] / count, level["sum_uniqueness"] / count,
            level["sum_size"] / count, level["sum_overall"] / count]


def level_code(level) -> str:
    """The ID players share, e.g. 30357300-001 (creator id, then that creator's level number)."""
    return f"{level['creator_id']:08d}-{level['creation_no']:03d}"


def download_list_back_url(session: Session, sort: int, position: int, list_area: int) -> str:
    """Back link from a detail page to the list it was opened from."""
    return (f"DOWNLOAD.php?{session.ids()}&SORT_TYPE={sort}&PAGE={position}&area={session.area}"
            f"&lang_type={session.lang_type}&areav={list_area}&map_id1=0&map_id2=0&t={session.timestamp}")


def level_detail(session: Session, level, date_text: str, sort: int, position: int, list_area: int) -> str:
    """DOWN2.php for a user level. Its GAME-STYLE block tells the game the file's size and
    checksum, and FRONT_LABEL=ON:4 makes the confirm button post the hidden binary.php form."""
    images = session.images
    code = level_code(level)
    back_url = download_list_back_url(session, sort, position, list_area)
    style_items = game_style(back_url,
                             after_back=[f"DOWN_CRC={level['crc']}", f"DOWN_SIZE={level['data_size']}",
                                         "MAP_TYPE=0", f"MAP_ID=ID {code}"],
                             at_end=["FRONT_LABEL=ON:4"])
    rating_text = "/".join(f"{average:.2f}" for average in rating_averages(level))
    if session.japanese:
        player, boss = level["player_jp"], level["boss_jp"]
        scenery_pack, enemy_pack = level["scenery_jp"], level["enemy_jp"]
        downloads_text = fullwidth(level["downloads"]) + "回"
        size_text = fullwidth(f"{level['size_kb']}KB")
        code_text, rating_text = fullwidth(code), fullwidth(rating_text)
        first_column_width, second_column_width = 188, 154
    else:
        player, boss = level["player_en"], level["boss_en"]
        scenery_pack, enemy_pack = level["scenery_en"], level["enemy_en"]
        downloads_text, size_text, code_text = str(level["downloads"]), f"{level['size_kb']}KB", code
        first_column_width, second_column_width = 218, 124

    def detail_cell(icon_number: int, text: str, width: int | None = None, colspan: int | None = None) -> str:
        """An icon and its value, as one pair of table cells."""
        attributes = (f" width={width}" if width else "") + (f" colspan={colspan}" if colspan else "")
        return (f"   <td width=32>\n    <img src=../{images}/r_icon{icon_number}.gif width=32 height=24 >\n   </td>\n"
                f"   <td{attributes}>\n\t{text}\n   </td>\n")

    return "".join([
        page_head("ダウンロード", style_items), screen_open(images),
        f' <table cellspacing=0 cellpadding=0 border=0 width=480 height=44 background="../{images}/DL_dl_Ubar.gif">\n'
        "  <tr>\n   <td colspan=3 width=480 height=7></td>\n  </tr>\n  <tr>\n   <td width=22 height=37></td>\n"
        f'   <td width=282 height=37 background="../{images}/title.gif">\n\t　{html_name(level["name"])} </td>\n'
        "   <td width=176 height=37></td>\n  </tr>\n </table>\n"
        " <table cellspacing=0 cellpadding=0 border=0 width=480 height=124>\n  <tr>\n"
        "   <td width=32 height=124></td>\n"
        f'   <td width=5  ><img src="../{images}/DL_dl_tate.gif" width=5 height=124></td>\n'
        "   <td width=406 bgcolor=#35866E>\n"
        " <table cellspacing=0 cellpadding=0 border=0>\n  <tr>\n   <td width=406 height=4 colspan=4>\n"
        "   </td>\n  </tr>\n</table>\n"
        " <table cellspacing=0 cellpadding=0 border=0>\n  <tr>\n",
        detail_cell(1, player or "", width=first_column_width), detail_cell(2, boss or "", width=second_column_width),
        "  </tr>\n  <tr>\n",
        detail_cell(6, scenery_pack or ""), detail_cell(7, enemy_pack or ""),
        "  </tr>\n  <tr>\n",
        detail_cell(3, downloads_text), detail_cell(8, date_text),
        "  </tr>\n  <tr>\n",
        detail_cell(9, code_text + "\n"), detail_cell(4, size_text),
        "  </tr>\n  <tr>\n",
        # Rated levels have a <BR> after the scores; unrated ones did not.
        detail_cell(5, rating_text + ("\n<BR>" if level["rating_count"] else ""), colspan=3),
        "  </tr>\n</table>\n   </td>\n"
        f'   <td width=5  ><img src="../{images}/DL_dl_tate.gif" width=5 height=124></td>\n'
        "   <td width=32 ></td>\n  </tr>\n</table>\n",
        binary_download_form(session, sort, position, level["id"], list_area, html_name(level["name"])),
        screen_footer(images, gap_height=13),
        SCREEN_CLOSE, PAGE_END])


def binary_download_form(session: Session, sort: int, position: int, level_id: int, list_area: int,
                         alt_text: str) -> str:
    """The invisible form that the confirm button submits to fetch the level file."""
    return (f' <table cellspacing=0 cellpadding=0 border=0 width=480 height=30 background="../{session.images}/inf_Dbar.gif">\n'
            "  <tr>\n   <td width=92 height=30></td>\n  <form DOWNLOAD action=\"binary.php\" method=post >\n"
            "   <td width=56 height=30 align=center>\n"
            f"     <input type=hidden name=u1          value={session.u1} >\n"
            f"     <input type=hidden name=u2          value={session.u2} >\n"
            f"     <input type=hidden name=tp          value={sort} >\n"
            f"     <input type=hidden name=pg          value={position} >\n"
            f"     <input type=hidden name=mi          value={level_id} >\n"
            "     <input type=hidden name=am          value=2 >\n"
            f"     <input type=hidden name=area        value={session.area} >\n"
            f"     <input type=hidden name=areav       value={list_area} >\n"
            f"     <input type=hidden name=langt       value={session.lang_type} >\n"
            f'     <input type=image src="" name=submit width=0 height=0 ALT="{alt_text}">\n'
            "   </td>\n  </form>\n   <td width=81 ></td>\n   <td width=22 ></td>\n   <td width=81 ></td>\n"
            "   <td width=56 ></td>\n   <td width=92 ></td>\n  </tr>\n</table>\n")


def special_detail(session: Session, captured_html: str, sort: int, position: int, list_area: int) -> str:
    """DOWN2.php for Capcom content: the captured page with this console's values."""
    html = fill_capture(captured_html, session)
    html = set_back_link(html, download_list_back_url(session, sort, position, list_area))
    replacements = {"pg": position, "tp": sort, "area": session.area, "areav": list_area}
    for field_name, value in replacements.items():
        html = re.sub(rf"(name={field_name}\s+value=)\d+", lambda match, value=value: f"{match.group(1)}{value}", html)
    return html


# ---------------------------------------------------------------------------
# STATUS / STATUS2
# ---------------------------------------------------------------------------

def status_list_url(session: Session, offset: int) -> str:
    """Link to the player's own-uploads list starting at row `offset`."""
    return (f"STATUS.php?{session.ids()}&PAGE={offset}&area={session.area}"
            f"&lang_type={session.lang_type}&t={session.timestamp}")


def information_status_tabs(session: Session, open_tab: str, up_target: str | None) -> str:
    """The INFORMATION | STATUS tab bar shared by both lists. `open_tab` is "status" or "information"."""
    images = session.images

    def tab_form(action: str, image: str) -> str:
        """The clickable tab that opens the other list."""
        return (f'  <form action="{action}" method="post">\n   <td width=184 height=39 valign=top>\n'
                f"     <input type=hidden name=u1          value={session.u1} >\n"
                f"     <input type=hidden name=u2          value={session.u2} >\n"
                f"     <input type=hidden name=area        value={session.area} >\n"
                f"     <input type=hidden name=lang_type   value={session.lang_type} >\n"
                "     <input type=hidden name=SORT_TYPE   value=0  >\n"
                "     <input type=hidden name=PAGE        value=0  >\n"
                f'     <input type=image  name=submit src="../{images}/{image}" width=184 height=39>\n'
                "   </td>\n  </form>\n")

    up_arrow = (f"   <td width=52 align=center valign=bottom>\n<a href={arrow_target(up_target)}>"
                f"<img src=\"../{images}/UP.gif\" width=24 height=24></a>\n   </td>\n")
    parts = [f' <table cellspacing=0 cellpadding=0 border=0 width=480 height=54 background="../{images}/DL_Ubar.gif">\n'
             "  <tr>\n   <td width=30 height=54></td>\n"]
    if open_tab == "status":
        parts += [tab_form("INFORMATION.php", "inf_b_s_01.gif"), up_arrow,
                  f'   <td width=184 height=39 valign=bottom><img src="../{images}/inf_b_02.gif" width=184 height=39></td>\n']
    else:
        parts += [f'   <td width=184 height=39 valign=bottom><img src="../{images}/inf_b_01.gif" width=183 height=39></td>\n',
                  up_arrow, tab_form("STATUS.php", "inf_b_s_02.gif")]
    parts.append("   <td width=30></td>\n  </tr>\n</table>\n")
    return "".join(parts)


def status_list(session: Session, offset: int, rows: list[ListRow], has_next_page: bool) -> str:
    """STATUS.php: the levels this player uploaded, two screens per page."""
    images = session.images
    back_url = f"ONLINE-MAIN.php?{session.ids()}&area={session.area}&lang_type={session.lang_type}&t={session.timestamp}"
    previous_page = status_list_url(session, max(0, offset - ROWS_PER_SCREEN)) if offset > 0 else None
    next_page = status_list_url(session, offset + LEVELS_PER_STATUS_PAGE) if has_next_page else None

    parts = [page_head("ステータス", game_style(back_url, at_end=["FRONT_LABEL=ON:1"]))]
    screens = split_into_screens(rows)
    for screen_number, screen_rows in enumerate(screens):
        up_target, down_target = arrow_targets(screen_number, len(screens), previous_page, next_page)
        first_row_index = screen_number * ROWS_PER_SCREEN
        parts.append(f"<a name={screen_number + 1:03d}></a>\n")
        parts.append(screen_open(images))
        parts.append(information_status_tabs(session, "status", up_target))
        parts.append(" <table cellspacing=0 cellpadding=0 border=0 width=480 height=124>\n  <tr>\n"
                     "   <td width=32 height=124></td>\n"
                     f'   <td width=5  ><img src="../{images}/DL_tate.gif" width=5 height=124></td>\n'
                     "   <td width=406 bgcolor=#4264BA>\n <table cellspacing=0 cellpadding=0 border=0>\n"
                     f"<IMG SRC=\"\" WIDTH=0 HEIGHT=0 USEMAP=#LINK_BOX{first_row_index} BORDER=0>\n"
                     f"<MAP NAME=LINK_BOX{first_row_index}>\n")
        for row_number in range(ROWS_PER_SCREEN):
            if row_number < len(screen_rows):
                row = screen_rows[row_number]
                detail_url = (f"STATUS2.php?{session.ids()}&pg={offset + first_row_index + row_number}"
                              f"&mi={row.level_id}&am=2&area={session.area}&lang_type={session.lang_type}"
                              f"&t={session.timestamp}")
                top = 6 + 16 * row_number
                parts.append("  <tr>\n   <td width=10 height=16 align=right></td>\n"
                             f'   <td width=270 align=left >   <AREA SHAPE=RECT COORDS="10,{top},400,{top + 17}" '
                             f'HREF="{detail_url}">{html_name(row.name)}</a></td>\n'
                             f"   <td width=126 align=left >：{row.right_column}</td>\n  </tr>\n")
            else:
                parts.append("  <tr>\n   <td width=10  height=16 align=right></td>\n"
                             f"   <td width=270 align=left >{EMPTY_LEVEL_NAME}</td>\n"
                             "   <td width=126 align=left >：--/--/----</td>\n  </tr>\n")
        parts.append(" </table>\n</MAP>\n   </td>\n"
                     f'   <td width=5  ><img src="../{images}/DL_tate.gif" width=5 height=124></td>\n'
                     "   <td width=32 ></td>\n  </tr>\n</table>\n")
        parts.append(down_arrow_bar(images, down_target))
        parts.append(screen_footer(images, left_width=206, right_width=274))
        parts.append(SCREEN_CLOSE)
    parts.append(PAGE_END)
    return "".join(parts)


BAR_COLOURS = ["momo", "blue", "green", "yellow", "red"]   # 1 point .. 5 points
BAR_TOTAL_WIDTH = 250


def bar_widths(votes_per_score: list[float]) -> list[int]:
    """Pixel widths of the five coloured bars for one criterion; together they fill 250 px.
    Vote counts of archived levels are fractional (they were worked back out of the captured
    bar widths), which lets the original bars be drawn again pixel for pixel."""
    total_votes = sum(votes_per_score)
    if not total_votes:
        return [0] * 5
    widths = [round(BAR_TOTAL_WIDTH * votes / total_votes) for votes in votes_per_score]
    rounding_error = BAR_TOTAL_WIDTH - sum(widths)
    if rounding_error:
        biggest = max(range(5), key=lambda score_index: votes_per_score[score_index])
        widths[biggest] += rounding_error
    return widths


def right_aligned(number, width: int = 5) -> str:
    """A full-width number padded on the left with full-width spaces to `width` characters,
    the way STATUS2 lines up its download and rating counts."""
    digits = fullwidth(number)
    return "　" * max(0, width - len(digits)) + digits


def status_detail(session: Session, level, back_offset: int) -> str:
    """STATUS2.php: downloads, rating count and a bar chart of the votes for one level."""
    images = session.images
    back_url = status_list_url(session, back_offset)
    rating_count = level["rating_count"]
    histogram = json.loads(level["hist"]) if level["hist"] else [[0] * 5 for _ in range(4)]
    if session.japanese:
        criteria_labels = ["むずかしさ", "ユニークさ", "ステージの広さ", "総合評価"]
        review_label, count_suffix = "評価", "回"
    else:
        criteria_labels = ["DIFFICULTY", "UNIQUENESS", "SIZE", "OVERALL"]
        review_label, count_suffix = "REVIEW", ""
    downloads_text = right_aligned(level["downloads"]) + count_suffix
    raters_text = right_aligned(rating_count) + count_suffix
    code_text = fullwidth(level_code(level))
    # The captured page writes "&nbsp;" and then pads the number with full-width spaces.

    parts = [page_head("ステータス詳細", game_style(back_url, at_end=["FRONT_LABEL=ON:4"])), screen_open(images),
             f' <table cellspacing=0 cellpadding=0 border=0 width=480 height=44 background="../{images}/DL_dl_Ubar.gif">\n'
             "  <tr>\n   <td width=480 height=7 colspan=3></td>\n  </tr>\n  <tr>\n   <td width=22 height=37></td>\n"
             f'   <td width=282 height=37 background="../{images}/title.gif">\n\t　{html_name(level["name"])}\n   </td>\n'
             "   <td width=176 height=37></td>\n  </tr>\n </table>\n"
             " <table cellspacing=0 cellpadding=0 border=0 width=480 height=132>\n  <tr>\n   <td width=32 height=132></td>\n"
             f'   <td width=5  ><img src="../{images}/DL_dl_tate.gif" width=5 height=132></td>\n'
             "   <td width=406 bgcolor=#35866E>\n"
             f"　<img src=../{images}/r_icon3.gif width=32 height=24 >&nbsp;{downloads_text}　"
             f"<img src=../{images}/r_icon9.gif width=32 height=24 >{code_text}<BR>\n"
             f"　<img src=../{images}/r_icon5.gif width=32 height=24 >&nbsp;{raters_text}<BR>\n"
             " <table cellspacing=0 cellpadding=0 border=0 width=406 height=18>\n  <tr>\n"
             "   <td width=406 height=1 colspan=7></td>\n  </tr>\n  <tr>\n"
             f"   <td width=136 height=16>&nbsp;{review_label}</td>\n"
             f'   <td width=250 background="../{images}/line_color.gif">\n'
             " <table cellspacing=0 cellpadding=0 border=0 width=250 height=16>\n  <tr>\n"
             "   <td width=50 height=16 align=center><font size=1 color=black>１Ｐ</font></td>\n"
             "   <td width=50 align=center><font size=1 color=black>２Ｐ</font></td>\n"
             "   <td width=50 align=center><font size=1 color=black>３Ｐ</font></td>\n"
             "   <td width=50 align=center><font size=1 color=black>４Ｐ</font></td>\n"
             "   <td width=50 align=center><font size=1 color=black>５Ｐ</font></td>\n"
             "  </tr>\n </table>\n   </td>\n   <td width=20 height=16></td>\n  </tr>\n  <tr>\n"
             "   <td width=406 height=1 colspan=7></td>\n  </tr>\n </table>\n"
             "<table cellspacing=0 cellpadding=0 border=0 width=406 >\n"]
    for label, votes_per_score in zip(criteria_labels, histogram):
        bars = "".join(f'<img src="../{images}/line_{colour}.gif" width={width} height=16 >'
                       for colour, width in zip(BAR_COLOURS, bar_widths(votes_per_score)) if width)
        parts.append(f"<tr>\n <td width=136 >\n　{label}</td>\n"
                     f' <td width=250 height=16 background="../{images}/line_null.gif">{bars}</td>\n'
                     " <td width=20></td>\n</tr>\n")
    parts.append("</table>\n   </td>\n"
                 f'   <td width=5  ><img src="../{images}/DL_dl_tate.gif" width=5 height=132></td>\n'
                 "   <td width=32 ></td>\n  </tr>\n</table>\n"
                 f' <table cellspacing=0 cellpadding=0 border=0 width=480 height=30 background="../{images}/inf_Dbar.gif">\n'
                 "  <tr>\n   <td width=480 height=30></td>\n  </tr>\n</table>\n")
    parts.append(screen_footer(images, button_image="botton_02.gif", gap_height=5))
    parts += [SCREEN_CLOSE, PAGE_END]
    return "".join(parts)


# ---------------------------------------------------------------------------
# INFORMATION / INFO00
# ---------------------------------------------------------------------------

def information_list_url(session: Session, offset: int) -> str:
    """Link to the news list starting at row `offset`."""
    return (f"INFORMATION.php?{session.ids()}&PAGE={offset}&area={session.area}"
            f"&lang_type={session.lang_type}&t={session.timestamp}")


def information_list(session: Session, offset: int, posts: list[tuple[int, str]], has_next_page: bool) -> str:
    """INFORMATION.php: news titles, five screens per page. `posts` is [(news id, title)]."""
    images = session.images
    back_url = f"ONLINE-MAIN.php?{session.ids()}&area={session.area}&lang_type={session.lang_type}&t={session.timestamp}"
    previous_page = information_list_url(session, max(0, offset - ROWS_PER_SCREEN)) if offset > 0 else None
    next_page = information_list_url(session, offset + POSTS_PER_INFORMATION_PAGE) if has_next_page else None
    left_edge_rows = "".join("  <tr>\n   <td width=32 height=16></td>\n  </tr>\n" for _ in range(ROWS_PER_SCREEN))

    parts = [page_head("インフォメーション", game_style(back_url, at_end=["FRONT_LABEL=ON:1"]))]
    screens = split_into_screens(posts)
    for screen_number, screen_posts in enumerate(screens):
        up_target, down_target = arrow_targets(screen_number, len(screens), previous_page, next_page)
        first_row_index = screen_number * ROWS_PER_SCREEN
        parts.append(f"<a name={screen_number + 1:03d}></a>\n")
        parts.append(screen_open(images))
        parts.append(information_status_tabs(session, "information", up_target))
        parts.append(" <table cellspacing=0 cellpadding=0 border=0 width=480 height=124>\n  <tr>\n"
                     "   <td width=26 height=124></td>\n"
                     f'   <td width=32 background="../{images}/DL_tate_new.gif" >\n'
                     f"    <table cellspacing=0 cellpadding=0 border=0 width=32>\n{left_edge_rows}    </table>\n   </td>\n"
                     "   <td width=385 bgcolor=#4264BA>\n"
                     f"<IMG SRC=\"\" WIDTH=0 HEIGHT=0 USEMAP=#LINK_BOX{first_row_index} BORDER=0>\n"
                     f"<MAP NAME=LINK_BOX{first_row_index}>\n"
                     " <table cellspacing=0 cellpadding=0 border=0>\n")
        for row_number in range(ROWS_PER_SCREEN):
            if row_number < len(screen_posts):
                news_id, title = screen_posts[row_number]
                post_url = (f"INFO00.php?{session.ids()}&PAGE={offset + first_row_index + row_number}&ID={news_id}"
                            f"&area={session.area}&lang_type={session.lang_type}&t={session.timestamp}")
                top = 16 * row_number
                parts.append("  <tr>\n   <td width=1  height=16 align=right></td>\n   <td width=384 align=left>\n"
                             f'   <AREA SHAPE=RECT COORDS="1,{top},371,{top + 16}" HREF="{post_url}">{title}</td>\n'
                             "  </tr>\n")
            else:
                parts.append(f"  <tr>\n   <td width=1 height=16></td>\n   <td width=384>{EMPTY_NEWS_TITLE}</td>\n  </tr>\n")
        parts.append("  </table>\n</MAP>\n   </td>\n"
                     f'   <td width=5  ><img src="../{images}/DL_tate.gif" width=5 height=124></td>\n'
                     "   <td width=32 ></td>\n  </tr>\n</table>\n")
        parts.append(down_arrow_bar(images, down_target))
        parts.append(screen_footer(images))
        parts.append(SCREEN_CLOSE)
    parts.append(PAGE_END)
    return "".join(parts)


def news_post(session: Session, captured_html: str, list_position: int) -> str:
    """INFO00.php: a captured news post whose Back button returns to the list."""
    return set_back_link(fill_capture(captured_html, session), information_list_url(session, list_position))


# ---------------------------------------------------------------------------
# Upload results and errors
# ---------------------------------------------------------------------------

def upload_result(session: Session, captured_html: str, level_name: str, new_code: str | None) -> str:
    """The "Upload complete" or "already uploaded" page with this level's name and new ID."""
    html = fill_capture(captured_html, session)
    html = set_back_link(html, f"ONLINE-MAIN.php?{session.ids()}&area={session.area}"
                               f"&lang_type={session.lang_type}&t={session.timestamp}")
    html = re.sub(r'(background="\.\./[a-z_]+/title\.gif">\s*\n\t　)[^\n]*',
                  lambda match: match.group(1) + html_name(level_name), html, count=1)
    if new_code:
        shown_code = fullwidth(new_code) if session.japanese else new_code
        html = re.sub(r"<B>[0-9０-９\-]+</B>", f"<B>{shown_code}</B>", html, count=1)
    return html


def error_page(captured_html: str, message: str | None = None) -> str:
    """A captured error page, optionally with a different message."""
    if message:
        return re.sub(r"(<font color=white>\s*\n)[^\n]*", lambda match: match.group(1) + message,
                      captured_html, count=1)
    return captured_html
