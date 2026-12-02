"""A "\\" outside the path of a special URL.

The WHATWG URL Standard reads "\\" as "/" only in the authority and the path
of a special URL. It is not in the path, opaque path, query or fragment
percent-encode sets, so it stays as written everywhere else. RFC 3986 does
not allow it, so RFC mode rejects it.
"""

import pickle
from typing import Literal

import pytest

from yarl import URL


@pytest.mark.parametrize(
    ("url", "expected", "raw_path", "query_string", "fragment"),
    [
        ("non-special:\\\\opaque", "non-special:\\\\opaque", "\\\\opaque", "", ""),
        (
            "non-special:\\\\opaque/path",
            "non-special:\\\\opaque/path",
            "\\\\opaque/path",
            "",
            "",
        ),
        (
            "non-special:\\\\opaque\\path",
            "non-special:\\\\opaque\\path",
            "\\\\opaque\\path",
            "",
            "",
        ),
        ("non-special:\\/opaque", "non-special:\\/opaque", "\\/opaque", "", ""),
        ("non-special:/\\path", "non-special:/\\path", "/\\path", "", ""),
        (
            "non-special://host/a\\b",
            "non-special://host/a\\b",
            "/a\\b",
            "",
            "",
        ),
        ("sc:\\../", "sc:\\../", "\\../", "", ""),
        ("foo://h/a?b\\c#d\\e", "foo://h/a?b\\c#d\\e", "/a", "b\\c", "d\\e"),
        ("http://h/a?b\\c#d\\e", "http://h/a?b\\c#d\\e", "/a", "b\\c", "d\\e"),
        ("wss://h/a?b\\c#d\\e", "wss://h/a?b\\c#d\\e", "/a", "b\\c", "d\\e"),
        # An encoded "\\" stays encoded.
        ("foo://h/a%5cb\\c", "foo://h/a%5Cb\\c", "/a%5Cb\\c", "", ""),
    ],
)
def test_parse(
    url: str, expected: str, raw_path: str, query_string: str, fragment: str
) -> None:
    parsed = URL(url)
    assert str(parsed) == expected
    assert parsed.raw_path == raw_path
    assert parsed.path == raw_path.replace("%5C", "\\")
    assert parsed.raw_query_string == parsed.query_string == query_string
    assert parsed.raw_fragment == parsed.fragment == fragment
    assert URL(str(parsed)) == parsed
    assert pickle.loads(pickle.dumps(parsed)) == parsed


@pytest.mark.parametrize(
    ("reference", "base", "expected"),
    [
        ("\\a", "foo://foo/a", "foo://foo/\\a"),
        ("\\/a", "foo://foo/a", "foo://foo/\\/a"),
        ("\\\\a", "foo://foo/a", "foo://foo/\\\\a"),
        ("#\\", "http://example.org/foo/bar", "http://example.org/foo/bar#\\"),
        ("?a\\b", "http://h/x", "http://h/x?a\\b"),
        ("a\\b", "foo://h/x/", "foo://h/x/a\\b"),
        # A special base reads it as "/".
        ("\\a", "http://h/x", "http://h/a"),
        ("a\\b", "http://h/x/", "http://h/x/a/b"),
    ],
)
def test_join(reference: str, base: str, expected: str) -> None:
    joined = URL(base).join(URL(reference))
    assert str(joined) == expected
    assert URL(str(joined)) == joined
    assert str(URL(base).join(pickle.loads(pickle.dumps(URL(reference))))) == expected


@pytest.mark.parametrize(
    "url",
    [
        "non-special:\\\\opaque",
        "non-special://host/a\\b",
        "sc:\\../",
        "\\a",
        "#\\",
        "foo://h/a?b\\c",
        "http://h/a#d\\e",
    ],
)
def test_rfc_mode_rejects(url: str) -> None:
    with pytest.raises(ValueError, match="RFC 3986 does not allow"):
        URL(url, mode="rfc")


@pytest.mark.parametrize(
    ("scheme", "expected"),
    [
        # A special path reads "\\" as "/", so it is encoded there.
        ("http", "http://h/a%5Cb?c\\#d\\"),
        ("file", "file://h/a%5Cb?c\\#d\\"),
        ("bar", "bar://h/a\\b?c\\#d\\"),
        # A network-path reference reads it as "/" too.
        ("", "//h/a%5Cb?c\\#d\\"),
    ],
)
def test_with_scheme(scheme: str, expected: str) -> None:
    url = URL("foo://h/a\\b?c\\#d\\").with_scheme(scheme)
    assert str(url) == expected
    assert url.path == "/a\\b"
    assert URL(str(url)) == url


def test_builders_whatwg() -> None:
    url = URL("http://h/")
    assert str(url.with_query({"a\\": "\\"})) == "http://h/?a\\=\\"
    assert str(url.with_query("a=\\")) == "http://h/?a=\\"
    assert str(url.extend_query(a="\\")) == "http://h/?a=\\"
    assert str(URL("http://h/?a=%5C").extend_query(b="\\")) == "http://h/?a=%5C&b=\\"
    assert str(url.update_query(a="\\")) == "http://h/?a=\\"
    assert str(url.with_fragment("\\")) == "http://h/#\\"
    built = URL.build(scheme="foo", host="h", path="/a\\b", query={"c": "\\"})
    assert str(built) == "foo://h/a%5Cb?c=\\"
    built = URL.build(scheme="http", host="h", query_string="c\\", fragment="d\\")
    assert str(built) == "http://h/?c\\#d\\"
    # A "%5C" written by the caller is a decoded value, not an escape.
    assert str(url.with_query(a="%5C")) == "http://h/?a=%255C"
    assert str(url.with_fragment("%5C")) == "http://h/#%255C"


