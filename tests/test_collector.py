from collections.abc import Callable, Mapping

import pytest
from prometheus_client import CollectorRegistry, generate_latest

from rtorrent_exporter import RTorrentClient, RTorrentCollector

from .conftest import FakeRTorrent, peer, torrent

FILM = {"info_hash": "AA", "name": "film"}


def registry(
    server: FakeRTorrent,
    *,
    peers: bool = False,
    peer_limit: int | None = 10,
    peer_labels: Mapping[str, Callable[[str], str]] | None = None,
) -> CollectorRegistry:
    result = CollectorRegistry(auto_describe=True)
    result.register(
        RTorrentCollector(
            RTorrentClient(server.url),
            peers=peers,
            peer_limit=peer_limit,
            peer_labels=peer_labels,
        )
    )
    return result


def exported_ips(result: CollectorRegistry) -> list[str]:
    return [
        sample.labels["ip"]
        for metric in result.collect()
        if metric.name == "rtorrent_peer_connections"
        for sample in metric.samples
    ]


def test_global_metrics(rtorrent: FakeRTorrent) -> None:
    value = registry(rtorrent).get_sample_value
    assert value("rtorrent_up") == 1
    assert value("rtorrent_upload_bytes_per_second") == 1500
    assert value("rtorrent_uploaded_bytes_total") == 5e12
    assert value("rtorrent_max_uploads") == 200
    versions = {"client_version": "0.9.8", "library_version": "0.13.8"}
    assert value("rtorrent_info", versions) == 1


def test_torrent_metrics(rtorrent: FakeRTorrent) -> None:
    rtorrent.torrents.append(torrent("BB", is_active=0))
    value = registry(rtorrent).get_sample_value
    assert value("rtorrent_torrents", {"state": "seeding"}) == 1
    assert value("rtorrent_torrents", {"state": "stopped"}) == 1
    assert value("rtorrent_torrents", {"state": "hashing"}) == 0
    assert value("rtorrent_torrent_uploaded_bytes_total", FILM) == 4e11
    assert value("rtorrent_torrent_size_bytes", FILM) == 2e11
    details = {"directory": "/data", "base_path": "/data/film", "label": "dcp"}
    assert value("rtorrent_torrent_info", {**FILM, **details}) == 1


def test_unavailable_stat_is_not_exported(rtorrent: FakeRTorrent) -> None:
    del rtorrent.stats["throttle.unchoked_uploads"]
    value = registry(rtorrent).get_sample_value
    assert value("rtorrent_unchoked_uploads") is None
    assert value("rtorrent_up") == 1


def test_rtorrent_down(rtorrent: FakeRTorrent) -> None:
    rtorrent.raw_response = b""
    output = generate_latest(registry(rtorrent)).decode()
    assert [line for line in output.splitlines() if line[0] != "#"] == [
        "rtorrent_up 0.0"
    ]


def test_registering_does_not_query_rtorrent(rtorrent: FakeRTorrent) -> None:
    registry(rtorrent)
    assert rtorrent.requests == []


def test_peers_are_off_by_default(rtorrent: FakeRTorrent) -> None:
    rtorrent.peers["AA"] = [peer("10.0.0.1", up=5)]
    assert b"10.0.0.1" not in generate_latest(registry(rtorrent))
    assert "p.multicall" not in rtorrent.requests


def test_peer_metrics(rtorrent: FakeRTorrent) -> None:
    rtorrent.peers["AA"] = [peer("10.0.0.1", up=5, down=2)]
    value = registry(rtorrent, peers=True).get_sample_value
    labels = {**FILM, "ip": "10.0.0.1"}
    assert value("rtorrent_peer_upload_bytes_per_second", labels) == 5
    assert value("rtorrent_peer_download_bytes_per_second", labels) == 2
    assert value("rtorrent_peer_completed_ratio", labels) == 0.5
    assert value("rtorrent_peer_incoming_connections", labels) == 1


def test_connections_from_one_ip_are_merged(rtorrent: FakeRTorrent) -> None:
    rtorrent.peers["AA"] = [
        peer("10.0.0.1", port=1, up=5, completed=10),
        peer("10.0.0.1", port=2, up=7, completed=90),
    ]
    result = registry(rtorrent, peers=True)
    labels = {**FILM, "ip": "10.0.0.1"}
    assert exported_ips(result) == ["10.0.0.1"]
    value = result.get_sample_value
    assert value("rtorrent_peer_upload_bytes_per_second", labels) == 12
    assert value("rtorrent_peer_connections", labels) == 2
    assert value("rtorrent_peer_completed_ratio", labels) == 0.9


def test_peer_limit_keeps_the_fastest(rtorrent: FakeRTorrent) -> None:
    rtorrent.peers["AA"] = [
        peer("10.0.0.1", up=1),
        peer("10.0.0.2", down=50),
        peer("10.0.0.3", up=9),
        peer("10.0.0.4"),
    ]
    limited = registry(rtorrent, peers=True, peer_limit=2)
    assert exported_ips(limited) == ["10.0.0.2", "10.0.0.3"]
    unlimited = registry(rtorrent, peers=True, peer_limit=None)
    assert exported_ips(unlimited) == ["10.0.0.2", "10.0.0.3", "10.0.0.1"]


def test_torrent_removed_during_the_scrape(rtorrent: FakeRTorrent) -> None:
    rtorrent.peers = {}
    assert registry(rtorrent, peers=True).get_sample_value("rtorrent_up") == 1


def test_peers_not_supported(rtorrent: FakeRTorrent) -> None:
    rtorrent.methods.remove("p.multicall")
    result = registry(rtorrent, peers=True)
    assert result.get_sample_value("rtorrent_up") == 1
    assert result.get_sample_value("rtorrent_torrent_size_bytes", FILM) == 2e11
    assert exported_ips(result) == []


def test_peer_labels(rtorrent: FakeRTorrent) -> None:
    rtorrent.peers["AA"] = [peer("10.0.0.1", up=5), peer("10.0.0.2", up=4)]
    sites = {"10.0.0.1": "PARIS"}

    def broken(ip: str) -> str:
        raise RuntimeError(ip)

    value = registry(
        rtorrent,
        peers=True,
        peer_labels={"site": lambda ip: sites.get(ip, "unknown"), "broken": broken},
    ).get_sample_value
    name = "rtorrent_peer_upload_bytes_per_second"
    first = {**FILM, "ip": "10.0.0.1", "site": "PARIS", "broken": ""}
    second = {**FILM, "ip": "10.0.0.2", "site": "unknown", "broken": ""}
    assert value(name, first) == 5
    assert value(name, second) == 4


def test_invalid_options() -> None:
    client = RTorrentClient("scgi://localhost:5000")
    with pytest.raises(ValueError, match="reserved"):
        RTorrentCollector(client, peer_labels={"ip": str})
    with pytest.raises(ValueError, match="peer_limit"):
        RTorrentCollector(client, peer_limit=0)
