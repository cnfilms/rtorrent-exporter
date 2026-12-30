import socketserver
import threading
import xmlrpc.client
from collections.abc import Callable, Iterator
from typing import Any

import pytest

Handler = Callable[..., Any]


def _dump_i8(
    _: xmlrpc.client.Marshaller, value: int, write: Callable[[str], object]
) -> None:
    write(f"<value><i8>{value}</i8></value>")


class _I8Marshaller(xmlrpc.client.Marshaller):
    """rTorrent sends 64-bit integers as <i8>, which the stdlib cannot write."""

    dispatch = {**xmlrpc.client.Marshaller.dispatch, int: _dump_i8}


def _response(value: Any) -> bytes:
    if isinstance(value, xmlrpc.client.Fault):
        return xmlrpc.client.dumps(value).encode()
    params = _I8Marshaller().dumps((value,))
    return f"<?xml version='1.0'?><methodResponse>{params}</methodResponse>".encode()


class FakeRTorrent(socketserver.ThreadingTCPServer):
    """SCGI server that answers with `torrents`, `peers` and `stats`."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Request)
        self.url = f"scgi://127.0.0.1:{self.server_address[1]}"
        self.torrents: list[dict[str, Any]] = []
        self.peers: dict[str, list[dict[str, Any]]] = {}
        self.stats: dict[str, Any] = {}
        self.raw_response: bytes | None = None
        self.methods = {"d.multicall2", "p.multicall", *torrent(""), *peer("")}
        self.requests: list[str] = []

    def answer(self, method: str, params: tuple[Any, ...]) -> Any:
        if method == "system.multicall":
            return [
                [self.stats[call["methodName"]]]
                if call["methodName"] in self.stats
                else {"faultCode": -506, "faultString": "not defined"}
                for call in params[0]
            ]
        if method == "system.listMethods":
            return [name.rstrip("=") for name in (*self.methods, *self.stats)]
        if method not in self.methods:
            return xmlrpc.client.Fault(-506, f"Method '{method}' not defined")
        if method == "d.multicall2":
            assert params[:2] == ("", "main")
            return [[t[c] for c in params[2:]] for t in self.torrents]
        if method == "d.multicall":
            assert params[0] == "main"
            return [[t[c] for c in params[1:]] for t in self.torrents]
        if method == "p.multicall":
            if params[0] not in self.peers:
                return xmlrpc.client.Fault(-501, "Could not find info-hash.")
            return [[p[c] for c in params[2:]] for p in self.peers[params[0]]]
        raise AssertionError(method)

    def downgrade(self) -> None:
        """Use the command names of rTorrent 0.8."""
        self.torrents = [_old_names(t) for t in self.torrents]
        self.peers = {h: [_old_names(p) for p in ps] for h, ps in self.peers.items()}
        self.methods = {
            "d.multicall",
            "p.multicall",
            *_old_names(torrent("")),
            *_old_names(peer("")),
        }
        self.stats = {
            "system.client_version": "0.8.6",
            "system.library_version": "0.12.6",
            "get_up_rate": 1500,
            "get_down_rate": 20,
            "get_up_total": 5_000_000_000_000,
            "get_down_total": 300,
            "get_max_uploads_global": 200,
        }


def _old_names(row: dict[str, Any]) -> dict[str, Any]:
    """d.up.rate= becomes d.get_up_rate=, but d.is_active= does not change."""
    return {
        name if ".is_" in name else f"{name[:2]}get_{name[2:].replace('.', '_')}": value
        for name, value in row.items()
    }


class _Request(socketserver.StreamRequestHandler):
    server: FakeRTorrent

    def handle(self) -> None:
        size = b""
        while (byte := self.rfile.read(1)) != b":":
            size += byte
        fields = self.rfile.read(int(size)).split(b"\0")
        assert self.rfile.read(1) == b","
        assert fields[0] == b"CONTENT_LENGTH"
        params, method = xmlrpc.client.loads(self.rfile.read(int(fields[1])))
        assert method is not None
        self.server.requests.append(method)
        if self.server.raw_response is not None:
            self.wfile.write(self.server.raw_response)
            return
        body = _response(self.server.answer(method, params))
        self.wfile.write(
            b"Status: 200 OK\r\nContent-Type: text/xml\r\n"
            b"Content-Length: %d\r\n\r\n%b" % (len(body), body)
        )


@pytest.fixture
def rtorrent() -> Iterator[FakeRTorrent]:
    with FakeRTorrent() as server:
        threading.Thread(target=server.serve_forever, args=(0.01,)).start()
        server.stats = {
            "system.client_version": "0.9.8",
            "system.library_version": "0.13.8",
            "throttle.global_up.rate": 1500,
            "throttle.global_down.rate": 20,
            "throttle.global_up.total": 5_000_000_000_000,
            "throttle.global_down.total": 300,
            "throttle.unchoked_uploads": 4,
            "throttle.max_uploads.global": 200,
        }
        server.torrents = [torrent("AA", name="film")]
        server.peers = {"AA": []}
        yield server
        server.shutdown()


def torrent(info_hash: str, **values: Any) -> dict[str, Any]:
    return {
        "d.hash=": info_hash,
        "d.name=": values.get("name", info_hash),
        "d.directory=": "/data",
        "d.base_path=": "/data/film",
        "d.custom1=": "dcp",
        "d.size_bytes=": 200_000_000_000,
        "d.completed_bytes=": 200_000_000_000,
        "d.up.rate=": 1000,
        "d.down.rate=": 0,
        "d.up.total=": 400_000_000_000,
        "d.down.total=": 7,
        "d.peers_connected=": values.get("peers_connected", 1),
        "d.is_active=": values.get("is_active", 1),
        "d.complete=": values.get("complete", 1),
        "d.hashing=": values.get("hashing", 0),
    }


def peer(ip: str, **values: Any) -> dict[str, Any]:
    return {
        "p.address=": ip,
        "p.port=": values.get("port", 50000),
        "p.client_version=": "rTorrent 0.9.8",
        "p.up_rate=": values.get("up", 0),
        "p.down_rate=": values.get("down", 0),
        "p.up_total=": 10,
        "p.down_total=": 20,
        "p.completed_percent=": values.get("completed", 50),
        "p.is_incoming=": 1,
        "p.is_encrypted=": 0,
        "p.is_snubbed=": 0,
    }
