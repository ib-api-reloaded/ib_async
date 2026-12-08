from __future__ import annotations

from types import SimpleNamespace

import pytest

import ib_async as ibi


def test_disconnect_emits_disconnected_event_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib = ibi.IB()
    disconnect_count = 0

    def on_disconnect() -> None:
        nonlocal disconnect_count
        disconnect_count += 1

    def fake_disconnect() -> None:
        ib.client.apiEnd.emit()

    monkeypatch.setattr(ib.client, "isConnected", lambda: True)
    monkeypatch.setattr(
        ib.client,
        "connectionStats",
        lambda: SimpleNamespace(
            numBytesSent=0,
            numMsgSent=0,
            numBytesRecv=0,
            numMsgRecv=0,
            duration=0,
        ),
    )
    monkeypatch.setattr(ib.client, "disconnect", fake_disconnect)

    ib.disconnectedEvent += on_disconnect
    ib.disconnect()

    assert disconnect_count == 1
