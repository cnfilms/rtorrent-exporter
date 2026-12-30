# rtorrent-exporter

Prometheus exporter for [rTorrent](https://github.com/rakshasa/rtorrent), with
optional per-peer metrics. Use it as a command, or as a Python library to add
your own labels.

Requires Python 3.10 or later and rTorrent 0.9.2 or later. Tested with rTorrent
0.9.2, 0.9.7, 0.9.8 and 0.16.17.

## Installation

```bash
uv tool install rtorrent-exporter  # or: pipx install rtorrent-exporter
```

To run it with Docker, see [Docker](#docker).

## Usage

Enable SCGI in `.rtorrent.rc`:

```
network.scgi.open_local = /run/rtorrent/rpc.socket
```

SCGI has no authentication, and gives full control of rTorrent: prefer a socket,
or a port open on `127.0.0.1` only.

```bash
rtorrent-exporter --rtorrent-url scgi:///run/rtorrent/rpc.socket
curl http://localhost:9533/metrics
```

| Option | Environment variable | Default |
|---|---|---|
| `--rtorrent-url` | `RTORRENT_SCGI_URL` | `scgi://localhost:5000` |
| `--host` | `EXPORTER_HOST` | `0.0.0.0` |
| `--port` | `EXPORTER_PORT` | `9533` |
| `--timeout` | `RTORRENT_TIMEOUT` | `10` (seconds, for each request to rTorrent) |
| `--peers` / `--no-peers` | `EXPORTER_PEERS` | off |
| `--peer-limit` | `EXPORTER_PEER_LIMIT` | `10` (peers per torrent, fastest first, `0` for all) |

rTorrent is queried at each scrape. If it does not answer, `rtorrent_up` is `0`
and the other metrics are absent.

Add it to `prometheus.yml`:

```yaml
scrape_configs:
  - job_name: rtorrent
    scrape_interval: 30s
    static_configs:
      - targets: ["localhost:9533"]
```

### Docker

No image is published: Docker Compose builds it from this repository.

```yaml
services:
  rtorrent-exporter:
    build: https://github.com/cnfilms/rtorrent-exporter.git
    restart: unless-stopped
    user: "1000:1000" # a user that can write to the socket
    environment:
      RTORRENT_SCGI_URL: scgi:///run/rtorrent/rpc.socket
    volumes:
      - /run/rtorrent:/run/rtorrent
    ports:
      - "127.0.0.1:9533:9533"
```

Set the options with environment variables, not arguments: the health check of the
image reads `EXPORTER_PORT`.

Mount the directory, not the socket: rTorrent creates a new socket when it
restarts.

If rTorrent listens on a port of `127.0.0.1` instead, replace `user`, `volumes`
and `ports` with `network_mode: host`, and set `RTORRENT_SCGI_URL` to
`scgi://127.0.0.1:5000`. The exporter then listens on all the interfaces of the
host, unless you set `EXPORTER_HOST` to `127.0.0.1`.

### Grafana

Import [`dashboards/rtorrent.json`](dashboards/rtorrent.json). It shows the
transfer rates, the torrents and, with `--peers`, the peers.

## Metrics

Rates and totals are seen from rTorrent: *upload* is what it sends. A peer that
downloads from your server appears in the *upload* metrics.

### Global

| Metric | Type |
|---|---|
| `rtorrent_up` | Gauge |
| `rtorrent_info{client_version, library_version}` | Info |
| `rtorrent_upload_bytes_per_second`, `rtorrent_download_bytes_per_second` | Gauge |
| `rtorrent_uploaded_bytes_total`, `rtorrent_downloaded_bytes_total` | Counter |
| `rtorrent_unchoked_uploads`, `rtorrent_max_uploads` | Gauge |
| `rtorrent_torrents{state}`: `seeding`, `leeching`, `stopped`, `hashing` | Gauge |

### Per torrent: `{info_hash, name}`

| Metric | Type |
|---|---|
| `rtorrent_torrent_info{directory, base_path, label}` | Info |
| `rtorrent_torrent_size_bytes`, `rtorrent_torrent_completed_bytes` | Gauge |
| `rtorrent_torrent_upload_bytes_per_second`, `rtorrent_torrent_download_bytes_per_second` | Gauge |
| `rtorrent_torrent_uploaded_bytes_total`, `rtorrent_torrent_downloaded_bytes_total` | Counter |
| `rtorrent_torrent_peers_connected` | Gauge |

### Per peer, with `--peers`: `{info_hash, name, ip}`

These metrics **expose the IP addresses of the peers** and can create many time
series. Only peers that are transferring data are exported. Connections from the
same IP address are merged.

| Metric | Type |
|---|---|
| `rtorrent_peer_upload_bytes_per_second`, `rtorrent_peer_download_bytes_per_second` | Gauge |
| `rtorrent_peer_uploaded_bytes`, `rtorrent_peer_downloaded_bytes` | Gauge |
| `rtorrent_peer_completed_ratio` | Gauge |
| `rtorrent_peer_connections` | Gauge |
| `rtorrent_peer_incoming_connections`, `rtorrent_peer_encrypted_connections`, `rtorrent_peer_snubbed_connections` | Gauge |

## As a library

`peer_labels` adds labels computed from the IP address of the peer:

```python
from prometheus_client import REGISTRY, start_http_server
from rtorrent_exporter import RTorrentClient, RTorrentCollector

sites = {"192.0.2.10": "paris", "192.0.2.20": "lyon"}

client = RTorrentClient("scgi://localhost:5000")
REGISTRY.register(
    RTorrentCollector(
        client,
        peers=True,
        peer_limit=None,
        peer_labels={"site": lambda ip: sites.get(ip, "unknown")},
    )
)
server, thread = start_http_server(9533)
thread.join()
```

The functions run during the scrape: keep them fast, for example by reading a
cache that another thread refreshes.

`RTorrentClient` can also be used alone, with `stats()`, `torrents()` and
`peers(info_hash)`.

## Development

```bash
uv sync
uv run pytest
uv run ruff format && uv run ruff check && uv run mypy
```

To release, set the version with `uv version <version>`, commit, then push a tag
with the same name (`0.1.0`, no `v`). GitHub Actions publishes it to PyPI.
