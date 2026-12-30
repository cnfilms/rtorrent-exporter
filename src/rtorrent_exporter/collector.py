import logging
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping

from prometheus_client.core import (
    CounterMetricFamily,
    GaugeMetricFamily,
    InfoMetricFamily,
    Metric,
)
from prometheus_client.registry import Collector

from .client import (
    Peer,
    RTorrentClient,
    RTorrentError,
    RTorrentUnsupportedError,
    Stats,
    Torrent,
)

logger = logging.getLogger(__name__)

_STATES = ("seeding", "leeching", "stopped", "hashing")
_TORRENT_LABELS = ("info_hash", "name")
_PEER_LABELS = ("info_hash", "name", "ip")


class RTorrentCollector(Collector):
    """Prometheus collector that queries rTorrent at each scrape.

    `peers` turns on the per-peer metrics. They are off by default: they expose
    IP addresses and create many time series.

    `peer_limit` keeps, for each torrent, the peers with the highest transfer
    rates; None keeps them all. Peers that transfer nothing are never exported.

    `peer_labels` adds labels to the per-peer metrics: each function receives
    the IP address of the peer and returns the value of the label.
    """

    def __init__(
        self,
        client: RTorrentClient,
        *,
        peers: bool = False,
        peer_limit: int | None = 10,
        peer_labels: Mapping[str, Callable[[str], str]] | None = None,
    ) -> None:
        self._client = client
        self._peers = peers
        self._peer_limit = peer_limit
        self._peer_labels = dict(peer_labels or {})
        if peer_limit is not None and peer_limit < 1:
            raise ValueError("peer_limit must be at least 1, or None for no limit")
        if reserved := self._peer_labels.keys() & set(_PEER_LABELS):
            raise ValueError(f"reserved peer labels: {', '.join(sorted(reserved))}")

    def describe(self) -> Iterable[Metric]:
        # Without this, registering the collector would query rTorrent.
        return []

    def collect(self) -> Iterable[Metric]:
        up = GaugeMetricFamily("rtorrent_up", "1 if rTorrent answered, else 0")
        try:
            metrics = self._collect()
        except RTorrentError as e:
            logger.error("%s", e)
            up.add_metric([], 0)
            return [up]
        up.add_metric([], 1)
        return [up, *metrics]

    def _collect(self) -> list[Metric]:
        torrents = self._client.torrents()
        metrics = [
            *_stats_metrics(self._client.stats()),
            *_torrent_metrics(torrents),
        ]
        if self._peers:
            try:
                metrics += self._peer_metrics(torrents)
            except RTorrentUnsupportedError as e:
                logger.warning("no peer metrics: %s", e)
        return metrics

    def _peer_metrics(self, torrents: list[Torrent]) -> list[Metric]:
        labels = (*_PEER_LABELS, *self._peer_labels)

        def gauge(name: str, documentation: str) -> GaugeMetricFamily:
            return GaugeMetricFamily(
                f"rtorrent_peer_{name}", documentation, labels=labels
            )

        upload_rate = gauge(
            "upload_bytes_per_second", "Rate of data sent to the peer (it downloads)"
        )
        download_rate = gauge(
            "download_bytes_per_second", "Rate of data received from the peer"
        )
        uploaded = gauge(
            "uploaded_bytes", "Data sent to the peer over its current connections"
        )
        downloaded = gauge(
            "downloaded_bytes",
            "Data received from the peer over its current connections",
        )
        completed = gauge("completed_ratio", "Part of the torrent the peer has (0-1)")
        connections = gauge("connections", "Connections with the peer")
        incoming = gauge("incoming_connections", "Connections opened by the peer")
        encrypted = gauge("encrypted_connections", "Encrypted connections")
        snubbed = gauge("snubbed_connections", "Snubbed connections")

        extra: dict[str, list[str]] = {}
        for torrent in torrents:
            if not torrent.peers_connected:
                continue
            for ip, group in self._top_peers(self._client.peers(torrent.info_hash)):
                if ip not in extra:
                    extra[ip] = self._extra_labels(ip)
                values = [torrent.info_hash, torrent.name, ip, *extra[ip]]
                upload_rate.add_metric(values, sum(p.upload_rate for p in group))
                download_rate.add_metric(values, sum(p.download_rate for p in group))
                uploaded.add_metric(values, sum(p.uploaded_bytes for p in group))
                downloaded.add_metric(values, sum(p.downloaded_bytes for p in group))
                completed.add_metric(
                    values, max(p.completed_percent for p in group) / 100
                )
                connections.add_metric(values, len(group))
                incoming.add_metric(values, sum(p.is_incoming for p in group))
                encrypted.add_metric(values, sum(p.is_encrypted for p in group))
                snubbed.add_metric(values, sum(p.is_snubbed for p in group))
        return [
            upload_rate,
            download_rate,
            uploaded,
            downloaded,
            completed,
            connections,
            incoming,
            encrypted,
            snubbed,
        ]

    def _top_peers(self, peers: list[Peer]) -> list[tuple[str, list[Peer]]]:
        """Active peers, fastest first.

        Connections are grouped by IP: several clients behind the same address
        would otherwise produce the same time series twice, which Prometheus
        rejects.
        """
        by_ip: defaultdict[str, list[Peer]] = defaultdict(list)
        for peer in peers:
            by_ip[peer.ip].append(peer)
        rates = {
            ip: sum(p.upload_rate + p.download_rate for p in group)
            for ip, group in by_ip.items()
        }
        active = sorted((ip for ip in by_ip if rates[ip]), key=lambda ip: -rates[ip])
        return [(ip, by_ip[ip]) for ip in active[: self._peer_limit]]

    def _extra_labels(self, ip: str) -> list[str]:
        values = []
        for name, function in self._peer_labels.items():
            try:
                values.append(str(function(ip)))
            except Exception:
                # A failing lookup must not hide the metrics of rTorrent.
                logger.exception("peer label %r failed", name)
                values.append("")
        return values


