# Mega Man Powered Up replacement server

A stand-in for the online service of the PSP game *Mega Man Powered Up* (*Rockman Rockman*),
which Capcom closed on 30 November 2022. It serves the in-game "Mega Man Powered Up WEB" pages
from `phantom.capcom.co.jp/psp/ROCKPSP/`, so players can:

* browse and download the **83,130 archived user levels** (newest, most downloaded, top rated,
  Hall of Fame, search by ID), in the Japanese, American and European lists;
* download the **Capcom content** (unlock data, special stages, packs) from the SPECIAL tab;
* **upload** new levels and get a level ID to share;
* see their uploads and the rating breakdown of each one (STATUS);
* send ratings, and read the original news posts (INFORMATION).

The pages are rebuilt from pages captured from the real service before it closed, so the game
sees the same HTML, the same `GAME-STYLE` control blocks and the same images it always did.

> **Status:** every page works end to end in automated tests that send requests exactly the way
> the decrypted game code builds them, and the generated pages match the captured originals.
> All functionality (connecting, downloading a level, uploading a level, reading information) has **only been tested on PPSSPP**.
> Additional points still to confirm are listed under [Unknowns](#unknowns).

---

## How it works (short version)

The game's built-in browser talks plain HTML forms to a handful of `.php` pages:

| Page | What it does |
|---|---|
| `ROCKMAN-TOP.php` | The first page: `GET ?rom_type=1&lang_type=N&eval=0&koide=0`. Shows "accept / decline". |
| `src/ONLINE-MAIN.php` | "I accept" sends the console ID. Main menu. Hands out two numbers, `u1` and `u2`, that identify the console from then on. |
| `src/DNTOP.php` → `src/DOWNLOAD.php` | Download menu and level lists (7 rows per screen, 21 per page). |
| `src/DOWN2.php` | Level details. Its `GAME-STYLE` block gives the file's size and checksum. |
| `src/binary.php` | The level file itself. |
| `src/upload_file.php` | Upload a level. |
| `src/STATUS.php`, `src/STATUS2.php` | Your uploads and their ratings. |
| `src/INFORMATION.php`, `src/INFO00.php` | News. |

The download checksum (`DOWN_CRC`, and `MAP_CRC` on upload) is the 16-bit sum of every byte of
the file.

A few things about the game's browser shape the code (all found in the decrypted game code):

* **Plain HTTP only**, port 80. The start URL is hard-coded as `http://`; no certificate is needed.
* **The console ID.** When a page has a hidden input named `koide` or `koike`, the browser
  replaces its value with an ID made from the console's OpenPSID and sends it as `kode` / `koke`.
  The server decodes it (`gamerequest.py`). The same 16 bytes are stored at 0x53 of every level a
  console saves, so a returning player is matched to their archived levels and keeps their old
  creator ID for new uploads. (In the archive a console maps to one creator ID in all but about
  1.5% of cases; where it made levels under several IDs, the ID with the most levels is used.)
* **The map_key identifies a level save.** It is base64 of the creator's OpenPSID plus the level's
  creation time, and the server works it out from the file (`leveldata.map_key_for`). That lets
  the server check what the game sends on upload, recognise a level that was uploaded before
  (including the 83,130 archived ones), and match ratings to levels.
* **Ratings** come with the Accept form to `ONLINE-MAIN.php`: up to 30 `m[]` values (map_keys of
  rated levels), each followed by four `v[]` scores from 0 to 4 (difficulty, uniqueness, size,
  overall).
* **Uploads are not standard multipart**: LF line endings and no closing boundary. The server has
  its own parser (`gamerequest.py`).
* **Only status 200 works.** Any other status is a connection error to the game, so errors are
  served as the captured error pages with status 200, and redirects are never used.
* **Responses must stay under 98,304 bytes**, the game's receive buffer.
* **Text encoding:** the game assumes Shift-JIS unless the `Content-Type` header names a charset,
  so every page is sent as `text/html; charset=UTF-8`. Non-ASCII text the game sends is Shift-JIS.

The full write-ups are in `../Mega Man Powered Up Replacement Server Research/`:
`Findings and Plan.md` (the service, from the archive), `EBOOT Network Analysis.md`
(the game's network code) and `Hidden and Undocumented Features.md` (ratings, map_key, unlocks).

## Requirements

* Python 3.12 or newer, and `pip install -r requirements.txt` (`aiohttp` and `psycopg`), **or** Docker.
* PostgreSQL 14 or newer (Docker Compose starts one for you). All levels, pages, news, players
  and ratings live there; only the images, a spare copy of each upload and the request log are
  kept on disk in `data/`.
* The archive of the original service: the `Mega Man Powered Up Raw Data` folder
  (`Database/levelData.db` and `Raw Data/...`). It is only needed once, to build the server's
  database. It is not part of this repository; it comes from the Internet Archive item
  [Mega_Man_Powered_Up_Documentation](https://archive.org/details/Mega_Man_Powered_Up_Documentation).

## Quick start (on your own PC)

```sh
pip install -r requirements.txt

# 0. Create a database and a user for it (any name and password you like).
createuser -P mmpu
createdb -O mmpu mmpu
export MMPU_DATABASE_URL=postgresql://mmpu:<password>@localhost:5432/mmpu
# (PowerShell: $env:MMPU_DATABASE_URL = "postgresql://mmpu:<password>@localhost:5432/mmpu")

# 1. Fill the database and data/static/ from the archive (a few minutes, about 260 MB).
python -m mmpu_server import --archive "../Mega Man Powered Up Raw Data"

# 2. Run the server on port 80, with the DNS helper on port 53.
python -m mmpu_server serve --dns
```

Open <http://localhost/> and you should see "Mega Man Powered Up replacement server is running."
Ports below 1024 may need administrator rights; use `--port 8080` to test without them
(the game itself always connects to port 80).

## Connecting the game

The game looks up `phantom.capcom.co.jp`. Make that name resolve to your server:

* **DNS helper (easiest).** Run the server with `--dns` (or `MMPU_DNS=1` in Docker). It answers
  `phantom.capcom.co.jp` with the server's address and refuses every other name (set
  `MMPU_DNS_FORWARD=1` to relay them to 1.1.1.1 instead, on a private network only). Then set
  the **primary DNS** of the console's network connection to the server's IP address:
  * *PSP:* Settings → Network Settings → Infrastructure Mode → your connection → Custom →
    DNS Setting: Manual → Primary DNS.
  * *PPSSPP:* the DNS setting should work correctly with development builds of PPSSPP. If not, close
    PPSSPP and add this to `memstick/PSP/SYSTEM/ppsspp.ini`:
    ```
    [HostAliases]
    phantom.capcom.co.jp = <server IP>
    ```
    Once a public server exists, an entry for `ULUS10091` can be submitted to PPSSPP's
    `infra-dns.json` (used when "automatic DNS" is on) so players need no setup at all.
* **Your own DNS.** If you run Pi-hole, a router with local DNS, or similar, add a record
  `phantom.capcom.co.jp → <server IP>` instead and leave the helper off.

Then go to *Construction → Mega Man Powered Up WEB* in the game.

## Deploying with Docker (for a remote server)

`docker-compose.yml` runs two containers: `database` (PostgreSQL 18, data in the `database`
volume) and `server` (this code, with images and logs in `./data`). PostgreSQL is not published
to the outside; only the server can reach it.

**Before the first start, create `.env`:** copy `.env.example` to `.env` and set
`POSTGRES_PASSWORD` to a long random value (`openssl rand -base64 24 | tr -d '/+='`), plus
`MMPU_PUBLIC_IP` if you run the DNS helper. Docker Compose reads `.env` on its own, and the file
is in `.gitignore`, so the password stays out of Git. Compose refuses to start without it.

```sh
docker compose build                 # build the server image
docker compose up -d database        # start PostgreSQL
docker compose run --rm importer     # fill it from ../Mega Man Powered Up Raw Data (one time)
docker compose up -d                 # start the server
docker compose logs -f server
```

To run it on a remote machine (a VPS, a home server, ...):

1. Copy this project folder and the archive to the remote machine, side by side as here, for
   example `scp -r "Mega Man Powered Up Replacement Server" "Mega Man Powered Up Raw Data" user@host:mmpu/`.
   (The archive can be deleted from the server after the import.)
2. On the remote machine, in the project folder, run the four `docker compose` commands above.
3. Open **TCP port 80** in the machine's firewall. The `80:80/tcp` line in `docker-compose.yml`
   must stay in place. For the DNS helper keep the `53:53/udp` line and `MMPU_DNS: "1"`, set
   `MMPU_PUBLIC_IP` in `.env`, and open **UDP port 53**. To run without the helper, comment
   out the `53:53/udp` line and set `MMPU_DNS: "0"`.
4. Players point their console's primary DNS at that IP (see [Connecting the game](#connecting-the-game)).

**Backups.** Everything that changes (players, uploads, ratings, download counts) is in
PostgreSQL. Back it up with
`docker compose exec database pg_dump -U mmpu -Fc mmpu > mmpu-$(date +%F).dump`
and restore with `pg_restore -U mmpu -d mmpu --clean`. `data/uploads/` also keeps a plain copy
of every uploaded level file.

**Updating** is `git pull && docker compose up -d --build`; the database volume is left alone.
Running the importer again refreshes the archived levels and pages but keeps players' uploads,
accounts and ratings.

**Upgrading from a version without `.env`:** move the password from `docker-compose.yml` into
`.env` as `POSTGRES_PASSWORD=...` (the same value, so the existing database still accepts it),
then `docker compose up -d --build`.

**Using a managed PostgreSQL** (or one you already run) instead of the container: remove the
`database` service and its `depends_on` entries, and point `MMPU_DATABASE_URL` at it.

## Configuration

Every setting is an environment variable (Docker: the `environment:` block in `docker-compose.yml`).

| Variable | Default | Meaning |
|---|---|---|
| `MMPU_DATABASE_URL` | `postgresql://mmpu:mmpu@localhost:5432/mmpu` | The PostgreSQL database ([URL format](https://www.postgresql.org/docs/current/libpq-connect.html#LIBPQ-CONNSTRING-URIS)) |
| `MMPU_DATA_DIR` | `./data` (`/data` in Docker) | Where `static/` (images), `uploads/` and `logs/` live |
| `MMPU_ARCHIVE_DIR` | `../Mega Man Powered Up Raw Data` (`/archive` in Docker) | The archive, for `import` only |
| `MMPU_HTTP_HOST` / `MMPU_HTTP_PORT` | `0.0.0.0` / `80` | Where the web server listens |
| `MMPU_DNS` | `0` | `1` runs the DNS helper with the web server |
| `MMPU_DNS_PORT` | `53` | DNS helper port (UDP) |
| `MMPU_DNS_NAMES` | `phantom.capcom.co.jp` | Comma-separated names the helper answers |
| `MMPU_PUBLIC_IP` | auto (LAN address) | The address the helper hands out |
| `MMPU_DNS_FORWARD` | `0` | `1` relays all other names to `MMPU_DNS_UPSTREAM`; otherwise they are refused |
| `MMPU_DNS_UPSTREAM` | `1.1.1.1` | Resolver for other names when forwarding is on |
| `MMPU_DNS_RATE` | `30` | DNS queries one address may send per minute (`0` = no limit) |
| `MMPU_STRICT_CHECKSUM` | `1` | Reject uploads whose `MAP_CRC` does not match the file |
| `MMPU_MAX_UPLOAD` | `65536` | Largest accepted upload, in bytes |
| `MMPU_UPLOADS_PER_DAY` | `20` | New levels one address may upload per UTC day (`0` = no limit) |
| `MMPU_LOG_REQUESTS` | `1` | Log every request and its form fields to `data/logs/requests.log` |
| `MMPU_LOG_MAX_MB` | `50` | Size at which `requests.log` moves to `requests.log.1` |

Command line equivalents: `python -m mmpu_server serve --host --port --data --database --dns`,
`python -m mmpu_server import --archive --data --database --limit N`, `python -m mmpu_server dns --ip --port`.

## Security

The game only speaks plain HTTP, so traffic between consoles and the server can't be encrypted.
What the server does to limit harm:

* **DNS helper.** It answers only the game's host name and refuses everything else, so it is not
  an open resolver that can be used to flood other machines. Each address may send 30 queries a
  minute; replies, malformed packets and `ANY` queries get nothing useful back. Turn on
  `MMPU_DNS_FORWARD` only on a private network.
* **Uploads.** Files must be the game's exact size and checksum, at most 20 new levels per
  address per day, and form bodies are capped at 128 KB.
* **Containers.** `docker-compose.yml` drops every Linux capability except binding ports
  below 1024, blocks privilege escalation, makes the filesystem read-only apart from `/data`
  and `/tmp`, and caps Docker's logs at 30 MB per container. `requests.log` rotates at 50 MB.
* **Database.** PostgreSQL is not published outside Docker, and its password lives in `.env`.

What to do on the host (a VPS, for example):

* **Firewall.** Allow only what you need, for example with ufw:
  `ufw default deny incoming; ufw allow OpenSSH; ufw allow 80/tcp; ufw allow 53/udp; ufw enable`.
  Ports that Docker publishes bypass ufw, so never add a `ports:` entry for the database.
* **SSH.** Log in with keys, set `PasswordAuthentication no` in `/etc/ssh/sshd_config`, and
  consider `fail2ban`.
* **Updates.** Enable automatic security updates (`unattended-upgrades` on Debian and Ubuntu),
  and from time to time run `docker compose pull && docker compose up -d --build` to pick up
  fixes in the PostgreSQL and Python images.
* **Logs.** `requests.log` records players' IP addresses and console IDs. Once the server is
  stable, set `MMPU_LOG_REQUESTS: "0"`, and delete old logs you no longer need.
* **Backups.** Keep `pg_dump` backups off the server (see [Backups](#deploying-with-docker-for-a-remote-server)).

## Project layout

```
mmpu_server/
  __main__.py    command line: serve | import | dns
  app.py         the web server: one method per .php page (start reading here)
  pages.py       builds the HTML of every page
  importer.py    copies the archive into PostgreSQL and data/static/
  db.py          PostgreSQL schema, the async connection pool, small query helpers
  leveldata.py   reads the header of a level file (players, boss, packs, name)
  gamerequest.py reads what the game sends: console ID, its multipart uploads, Shift-JIS text
  dnsserver.py   the optional DNS helper
  util.py        regions, number/date formatting, the checksum
  config.py      settings from environment variables
tests/
  flow_test.py              walks through every page like the game does
  compare_with_captures.py  renders pages from real data and diffs them with the captured originals
Dockerfile, docker-compose.yml
```

`app.py` starts with the order a visit goes through the pages; each page method says what it
receives and what it answers.

## Tests

Use a scratch database for the flow test: it registers test consoles and uploads a level.

```sh
# Quick: import the newest 300 levels into a scratch database and walk through every page
createdb mmpu_test
export MMPU_DATABASE_URL=postgresql://mmpu:<password>@localhost:5432/mmpu_test
python -m mmpu_server import --data /tmp/mmpu-test --limit 300
python tests/flow_test.py /tmp/mmpu-test

# Fidelity: compare generated pages with the captured originals (needs a full import)
python tests/compare_with_captures.py
```

## Unknowns

These could not be settled from the archive alone and need a real session with the game.
`data/logs/requests.log` records everything the game sends, which should answer them.

Settled by the EBOOT analysis: plain HTTP (no TLS), the console ID format, the upload format,
the map_key, and the rating fields. Still open:

* **First visit vs return visit.** The game's first request carries `koide=0`, so the server cannot
  tell a new console from a returning one there and always shows the accept screen (which links
  to the agreement text). The original may have shown the scrolling agreement to new consoles.
* **The rating prompt.** No capture shows what the original server answered when ratings were
  sent; the server stores them and shows the main menu as usual. Every rating is also logged in
  the `ratings` table, matched or not.
* **Shared emulator IDs.** PPSSPP reports a fixed placeholder OpenPSID (`1002a344…0f9d`, used by
  5 creators in the archive), so the server cannot tell PPSSPP players apart: they share one
  account and one creator ID. Real PSPs are unique. Telling emulator players apart would need a
  change on the emulator side.
* **GET or POST** for the first request (the server accepts both), and the exact field names on a
  real console (`kode`/`koke`; all four names are accepted).
* **Japanese and European builds** were not analysed; only the US EBOOT (ULUS10091) was.

## Upgrading an existing installation

Changes to the database are applied automatically when the server or the importer starts.
After an update that changes how archived data is imported (see the release notes), run the
importer again (`docker compose run --rm importer`); it updates archived levels in place and
keeps players' uploads, accounts and ratings.

* **Ratings / map_key update:** run the importer again once, so archived levels get their
  map_key. Until then ratings for archived levels and duplicate detection of re-uploaded archived
  levels do not work.

## About the data

This repository contains code only. The level files, captured pages, images and news posts
come from your own copy of the archive and are written to your database and to `data/`,
which is in `.gitignore`.
Mega Man is a trademark of Capcom; this is a completely unaffiliated, unofficial fan project 
to keep a closed game feature working.

## License

Copyright (C) 2026 Greg Maxwell.

The code in this repository is licensed under the [GNU General Public License v3.0](LICENSE),
version 3 or (at your option) any later version.
The archived levels, pages and images of the original service are not part of it: they remain
Capcom's and come from the archive linked under [Requirements](#requirements).
