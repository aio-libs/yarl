"""WHATWG mode keeps what the percent-encode set of a component does not have.

The WHATWG URL Standard percent-encodes a smaller set of characters than
RFC 3986 does: "[", "]" and "|" stay as written in the path, "[", "]", "^",
"|", "{", "}" and backtick in the query, and "#", "[", "]", "^", "|", "{" and
"}" in the fragment. WHATWG mode keeps them, and their escapes stay encoded.
RFC 3986 mode rejects them, so they are encoded wherever a WHATWG mode URL
moves into RFC 3986 mode.
"""

import pickle

import pytest

from yarl import URL

# Inputs with the expected href, checked against the WHATWG URL Standard.
PARSED = [
    ("http://h/a[b]|c", "http://h/a[b]|c"),
    # "^", "{", "}" and backtick are in the path percent-encode set.
    ("http://h/^{}`", "http://h/%5E%7B%7D%60"),
    ("foo://h/a[b]|c", "foo://h/a[b]|c"),
    ("http://h/?a[]=1&b=^|{}`", "http://h/?a[]=1&b=^|{}`"),
    ("http://h/#a#[]^|{}", "http://h/#a#[]^|{}"),
    # Backtick is in the fragment percent-encode set.
    ("http://h/#a`b", "http://h/#a%60b"),
    # Escapes of the characters kept as written stay encoded.
    (
        "http://h/%5B%5D%7C?%5B%5E%60#%23%5B%7B",
        "http://h/%5B%5D%7C?%5B%5E%60#%23%5B%7B",
    ),
    ("http://h/a[%5B]?b[%5B]#c[%5B]", "http://h/a[%5B]?b[%5B]#c[%5B]"),
    ("foo:a[b]|c?x[=1#y#", "foo:a[b]|c?x[=1#y#"),
    ("file:///C|a[b]", "file:///C|a[b]"),
]


@pytest.mark.parametrize(("url", "expected"), PARSED)
def test_parse(url: str, expected: str) -> None:
    assert str(URL(url)) == expected


@pytest.mark.parametrize(
    ("reference", "base", "expected"),
    [
        (
            "[61:24:74]:98",
            "http://example.org/foo/bar",
            "http://example.org/foo/[61:24:74]:98",
        ),
        (
            "http://foo/path;a??e#f#g",
            "http://example.org/foo/bar",
            "http://foo/path;a??e#f#g",
        ),
        (
            "http://`{}:`{}@h/`{}?`{}",
            "http://doesnotmatter/",
            "http://%60%7B%7D:%60%7B%7D@h/%60%7B%7D?`{}",
        ),
        ("a|b", "file://host/dir/file", "file://host/dir/a|b"),
        ("///[::1]/x", "http://example.org/", "http://[::1]/x"),
    ],
)
def test_join(reference: str, base: str, expected: str) -> None:
    assert str(URL(base).join(URL(reference))) == expected


@pytest.mark.parametrize("url", [url for url, _ in PARSED])
def test_round_trip(url: str) -> None:
    parsed = URL(url)
    assert URL(str(parsed)) == parsed
    assert URL(parsed.human_repr()) == parsed
    assert eval(repr(parsed)) == parsed
    assert pickle.loads(pickle.dumps(parsed)) == parsed


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://h/a%5Bb[", "http://h/a%5Bb["),
        ("http://h/a\\%5Cb%5B", "http://h/a/%5Cb%5B"),
        ("foo://h/a\\%5Cb%5B", "foo://h/a\\%5Cb%5B"),
        ("http://h/?a%5B[=%5D]&%7B{=", "http://h/?a%5B[=%5D]&%7B{="),
        ("http://h/#%23#%5B[%7D}", "http://h/#%23#%5B[%7D}"),
    ],
)
def test_human_repr_keeps_escapes(url: str, expected: str) -> None:
    parsed = URL(url)
    assert parsed.human_repr() == expected
    assert URL(parsed.human_repr()) == parsed


@pytest.mark.parametrize(
    "url", ["http://h/a%5bb%7c", "http://h/?a=%5e%7c%60", "http://h/#%23%5b%7d"]
)
def test_human_repr_keeps_lowercase_escapes(url: str) -> None:
    # encoded=True keeps the case of an escape; decoding it would give a
    # character that WHATWG mode keeps as written.
    parsed = URL(url, encoded=True)
    assert parsed.human_repr() == url
    assert URL(parsed.human_repr(), encoded=True) == parsed


def test_human_repr_query_pairs() -> None:
    # The pairs are split and decoded as for URL.query: "+" is a space and
    # "%2B" stays encoded. A name without "=" and an empty pair are kept.
    url = URL("http://h/?a%5B&&k=%2B+&")
    assert url.human_repr() == "http://h/?a%5B&&k=%2B &"
    assert URL(url.human_repr()) == url


