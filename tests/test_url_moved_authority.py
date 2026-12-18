"""A URL moved under another scheme or mode keeps an authority both accept."""

from collections.abc import Callable

import pytest

from yarl import URL


@pytest.mark.parametrize("char", '"`{}')
@pytest.mark.parametrize(
    "move",
    [
        lambda url: URL(url, mode="rfc"),
        lambda url: URL("sc://b/x", mode="rfc").join(url),
    ],
    ids=["mode", "join"],
)
def test_whatwg_only_host_char_rejected_in_rfc_mode(
    char: str, move: Callable[[URL], URL]
) -> None:
    # As URL(f"http://a{char}b/", mode="rfc") does, see _rfc_host_error().
    url = URL(f"http://a{char}b/")
    with pytest.raises(ValueError, match="cannot contain"):
        move(url)


@pytest.mark.parametrize("host", ["a%b", "%", "%zz"])
@pytest.mark.parametrize(
    "move",
    [
        lambda url: URL(url, mode="rfc"),
        lambda url: url.with_scheme(""),
    ],
    ids=["mode", "with_scheme"],
)
def test_opaque_host_checked_as_a_domain(host: str, move: Callable[[URL], URL]) -> None:
    # RFC 3986 mode and a relative URL encode the host as a domain, as
    # URL(f"sc://{host}/", mode="rfc") and URL(f"//{host}/") do.
    url = URL(f"sc://{host}/")
    with pytest.raises(ValueError, match="cannot contain"):
        move(url)


def test_opaque_host_kept_under_another_opaque_scheme() -> None:
    assert str(URL("sc://A{b/p").with_scheme("urn")) == "urn://A{b/p"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://a%b@h/p", "http://a%25b@h/p"),
        ("http://a%b:c%d@h/p", "http://a%25b:c%25d@h/p"),
        ("http://:c%@h/p", "http://:c%25@h/p"),
        ("sc://a%41b@h/p", "sc://aAb@h/p"),
    ],
)
def test_userinfo_requoted_in_rfc_mode(url: str, expected: str) -> None:
    # As URL(url, mode="rfc") does, see _whatwg_requote_userinfo().
    moved = URL(URL(url), mode="rfc")
    assert str(moved) == expected
    assert URL(expected, mode="rfc") == moved


@pytest.mark.parametrize(
    ("move", "match"),
    [
        (lambda url: URL(url, mode="whatwg"), "host is required with userinfo"),
        (lambda url: url.with_scheme("ws"), "host is required for absolute urls"),
    ],
    ids=["mode", "with_scheme"],
)
def test_authority_without_a_host_rejected(
    move: Callable[[URL], URL], match: str
) -> None:
    # Only RFC 3986 mode keeps "file://u@/p", and only under a scheme that
    # needs no host, see _check_missing_host().
    url = URL("file://u@/p", mode="rfc")
    with pytest.raises(ValueError, match=match):
        move(url)


def test_authority_without_a_host_kept_in_rfc_mode() -> None:
    assert str(URL("file://u@/p", mode="rfc").with_scheme("urn")) == "urn://u@/p"
