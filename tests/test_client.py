import socket
import socketserver
import threading
from pathlib import Path

import pytest

from rtorrent_exporter import (
    RTorrentClient,
    RTorrentError,
    RTorrentUnsupportedError,
)

from .conftest import FakeRTorrent, peer, torrent


def test_torrents(rtorrent: FakeRTorrent) -> None:
    (result,) = RTorrentClient(rtorrent.url).torrents()
    assert result.info_hash == "AA"
    assert result.name == "film"
    assert result.uploaded_bytes == 400_000_000_000
    assert result.is_active is True


@pytest.mark.parametrize(
    ("values", "state"),
    [
        ({}, "seeding"),
        ({"complete": 0}, "leeching"),
        ({"is_active": 0}, "stopped"),
        ({"is_active": 0, "hashing": 1}, "hashing"),
    ],
)
def test_state(rtorrent: FakeRTorrent, values: dict[str, int], state: str) -> None:
    rtorrent.torrents = [torrent("AA", **values)]
    assert RTorrentClient(rtorrent.url).torrents()[0].state == state


def test_peers(rtorrent: FakeRTorrent) -> None:
    rtorrent.peers["AA"] = [peer("10.0.0.1", up=12, down=3)]
    (result,) = RTorrentClient(rtorrent.url).peers("AA")
    assert (result.ip, result.port) == ("10.0.0.1", 50000)
    assert (result.upload_rate, result.download_rate) == (12, 3)
    assert (result.is_incoming, result.is_encrypted) == (True, False)


def test_peers_of_removed_torrent(rtorrent: FakeRTorrent) -> None:
    assert RTorrentClient(rtorrent.url).peers("GONE") == []


def test_old_command_names(rtorrent: FakeRTorrent) -> None:
    rtorrent.peers["AA"] = [peer("10.0.0.1", up=12)]
    client = RTorrentClient(rtorrent.url)
    expected = client.torrents(), client.peers("AA")
    rtorrent.downgrade()
    client = RTorrentClient(rtorrent.url)
    assert (client.torrents(), client.peers("AA")) == expected
    stats = client.stats()
    assert (stats.client_version, stats.upload_rate) == ("0.8.6", 1500)
    assert stats.unchoked_uploads is None


def test_commands_are_listed_once(rtorrent: FakeRTorrent) -> None:
    client = RTorrentClient(rtorrent.url)
    client.torrents()
    client.stats()
    client.torrents()
    assert rtorrent.requests.count("system.listMethods") == 1


def test_recovers_when_rtorrent_changes_version(rtorrent: FakeRTorrent) -> None:
    client = RTorrentClient(rtorrent.url)
    client.torrents()
    rtorrent.downgrade()
    with pytest.raises(RTorrentError):
        client.torrents()
    assert client.torrents()[0].name == "film"


def test_peers_not_supported(rtorrent: FakeRTorrent) -> None:
    rtorrent.methods.remove("p.multicall")
    with pytest.raises(RTorrentUnsupportedError):
        RTorrentClient(rtorrent.url).peers("AA")


def test_missing_stat_is_none(rtorrent: FakeRTorrent) -> None:
    del rtorrent.stats["throttle.unchoked_uploads"]
    stats = RTorrentClient(rtorrent.url).stats()
    assert stats.unchoked_uploads is None
    assert stats.max_uploads == 200


def test_name_with_invalid_bytes(rtorrent: FakeRTorrent) -> None:
    body = (
        b"<?xml version='1.0'?><methodResponse><params><param><value>"
        b"<string>a\x01b\xffc</string></value></param></params></methodResponse>"
    )
    rtorrent.raw_response = b"Status: 200 OK\r\n\r\n" + body
    assert RTorrentClient(rtorrent.url).call("d.name", "AA") == "a\ufffdb\ufffdc"


@pytest.mark.parametrize(
    "response",
    [
        b"",
        b"garbage",
        b"Status: 200 OK\r\n\r\nnot xml",
        b"Status: 200 OK\r\nContent-Length: 99\r\n\r\n<?xml",
    ],
)
def test_unreadable_answer(rtorrent: FakeRTorrent, response: bytes) -> None:
    rtorrent.raw_response = response
    with pytest.raises(RTorrentError):
        RTorrentClient(rtorrent.url).torrents()


def test_unreachable() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    with pytest.raises(RTorrentError, match="cannot reach"):
        RTorrentClient(f"scgi://127.0.0.1:{port}").torrents()


def test_timeout() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        client = RTorrentClient(
            f"scgi://127.0.0.1:{server.getsockname()[1]}", timeout=0.1
        )
        with pytest.raises(RTorrentError, match="timed out"):
            client.torrents()


def test_unix_socket(tmp_path: Path) -> None:
    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            self.request.recv(65536)
            self.request.sendall(
                b"Status: 200 OK\r\n\r\n<methodResponse><params><param><value>"
                b"<i8>42</i8></value></param></params></methodResponse>"
            )

    path = str(tmp_path / "rpc.socket")
    with socketserver.UnixStreamServer(path, Handler) as server:
        threading.Thread(target=server.handle_request).start()
        assert RTorrentClient(f"scgi://{path}").call("system.pid") == 42


@pytest.mark.parametrize(
    "url", ["http://localhost/RPC2", "scgi://localhost", "scgi://", "localhost:5000"]
)
def test_invalid_url(url: str) -> None:
    with pytest.raises(ValueError, match="rTorrent URL"):
        RTorrentClient(url)