def test_builders_rfc() -> None:
    url = URL("http://h/", mode="rfc")
    assert str(url.with_query(a="\\")) == "http://h/?a=%5C"
    assert str(url.extend_query(a="\\")) == "http://h/?a=%5C"
    assert str(url.update_query(a="\\")) == "http://h/?a=%5C"
    assert str(url.with_fragment("\\")) == "http://h/#%5C"
    built = URL.build(
        scheme="http", host="h", query_string="c\\", fragment="d\\", mode="rfc"
    )
    assert str(built) == "http://h/?c%5C#d%5C"


def test_human_repr_round_trip() -> None:
    url = URL.build(scheme="foo", host="h", path="/a\\b", query={"c": "\\"})
    url = url.with_fragment("\\")
    assert url.human_repr() == "foo://h/a%5Cb?c=\\#\\"
    assert URL(url.human_repr()) == url


@pytest.mark.parametrize(
    ("base", "mode", "reference", "expected", "path"),
    [
        # A builder drops what join() reads instead of the parsed path.
        ("http://h/", "whatwg", URL("a\\b") / "c", "http://h/a%5Cb/c", "/a\\b/c"),
        (
            "http://h/",
            "whatwg",
            URL("a\\b").with_suffix(".x"),
            "http://h/a%5Cb.x",
            "/a\\b.x",
        ),
        (
            "http://h/",
            "whatwg",
            URL("foo://h/a\\b/c").relative(),
            "http://h/a%5Cb/c",
            "/a\\b/c",
        ),
        ("//h/", "whatwg", URL("a\\b") / "c", "//h/a%5Cb/c", "/a\\b/c"),
        ("foo://h/", "whatwg", URL("a\\b") / "c", "foo://h/a\\b/c", "/a\\b/c"),
        # RFC 3986 mode has no "\\".
        ("http://h/x/", "rfc", URL("a\\b"), "http://h/x/a%5Cb", "/x/a\\b"),
        ("foo://h/x/", "rfc", URL("a\\b"), "foo://h/x/a%5Cb", "/x/a\\b"),
        ("http://h/", "rfc", URL("foo://h/a\\b"), "foo://h/a%5Cb", "/a\\b"),
    ],
)
def test_join_encodes_where_read_as_slash(
    base: str,
    mode: Literal["rfc", "whatwg"],
    reference: URL,
    expected: str,
    path: str,
) -> None:
    joined = URL(base, mode=mode).join(reference)
    assert str(joined) == expected
    assert joined.path == path
    assert URL(str(joined), mode=mode) == joined


def test_mode_change_to_rfc() -> None:
    url = URL(URL("foo://h/a\\b"), mode="rfc")
    assert str(url) == "foo://h/a%5Cb"
    assert URL(str(url), mode="rfc") == url


@pytest.mark.parametrize(
    "url",
    [
        "foo://h/a\\b",
        "foo://h/a%5Cb",
        "foo://h/a%5Cb\\c%255C",
        "\\a",
        "a%5Cb",
        "http://h/a%5Cb",
        "http://h/?a=%5C",
        "http://h/?a=\\",
        "http://h/#%5C",
        "http://h/#\\%5C",
    ],
)
def test_human_repr_keeps_spelling(url: str) -> None:
    assert URL(url).human_repr() == url
    assert URL(URL(url).human_repr()) == URL(url)


def test_human_repr_encoded_special_path() -> None:
    url = URL("http://h/a\\b", encoded=True)
    assert url.human_repr() == "http://h/a%5Cb"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (URL("http://h/#\\"), "URL('http://h/#\\\\')"),
        (URL("foo://h/a\\nb"), "URL('foo://h/a\\\\nb')"),
        (URL(URL("foo://h/a\\b"), mode="rfc"), "URL('foo://h/a%5Cb', mode='rfc')"),
    ],
)
def test_repr(url: URL, expected: str) -> None:
    assert repr(url) == expected
    assert eval(repr(url)) == url  # noqa: S307


@pytest.mark.parametrize(
    ("base", "reference", "expected"),
    [
        # A non-special network-path reference keeps it.
        ("sftp://h/x", URL("sftp://g/a\\b"), "sftp://g/a\\b"),
        ("sftp://h/x?", URL("sftp://g/a\\b"), "sftp://g/a\\b"),
        # A special one reads it as "/".
        ("http://h/", URL("//g/a\\b", encoded=True), "http://g/a%5Cb"),
        ("http://h/?", URL("//g/a\\b", encoded=True), "http://g/a%5Cb"),
        # A base with an empty query joins in _join_with_empty().
        ("http://h/x/?", URL("a\\b") / "c", "http://h/x/a%5Cb/c"),
        ("foo://h/x/?", URL("a\\b") / "c", "foo://h/x/a\\b/c"),
    ],
)
def test_join_network_path_and_empty_query(
    base: str, reference: URL, expected: str
) -> None:
    joined = URL(base).join(reference)
    assert str(joined) == expected
    assert URL(str(joined)) == joined
