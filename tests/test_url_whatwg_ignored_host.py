"""WHATWG mode drops the code points UTS #46 ignores from a domain.

The WHATWG URL Standard runs domain to ASCII, which maps the code points
with the UTS #46 "ignored" status to nothing. RFC 3986 mode rejects them.
"""

import pytest

from yarl import URL


@pytest.mark.parametrize(
    ("url", "base", "expected"),
    [
        ("file://a\xadb/p", None, "file://ab/p"),
        ("https://a\xadb/", None, "https://ab/"),
        (
            "http://GOO\u200b\u2060\ufeffgoo.com",
            "http://other.com/",
            "http://googoo.com",
        ),
        ("http://look\u180eout.net/", None, "http://lookout.net/"),
        ("http://look\u034fout.net/", None, "http://lookout.net/"),
        # The soft hyphen goes before NFC, which then makes U+2260.
        ("http://=\xad\u0338/", None, "http://xn--1ch/"),
        # A host that is an IPv4 address once dropped.
        ("http://1.2.3.4\xad/", None, "http://1.2.3.4/"),
        ("http://u:p@A\xadB:8080/", None, "http://u:p@ab:8080/"),
    ],
)
def test_parse(url: str, base: str | None, expected: str) -> None:
    parsed = URL(url) if base is None else URL(base).join(URL(url))
    assert str(parsed) == expected
    with pytest.raises(ValueError):
        URL(url, mode="rfc")


@pytest.mark.parametrize(
    "host",
    [
        # Nothing left.
        "\xad",
        "\u200b\ufeff",
        # Default-ignorable code points that UTS #46 does not ignore: the
        # zero width joiner is a deviation, the others are disallowed.
        "e\u200dvil.com",
        "e\u200evil.com",
        "e\u1806vil.com",
        "e\U000e0001vil.com",
        "a\xadb\u200ec",
    ],
)
def test_rejected(host: str) -> None:
    with pytest.raises(ValueError, match="cannot contain"):
        URL(f"https://{host}/")
    with pytest.raises(ValueError, match="cannot contain"):
        URL.build(scheme="https", host=host)


def test_ipv6_rejected() -> None:
    # WHATWG parses an IPv6 address as written, without domain to ASCII.
    with pytest.raises(ValueError, match="cannot contain"):
        URL("http://[::\xad1]/")
    with pytest.raises(ValueError, match="cannot contain"):
        URL.build(scheme="http", host="::\xad1")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.%\xad31/",
        "http://a%\xad41b/",
        "http://1.2.3.4%\xad31/",
        # A relative reference, which WHATWG rejects against any base.
        "//a%\xad41b/p",
    ],
)
def test_no_escape_made(url: str) -> None:
    # WHATWG percent-decodes before it drops the soft hyphen, so the "%"
    # left in front of the digits does not start an escape.
    with pytest.raises(ValueError, match="once percent-decoded"):
        URL(url)


def test_mixed_escape() -> None:
    assert str(URL("http://a%41\xadb/")) == "http://aab/"


def test_build_authority_decoded_before_check() -> None:
    # "<" combines with the decoded U+0338 into U+226E once the soft hyphen
    # is dropped, as it does without the soft hyphen.
    url = URL.build(scheme="http", authority="<\xad%CC%B8", path="/p")
    assert str(url) == "http://xn--gdh/p"


def test_forbidden_left_in_authority() -> None:
    # URL.build(authority=...) does not validate the host otherwise.
    with pytest.raises(ValueError, match="cannot contain '/'"):
        URL.build(scheme="http", authority="a\xad/b", path="/p")


def test_rejected_reports_not_ignored() -> None:
    with pytest.raises(ValueError, match=r"cannot contain '\\u200e' \(at position 3\)"):
        URL("https://a\xadb\u200ec/")


@pytest.mark.parametrize("url", ["https://%C2%AD/", "https://a%E2%80%8Db/"])
def test_percent_encoded_rejected(url: str) -> None:
    with pytest.raises(ValueError, match="once percent-decoded"):
        URL(url)
    assert URL(url, mode="rfc").raw_host == url[8:-1].lower()


@pytest.mark.parametrize(
    ("url", "expected"),
    [("https://a%C2%ADb/", "https://ab/"), ("file://a%C2%ADb/p", "file://ab/p")],
)
def test_percent_encoded(url: str, expected: str) -> None:
    assert str(URL(url)) == expected
    rfc_url = URL(url, mode="rfc")
    assert rfc_url.raw_host == "a%c2%adb"
    assert str(URL(rfc_url, mode="whatwg")) == expected


def test_rfc_mode_error() -> None:
    with pytest.raises(ValueError, match=r"cannot contain '\\xad' \(at position 1\)"):
        URL("https://a\xadb/", mode="rfc")


def test_non_special_opaque_host() -> None:
    # An opaque host does not go through domain to ASCII.
    assert str(URL("sc://a\xadb/")) == "sc://a%C2%ADb/"
    assert str(URL("sc://x/").with_host("a\xadb")) == "sc://a%C2%ADb/"
    assert str(URL.build(scheme="sc", host="a\xadb")) == "sc://a%C2%ADb"


def test_build() -> None:
    assert URL.build(scheme="http", host="e\u200bvil.com").raw_host == "evil.com"
    url = URL.build(scheme="http", authority="u@a\xadb:81")
    assert str(url) == "http://u@ab:81"
    with pytest.raises(ValueError, match="cannot contain"):
        URL.build(scheme="http", host="a\xadb", mode="rfc")
    with pytest.raises(ValueError, match="cannot contain"):
        URL.build(scheme="http", authority="u@a\xadb:81", mode="rfc")


def test_with_host() -> None:
    assert str(URL("http://x/p").with_host("a\xadb")) == "http://ab/p"
    with pytest.raises(ValueError, match="cannot contain"):
        URL("http://x/p", mode="rfc").with_host("a\xadb")


def test_with_scheme() -> None:
    assert str(URL("sc://a\xadb/p").with_scheme("http")) == "http://ab/p"


def test_join() -> None:
    url = URL("http://example.com/").join(URL("//a\xadb/p"))
    assert str(url) == "http://ab/p"
