"""FlexReport only fetches over http(s), waits for the statement and raises
on error responses."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from ib_async.flexreport import FLEXREPORT_URL, FlexError, FlexReport


def _response(xml: str) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = xml.encode()
    return resp


def test_default_url_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IB_FLEXREPORT_URL", raising=False)
    assert FlexReport().get_url() == FLEXREPORT_URL


@pytest.mark.parametrize(
    "url",
    ["file://localhost/etc/passwd", "ftp://example.com/x", "not a url", "https://"],
)
def test_configured_url_must_be_http_with_a_host(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("IB_FLEXREPORT_URL", url)
    with pytest.raises(FlexError, match="IB_FLEXREPORT_URL"):
        FlexReport().get_url()


def test_server_supplied_statement_url_must_be_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("IB_FLEXREPORT_URL", raising=False)
    first = _response(
        "<FlexStatementResponse><Status>Success</Status>"
        "<ReferenceCode>123</ReferenceCode><Url>file:///etc/passwd</Url>"
        "</FlexStatementResponse>"
    )
    with (
        patch("ib_async.flexreport.urlopen", return_value=first) as opened,
        pytest.raises(FlexError, match="Flex response Url"),
    ):
        FlexReport().download("token", "query")
    assert opened.call_count == 1  # the file:// URL is never opened


def test_success_response_without_reference_code_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("IB_FLEXREPORT_URL", raising=False)
    first = _response(
        "<FlexStatementResponse><Status>Success</Status>"
        "<Url>https://example.com/get</Url></FlexStatementResponse>"
    )
    with (
        patch("ib_async.flexreport.urlopen", return_value=first),
        pytest.raises(FlexError, match="ReferenceCode"),
    ):
        FlexReport().download("token", "query")


_SENT = (
    "<FlexStatementResponse><Status>Success</Status>"
    "<ReferenceCode>123</ReferenceCode><Url>https://example.com/get</Url>"
    "</FlexStatementResponse>"
)


def _failed(code: int, message: str) -> str:
    return (
        f"<FlexStatementResponse><Status>Fail</Status><ErrorCode>{code}</ErrorCode>"
        f"<ErrorMessage>{message}</ErrorMessage></FlexStatementResponse>"
    )


def test_download_waits_until_the_statement_is_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("IB_FLEXREPORT_URL", raising=False)
    working = _failed(1019, "Statement generation in progress.")
    ready = '<FlexQueryResponse><Trade symbol="AAPL"/></FlexQueryResponse>'
    responses = [_response(xml) for xml in (_SENT, *[working] * 20, ready)]
    with (
        patch("ib_async.flexreport.urlopen", side_effect=responses),
        patch("ib_async.flexreport.time.sleep") as slept,
    ):
        report = FlexReport("token", "query")
    assert [vars(trade) for trade in report.extract("Trade")] == [{"symbol": "AAPL"}]
    # 21 statement requests, at most 10 a minute
    assert sum([call.args[0] for call in slept.call_args_list]) >= 120


def test_statement_error_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IB_FLEXREPORT_URL", raising=False)
    responses = [_response(_SENT), _response(_failed(1015, "Token is invalid."))]
    with (
        patch("ib_async.flexreport.urlopen", side_effect=responses),
        patch("ib_async.flexreport.time.sleep"),
        pytest.raises(FlexError, match="1015: Token is invalid"),
    ):
        FlexReport("token", "query")
