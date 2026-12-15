"""The version range ``connectAsync`` actually puts on the wire.

TWS negotiates ``min(server max, client max)`` from the ``v{Min}..{Max}``
banner. The client accepts server version 226 (TWS API 10.51) and
later, which every TWS / IB Gateway IBKR accepts from December 15, 2026
speaks, and offers up to 228 (TWS API 10.53).
Other tests rebuild the banner format by
hand; these capture the bytes the real connect path sends, so a cap
that drifts from the protocol IBKR publishes shows up here.
"""

from __future__ import annotations

import asyncio
import struct

import pytest

import ib_async as ibi


class _RecordingConnection:
    """Accepts the connect, records every frame, never answers."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    async def connectAsync(self, host: str, port: int) -> None:
        return None

    def sendMsg(self, msg: bytes) -> None:
        self.sent.append(msg)

    def disconnect(self) -> None:
        return None


def _sentBanner() -> bytes:
    ib = ibi.IB()
    conn = _RecordingConnection()
    ib.client.conn = conn  # type: ignore[assignment]

    # The banner goes out as soon as the socket connects. No server
    # answers, so the connect is then cancelled; only the banner matters.
    loop = ibi.util.getLoop()
    connecting = loop.create_task(
        ib.client.connectAsync("127.0.0.1", 7497, 1, timeout=0)
    )
    loop.run_until_complete(asyncio.sleep(0))
    banner = conn.sent[0]
    connecting.cancel()
    with pytest.raises(asyncio.CancelledError):
        loop.run_until_complete(connecting)
    return banner


def test_banner_asks_for_server_versions_10_51_to_10_53() -> None:
    body = b"v226..228"

    assert _sentBanner() == b"API\0" + struct.pack(">I", len(body)) + body