@pytest.mark.parametrize(
    "query", ["?a%5B", "?a%5B&&b", "?&a=%5B&", "?=%5B", "?a=%5B=%3D;b", "?a;%5B=%3B"]
)
def test_human_repr_query_pairs_as_written(query: str) -> None:
    url = URL(f"http://h/{query}")
    assert url.human_repr() == f"http://h/{query}"
    assert URL(url.human_repr()) == url


def test_human_repr_decodes_other_escapes() -> None:
    url = URL("http://h/%41[%5B?%41=%5B#%41%5B")
    assert url.human_repr() == "http://h/A[%5B?A=%5B#A%5B"


def test_query_builders() -> None:
    url = URL("http://h/")
    assert str(url.with_query("a[]=^|{}`")) == "http://h/?a[]=^|{}`"
    assert str(url.with_query({"a[]": "{}"})) == "http://h/?a[]={}"
    assert str(url.with_query([("a[]", "`")])) == "http://h/?a[]=`"
    assert str(url.extend_query({"a[]": "1"})) == "http://h/?a[]=1"
    assert str(url.update_query({"a[]": "|"})) == "http://h/?a[]=|"
    assert str(URL.build(scheme="http", host="h", query={"a[]": "^"})) == (
        "http://h/?a[]=^"
    )
    # "#" stays encoded in the query.
    assert str(url.with_query({"a#": "1"})) == "http://h/?a%23=1"


def test_fragment_builders() -> None:
    url = URL("http://h/")
    assert str(url.with_fragment("a#[]^|{}`")) == "http://h/#a#[]^|{}%60"
    assert str(URL.build(scheme="http", host="h", fragment="a#[")) == "http://h/#a#["


def test_path_builders_encode() -> None:
    url = URL("http://h/")
    assert str(url / "a[b]|") == "http://h/a%5Bb%5D%7C"
    assert str(url.with_path("/a[b]|")) == "http://h/a%5Bb%5D%7C"
    assert str(URL.build(scheme="http", host="h", path="/a[")) == "http://h/a%5B"


def test_rfc_mode_builders_encode() -> None:
    url = URL("http://h/", mode="rfc")
    assert str(url.with_query({"a[]": "^|{}`"})) == "http://h/?a%5B%5D=%5E%7C%7B%7D%60"
    assert str(url.with_fragment("a#[")) == "http://h/#a%23%5B"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "http://h/a[b]|?q[]^|{}`\\#f#[]^|{}\\",
            "http://h/a%5Bb%5D%7C?q%5B%5D%5E%7C%7B%7D%60%5C#f%23%5B%5D%5E%7C%7B%7D%5C",
        ),
        ("foo://h/a\\b[", "foo://h/a%5Cb%5B"),
        ("foo:a[b", "foo:a%5Bb"),
        ("a[b?c|#d#", "a%5Bb?c%7C#d%23"),
        ("http://h/a%5B", "http://h/a%5B"),
    ],
)
def test_to_rfc_mode(url: str, expected: str) -> None:
    rfc = URL(URL(url), mode="rfc")
    assert str(rfc) == expected
    assert URL(str(rfc), mode="rfc") == rfc


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        ("y[|]?q[^]#f#[", "http://h/x/y%5B%7C%5D?q%5B%5E%5D#f%23%5B"),
        ("y?q\\", "http://h/x/y?q%5C"),
        ("//g/[x]", "http://g/%5Bx%5D"),
        ("y", "http://h/x/y"),
        # A drive letter saved as written for a file base, see join().
        ("C|/x", "http://h/x/C%7C/x"),
        ("foo://g/[x]", "foo://g/%5Bx%5D"),
    ],
)
def test_join_rfc_base(reference: str, expected: str) -> None:
    joined = URL("http://h/x/z", mode="rfc").join(URL(reference))
    assert str(joined) == expected
    assert URL(str(joined), mode="rfc") == joined


def test_join_rfc_base_pipe_drive_authority() -> None:
    with pytest.raises(ValueError, match="drive letter"):
        URL("http://h/x", mode="rfc").join(URL("//C|/x"))


@pytest.mark.parametrize("url", ["http://h/a[b]|c", "foo://h/a[b]|?q[]^|{}`#f#[]"])
@pytest.mark.parametrize("scheme", ["http", "foo", "wss"])
def test_with_scheme(url: str, scheme: str) -> None:
    moved = URL(url).with_scheme(scheme)
    assert "[" in str(moved)
    assert URL(str(moved)) == moved


def test_with_scheme_empty() -> None:
    moved = URL("foo://h/a[b]?q[#f#").with_scheme("")
    assert str(moved) == "//h/a[b]?q[#f#"
    assert URL(str(moved)) == moved


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://h/a[b", r"'\[' in the path"),
        ("http://h/?a|", r"'\|' in the query"),
        ("http://h/#a#", "'#' in the fragment"),
    ],
)
def test_rfc_mode_rejects(url: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        URL(url, mode="rfc")
