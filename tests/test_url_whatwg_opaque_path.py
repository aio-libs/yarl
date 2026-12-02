"""WHATWG mode keeps " " and others as written in an opaque path.

A URL whose scheme is not special, which has no authority and whose path does
not start with "/", such as "sc:a b", has an opaque path in the WHATWG URL
Standard. It is encoded with the C0 control percent-encode set, which keeps
" ", '"', "<", ">", "^", "{", "}" and backtick as written, as well as what the
path percent-encode set keeps. A space right before "?" or "#" is written as
"%20", and stays so when the query or the fragment is removed. RFC 3986 mode
rejects these characters, so they are encoded wherever a WHATWG mode URL
moves into RFC 3986 mode or its path stops being opaque.
"""

import pickle

import pytest

from yarl import URL

# Inputs with the expected href, checked against the WHATWG URL Standard and
# the web-platform-tests URL data.
PARSED = [
    ("lolscheme:x x#x x", "lolscheme:x x#x%20x"),
    ("non-special:opaque  ?hi", "non-special:opaque %20?hi"),
    ("non-special:opaque  #hi", "non-special:opaque %20#hi"),
    ("non-special:opaque  x?hi", "non-special:opaque  x?hi"),
    ("non-special:opaque  x#hi", "non-special:opaque  x#hi"),
    ("non-special:opaque \t\t  \t#hi", "non-special:opaque  %20#hi"),
    ("non-special:opaque \t\t  #hi", "non-special:opaque  %20#hi"),
    ("non-special:opaque\t\t  \r #hi", "non-special:opaque  %20#hi"),
    ("a:\t foo.com", "a: foo.com"),
    (
        "non-special:cannot-be-a-base-url-!\"$%&'()*+,-.;<=>@[\\]^_`{|}~@/",
        "non-special:cannot-be-a-base-url-!\"$%&'()*+,-.;<=>@[\\]^_`{|}~@/",
    ),
    ("sc:a  ?", "sc:a %20?"),
    ("sc:a  #", "sc:a %20#"),
    # Escapes of the characters kept as written stay encoded.
    ("sc:a%20b%22%3C%3E%5E%60%7B%7D", "sc:a%20b%22%3C%3E%5E%60%7B%7D"),
    # The fragment uses its own percent-encode set.
    ("sc:a b#e f", "sc:a b#e%20f"),
    # A path that starts with "/" or follows an authority is not opaque.
    ("sc:/a b", "sc:/a%20b"),
    ("sc://h/a b", "sc://h/a%20b"),
    ("sc:///a b", "sc:///a%20b"),
    # Neither is the path of a special URL or a relative reference.
    ("http://h/a b", "http://h/a%20b"),
    ("a b", "a%20b"),
]


@pytest.mark.parametrize(("url", "expected"), PARSED)
def test_parse(url: str, expected: str) -> None:
    assert str(URL(url)) == expected


@pytest.mark.parametrize(("url", "expected"), PARSED)
def test_round_trip(url: str, expected: str) -> None:
    parsed = URL(url)
    assert URL(expected) == parsed
    assert hash(URL(expected)) == hash(parsed)
    assert pickle.loads(pickle.dumps(parsed)) == parsed


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("lolscheme:x x#x x", "' ' in the path"),
        ("non-special:opaque  ?hi", "' ' in the path"),
        ("non-special:opaque  x#hi", "' ' in the path"),
        ("non-special:opaque \t\t  #hi", "' ' in the path"),
        ("a: foo.com", "' ' in the path"),
        ('sc:a"b', "'\"' in the path"),
        ("sc:a<b", "'<' in the path"),
        ("sc:a`b", "'`' in the path"),
    ],
)
def test_rfc_mode_rejects(url: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        URL(url, mode="rfc")


def test_join_reference_with_another_scheme() -> None:
    joined = URL("http://example.org/foo/bar").join(URL("a:\t foo.com"))
    assert str(joined) == "a: foo.com"


def test_rfc_mode_join_reference_with_another_scheme() -> None:
    with pytest.raises(ValueError, match=r"'\\t' in the path"):
        URL("http://example.org/foo/bar", mode="rfc").join(
            URL("a:\t foo.com", mode="rfc")
        )


def test_repr() -> None:
    url = URL('sc:a b"<>^`{}')
    assert repr(url) == "URL('sc:a b\"<>^`{}')"
    assert eval(repr(url)) == url


def test_accessors() -> None:
    url = URL("non-special:opaque  ?hi")
    assert url.raw_path == "opaque %20"
    assert url.path == "opaque  "
    assert url.raw_query_string == "hi"
    url = URL("lolscheme:x x#x x")
    assert url.raw_path == "x x"
    assert url.path == "x x"
    assert url.raw_fragment == "x%20x"
    assert url.fragment == "x x"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("non-special:opaque  ?hi", "non-special:opaque %20"),
        ("non-special:opaque  #hi", "non-special:opaque %20"),
        ("non-special:opaque  x?hi", "non-special:opaque  x"),
        ("sc:a  ?q#f", "sc:a %20"),
    ],
)
def test_remove_query_and_fragment(url: str, expected: str) -> None:
    # The URL Standard keeps the path as it is when the query or the
    # fragment is removed.
    removed = URL(url).with_query(None).with_fragment(None)
    assert str(removed) == expected
    assert URL(str(removed)) == removed


