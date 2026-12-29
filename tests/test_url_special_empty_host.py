"""An empty host is rejected for the special schemes that need one.

The WHATWG host parser fails on an empty host for every special scheme but
file, and RFC 9110 section 4.2.1 rejects an http URI with an empty host, so
"http://", "http:///" and "http://?q" are invalid in both modes. "http:" and
"http:?q" have no authority: they are references to a base, and are written
out without "//".
"""

import pickle
from collections.abc import Callable
from typing import Literal
from urllib.parse import SplitResult

import pytest

from yarl import URL


@pytest.mark.parametrize(
    "url",
    [
        "http://",
        "http:///",
        "http:////",
        "http://?",
        "http://#",
        "http://?q",
        "http:///?q",
        "http://#f",
        "HTTP://?",
        "https://",
        "ws://",
        "wss://?q",
        "ftp://#f",
    ],
)
@pytest.mark.parametrize("mode", ["whatwg", "rfc"])
def test_rejected(url: str, mode: Literal["whatwg", "rfc"]) -> None:
    with pytest.raises(ValueError, match="host is required"):
        URL(url, mode=mode)


def test_path_after_empty_authority() -> None:
    # WHATWG mode skips the slashes and reads "p" as the host.
    assert str(URL("http:///p")) == "http://p"
    with pytest.raises(ValueError, match="host is required"):
        URL("http:///p", mode="rfc")


@pytest.mark.parametrize("url", ["file://", "sc://", "sc://?q"])
def test_other_schemes(url: str) -> None:
    # A file URL and a non-special URL may have an empty host.
    assert URL(url).raw_host is None


@pytest.mark.parametrize("url", ["http:", "http:/", "http:?q=1", "http:#f", "ws:?"])
def test_reference_without_authority(url: str) -> None:
    whatwg_url = URL(url)
    assert str(whatwg_url) == url
    assert whatwg_url.raw_host is None
    assert whatwg_url.raw_authority == ""
    assert whatwg_url.human_repr() == url
    assert URL(str(whatwg_url)) == whatwg_url
    assert pickle.loads(pickle.dumps(whatwg_url)) == whatwg_url
    rfc_url = URL(url, mode="rfc")
    assert str(rfc_url) == url
    assert whatwg_url == rfc_url
    assert hash(whatwg_url) == hash(rfc_url)


def test_reference_not_equal_with_root_path() -> None:
    assert URL("http:") != URL("http:/")


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (lambda: URL.build(scheme="http"), "http:"),
        (lambda: URL.build(scheme="https", query_string="q"), "https:?q"),
        (lambda: URL("http:").with_query("a=1"), "http:?a=1"),
        (lambda: URL("http:").with_fragment("f"), "http:#f"),
        (lambda: URL("http:?q").parent, "http:"),
    ],
)
def test_derived(make: Callable[[], URL], expected: str) -> None:
    assert str(make()) == expected


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        ("http:", "http://h/a?x"),
        ("http:?q", "http://h/a?q"),
        ("http:#f", "http://h/a?x#f"),
    ],
)
def test_join(reference: str, expected: str) -> None:
    # Against a base with the same scheme it is a relative reference.
    assert str(URL("http://h/a?x").join(URL(reference))) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [("http:", "http:"), ("sc://", "sc://"), ("file://", "file:///")],
)
def test_mode_change(url: str, expected: str) -> None:
    assert str(URL(URL(url, mode="rfc"))) == expected


@pytest.mark.parametrize("scheme", ["http", "https", "ws", "wss", "ftp", "HTTP"])
@pytest.mark.parametrize("path", ["a", "/a", "/evil.example/x", "a//b", "///", "//"])
@pytest.mark.parametrize("encoded", [False, True])
def test_build_path_without_host_rejected(
    scheme: str, path: str, encoded: bool
) -> None:
    # Written out such a URL is "http:/a", which the parser reads back with
    # "a" as the host, so URL.build() must not keep the path without one.
    with pytest.raises(ValueError, match="host is required"):
        URL.build(scheme=scheme, path=path, encoded=encoded)


@pytest.mark.parametrize("path", ["", "/"])
@pytest.mark.parametrize("encoded", [False, True])
def test_build_reference_path_kept(path: str, encoded: bool) -> None:
    # Only these two paths are written out without naming a host.
    url = URL.build(scheme="http", path=path, encoded=encoded)
    assert url.raw_host is None
    assert URL(str(url), encoded=encoded) == url


@pytest.mark.parametrize("scheme", ["sc", "file", ""])
@pytest.mark.parametrize("encoded", [False, True])
def test_build_path_without_host_kept(scheme: str, encoded: bool) -> None:
    # Only the special schemes that need a host read the path as one.
    url = URL.build(scheme=scheme, path="/a", encoded=encoded)
    assert url.raw_host is None
    assert URL(str(url), encoded=encoded) == url


