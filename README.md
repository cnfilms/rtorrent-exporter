[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://www.mypy-lang.org/static/mypy_badge.svg)](https://mypy-lang.org/)
[![pypi](https://img.shields.io/pypi/v/rtorrent-exporter.svg)](https://pypi.org/project/rtorrent-exporter/)
[![PyPI Downloads](https://static.pepy.tech/personalized-badge/rtorrent-exporter?period=total&units=INTERNATIONAL_SYSTEM&left_color=BLACK&right_color=GREEN&left_text=downloads)](https://pepy.tech/projects/rtorrent-exporter)

# rTorrent Exporter
A Prometheus exporter for [rTorrent](https://github.com/rakshasa/rtorrent) metrics, with optional per-peer metrics

![rtorrent-exporter-dashboard-example](https://github.com/cnfilms/rtorrent-exporter/raw/main/docs/images/dashboard-example.png)

Requires Python 3.10 or later and rTorrent 0.9.2 or later. Tested with rTorrent
0.9.2, 0.9.7, 0.9.8 and 0.16.17.

# Installation
```bash
uv tool install rtorrent-exporter  # or: pipx install rtorrent-exporter
```

# Usage
## Basic Example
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

Add it to `prometheus.yml`:

```yaml
scrape_configs:
  - job_name: rtorrent
    scrape_interval: 30s
    static_configs:
      - targets: ["localhost:9533"]
```

## Docker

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

# Configuration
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

# Metrics
Rates and totals are seen from rTorrent: *upload* is what it sends. A peer that
downloads from your server appears in the *upload* metrics.

## Global
Name | Description | Type
---|---|---
rtorrent_up | `1` if rTorrent answered, else `0`. | Gauge
rtorrent_info | Versions, in the labels `client_version` and `library_version`. | Info
rtorrent_upload_bytes_per_second | Global upload rate. | Gauge
rtorrent_download_bytes_per_second | Global download rate. | Gauge
rtorrent_uploaded_bytes_total | Data sent since rTorrent started. | Counter
rtorrent_downloaded_bytes_total | Data received since rTorrent started. | Counter
rtorrent_unchoked_uploads | Upload slots in use. | Gauge
rtorrent_max_uploads | Global upload slot limit, `0` if none. | Gauge
rtorrent_torrents | Torrents by `state`: `seeding`, `leeching`, `stopped` or `hashing`. | Gauge

## Per torrent
Labels: `info_hash`, `name`.

Name | Description | Type
---|---|---
rtorrent_torrent_info | Details, in the labels `directory`, `base_path` and `label`. | Info
rtorrent_torrent_size_bytes | Torrent size. | Gauge
rtorrent_torrent_completed_bytes | Data available locally. | Gauge
rtorrent_torrent_upload_bytes_per_second | Upload rate. | Gauge
rtorrent_torrent_download_bytes_per_second | Download rate. | Gauge
rtorrent_torrent_uploaded_bytes_total | Data sent. | Counter
rtorrent_torrent_downloaded_bytes_total | Data received. | Counter
rtorrent_torrent_peers_connected | Connected peers. | Gauge

## Per peer
Only with `--peers`. Labels: `info_hash`, `name`, `ip`.

These metrics **expose the IP addresses of the peers** and can create many time
series. Only peers that are transferring data are exported. Connections from the
same IP address are merged.

Name | Description | Type
---|---|---
rtorrent_peer_upload_bytes_per_second | Rate of data sent to the peer. | Gauge
rtorrent_peer_download_bytes_per_second | Rate of data received from the peer. | Gauge
rtorrent_peer_uploaded_bytes | Data sent over the current connections. | Gauge
rtorrent_peer_downloaded_bytes | Data received over the current connections. | Gauge
rtorrent_peer_completed_ratio | Part of the torrent the peer has, from `0` to `1`. | Gauge
rtorrent_peer_connections | Connections with the peer. | Gauge
rtorrent_peer_incoming_connections | Connections opened by the peer. | Gauge
rtorrent_peer_encrypted_connections | Encrypted connections. | Gauge
rtorrent_peer_snubbed_connections | Snubbed connections. | Gauge

# Dashboard
See [Grafana Dashboard](https://github.com/cnfilms/rtorrent-exporter/blob/main/docs/grafana/dashboard.json) to import the
example dashboard in your instance. The screenshot above shows it with fictional data.
Its last section shows the peers, and requires `--peers`.

# Development
```bash
uv sync
uv run pytest
uv run ruff format && uv run ruff check && uv run mypy
```

To release, push a tag such as `v1.2.3`. GitHub Actions takes the version from the
tag, publishes to PyPI and creates the GitHub release.
