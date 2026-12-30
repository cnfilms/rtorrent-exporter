"""Minimal read-only rTorrent client: XML-RPC over SCGI."""

import re
import socket
import time
import xmlrpc.client
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from xml.parsers.expat import ExpatError

# Torrent names may hold bytes that are not allowed in XML 1.0, and rTorrent
# sends them as they are.
_INVALID_XML_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


class RTorrentError(Exception):
    """rTorrent cannot be reached, or its answer cannot be read."""


class RTorrentCommandError(RTorrentError):
    """rTorrent refused a command (unknown command, torrent removed, ...)."""


class RTorrentUnsupportedError(RTorrentError):
    """This version of rTorrent cannot provide the data."""


@dataclass(frozen=True)
class Stats:
    """Global values. A value is None if this rTorrent does not provide it."""

    client_version: str | None
    library_version: str | None
    upload_rate: int | None
    download_rate: int | None
    uploaded_bytes: int | None
    downloaded_bytes: int | None
    unchoked_uploads: int | None
    max_uploads: int | None


@dataclass(frozen=True)
class Torrent:
    info_hash: str
    name: str
    directory: str
    base_path: str
    label: str  # custom1, where ruTorrent and others store the label
    size_bytes: int
    completed_bytes: int
    upload_rate: int
    download_rate: int
    uploaded_bytes: int
    downloaded_bytes: int
    peers_connected: int
    is_active: bool
    is_complete: bool
    is_hashing: bool

    @property
    def state(self) -> str:
        if self.is_hashing:
            return "hashing"
        if not self.is_active:
            return "stopped"
        return "seeding" if self.is_complete else "leeching"


@dataclass(frozen=True)
class Peer:
    """One connection. Rates and totals are seen from rTorrent.

    `upload_rate` is what rTorrent sends to the peer: a peer that is
    downloading from this server has an `upload_rate` above zero.
    """

    ip: str
    port: int
    client_version: str
    upload_rate: int
    download_rate: int
    uploaded_bytes: int
    downloaded_bytes: int
    completed_percent: int
    is_incoming: bool
    is_encrypted: bool
    is_snubbed: bool


# Current name and name before rTorrent 0.9, in the order of the fields of the
# matching dataclass.
_STATS_COMMANDS = (
    ("system.client_version", "system.client_version"),
    ("system.library_version", "system.library_version"),
    ("throttle.global_up.rate", "get_up_rate"),
    ("throttle.global_down.rate", "get_down_rate"),
    ("throttle.global_up.total", "get_up_total"),
    ("throttle.global_down.total", "get_down_total"),
    ("throttle.unchoked_uploads", "throttle.unchoked_uploads"),
    ("throttle.max_uploads.global", "get_max_uploads_global"),
)
_TORRENT_COMMANDS = (
    ("d.hash", "d.get_hash"),
    ("d.name", "d.get_name"),
    ("d.directory", "d.get_directory"),
    ("d.base_path", "d.get_base_path"),
    ("d.custom1", "d.get_custom1"),
    ("d.size_bytes", "d.get_size_bytes"),
    ("d.completed_bytes", "d.get_completed_bytes"),
    ("d.up.rate", "d.get_up_rate"),
    ("d.down.rate", "d.get_down_rate"),
    ("d.up.total", "d.get_up_total"),
    ("d.down.total", "d.get_down_total"),
    ("d.peers_connected", "d.get_peers_connected"),
    ("d.is_active", "d.is_active"),
    ("d.complete", "d.get_complete"),
    ("d.hashing", "d.get_hashing"),
)
_PEER_COMMANDS = (
    ("p.address", "p.get_address"),
    ("p.port", "p.get_port"),
    ("p.client_version", "p.get_client_version"),
    ("p.up_rate", "p.get_up_rate"),
    ("p.down_rate", "p.get_down_rate"),
    ("p.up_total", "p.get_up_total"),
    ("p.down_total", "p.get_down_total"),
    ("p.completed_percent", "p.get_completed_percent"),
    ("p.is_incoming", "p.is_incoming"),
    ("p.is_encrypted", "p.is_encrypted"),
    ("p.is_snubbed", "p.is_snubbed"),
)


