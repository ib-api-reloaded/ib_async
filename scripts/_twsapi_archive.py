"""Fetch, verify, and extract IBKR's TWS API archive.

Shared by ``scripts/generate_protos.py`` (build-time fetch into the
cache) and ``scripts/twsapi.py`` (operator status / pin bump), so both
read the archive through one path with one set of failure messages.

IBKR served the archive as ``twsapi_macunix.<version>.zip`` up to
10.51 and prunes old versions from that location without notice. From
10.53 its installer page offers only unversioned ``latest`` / ``stable``
installers. An archive here is either a zip or IBKR's Linux installer,
which ``_twsapi_installer`` reads into the zip's layout.

The SHA256 pin covers the ``.proto`` files, the only part a build uses,
and not the archive around them. IBKR replaces the file behind an
unversioned installer URL with each release: a release that keeps the
definitions still builds, and one that changes them is refused until the
pin is moved. A pinned build has to notice when its archive has
disappeared and say what to do about it, rather than surfacing a bare
``HTTPError`` from deep inside ``urllib``.
"""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import urllib.error
import urllib.request
import zipfile
from collections.abc import Mapping
from pathlib import Path

import _twsapi_installer as installer

ARCHIVE_ENV = "IB_TWSAPI_ARCHIVE"
INDEX_URL = "https://download2.interactivebrokers.com/installers/tws-api/index.html"
FETCH_TIMEOUT_SECONDS = 120

PROTO_PREFIX = "IBJts/source/proto/"
VERSION_MEMBER = "IBJts/API_VersionNum.txt"

# The installer page heads each channel with ``<h2><span>Latest</span></h2>``
# and names its version in the same header block. Anchoring on the
# ``<h2>`` matters: the page's nav also uses bare ``<span>`` labels.
_CHANNEL_RE = re.compile(
    r"<h2>\s*<span>(?P<channel>\w+)</span>\s*</h2>"
    r".*?Version:\s*<strong>(?P<version>[\d.]+)</strong>",
    re.DOTALL,
)


class ArchiveUnavailable(Exception):
    """The archive could not be read from the given URL or path."""


def read(source: str) -> bytes:
    """Return the archive bytes from ``source``, a URL or a local path.

    Raises :class:`ArchiveUnavailable` with an operator-facing reason —
    a 404 in particular means IBKR has pruned that version.
    """
    if not source.startswith(("http://", "https://")):
        path = Path(source).expanduser()
        if not path.is_file():
            raise ArchiveUnavailable(f"no such archive file: {path}")
        return path.read_bytes()

    try:
        with urllib.request.urlopen(source, timeout=FETCH_TIMEOUT_SECONDS) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise ArchiveUnavailable(
                f"{source} returned 404 — IBKR no longer serves this version"
            ) from exc
        raise ArchiveUnavailable(f"{source} returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ArchiveUnavailable(f"{source} unreachable: {exc.reason}") from exc


def probe(url: str) -> int | None:
    """HTTP status of a ``HEAD`` on ``url``, or None if unreachable."""
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_SECONDS) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except urllib.error.URLError:
        return None


def definitions(data: bytes) -> dict[str, bytes]:
    """The ``.proto`` files of an archive or installer, by file name.

    Raises :class:`ArchiveUnavailable` when ``data`` is neither."""
    try:
        with zipfile.ZipFile(io.BytesIO(as_zip(data))) as zf:
            return {
                name.removeprefix(PROTO_PREFIX): zf.read(name)
                for name in zf.namelist()
                if name.startswith(PROTO_PREFIX) and name.endswith(".proto")
            }
    except (installer.UnreadableInstaller, zipfile.BadZipFile) as exc:
        raise ArchiveUnavailable(f"not a TWS API zip or installer: {exc}") from exc


def extracted(proto_dir: Path) -> dict[str, bytes]:
    """:func:`definitions` as :func:`extract` left them in ``proto_dir``."""
    return {path.name: path.read_bytes() for path in proto_dir.glob("*.proto")}


def digest(protos: Mapping[str, bytes]) -> str:
    """The SHA256 a pin records for a set of ``.proto`` files.

    It covers each file's name and content, and nothing else, so two
    archives with the same definitions have the same digest. It is the
    SHA256 of ``sha256sum``'s output for the files in name order."""
    lines = [
        f"{hashlib.sha256(content).hexdigest()}  {name}\n"
        for name, content in sorted(protos.items())
    ]
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def layout_problems(data: bytes, dotted_version: str) -> list[str]:
    """Everything wrong with ``data`` as a pinnable archive, or nothing.

    A pinnable archive carries the schemas we compile and a version
    marker matching the version it was fetched as.
    """
    try:
        data = as_zip(data)
    except installer.UnreadableInstaller as exc:
        return [f"unreadable installer: {exc}"]
    try:
        names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
    except zipfile.BadZipFile:
        return ["not a zip archive or installer"]

    problems = []
    if not any(n.startswith(PROTO_PREFIX) and n.endswith(".proto") for n in names):
        problems.append(f"no .proto files under {PROTO_PREFIX}")
    if VERSION_MEMBER not in names:
        problems.append(f"missing {VERSION_MEMBER}")
    else:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            marker = zf.read(VERSION_MEMBER).decode().strip()
        if not marker_matches(marker, dotted_version):
            problems.append(
                f"{VERSION_MEMBER} says {marker!r}, expected "
                f"'API_Version={dotted_version}'"
            )

    return problems


def extract(data: bytes, dest: Path) -> None:
    """Replace ``dest`` with only the members the build uses: the
    ``.proto`` schemas and the version marker."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    with zipfile.ZipFile(io.BytesIO(as_zip(data))) as zf:
        keep = [
            m
            for m in zf.namelist()
            if m.startswith(PROTO_PREFIX) or m == VERSION_MEMBER
        ]
        zf.extractall(dest, keep)


def marker_matches(marker: str, dotted_version: str) -> bool:
    """Whether a version marker names ``dotted_version``. The zip writes
    ``API_Version=10.51.01``, the installer ``API_Version=1053.01``."""
    name, _, version = marker.partition("=")
    return name == "API_Version" and (
        version.replace(".", "") == dotted_version.replace(".", "")
    )


def as_zip(data: bytes) -> bytes:
    """``data`` in IBKR's zip layout: a zip as it is, an installer read
    into it."""
    return installer.to_zip(data) if installer.is_installer(data) else data


def published_versions(html: str) -> dict[str, str]:
    """Map IBKR's installer channels to versions, e.g. ``{"Latest": "1051.01"}``."""
    return {m["channel"]: m["version"] for m in _CHANNEL_RE.finditer(html)}


def fetch_published_versions() -> dict[str, str]:
    """:func:`published_versions` for the live installer page."""
    with urllib.request.urlopen(INDEX_URL, timeout=FETCH_TIMEOUT_SECONDS) as resp:
        return published_versions(resp.read().decode("utf-8", "replace"))
