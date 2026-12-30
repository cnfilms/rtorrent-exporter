import argparse
import logging
import os
import signal
import threading
from collections.abc import Sequence

from prometheus_client import REGISTRY, start_http_server

from .client import RTorrentClient
from .collector import RTorrentCollector

logger = logging.getLogger(__name__)


def _parser() -> argparse.ArgumentParser:
    env = os.environ.get
    parser = argparse.ArgumentParser(
        prog="rtorrent-exporter",
        description="Prometheus exporter for rTorrent.",
        epilog="Each option can also be set with the environment variable in brackets.",
    )
    parser.add_argument(
        "--rtorrent-url",
        default=env("RTORRENT_SCGI_URL", "scgi://localhost:5000"),
        help="scgi://host:port or scgi:///path/to/socket "
        "[RTORRENT_SCGI_URL] (default: %(default)s)",
    )
    parser.add_argument(
        "--host",
        default=env("EXPORTER_HOST", "0.0.0.0"),
        help="listen address [EXPORTER_HOST] (default: %(default)s)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=env("EXPORTER_PORT", "9533"),
        help="listen port [EXPORTER_PORT] (default: %(default)s)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=env("RTORRENT_TIMEOUT", "10"),
        help="seconds allowed for each request to rTorrent "
        "[RTORRENT_TIMEOUT] (default: %(default)s)",
    )
    parser.add_argument(
        "--peers",
        action=argparse.BooleanOptionalAction,
        default=env("EXPORTER_PEERS", "").lower() in ("1", "true", "yes"),
        help="export per-peer metrics, which expose IP addresses "
        "[EXPORTER_PEERS] (default: off)",
    )
    parser.add_argument(
        "--peer-limit",
        type=int,
        default=env("EXPORTER_PEER_LIMIT", "10"),
        help="peers exported per torrent, fastest first, 0 for all "
        "[EXPORTER_PEER_LIMIT] (default: %(default)s)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = _parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    try:
        client = RTorrentClient(args.rtorrent_url, timeout=args.timeout)
        collector = RTorrentCollector(
            client, peers=args.peers, peer_limit=args.peer_limit or None
        )
    except ValueError as e:
        parser.error(str(e))

    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())

    REGISTRY.register(collector)
    server, thread = start_http_server(args.port, addr=args.host)
    logger.info("listening on %s:%s", args.host, args.port)
    stop.wait()
    server.shutdown()
    thread.join()