class RTorrentClient:
    """Read data from rTorrent.

    `url` is `scgi://host:port` (`network.scgi.open_port`) or
    `scgi:///path/to/rpc.socket` (`network.scgi.open_local`). `timeout`, in
    seconds, bounds each request. Every request opens its own connection, so a
    client can be shared between threads.
    """

    def __init__(self, url: str, timeout: float = 10) -> None:
        parts = urlsplit(url)
        self._address: str | tuple[str, int]
        if parts.scheme != "scgi":
            raise ValueError(f"unsupported rTorrent URL {url!r}: expected scgi://")
        if parts.hostname and parts.port:
            self._address = (parts.hostname, parts.port)
        elif parts.path and not parts.netloc:
            self._address = parts.path
        else:
            raise ValueError(
                f"invalid rTorrent URL {url!r}: "
                "expected scgi://host:port or scgi:///path/to/socket"
            )
        self._timeout = timeout
        self._methods: frozenset[str] | None = None

    def stats(self) -> Stats:
        methods = self._supported_methods()
        calls = [
            {"methodName": name if name in methods else old_name, "params": []}
            for name, old_name in _STATS_COMMANDS
        ]
        results = self.call("system.multicall", calls)
        # A success is a one-item list, a failure is a fault struct.
        return Stats(*(r[0] if isinstance(r, list) else None for r in results))

    def torrents(self) -> list[Torrent]:
        commands = self._row_commands(_TORRENT_COMMANDS)
        if "d.multicall2" in self._supported_methods():
            rows = self.call("d.multicall2", "", "main", *commands)
        else:
            rows = self.call("d.multicall", "main", *commands)
        return [Torrent(*row[:12], *map(bool, row[12:])) for row in rows]

    def peers(self, info_hash: str) -> list[Peer]:
        """Peers of a torrent; empty if the torrent no longer exists.

        rTorrent 0.7 cannot list peers: raises RTorrentUnsupportedError.
        """
        if "p.multicall" not in self._supported_methods():
            raise RTorrentUnsupportedError("this rTorrent cannot list peers")
        commands = self._row_commands(_PEER_COMMANDS)
        try:
            rows = self.call("p.multicall", info_hash, "", *commands)
        except RTorrentCommandError:
            return []
        return [Peer(*row[:8], *map(bool, row[8:])) for row in rows]

    def _supported_methods(self) -> frozenset[str]:
        methods = self._methods
        if methods is None:
            methods = self._methods = frozenset(self.call("system.listMethods"))
        return methods

    def _row_commands(self, commands: tuple[tuple[str, str], ...]) -> list[str]:
        methods = self._supported_methods()
        return [
            f"{name if name in methods else old_name}=" for name, old_name in commands
        ]

    def call(self, method: str, *params: Any) -> Any:
        """Call any XML-RPC command."""
        try:
            return self._call(method, params)
        except RTorrentError:
            # rTorrent may have been replaced by another version.
            self._methods = None
            raise

    def _call(self, method: str, params: tuple[Any, ...]) -> Any:
        request = xmlrpc.client.dumps(params, method).encode()
        try:
            body = _response_body(self._send(request))
            text = _INVALID_XML_CHARS.sub("\ufffd", body.decode(errors="replace"))
            (result,), _ = xmlrpc.client.loads(text)
        except xmlrpc.client.Fault as e:
            raise RTorrentCommandError(f"{method}: {e.faultString}") from e
        except OSError as e:
            raise RTorrentError(f"cannot reach rTorrent: {e}") from e
        except (ExpatError, xmlrpc.client.Error, ValueError) as e:
            raise RTorrentError(f"{method}: unreadable answer: {e}") from e
        return result

    def _send(self, body: bytes) -> bytes:
        headers = b"".join(
            name + b"\0" + value + b"\0"
            for name, value in (
                (b"CONTENT_LENGTH", str(len(body)).encode()),
                (b"SCGI", b"1"),
                (b"REQUEST_METHOD", b"POST"),
                (b"REQUEST_URI", b"/RPC2"),
            )
        )
        deadline = time.monotonic() + self._timeout
        with self._connect() as sock:
            sock.sendall(str(len(headers)).encode() + b":" + headers + b"," + body)
            chunks: list[bytes] = []
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("timed out")
                sock.settimeout(remaining)
                chunk = sock.recv(65536)
                if not chunk:
                    return b"".join(chunks)
                chunks.append(chunk)

    def _connect(self) -> socket.socket:
        if isinstance(self._address, tuple):
            return socket.create_connection(self._address, self._timeout)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self._timeout)
            sock.connect(self._address)
        except OSError:
            sock.close()
            raise
        return sock


def _response_body(response: bytes) -> bytes:
    head, separator, body = response.partition(b"\r\n\r\n")
    if not separator:
        raise ValueError("no header" if response else "empty response")
    length = re.search(rb"(?im)^content-length:\s*(\d+)", head)
    if length and len(body) < int(length[1]):
        raise ValueError("truncated response")
    return body