def test_add_query_and_fragment() -> None:
    url = URL("non-special:opaque  x?hi").with_query(None)
    assert str(url.with_query("q")) == "non-special:opaque  x?q"
    assert str(url.with_fragment("f")) == "non-special:opaque  x#f"
    assert str(URL("sc:a  #f").with_fragment("g h")) == "sc:a %20#g%20h"
    assert str(URL("sc:a b").with_query("c d")) == "sc:a b?c+d"


def test_human_repr() -> None:
    url = URL("non-special:opaque  ?a=b#f")
    assert url.human_repr() == "non-special:opaque %20?a=b#f"
    assert URL(url.human_repr()) == url
    url = URL("sc:a%20b%22 c")
    assert url.human_repr() == "sc:a%20b%22 c"
    assert URL(url.human_repr()) == url


def test_escapes_differ() -> None:
    # The URL Standard does not decode escapes, so these are two URLs.
    assert URL("sc:a b") != URL("sc:a%20b")


def test_builders_encode() -> None:
    assert str(URL.build(scheme="sc", path="a b")) == "sc:a%20b"
    assert str(URL.build(scheme="sc", path="a b", encoded=True)) == "sc:a b"
    assert str(URL("sc:x").with_name("a b")) == "sc:a%20b"


def test_encoded_keeps_as_written() -> None:
    url = URL("sc:a  ?q", encoded=True)
    assert url.raw_path == "a  "
    assert str(url) == "sc:a  ?q"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("lolscheme:x x#x x", "lolscheme:x%20x#x%20x"),
        ("non-special:opaque  ?hi", "non-special:opaque%20%20?hi"),
        ('sc:a"<>^`{}|[]\\b', "sc:a%22%3C%3E%5E%60%7B%7D%7C%5B%5D%5Cb"),
        # Only an opaque path keeps " " as written.
        ("sc:/a[b]", "sc:/a%5Bb%5D"),
    ],
)
def test_to_rfc_mode(url: str, expected: str) -> None:
    moved = URL(URL(url), mode="rfc")
    assert str(moved) == expected
    assert URL(str(moved), mode="rfc") == moved


def test_join_rfc_base() -> None:
    joined = URL("http://h/", mode="rfc").join(URL('sc:a b"c'))
    assert str(joined) == "sc:a%20b%22c"
    assert joined.mode == "rfc"


def test_join_rfc_base_same_scheme() -> None:
    joined = URL("svn://h/x", mode="rfc").join(URL("svn:a b"))
    assert str(joined) == "svn:a%20b"


def test_join_merges_opaque_reference() -> None:
    # A reference with the scheme of the base is merged in WHATWG mode for
    # the schemes urllib marks as relative, and its path is no longer
    # opaque.
    joined = URL("svn://h/x").join(URL("svn:a b"))
    assert str(joined) == "svn://h/a%20b"
    assert str(URL("svn://h/x").join(URL("svn:a"))) == "svn://h/a"


def test_join_fragment_into_opaque_base() -> None:
    joined = URL("sc:a  ?q").join(URL("#f"))
    assert str(joined) == "sc:a %20?q#f"


@pytest.mark.parametrize(
    ("scheme", "expected"),
    [
        ("other", "other:a b%20?q"),
        ("file", "file:///a%20b%20?q"),
        ("", "a%20b%20?q"),
    ],
)
def test_with_scheme(scheme: str, expected: str) -> None:
    moved = URL("sc:a b ?q").with_scheme(scheme)
    assert str(moved) == expected
    assert str(URL(str(moved))) == expected


def test_with_scheme_relative_reference() -> None:
    assert str(URL("a b").with_scheme("sc")) == "sc:a%20b"


def test_from_rfc_mode() -> None:
    moved = URL(URL("sc:a%20b", mode="rfc"), mode="whatwg")
    assert str(moved) == "sc:a%20b"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (URL("sc:a /b").parent, "sc:a%20"),
        (URL("sc:a /b?q#f").parent, "sc:a%20"),
        (URL("sc:a b/c").parent, "sc:a b"),
        (URL("sc:a .txt").with_suffix(""), "sc:a%20"),
        (URL("sc:a .txt").with_suffix(".x"), "sc:a .x"),
        (URL("sc:a .txt").with_suffix("", keep_query=True), "sc:a%20"),
    ],
)
def test_shortened_path_keeps_trailing_space(url: URL, expected: str) -> None:
    # A path that ends with a space would lose it when parsed again.
    assert str(url) == expected
    assert URL(str(url)) == url


@pytest.mark.parametrize(
    ("base", "reference", "expected"),
    [
        ("svn:.//a b/x", "svn:d", "svn:/a%20b/d"),
        ("svn:.//a b/x?q", "svn:d?", "svn:/a%20b/d?"),
        ("svn:x y/z", "svn:d", "svn:x y/d"),
    ],
)
def test_join_merged_base_path(base: str, reference: str, expected: str) -> None:
    joined = URL(base).join(URL(reference))
    assert str(joined) == expected
    assert URL(str(joined)) == joined


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("sc:\ud800", "sc:"),
        ("sc:\ud800/a b", "sc:/a%20b"),
        ("sc:a \ud800?q", "sc:a%20?q"),
    ],
)
def test_lone_surrogate(url: str, expected: str) -> None:
    # The quoter drops a lone surrogate after the path was found opaque.
    parsed = URL(url)
    assert str(parsed) == expected
    assert URL(str(parsed)) == parsed