def test_build_path_without_host_rfc_mode() -> None:
    # RFC 3986 keeps "http:a" as a URI with a rootless path.
    assert str(URL.build(scheme="http", path="a", mode="rfc")) == "http:a"


@pytest.mark.parametrize("url", ["http:", "http:/", "http:?q", "http:#f"])
@pytest.mark.parametrize(
    "edit",
    [
        lambda u: u.with_path("/a"),
        lambda u: u.with_path("a"),
        lambda u: u.with_path("/a", encoded=True),
        lambda u: u.joinpath("a"),
        lambda u: u.joinpath("a", encoded=True),
        lambda u: u / "a",
        lambda u: u.with_name("n"),
    ],
    ids=[
        "path",
        "path-rel",
        "path-encoded",
        "joinpath",
        "joinpath-encoded",
        "div",
        "name",
    ],
)
def test_path_edit_without_host_rejected(url: str, edit: Callable[[URL], URL]) -> None:
    # A path added to a reference without an authority would be read back as
    # the host, see test_build_path_without_host_rejected().
    with pytest.raises(ValueError, match="host is required"):
        edit(URL(url))


@pytest.mark.parametrize("url", ["sc:", "sc:a", "file:", "/p", "p"])
@pytest.mark.parametrize(
    "edit",
    [lambda u: u.with_path("/a"), lambda u: u.joinpath("a"), lambda u: u / "a"],
    ids=["path", "joinpath", "div"],
)
def test_path_edit_without_host_kept(url: str, edit: Callable[[URL], URL]) -> None:
    edited = edit(URL(url))
    assert URL(str(edited)) == edited


@pytest.mark.parametrize("url", ["http:a", "http:/a", "http:a//b"])
def test_mode_change_path_without_host_rejected(url: str) -> None:
    # The RFC 3986 mode URL has a rootless path, which WHATWG mode would
    # write out as the host.
    assert URL(url, mode="rfc").raw_host is None
    with pytest.raises(ValueError, match="host is required"):
        URL(URL(url, mode="rfc"))


@pytest.mark.parametrize("path", ["a", "/a", "a//b"])
def test_split_result_path_without_host_rejected(path: str) -> None:
    split = SplitResult("http", "", path, "", "")
    with pytest.raises(ValueError, match="host is required"):
        URL(split, encoded=True)


def test_split_result_path_without_host_kept() -> None:
    split = SplitResult("sc", "", "a", "", "")
    assert URL(split, encoded=True).raw_host is None


@pytest.mark.parametrize("base", ["http:", "http:/", "http:?q", "http:#f", "ftp:"])
@pytest.mark.parametrize(
    "reference",
    ["evil.example/x", "/evil.example/x", "a", "a?q", "a#f", "./a", "d/../a"],
)
def test_join_path_without_host_rejected(base: str, reference: str) -> None:
    # join() merges the path of the reference into a base that has no
    # authority, which would be written out as the host, see
    # test_build_path_without_host_rejected().
    with pytest.raises(ValueError, match="host is required"):
        URL(base).join(URL(reference))


@pytest.mark.parametrize("base", ["http:", "http:/", "http:?q"])
@pytest.mark.parametrize("reference", ["", "?a=1", "#f"])
def test_join_without_path_kept(base: str, reference: str) -> None:
    # A reference without a path leaves the base path alone.
    joined = URL(base).join(URL(reference))
    assert joined.raw_host is None
    assert URL(str(joined)) == joined


@pytest.mark.parametrize("base", ["sc:/p", "sc:/", "file:", "file:/p"])
def test_join_path_without_host_kept(base: str) -> None:
    joined = URL(base).join(URL("a"))
    assert URL(str(joined)) == joined


@pytest.mark.parametrize(
    "edit",
    [
        lambda u: u.joinpath("evil.example/x"),
        lambda u: u.joinpath("./evil.example/x"),
        lambda u: u / "d/../evil.example/x",
        lambda u: u.with_path("./evil.example/x"),
        lambda u: u.join(URL("evil.example/x")),
        lambda u: u.join(URL("./evil.example/x")),
    ],
    ids=["joinpath", "joinpath-dot", "div-dot", "path-dot", "join", "join-dot"],
)
def test_empty_authority_path_edit_rejected(edit: Callable[[URL], URL]) -> None:
    # "encoded=True" keeps "http://", whose path is written after the
    # slashes, where WHATWG mode reads the host, see
    # test_path_after_empty_authority().
    with pytest.raises(ValueError, match="host is required"):
        edit(URL("http://", encoded=True))


@pytest.mark.parametrize("url", ["sc://", "file://"])
@pytest.mark.parametrize(
    "edit",
    [lambda u: u.joinpath("./a"), lambda u: u / "d/../a", lambda u: u.with_path("./a")],
    ids=["joinpath-dot", "div-dot", "path-dot"],
)
def test_empty_authority_path_edit_kept(url: str, edit: Callable[[URL], URL]) -> None:
    edited = edit(URL(url, encoded=True))
    assert URL(str(edited)) == edited