def _stats_metrics(stats: Stats) -> list[Metric]:
    info = InfoMetricFamily("rtorrent", "rTorrent versions")
    info.add_metric(
        [],
        {
            "client_version": stats.client_version or "",
            "library_version": stats.library_version or "",
        },
    )
    metrics: list[Metric] = [info]
    for name, documentation, value in (
        ("upload_bytes_per_second", "Global upload rate", stats.upload_rate),
        ("download_bytes_per_second", "Global download rate", stats.download_rate),
        ("unchoked_uploads", "Upload slots in use", stats.unchoked_uploads),
        ("max_uploads", "Global upload slot limit, 0 if none", stats.max_uploads),
    ):
        if value is not None:
            metrics.append(
                GaugeMetricFamily(f"rtorrent_{name}", documentation, value=value)
            )
    for name, documentation, value in (
        ("uploaded_bytes", "Data sent since rTorrent started", stats.uploaded_bytes),
        (
            "downloaded_bytes",
            "Data received since rTorrent started",
            stats.downloaded_bytes,
        ),
    ):
        if value is not None:
            metrics.append(
                CounterMetricFamily(f"rtorrent_{name}", documentation, value=value)
            )
    return metrics


def _torrent_metrics(torrents: list[Torrent]) -> list[Metric]:
    states = GaugeMetricFamily(
        "rtorrent_torrents", "Torrents by state", labels=["state"]
    )
    counts = Counter(torrent.state for torrent in torrents)
    for state in _STATES:
        states.add_metric([state], counts[state])

    info = InfoMetricFamily(
        "rtorrent_torrent", "Torrent details", labels=_TORRENT_LABELS
    )
    for torrent in torrents:
        info.add_metric(
            [torrent.info_hash, torrent.name],
            {
                "directory": torrent.directory,
                "base_path": torrent.base_path,
                "label": torrent.label,
            },
        )

    metrics: list[Metric] = [states, info]
    for name, documentation, attribute in (
        ("size_bytes", "Torrent size", "size_bytes"),
        ("completed_bytes", "Data available locally", "completed_bytes"),
        ("upload_bytes_per_second", "Torrent upload rate", "upload_rate"),
        ("download_bytes_per_second", "Torrent download rate", "download_rate"),
        ("peers_connected", "Connected peers", "peers_connected"),
    ):
        gauge = GaugeMetricFamily(
            f"rtorrent_torrent_{name}", documentation, labels=_TORRENT_LABELS
        )
        for torrent in torrents:
            gauge.add_metric(
                [torrent.info_hash, torrent.name], getattr(torrent, attribute)
            )
        metrics.append(gauge)
    for name, documentation in (
        ("uploaded_bytes", "Data sent for this torrent"),
        ("downloaded_bytes", "Data received for this torrent"),
    ):
        counter = CounterMetricFamily(
            f"rtorrent_torrent_{name}", documentation, labels=_TORRENT_LABELS
        )
        for torrent in torrents:
            counter.add_metric(
                [torrent.info_hash, torrent.name], getattr(torrent, name)
            )
        metrics.append(counter)
    return metrics
