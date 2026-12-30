"""Access to account statement webservice."""

from __future__ import annotations

import logging
import os
import time
import xml.etree.ElementTree as et
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse
from urllib.request import urlopen

from ib_async import util
from ib_async.objects import DynamicObject

if TYPE_CHECKING:
    import polars as pl

_logger = logging.getLogger("ib_async.flexreport")

FLEXREPORT_URL: Final = (
    "https://ndcdyn.interactivebrokers.com/AccountManagement/"
    "FlexWebService/SendRequest?"
)
"""
https://www.interactivebrokers.com/campus/ibkr-api-page/flex-web-service/#flex-generate-report
"""


# IBKR's version 3 error codes: "Statement generation in progress."
_IN_PROGRESS: Final = "1019"

# IBKR allows a token 10 requests a minute and answers more with error 1018.
_SECONDS_BETWEEN_REQUESTS: Final = 7


class FlexError(Exception):
    """IBKR refused a Flex request, or its answer cannot be read. For a
    refusal the message is IBKR's error code and text."""


def _refusal(response: et.Element) -> FlexError:
    """The error in a ``FlexStatementResponse``, IBKR's version 3 answer to
    a request it did not fulfil."""
    code = response.findtext("ErrorCode", "")
    return FlexError(f"{code}: {response.findtext('ErrorMessage', '')}")


_WEB_SCHEMES: Final = frozenset({"http", "https"})


def _webUrl(url: str | None, source: str) -> str:
    """Return ``url`` if it is an http(s) URL with a host; otherwise raise
    FlexError. Keeps ``urlopen`` from reading other schemes such as
    ``file://`` from a configured or server-supplied URL."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        parsed = None
    if parsed is None or parsed.scheme not in _WEB_SCHEMES or not parsed.netloc:
        raise FlexError(f"{source} is not an http(s) URL: {url!r}")
    return url or ""


def _requiredText(root: et.Element, tag: str) -> str:
    """Text of the response's ``tag`` element, or FlexError if missing."""
    elem = root.find(tag)
    if elem is None or not elem.text:
        raise FlexError(f"Flex response has no {tag}")
    return elem.text


class FlexReport:
    """
    To obtain a token:

    * Login to web portal
    * Go to Settings
    * Click on "Configure Flex Web Service"
    * Generate token
    """

    data: bytes
    root: et.Element

    def __init__(
        self,
        token: str | None = None,
        queryId: str | int | None = None,
        path: str | os.PathLike[str] | None = None,
    ) -> None:
        """
        Download a report by giving a valid ``token`` and ``queryId``,
        or load from file by giving a valid ``path``.

        To overwrite default URL, set env variable ``IB_FLEXREPORT_URL``.
        """
        if token and queryId:
            self.download(token, queryId)
        elif path:
            self.load(path)

    def topics(self) -> set[str]:
        """Get the set of topics that can be extracted from this report."""
        return {node.tag for node in self.root.iter() if node.attrib}

    def extract(self, topic: str, parseNumbers: bool = True) -> list[DynamicObject]:
        """
        Extract items of given topic and return as list of objects.

        The topic is a string like TradeConfirm, ChangeInDividendAccrual,
        Order, etc.
        """
        cls = type(topic, (DynamicObject,), {})
        results = [cls(**node.attrib) for node in self.root.iter(topic)]
        if parseNumbers:
            for obj in results:
                d = obj.__dict__
                for k, v in d.items():
                    with suppress(ValueError):
                        d[k] = float(v)
                        d[k] = int(v)
        return results

    def df(self, topic: str, parseNumbers: bool = True) -> pl.DataFrame:
        """Same as extract but return the result as a polars DataFrame
        (requires polars: ``pip install "ib_async[polars]"``)."""
        return util.df(self.extract(topic, parseNumbers))

    def get_url(self) -> str:
        """Generate flexreport URL."""
        return _webUrl(
            os.getenv("IB_FLEXREPORT_URL", FLEXREPORT_URL),
            "IB_FLEXREPORT_URL",
        )

    def download(self, token: str, queryId: str | int) -> None:
        """Download report for the given ``token`` and ``queryId``.

        Waits until IBKR has generated the report. Raises FlexError when
        IBKR refuses either request; the report loaded before, if any, is
        then unchanged."""
        base_url = self.get_url()
        query = f"t={token}&q={queryId}&v=3"
        root = et.fromstring(urlopen(base_url + query).read())
        if root.findtext("Status") != "Success":
            raise _refusal(root)
        code = _requiredText(root, "ReferenceCode")
        baseUrl = _webUrl(_requiredText(root, "Url"), "Flex response Url")
        _logger.info("Statement is being prepared...")

        url = f"{baseUrl}?q={code}&t={token}&v=3"
        time.sleep(1)
        while True:
            data = urlopen(url).read()
            root = et.fromstring(data)
            if root.tag != "FlexStatementResponse":
                break
            if root.findtext("ErrorCode") != _IN_PROGRESS:
                raise _refusal(root)
            _logger.info("still working...")
            time.sleep(_SECONDS_BETWEEN_REQUESTS)
        self.data, self.root = data, root
        _logger.info("Statement retrieved.")

    def load(self, path: str | os.PathLike[str]) -> None:
        """Load report from XML file. Raises FlexError if the file is not
        valid XML."""
        self.data = Path(path).read_bytes()
        try:
            self.root = et.fromstring(self.data)
        except et.ParseError as e:
            raise FlexError(f"{path} is not a Flex report: {e}") from e

    def save(self, path: str | os.PathLike[str]) -> None:
        """Save report to XML file."""
        Path(path).write_bytes(self.data)


if __name__ == "__main__":
    util.logToConsole()
    report = FlexReport("945692423458902392892687", "272555")
    print(report.topics())
    trades = report.extract("Trade")
    print(trades)
