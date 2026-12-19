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

"""Runtime settings. Every value can be overridden by an environment variable, which is how the
Docker image is configured."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str) -> str:
    """An environment variable, or `default` when it is not set."""
    return os.environ.get(name, default)


@dataclass
class Config:
    """Every setting of the server, read from MMPU_* environment variables."""

    # The PostgreSQL database that holds the levels, pages, news and players.
    database_url: str = field(default_factory=lambda: _env(
        "MMPU_DATABASE_URL", "postgresql://mmpu:mmpu@localhost:5432/mmpu"))

    # Where the static images, a plain copy of every upload, and the logs live.
    data_dir: Path = field(default_factory=lambda: Path(_env("MMPU_DATA_DIR", str(SERVER_ROOT / "data"))))
    # The archived "Mega Man Powered Up Raw Data" folder (only needed by the importer).
    archive_dir: Path = field(default_factory=lambda: Path(_env(
        "MMPU_ARCHIVE_DIR", str(SERVER_ROOT.parent / "Mega Man Powered Up Raw Data"))))

    http_host: str = field(default_factory=lambda: _env("MMPU_HTTP_HOST", "0.0.0.0"))
    http_port: int = field(default_factory=lambda: int(_env("MMPU_HTTP_PORT", "80")))

    # Optional DNS helper: answers these names with `public_ip` and refuses the rest
    # (see dns_forward).
    dns_enabled: bool = field(default_factory=lambda: _env("MMPU_DNS", "0") == "1")
    dns_port: int = field(default_factory=lambda: int(_env("MMPU_DNS_PORT", "53")))
    dns_upstream: str = field(default_factory=lambda: _env("MMPU_DNS_UPSTREAM", "1.1.1.1"))
    dns_names: tuple = field(default_factory=lambda: tuple(
        name.strip().lower().rstrip(".") for name in _env("MMPU_DNS_NAMES", "phantom.capcom.co.jp").split(",")
        if name.strip()))
    public_ip: str = field(default_factory=lambda: _env("MMPU_PUBLIC_IP", ""))
    # Relay other names to dns_upstream. Off by default: a public server that relays every name
    # is an "open resolver" that attackers use to flood other machines with DNS replies.
    dns_forward: bool = field(default_factory=lambda: _env("MMPU_DNS_FORWARD", "0") == "1")
    # Queries one address may send per minute; the rest are dropped without a reply.
    dns_queries_per_minute: int = field(default_factory=lambda: int(_env("MMPU_DNS_RATE", "30")))

    # Upload rules.
    strict_checksum: bool = field(default_factory=lambda: _env("MMPU_STRICT_CHECKSUM", "1") == "1")
    max_upload_bytes: int = field(default_factory=lambda: int(_env("MMPU_MAX_UPLOAD", str(64 * 1024))))
    # New levels one address may upload per day (0 = no limit). Counted per address, not per
    # console, because every PPSSPP player shares one console ID.
    uploads_per_day: int = field(default_factory=lambda: int(_env("MMPU_UPLOADS_PER_DAY", "20")))

    # Log every request (with form fields) to data/logs/requests.log. Very useful while we learn
    # exactly what the game sends; turn off once things are stable.
    log_requests: bool = field(default_factory=lambda: _env("MMPU_LOG_REQUESTS", "1") == "1")
    # requests.log is moved to requests.log.1 (replacing the older one) when it reaches this size.
    log_max_bytes: int = field(default_factory=lambda: int(_env("MMPU_LOG_MAX_MB", "50")) * 1024 * 1024)

    @property
    def static_dir(self) -> Path:
        """Folder of the images the pages load (img, img_us, img_eu)."""
        return self.data_dir / "static"

    @property
    def log_dir(self) -> Path:
        """Folder for requests.log."""
        return self.data_dir / "logs"
