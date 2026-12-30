"""FlexReport only fetches over http(s), waits for the statement, and raises
IBKR's errors and malformed responses."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import accumulate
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


ACCEPTED = (
    "<FlexStatementResponse><Status>Success</Status>"
    "<ReferenceCode>123</ReferenceCode><Url>https://example.com/get</Url>"
    "</FlexStatementResponse>"
)
STATEMENT = '<FlexQueryResponse><Trade symbol="AAPL"/></FlexQueryResponse>'


def _failed(code: int, message: str) -> str:
    """A version 3 error, the same for both requests."""
    return (
        f"<FlexStatementResponse><Status>Fail</Status><ErrorCode>{code}</ErrorCode>"
        f"<ErrorMessage>{message}</ErrorMessage></FlexStatementResponse>"
    )


IN_PROGRESS = _failed(1019, "Statement generation in progress.")


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    """The waits between requests, recorded and not slept."""
    monkeypatch.delenv("IB_FLEXREPORT_URL", raising=False)
    with patch("ib_async.flexreport.time.sleep") as sleep:
        yield sleep


def _answers(*xmls: str) -> list[MagicMock]:
    return [_response(xml) for xml in xmls]


def test_download_waits_until_the_statement_is_ready(slept: MagicMock) -> None:
    answers = _answers(ACCEPTED, *[IN_PROGRESS] * 20, STATEMENT)
    with patch("ib_async.flexreport.urlopen", side_effect=answers):
        report = FlexReport("token", "query")

    assert [vars(trade) for trade in report.extract("Trade")] == [{"symbol": "AAPL"}]
    # IBKR allows a token 10 requests a minute, the first one included.
    waits = [call.args[0] for call in slept.call_args_list]
    sent = [0, *accumulate(waits)]
    assert len(sent) == 22
    assert all(
        [later - earlier > 60 for earlier, later in zip(sent, sent[10:], strict=False)]
    )


@pytest.mark.parametrize(
    "answers",
    [
        [_failed(1015, "Token is invalid.")],
        [ACCEPTED, _failed(1015, "Token is invalid.")],
    ],
    ids=["request", "statement"],
)
def test_an_error_to_either_request_is_raised(
    slept: MagicMock, answers: list[str]
) -> None:
    with (
        patch("ib_async.flexreport.urlopen", side_effect=_answers(*answers)),
        pytest.raises(FlexError, match=r"^1015: Token is invalid\.$"),
    ):
        FlexReport("token", "query")


def test_a_failed_download_keeps_the_report_loaded_before(slept: MagicMock) -> None:
    """The error is never the report, so save() cannot write it as one."""
    failed = _failed(1021, "Statement could not be retrieved at this time.")
    answers = _answers(ACCEPTED, STATEMENT, ACCEPTED, IN_PROGRESS, failed)
    with patch("ib_async.flexreport.urlopen", side_effect=answers):
        report = FlexReport("token", "query")
        with pytest.raises(FlexError, match="1021"):
            report.download("token", "query")

    assert report.data == STATEMENT.encode()
    assert report.topics() == {"Trade"}
