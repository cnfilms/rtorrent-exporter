import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

from rtorrent_exporter.cli import main

from .conftest import FakeRTorrent


def test_serves_metrics_and_stops_on_sigterm(rtorrent: FakeRTorrent) -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "rtorrent_exporter", "--host", "127.0.0.1"],
        env={
            **os.environ,
            "RTORRENT_SCGI_URL": rtorrent.url,
            "EXPORTER_PORT": str(port),
        },
    )
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics") as r:
                    body = r.read().decode()
                break
            except OSError:
                time.sleep(0.05)
        assert "rtorrent_up 1.0" in body
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=5) == 0
    finally:
        process.kill()
        process.wait()


def test_invalid_url(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        main(["--rtorrent-url", "http://localhost"])
    assert error.value.code == 2
    assert "expected scgi://" in capsys.readouterr().err
