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

"""Optional DNS helper. Point the PSP's primary DNS at this machine and it will answer
phantom.capcom.co.jp with the replacement server's address.

Other names get a REFUSED reply unless MMPU_DNS_FORWARD=1, which relays them to a normal
resolver. Leave forwarding off on a public server: an open relay is abused to flood other
machines with DNS replies. Each address may also only send MMPU_DNS_RATE queries a minute."""

from __future__ import annotations

import asyncio
import logging
import socket
import struct
import time

from .config import Config

log = logging.getLogger("mmpu.dns")

QUERY_TYPE_A = 1
RESPONSE_CODE_REFUSED = 5
MAX_PARALLEL_FORWARDS = 64      # upstream lookups in flight at once; more queries are dropped
RATE_WINDOW_SECONDS = 60
MAX_TRACKED_ADDRESSES = 10_000  # the per-address counters are cleared if more than this are held


def read_question_name(packet: bytes, offset: int = 12) -> tuple[str, int]:
    """Decode the dotted name of the first question in a DNS query."""
    labels = []
    while True:
        length = packet[offset]
        offset += 1
        if length == 0:
            break
        if length > 63:   # a compression pointer or reserved bits: never valid in a question
            raise IndexError("bad label length")
        labels.append(packet[offset:offset + length].decode("ascii", errors="replace"))
        offset += length
    return ".".join(labels).lower(), offset


def build_answer(query: bytes, question_end: int, answer_ip: str) -> bytes:
    """Reply to `query` with a single A record pointing at `ip`."""
    query_id = query[:2]
    flags = b"\x81\x80"                       # response, recursion desired + available, no error
    counts = struct.pack(">HHHH", 1, 1, 0, 0)
    question = query[12:question_end + 4]     # name + type + class
    answer = (b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 300, 4) + socket.inet_aton(answer_ip))
    return query_id + flags + counts + question + answer


def build_refusal(query: bytes, question_end: int) -> bytes:
    """Reply to `query` with REFUSED and no answer: "this server does not look that name up"."""
    query_id = query[:2]
    recursion_desired = query[2] & 0x01
    flags = bytes([0x80 | recursion_desired, RESPONSE_CODE_REFUSED])
    counts = struct.pack(">HHHH", 1, 0, 0, 0)
    return query_id + flags + counts + query[12:question_end + 4]


class RateLimiter:
    """Counts queries per client address in fixed one-minute windows."""

    def __init__(self, limit_per_window: int):
        """`limit_per_window` queries per address per minute; 0 turns the limit off."""
        self.limit = limit_per_window
        self.window_started = time.monotonic()
        self.counts: dict[str, int] = {}

    def allow(self, address: str) -> bool:
        """Record one query from `address`; False once it is over the limit for this minute."""
        if self.limit <= 0:
            return True
        now = time.monotonic()
        if now - self.window_started >= RATE_WINDOW_SECONDS or len(self.counts) > MAX_TRACKED_ADDRESSES:
            self.window_started = now
            self.counts.clear()
        count = self.counts.get(address, 0) + 1
        self.counts[address] = count
        if count == self.limit + 1:
            log.warning("DNS rate limit reached for %s; dropping its queries for the rest of the minute", address)
        return count <= self.limit


class DnsProtocol(asyncio.DatagramProtocol):
    """Answers our names locally; other names are refused, or relayed when forwarding is on."""

    def __init__(self, config: Config, answer_ip: str):
        """`answer_ip` is the address handed out for the service's host names."""
        self.config = config
        self.answer_ip = answer_ip
        self.transport = None
        self.rate_limiter = RateLimiter(config.dns_queries_per_minute)
        self.forwards_in_flight = 0

    def connection_made(self, transport):
        """Keep the socket so replies can be sent."""
        self.transport = transport

    def datagram_received(self, query: bytes, client_address):
        """Answer one DNS query. Replies, malformed packets and queries over the rate limit are
        dropped silently, so the helper can't be used to bounce traffic at someone else."""
        if len(query) < 12 or query[2] & 0x80:          # too short, or a response rather than a query
            return
        question_count = struct.unpack(">H", query[4:6])[0]
        if question_count != 1:
            return
        try:
            name, question_end = read_question_name(query)
            query_type = struct.unpack(">H", query[question_end:question_end + 2])[0]
        except (IndexError, struct.error):
            return
        if not self.rate_limiter.allow(client_address[0]):
            return
        if name in self.config.dns_names:
            if query_type == QUERY_TYPE_A:
                log.info("DNS %s -> %s (for %s)", name, self.answer_ip, client_address[0])
                self.transport.sendto(build_answer(query, question_end, self.answer_ip), client_address)
            else:
                self.transport.sendto(build_refusal(query, question_end), client_address)
        elif self.config.dns_forward and self.forwards_in_flight < MAX_PARALLEL_FORWARDS:
            asyncio.ensure_future(self.forward(query, client_address))
        else:
            self.transport.sendto(build_refusal(query, question_end), client_address)

    async def forward(self, query: bytes, client_address):
        """Relay a query to the upstream resolver and pass its reply back to the client."""
        loop = asyncio.get_running_loop()
        upstream = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        upstream.setblocking(False)
        self.forwards_in_flight += 1
        try:
            await loop.sock_connect(upstream, (self.config.dns_upstream, 53))
            await loop.sock_sendall(upstream, query)
            reply = await asyncio.wait_for(loop.sock_recv(upstream, 4096), timeout=3)
            self.transport.sendto(reply, client_address)
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            upstream.close()
            self.forwards_in_flight -= 1


def guess_public_ip() -> str:
    """The address other devices on the network reach this machine at."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))   # no packet is sent; this just picks the outgoing interface
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


async def start_dns(config: Config):
    """Start answering DNS queries on config.dns_port (UDP)."""
    answer_ip = config.public_ip or guess_public_ip()
    loop = asyncio.get_running_loop()
    transport, _protocol = await loop.create_datagram_endpoint(lambda: DnsProtocol(config, answer_ip),
                                                               local_addr=(config.http_host, config.dns_port))
    log.info("DNS listening on %s:%s, answering %s with %s; other names %s", config.http_host,
             config.dns_port, ", ".join(config.dns_names), answer_ip,
             f"forwarded to {config.dns_upstream}" if config.dns_forward else "refused")
    return transport


def main(arguments: list[str]) -> None:
    """`python -m mmpu_server dns`: run only the DNS helper."""
    import argparse
    parser = argparse.ArgumentParser(prog="mmpu_server dns")
    parser.add_argument("--ip", help="address to hand out (default: this machine's LAN address)")
    parser.add_argument("--port", type=int, help="UDP port (default 53)")
    options = parser.parse_args(arguments)
    config = Config()
    if options.ip:
        config.public_ip = options.ip
    if options.port:
        config.dns_port = options.port
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    async def run_forever():
        """Serve DNS until the process is stopped."""
        await start_dns(config)
        await asyncio.Event().wait()

    asyncio.run(run_forever())
