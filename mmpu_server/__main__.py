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

"""Command line: python -m mmpu_server {serve,import,dns}"""

import sys


def main() -> None:
    """Dispatch to the sub-command named on the command line (default: serve)."""
    command, arguments = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("serve", [])
    if command == "import":
        from .importer import main as run_command
    elif command == "serve":
        from .app import main as run_command
    elif command == "dns":
        from .dnsserver import main as run_command
    else:
        sys.exit("usage: python -m mmpu_server {serve|import|dns} [options]")
    run_command(arguments)


if __name__ == "__main__":
    main()
