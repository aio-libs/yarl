import re
import warnings
from collections.abc import Callable, Mapping, Sequence
from enum import Enum, StrEnum
from functools import _CacheInfo, lru_cache
from importlib.util import find_spec
from ipaddress import ip_address
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    NoReturn,
    Self,
    TypedDict,
    TypeVar,
    cast,
    overload,
)
from urllib.parse import (
    SplitResult,
    quote,
    scheme_chars,
    unquote_to_bytes,
    uses_relative,
)

import idna
from multidict import MultiDict, MultiDictProxy, istr
from propcache.api import under_cached_property as cached_property

from ._parse import (
    EMPTY_AUTHORITY,
    EMPTY_FRAGMENT,
    EMPTY_QUERY,
    IP_FUTURE_RE,
    SPECIAL_SCHEMES,
    UNSAFE_URL_BYTES_TO_REMOVE,
    WHATWG_C0_CONTROL_OR_SPACE,
    ZONE_ID_RE,
    SplitURLType,
    _check_netloc,
    check_zone_id,
    has_dot_prefix,
    make_netloc,
    query_to_pairs,
    split_netloc,
    split_netloc_rfc,
    split_url,
    unsplit_result,
    unsplit_result_empty,
)
from ._path import (
    drive_letter,
    is_drive_letter,
    normalize_drive_letter,
    normalize_file_path,
    normalize_path,
    normalize_path_segments,
    remove_dot_segments,
    starts_with_drive_letter,
)
from ._query import (
    Query,
    QueryVariable,
    SimpleQuery,
    get_str_query,
    get_str_query_from_iterable,
    get_str_query_from_sequence_iterable,
    get_str_query_whatwg,
)
from ._quoters import (
    FRAGMENT_QUOTER,
    FRAGMENT_REQUOTER,
    PATH_QUOTER,
    PATH_REQUOTER,
    PATH_SAFE_UNQUOTER,
    QS_UNQUOTER,
    QUERY_PART_QUOTER,
    QUERY_QUOTER,
    QUERY_REQUOTER,
    QUOTER,
    REQUOTER,
    UNQUOTER,
    UNQUOTER_PLUS,
    WHATWG_FRAGMENT_CHARS,
    WHATWG_FRAGMENT_QUOTER,
    WHATWG_FRAGMENT_REQUOTER,
    WHATWG_OPAQUE_PATH_CHARS,
    WHATWG_OPAQUE_PATH_REQUOTER,
    WHATWG_PATH_CHARS,
    WHATWG_PATH_REQUOTER,
    WHATWG_QUERY_CHARS,
    WHATWG_QUERY_PART_QUOTER,
    WHATWG_QUERY_QUOTER,
    WHATWG_QUERY_REQUOTER,
    ZONE_ID_UNQUOTER,
    human_quote,
)

# Avoid Pydantic import if not used (increases yarl's import time by 3-7x).
HAS_PYDANTIC = find_spec("pydantic_core") is not None
if TYPE_CHECKING:
    from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler
    from pydantic.json_schema import JsonSchemaValue
    from pydantic_core import CoreSchema


DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21}
USES_RELATIVE = frozenset(uses_relative)
_SCHEME_CHARS = frozenset(scheme_chars)

# Special schemes https://url.spec.whatwg.org/#special-scheme
# are not allowed to have an empty host https://url.spec.whatwg.org/#url-representation
SCHEME_REQUIRES_HOST = frozenset(("http", "https", "ws", "wss", "ftp"))


# reg-name: unreserved / pct-encoded / sub-delims
# this pattern matches anything that is *not* in those classes. and is only used
# on lower-cased ASCII values.
NOT_REG_NAME = re.compile(
    r"""
        # any character not in the unreserved or sub-delims sets, plus %
        # (validated with the additional check for pct-encoded sequences below)
        [^a-z0-9\-._~!$&'()*+,;=%]
    |
        # % only allowed if it is part of a pct-encoded
        # sequence of 2 hex digits.
        %(?![0-9a-f]{2})
    """,
    re.VERBOSE,
)
# The characters that a WHATWG domain can have and an RFC 3986 reg-name
# cannot: WHATWG only rejects the forbidden domain code points.
_WHATWG_ONLY_HOST_RE = re.compile(r'["`{}]')
# NOT_REG_NAME with those characters allowed.
_NOT_WHATWG_DOMAIN_RE = re.compile(r"[^a-z0-9\-._~!$&'()*+,;=%\"`{}]|%(?![0-9a-f]{2})")

# Invisible default-ignorable / format code points that must not appear in a
# host (soft hyphen, zero-width space, word joiner, bidi controls, variation
# selectors, ...). Depending on the code point IDNA either silently deletes it
# (so ``e<ZWSP>vil.com`` encodes to ``evil.com``) or folds it into a different
# punycode host; either way the parsed host differs from the string an
# application validated. The set is the union of two authoritative sources,
# matching the two encoders _idna_encode dispatches to:
#
# 1. Unicode Default_Ignorable_Code_Point (uts46=True path via the ``idna``
#    package). Ranges taken from the DerivedCoreProperties data file:
#    https://www.unicode.org/Public/UCD/latest/ucd/DerivedCoreProperties.txt
#    (the E0000..E0FFF block is contiguous under this property).
# 2. RFC 3454 (Stringprep) Table B.1 "commonly mapped to nothing", used by the
#    stdlib ``str.encode("idna")`` / IDNA2003 nameprep fallback:
#    https://www.rfc-editor.org/rfc/rfc3454#appendix-B.1
#    This is the source of U+1806, which is not Default_Ignorable.
#
# Coverage is pinned to the installed ``idna``/Unicode data by a sweep test
# (test_default_ignorable_covers_idna_stripped in tests/test_url.py) that
# brute-forces every code point through _idna_encode and fails if any point it
# silently deletes is not matched here.
_DEFAULT_IGNORABLE_RE = re.compile(
    "["
    "\u00ad"  # SOFT HYPHEN
    "\u034f"  # COMBINING GRAPHEME JOINER
    "\u061c"  # ARABIC LETTER MARK
    "\u115f-\u1160"  # HANGUL CHOSEONG/JUNGSEONG FILLER
    "\u17b4-\u17b5"  # KHMER VOWEL INHERENT AQ/AA
    "\u1806"  # MONGOLIAN TODO SOFT HYPHEN (nameprep maps to nothing)
    "\u180b-\u180f"  # MONGOLIAN FVS ONE..FOUR and VOWEL SEPARATOR
    "\u200b-\u200f"  # ZERO WIDTH SPACE..RIGHT-TO-LEFT MARK
    "\u202a-\u202e"  # bidi embedding/override controls
    "\u2060-\u206f"  # WORD JOINER..NOMINAL DIGIT SHAPES
    "\u3164"  # HANGUL FILLER
    "\ufe00-\ufe0f"  # VARIATION SELECTOR-1..16
    "\ufeff"  # ZERO WIDTH NO-BREAK SPACE (BOM)
    "\uffa0"  # HALFWIDTH HANGUL FILLER
    "\ufff0-\ufff8"  # reserved default-ignorables
    "\U0001bca0-\U0001bca3"  # SHORTHAND FORMAT controls
    "\U0001d173-\U0001d17a"  # MUSICAL SYMBOL begin/end controls
    "\U000e0000-\U000e0fff"  # tags and VARIATION SELECTOR SUPPLEMENT
    "]"
)

# Zone IDs are OS-specific text strings with no format defined by the RFCs:
# https://datatracker.ietf.org/doc/html/rfc4007#section-11.2
# RFC 9844 §6.3 recommends rejecting characters inappropriate for the
# environment; for yarl we reject ASCII control characters (CTL):
# https://datatracker.ietf.org/doc/html/rfc9844#section-6-3
_ZONE_ID_UNSAFE_RE = re.compile(r"[\x00-\x1f\x7f]")
# A character of a zone identifier that RFC 6874 percent-encodes.
_ZONE_ID_REQUOTE_RE = re.compile(r"%(?![0-9A-Fa-f]{2})|[^0-9A-Za-z._~%-]")


def _quote_match(match: re.Match[str]) -> str:
    return quote(match[0], safe="")


_T = TypeVar("_T")


class UndefinedType(Enum):
    """Singleton type for use with not set sentinel values."""

    _singleton = 0


UNDEFINED = UndefinedType._singleton


class Mode(StrEnum):
    """URL standard a :class:`URL` follows."""

    RFC = "rfc"
    WHATWG = "whatwg"


Mode.__module__ = "yarl"
_WHATWG = Mode.WHATWG
# Members hash and compare as their values, so this maps both the members and
# the plain strings; much faster than calling ``Mode(value)``.
_MODE_BY_VALUE: dict[str, Mode] = {c.value: c for c in Mode}

ModeType = Mode | Literal["rfc", "whatwg"]


def _to_mode(value: ModeType) -> Mode:
    """Normalize a compatibility argument, rejecting unknown values."""
    try:
        mode = _MODE_BY_VALUE.get(value)
    except TypeError:  # unhashable, e.g. a list
        mode = None
    if mode is None:
        raise ValueError(f"{value!r} is not a valid Mode")
    return mode


class CacheInfo(TypedDict):
    """Host encoding cache."""

    idna_encode: _CacheInfo
    idna_decode: _CacheInfo
    ip_address: _CacheInfo
    host_validate: _CacheInfo
    encode_host: _CacheInfo


class _InternalURLCache(TypedDict, total=False):
    _val: SplitURLType
    _order_key: tuple[str, str, str, str, str, int]
    _join_path: str
    _origin: "URL"
    absolute: bool
    hash: int
    scheme: str
    raw_authority: str
    authority: str
    raw_user: str | None
    user: str | None
    raw_password: str | None
    password: str | None
    raw_host: str | None
    host: str | None
    host_subcomponent: str | None
    host_port_subcomponent: str | None
    port: int | None
    explicit_port: int | None
    raw_path: str
    path: str
    _parsed_query: list[tuple[str, str]]
    query: "MultiDictProxy[str]"
    raw_query_string: str
    query_string: str
    path_qs: str
    raw_path_qs: str
    raw_fragment: str
    fragment: str
    raw_parts: tuple[str, ...]
    parts: tuple[str, ...]
    parent: "URL"
    raw_name: str
    name: str
    raw_suffix: str
    suffix: str
    raw_suffixes: tuple[str, ...]
    suffixes: tuple[str, ...]


def rewrite_module(obj: _T) -> _T:
    obj.__module__ = "yarl"
    return obj


def _encode_relative_scheme_colon(path: str) -> str:
    """Re-encode a scheme-shaped leading ``:`` in a relative path to ``%3A``."""
    colon_pos = path.find(":")
    if colon_pos <= 0:
        return path
    for c in path[:colon_pos]:
        if c not in _SCHEME_CHARS:
            return path
    return path[:colon_pos] + "%3A" + path[colon_pos + 1 :]


def _encode_relative_colon(path: str, mode: Mode) -> str:
    """Re-encode a ``:`` in a relative path that would not parse back.

    WHATWG mode only encodes one that would read as a scheme. RFC 3986
    section 4.2 allows no ``:`` in the first segment at all, and RFC 3986
    mode rejects one when it parses a string, so it encodes all of them.
    """
    if mode is _WHATWG:
        return _encode_relative_scheme_colon(path)
    first, slash, rest = path.partition("/")
    return first.replace(":", "%3A") + slash + rest


def _check_missing_host(scheme: str, mode: Mode) -> None:
    """Reject an authority that has userinfo or a port but no host.

    Schemes that need a host always reject it. RFC 3986 allows an empty
    host otherwise, WHATWG rejects it for every scheme.
    """
    if scheme in SCHEME_REQUIRES_HOST:
        raise ValueError(
            f"Invalid URL: host is required for absolute urls with the {scheme} scheme"
        )
    if mode is Mode.WHATWG:
        raise ValueError("Invalid URL: host is required with userinfo or a port")


def _check_special_authority_path(scheme: str, path: str, mode: Mode) -> None:
    """Reject a path kept without the authority the scheme needs.

    In WHATWG mode the text after the scheme of a special URL is its
    authority, with or without "//", so "http:a" and "http:/a" are read back
    with "a" as the host, see _special_authority_url(). Without an authority
    such a URL can therefore keep only the empty path or "/", as the parser
    does for "http:" and "http:/"; any other path would name a host once the
    URL is written out. The callers check that there is no authority first.
    """
    if (
        mode is _WHATWG
        and path not in ("", "/")
        and scheme.lower() in SCHEME_REQUIRES_HOST
    ):
        raise ValueError(
            "Invalid URL: host is required for absolute urls with the "
            f"{scheme.lower()} scheme"
        )


def _check_whatwg_file_authority(authority: str) -> None:
    """Reject the userinfo and the port of a file URL in WHATWG mode.

    The WHATWG file host state reads the authority as a host only, which
    cannot have "@" or ":", so "file://user@host/" and "file://host:1/"
    fail. RFC 3986 mode keeps both. A Windows drive letter is not a host
    with an empty port: callers move it into the path first, see
    _whatwg_file_drive().
    """
    if "@" in authority or ":" in authority.rpartition("]")[2]:
        raise ValueError(
            f"Invalid URL: a file URL cannot have userinfo or a port, got {authority!r}"
        )


# The characters the userinfo percent-encode set of the WHATWG URL Standard
# leaves alone: the unreserved characters, the sub-delims other than ";" and
# "=", and "%", which is kept as written, also when it starts no
# percent-encoded octet.
_WHATWG_USERINFO_UNSAFE_RE = re.compile(r"[^A-Za-z0-9\-._~!$&'()*+,%]+")


def _quote_userinfo_match(match: "re.Match[str]") -> str:
    return quote(match.group(), safe="", errors="ignore")


def _whatwg_requote_userinfo(value: str) -> str:
    """Encode a parsed username or password as WHATWG mode does.

    The WHATWG URL Standard splits the userinfo at the last "@" and
    percent-encodes the username and the password with the userinfo
    percent-encode set, so "http://a b;@c@h" has the username "a%20b%3B%40c".
    A "%" is kept as written, "http://a%b@h" stays as it is. RFC 3986 mode
    accepts only a valid userinfo, which it requotes. See quote_userinfo()
    in _parse.py for a value that is not encoded.
    """
    if value.isascii() and value.isalnum():
        return value
    return _WHATWG_USERINFO_UNSAFE_RE.sub(_quote_userinfo_match, value)


def _empty_path(scheme: str, mode: Mode) -> str:
    """Return the path of a URL whose path became empty.

    A file URL has a path in WHATWG mode, "/" at least, so "file:///a" has
    the parent "file:///". Every other URL keeps the empty path.
    """
    return "/" if scheme == "file" and mode is _WHATWG else ""


def _whatwg_file_drive(netloc: str, path: str) -> str:
    """Return the path of a file URL whose authority is a drive letter.

    The WHATWG file host state reads a Windows drive letter in the authority
    as the start of the path, so "file://C:/x" and "file://C|/x" are
    "file:///C:/x", with an empty host.
    """
    return f"/{netloc[0]}:{path}"


def _normalize_path(path: str, scheme: str, mode: Mode) -> str:
    """Drop '.' and '..' from path, keeping the drive letter of a file URL.

    WHATWG mode keeps it, see normalize_file_path().
    """
    if scheme == "file" and mode is _WHATWG:
        return normalize_file_path(path)
    return normalize_path(path)


def _file_join_path(base: str, path: str) -> str:
    """Resolve the path of a reference against the path of a file URL base.

    The WHATWG file and file slash states, in WHATWG mode: a path that
    starts with a drive letter replaces the path of the base, an absolute
    path keeps the drive letter of the base, and the drive letter alone is
    never dropped from the base, so "x" against "file:///C:" is
    "file:///C:/x".
    """
    if path[0] == "/":
        if not starts_with_drive_letter(path, 1) and (drive := drive_letter(base)):
            path = f"/{drive}{path}"
    elif starts_with_drive_letter(path):
        path = f"/{path}"
    else:
        if base[:1] != "/":
            # A rootless base, or an empty one, which only encoded=True
            # leaves in a file URL.
            base = f"/{base}"
        if len(base) == 3 and drive_letter(base):
            path = f"{base}/{path}"
        else:
            path = base[: base.rfind("/") + 1] + path
    return normalize_file_path(path) if "." in path else path


def _is_pipe_drive_authority(join_path: str) -> bool:
    """Tell if a reference saved for join() has an authority like "C|".

    Only a file URL reads it as a drive letter, it is no host for others.
    """
    return (
        join_path[:2] == "//"
        and join_path[3:4] == "|"
        and starts_with_drive_letter(join_path, 2)
    )


def _rfc_host_error(host: str) -> str:
    """Explain why RFC 3986 mode rejected a host that WHATWG mode accepts.

    A domain can have '"', "`", "{" and "}", which an RFC 3986 reg-name
    cannot, see _encode_host(). WHATWG mode drops the code points that
    UTS #46 ignores, like the soft hyphen, see _uts46_not_ignored(). RFC 3987
    converts an internationalized host with IDNA, now IDNA2008 (RFC 5891),
    which disallows code points such as emoji. WHATWG mode keeps the IDNA2003 fallback of _idna_encode(), as
    UTS #46 accepts them.
    """
    if (invalid := _WHATWG_ONLY_HOST_RE.search(host)) or (
        invalid := _DEFAULT_IGNORABLE_RE.search(host)
    ):
        return (
            f"Host {host!r} cannot contain {invalid.group()!r}"
            f" (at position {invalid.start()})"
        )
    return f"Host {host!r} is not a valid IDNA2008 name"


# The RFC 3986 mode check below is guarded with ``mode is not _WHATWG`` at
# the call sites, so that the default mode does not pay for a call on the
# URL.build() hot path (CodSpeed).
def _check_rfc_authority(authority: str) -> None:
    """Reject "@" in the userinfo in RFC 3986 mode.

    RFC 3986 userinfo cannot contain "@", so "sc://a@b@c/" has no valid
    parse; WHATWG splits at the last "@" and percent-encodes the others.
    """
    if authority.count("@") > 1:
        raise ValueError(f"Invalid URL: userinfo cannot contain '@' in {authority!r}")


def _char_ranges(*pairs: tuple[int, int]) -> str:
    return "".join(f"{chr(first)}-{chr(last)}" for first, last in pairs)


# The characters of an IRI outside ASCII, RFC 3987 section 2.2, less the
# bidi formatting characters that section 4.1 forbids (U+200E, U+200F and
# U+202A to U+202E).
_UCSCHAR = _char_ranges(
    (0xA0, 0x200D),
    (0x2010, 0x2029),
    (0x202F, 0xD7FF),
    (0xF900, 0xFDCF),
    (0xFDF0, 0xFFEF),
    *((plane << 16, (plane << 16) + 0xFFFD) for plane in range(1, 14)),
    (0xE1000, 0xEFFFD),
)
_IPRIVATE = _char_ranges((0xE000, 0xF8FF), (0xF0000, 0xFFFFD), (0x100000, 0x10FFFD))
_UNRESERVED = r"A-Za-z0-9\-._~"
_IUNRESERVED = _UNRESERVED + _UCSCHAR
_SUB_DELIMS = "!$&'()*+,;="
_RFC_SPLIT_RE = re.compile(
    r"(?:([^:/?#]+):)?(?://([^/?#]*))?([^?#]*)(?:\?([^#]*))?(?:#(.*))?", re.S
)
_RFC_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+\-.]*")


def _rfc_re(chars: str) -> re.Pattern[str]:
    return re.compile(f"(?:[{chars}]|%[0-9A-Fa-f]{{2}})*")


# Several "@" are left to _check_rfc_authority(), which says so.
_RFC_USERINFO_RE = _rfc_re(f"{_IUNRESERVED}{_SUB_DELIMS}:@")
_RFC_REG_NAME_RE = _rfc_re(f"{_IUNRESERVED}{_SUB_DELIMS}")
_RFC_PATH_RE = _rfc_re(f"{_IUNRESERVED}{_SUB_DELIMS}:@/")
_RFC_QUERY_RE = _rfc_re(f"{_IUNRESERVED}{_SUB_DELIMS}:@/?{_IPRIVATE}")
_RFC_FRAGMENT_RE = _rfc_re(f"{_IUNRESERVED}{_SUB_DELIMS}:@/?")
_RFC_PORT_RE = re.compile("[0-9]*")
# The characters of IPv6address and IPvFuture, and of a zone identifier
# (RFC 6874); the parser checks the rest.
_RFC_IP_LITERAL_RE = _rfc_re(f"{_UNRESERVED}{_SUB_DELIMS}:")


def _check_rfc_component(
    url_str: str, name: str, value: str | None, pattern: re.Pattern[str]
) -> None:
    if value is None:
        return
    end = cast(re.Match[str], pattern.match(value)).end()
    if end == len(value):
        return
    char = value[end]
    if char == "%" and pattern is not _RFC_PORT_RE:
        what = "a '%' not followed by two hexadecimal digits"
    else:
        what = repr(char)
    raise ValueError(
        f"Invalid URL: RFC 3986 and RFC 3987 do not allow {what} in the {name}"
        f" of {url_str!r}"
    )


def _check_rfc_url(url_str: str) -> None:
    """Reject a URL string outside the grammar of RFC 3986 and RFC 3987.

    RFC 3986 mode takes IRIs (RFC 3987): URL() percent-encodes their
    non-ASCII characters and encodes a non-ASCII host with IDNA2008. Other
    characters, such as a space, "<" or a "%" that does not start a
    percent-encoded octet, make the string invalid, where WHATWG mode
    percent-encodes or removes them. The characters of an IP-literal host are
    checked here, its syntax when it is parsed.
    """
    if "\\" in url_str:
        raise ValueError(f"Invalid URL: RFC 3986 does not allow '\\' in {url_str!r}")
    # RFC 3986 Appendix B, with no preprocessing.
    match = cast(re.Match[str], _RFC_SPLIT_RE.fullmatch(url_str))
    scheme, authority, path, query, fragment = match.groups()
    if scheme is not None and _RFC_SCHEME_RE.fullmatch(scheme) is None:
        raise ValueError(
            f"Invalid URL: {scheme!r} is not a valid scheme in {url_str!r}"
        )
    if authority is not None:
        _check_rfc_authority(authority)
        userinfo, _, hostport = authority.rpartition("@")
        _check_rfc_component(url_str, "userinfo", userinfo, _RFC_USERINFO_RE)
        if hostport.startswith("["):
            literal, _, after = hostport[1:].partition("]")
            _check_rfc_component(url_str, "host", literal, _RFC_IP_LITERAL_RE)
            port = after.partition(":")[2]
        else:
            host, _, port = hostport.partition(":")
            _check_rfc_component(url_str, "host", host, _RFC_REG_NAME_RE)
        _check_rfc_component(url_str, "port", port, _RFC_PORT_RE)
    elif scheme is None and ":" in path.partition("/")[0]:
        # RFC 3986 section 4.2: "./" must come first to make it relative.
        raise ValueError(
            "Invalid URL: the first segment of a relative path cannot contain"
            f" ':' in {url_str!r}"
        )
    _check_rfc_component(url_str, "path", path, _RFC_PATH_RE)
    _check_rfc_component(url_str, "query", query, _RFC_QUERY_RE)
    _check_rfc_component(url_str, "fragment", fragment, _RFC_FRAGMENT_RE)


def _special_authority_url(
    scheme: str, path: str, query: str, fragment: str, empty: int, encoded: bool
) -> "URL":
    """Parse "http:host/p" or "http:///host/p" in WHATWG mode.

    The WHATWG URL Standard skips any slashes after the scheme of a special
    URL and reads an authority, so "http:/example.com/" and
    "http:///example.com/" are "http://example.com/". Against a base with the
    same scheme, an input without "//" is the relative reference
    "/example.com/" instead; its path is kept for join().
    """
    url_str = f"{scheme}://{path.lstrip('/')}"
    if query or empty & EMPTY_QUERY:
        url_str = f"{url_str}?{query}"
    if fragment or empty & EMPTY_FRAGMENT:
        url_str = f"{url_str}#{fragment}"
    if encoded:
        url = _pre_encoded_url(url_str, _WHATWG)
    else:
        url = _encode_url(url_str, _WHATWG)
        path = WHATWG_PATH_REQUOTER(path)
    if not empty & EMPTY_AUTHORITY:
        url._cache["_join_path"] = path
    return url


def _is_special_authority_path(scheme: str, path: str, mode: Mode) -> bool:
    """Tell if the path of a URL without a host is its authority in WHATWG mode.

    Only a path with text after the leading slashes is, so "http:", "http:/"
    and "http:///" stay as they are: against a base with the same scheme the
    WHATWG parser reads the first two as references to the base, and alone
    it rejects all of them.
    """
    return mode is _WHATWG and scheme in SCHEME_REQUIRES_HOST and path.lstrip("/") != ""


def _is_opaque_path(scheme: str, netloc: str, path: str, empty: int) -> bool:
    """Tell if the path of a WHATWG mode URL is an opaque path.

    The WHATWG URL Standard gives a URL whose scheme is not special, which has
    no authority and whose path does not start with "/", such as "sc:a b" or
    "mailto:a@b", an opaque path, which keeps more characters as written, see
    WHATWG_OPAQUE_PATH_CHARS.
    """
    return bool(
        scheme
        and not netloc
        and path[:1] != "/"
        and scheme not in SPECIAL_SCHEMES
        and not empty & EMPTY_AUTHORITY
    )


def _derived_opaque_path(path: str) -> str:
    """Return path, made from an opaque path, as WHATWG mode stores it.

    Parsing, parent, with_suffix() and join() can turn an opaque path into
    one that starts with "/", which is not opaque and must not have the
    characters only an opaque path keeps as written, or into one that ends
    with a space, which "?", "#" or the end of the URL string would make
    "%20" or drop when it is parsed again.
    """
    if path[:1] == "/":
        return _WHATWG_OPAQUE_ONLY_RE.sub(_pct_encode_match, path)
    if path[-1:] == " ":
        return f"{path[:-1]}%20"
    return path


def _backslashes(url_str: str) -> tuple[str, bool]:
    """Handle "\\" in a URL string before it is parsed in WHATWG mode.

    RFC 3986 has no "\\" in its grammar, so RFC 3986 mode rejects it (see
    _check_rfc_url()). The WHATWG URL Standard reads it as "/" in the
    authority and the path of a special URL, and so does WHATWG mode; other
    schemes keep it as written, as do the query and the fragment.

    Return the string with "\\" read as "/" and whether it is a relative
    reference, whose "\\" is read as "/" only when it is joined with a
    special base: against another base, "\\/a" must not become the
    network-path reference "//a".
    """
    # Find the scheme the way split_url() does.
    url = url_str.strip(WHATWG_C0_CONTROL_OR_SPACE)
    for b in UNSAFE_URL_BYTES_TO_REMOVE:
        url = url.replace(b, "")
    i = url.find(":")
    relative = True
    if i > 0 and all(c in _SCHEME_CHARS for c in url[:i]):
        if url[:i].lower() not in SPECIAL_SCHEMES:
            return url_str, False
        relative = False
    end = len(url)
    for c in "?#":
        if (pos := url.find(c)) >= 0 and pos < end:
            end = pos
    return url[:end].replace("\\", "/") + url[end:], relative


def _encode_url(url_str: str, mode: Mode, backslashes: bool = True) -> "URL":
    """Parse unencoded URL."""
    cache: _InternalURLCache = {}
    if backslashes and "\\" in url_str:
        special_str, relative = _backslashes(url_str)
        if not relative:
            url_str = special_str
        elif not url_str.lstrip(WHATWG_C0_CONTROL_OR_SPACE).startswith("//"):
            # Keep "\\" as a character; join() reads it as "/" when the base
            # is special.
            url = _encode_url(url_str, mode, False)
            url._cache["_join_path"] = special_str
            return url
        else:
            # A network-path reference has an authority either way, and one
            # with "\\" in it would be rejected.
            url_str = special_str
    host: str | None
    scheme, netloc, path, query, fragment, empty = split_url(url_str)
    if not netloc and _is_special_authority_path(scheme, path, mode):
        return _special_authority_url(scheme, path, query, fragment, empty, False)
    if scheme == "file":
        if mode is _WHATWG:
            if is_drive_letter(netloc):
                path = _whatwg_file_drive(netloc, path)
                netloc = ""
                empty |= EMPTY_AUTHORITY
            if "|" in path:
                path = normalize_drive_letter(path)
    elif (
        not scheme
        and mode is _WHATWG
        and (
            is_drive_letter(netloc)
            or ("|" in path and normalize_drive_letter(path) is not path)
        )
    ):
        # A drive letter means something else when the reference is joined
        # with a file URL, see join(); it is kept for that.
        cache["_join_path"] = (
            f"//{netloc}{path}" if netloc or empty & EMPTY_AUTHORITY else path
        )
        if netloc[1:] == "|":
            # Not a host, so the file URL is the only meaning it has.
            path = _whatwg_file_drive(netloc, path)
            netloc = ""
            empty |= EMPTY_AUTHORITY
    if not netloc:  # netloc
        if empty & EMPTY_AUTHORITY and scheme in SCHEME_REQUIRES_HOST:
            # The WHATWG host parser fails on the empty host, and RFC 9110
            # section 4.2.1 rejects it: "http://", "http:///" and "http://?q"
            # are invalid. "http:" and "http:?q" have no authority, they are
            # references to a base.
            _check_missing_host(scheme, mode)
        elif (
            empty & EMPTY_AUTHORITY
            and not scheme
            and mode is _WHATWG
            and ("%" in path or "[" in path)
            and "_join_path" not in cache
        ):
            # Against an http base join() reads the path of "///h/p" as an
            # authority, where "%38" and "[" must stay as written; the path
            # quoter would decode the first and encode the second. "//" keeps
            # the empty authority for a file base.
            cache["_join_path"] = f"//{path}"
        host = ""
    else:
        if ":" in netloc or "@" in netloc or "[" in netloc:
            # Complex netloc
            if mode is _WHATWG:
                username, password, host, port = split_netloc(netloc)
            else:
                username, password, host, port = split_netloc_rfc(netloc)
        else:
            username = password = port = None
            host = netloc
        if host is None:
            # The authority is not empty, so it has userinfo or a port.
            _check_missing_host(scheme, mode)
            host = ""
            if port is None and username is None:
                # Only an empty port, which RFC 3986 section 6.2.3 drops:
                # "sc://:/" is "sc:///", the authority is kept.
                empty |= EMPTY_AUTHORITY
        # The parser historically encoded without validation, which let
        # control characters (NUL/C0) and IDNA-normalized delimiters into
        # the host, producing a ``str(url)`` that yarl cannot re-parse
        # (#1829). Validate like the builder APIs do, but keep accepting an
        # empty IPv6 zone identifier, which parsing has always allowed (#998).
        if (
            scheme not in SPECIAL_SCHEMES
            and mode is _WHATWG
            and _is_opaque_host(scheme, host)
        ):
            host = _encode_opaque_host(host)
        else:
            encoded, whatwg_host, not_rfc = _encode_host(
                host, validate_host=True, reject_empty_zone=False
            )
            if not_rfc and mode is not _WHATWG:
                raise ValueError(_rfc_host_error(host))
            host = encoded
            if (
                whatwg_host is not host
                and mode is _WHATWG
                and (scheme in SPECIAL_SCHEMES or host[0] == "[")
            ):
                host = _whatwg_special_host(host, whatwg_host)
        if mode is _WHATWG and scheme == "file":
            _check_whatwg_file_authority(netloc)
            if host == "localhost":
                # The WHATWG file host state turns "localhost" into the empty
                # host: "file://localhost/p" is "file:///p".
                host = ""
                empty |= EMPTY_AUTHORITY
        # Remove brackets as host encoder adds back brackets for IPv6 addresses.
        # An IPvFuture address keeps them, see split_netloc().
        # An empty host (RFC mode, e.g. "sc://user@:8080") is None, as for
        # built and pre-encoded URLs.
        cache["raw_host"] = (
            host[1:-1] if "[" in host and host[1] != "v" else host
        ) or None
        cache["explicit_port"] = port
        if password is None and username is None:
            # Fast path for URLs without user, password
            netloc = host if port is None else f"{host}:{port}"
            cache["raw_user"] = None
            cache["raw_password"] = None
        else:
            if mode is _WHATWG:
                # WHATWG writes ":" only before a password that is not
                # empty: "http://a:@h" is "http://a@h", "http://:@h" is
                # "http://h". RFC 3986 keeps the empty userinfo and an
                # empty username is "", see split_netloc_rfc().
                raw_user = _whatwg_requote_userinfo(username) if username else None
                raw_password = _whatwg_requote_userinfo(password) if password else None
            else:
                raw_user = REQUOTER(username) if username else username
                raw_password = REQUOTER(password) if password else password
            netloc = make_netloc(raw_user, raw_password, host, port)
            cache["raw_user"] = raw_user
            cache["raw_password"] = raw_password

    if path:
        # WHATWG mode keeps a "%" that does not start a "%XX" escape, RFC
        # mode encodes it as "%25"
        if mode is not _WHATWG:
            path = PATH_REQUOTER(path)
        elif _is_opaque_path(scheme, netloc, path, empty):
            # The URL string has no trailing spaces, so a space at the end
            # of the path comes before "?" or "#", and WHATWG writes it as
            # "%20": "sc:a  ?q" is "sc:a %20?q". It stays so when the query
            # or the fragment is removed. The quoter drops a lone surrogate,
            # which can leave a path that starts with "/" and is not opaque.
            path = _derived_opaque_path(WHATWG_OPAQUE_PATH_REQUOTER(path))
        else:
            path = WHATWG_PATH_REQUOTER(path)
        if mode is _WHATWG and scheme == "file" and not netloc and path[:1] != "/":
            # A file URL always has an authority in WHATWG mode, also an
            # empty one, and its path is absolute: "file:a" is "file:///a".
            # As a reference the path is relative to the path of a file
            # base, so join() takes the path as it is written.
            cache["_join_path"] = path
            path = f"/{path}"
            empty |= EMPTY_AUTHORITY
        if "." in path and (netloc or (mode is _WHATWG and scheme == "file")):
            # "file:///a/../b" and "file:a/../b" are "file:///b".
            path = _normalize_path(path, scheme, mode)
        elif not scheme and not netloc:
            path = _encode_relative_scheme_colon(path)
        elif mode is not _WHATWG and "." in path:
            # RFC 3986 section 5.2.2 removes the dot segments of any URI
            # with a scheme, also one without an authority ("file:.." is
            # "file:").
            path = remove_dot_segments(path)
        if not netloc and has_dot_prefix(path) and not empty & EMPTY_AUTHORITY:
            # Undo the "/." that str() puts in front of a path starting
            # with "//" when there is no authority.
            path = path[2:]
    if query:
        query = (WHATWG_QUERY_REQUOTER if mode is _WHATWG else QUERY_REQUOTER)(query)
    if fragment:
        fragment = (WHATWG_FRAGMENT_REQUOTER if mode is _WHATWG else FRAGMENT_REQUOTER)(
            fragment
        )

    if not path and scheme == "file" and mode is _WHATWG:
        # A file URL has a path in WHATWG mode, "/" at least: "file:" and
        # "file://h" are "file:///" and "file://h/".
        if not netloc and not empty & EMPTY_AUTHORITY:
            # As a reference "file:" and "file:?q" keep the path of a file
            # base, so join() takes the path as it is written.
            cache["_join_path"] = ""
            empty |= EMPTY_AUTHORITY
        path = "/"
    cache["scheme"] = scheme
    cache["raw_path"] = "/" if not path and netloc else path
    cache["raw_query_string"] = query
    cache["raw_fragment"] = fragment

    self = object.__new__(URL)
    self._scheme = scheme
    self._netloc = netloc
    self._path = path
    self._query = query
    self._fragment = fragment
    self._empty = empty
    self._cache = cache
    self._mode = mode
    return self


def _pre_encoded_url(url_str: str, mode: Mode) -> "URL":
    """Parse pre-encoded URL."""
    val = split_url(url_str)
    scheme, netloc, path, query, fragment, empty = val
    if not netloc and _is_special_authority_path(scheme, path, mode):
        return _special_authority_url(scheme, path, query, fragment, empty, True)
    self = object.__new__(URL)
    (
        self._scheme,
        self._netloc,
        self._path,
        self._query,
        self._fragment,
        self._empty,
    ) = val
    if (
        not self._netloc
        and has_dot_prefix(self._path)
        and not self._empty & EMPTY_AUTHORITY
    ):
        # Undo the "/." that str() puts in front of a path starting with
        # "//" when there is no authority, as the unencoded parser does.
        self._path = self._path[2:]
    self._cache = {}
    self._mode = mode
    return self


# One cache per compatibility mode keeps the single ``str`` argument, which
# ``lru_cache`` uses as the key directly instead of building a tuple.
@lru_cache
def encode_url(url_str: str) -> "URL":
    """Parse unencoded URL in WHATWG mode."""
    return _encode_url(url_str, Mode.WHATWG)


@lru_cache
def encode_url_rfc(url_str: str) -> "URL":
    """Parse unencoded URL in RFC 3986 mode."""
    _check_rfc_url(url_str)
    return _encode_url(url_str, Mode.RFC)


@lru_cache
def pre_encoded_url(url_str: str) -> "URL":
    """Parse pre-encoded URL in WHATWG mode."""
    return _pre_encoded_url(url_str, Mode.WHATWG)


@lru_cache
def pre_encoded_url_rfc(url_str: str) -> "URL":
    """Parse pre-encoded URL in RFC 3986 mode."""
    return _pre_encoded_url(url_str, Mode.RFC)


@lru_cache
def build_pre_encoded_url(
    scheme: str,
    authority: str,
    user: str | None,
    password: str | None,
    host: str,
    port: int | None,
    path: str,
    query_string: str,
    fragment: str,
    mode: Mode,
) -> "URL":
    """Build a pre-encoded URL from parts."""
    self = object.__new__(URL)
    self._scheme = scheme
    if authority:
        self._netloc = authority
    elif host:
        if port is not None:
            port = None if port == DEFAULT_PORTS.get(scheme) else port
        if user is None and password is None:
            self._netloc = host if port is None else f"{host}:{port}"
        else:
            if not user and mode is _WHATWG:
                # WHATWG has no empty userinfo, see make_netloc().
                user = None
            self._netloc = make_netloc(user, password, host, port)
    else:
        self._netloc = ""
        if path and scheme:
            _check_special_authority_path(scheme, path, mode)
    if path and not scheme and not self._netloc and ":" in path:
        path = _encode_relative_colon(path, mode)
    self._path = path
    self._query = query_string
    self._fragment = fragment
    self._empty = 0
    self._cache = {}
    self._mode = mode
    return self


def _kept_empty(keep_query: bool, keep_fragment: bool) -> int:
    """Return the mask of empty components kept by a path replacement."""
    return (
        EMPTY_AUTHORITY
        | (EMPTY_QUERY if keep_query else 0)
        | (EMPTY_FRAGMENT if keep_fragment else 0)
    )


def from_parts_uncached(
    scheme: str,
    netloc: str,
    path: str,
    query: str,
    fragment: str,
    mode: Mode,
    empty: int = 0,
) -> "URL":
    """Create a new URL from parts.

    *empty* marks which empty components are present, see split_url(); it
    must not have bits for components that are not empty.
    """
    self = object.__new__(URL)
    self._scheme = scheme
    self._netloc = netloc
    if path and not scheme and not netloc and ":" in path:
        path = _encode_relative_colon(path, mode)
    self._path = path
    self._query = query
    self._fragment = fragment
    self._empty = empty
    self._cache = {}
    self._mode = mode
    return self


from_parts = lru_cache(from_parts_uncached)


@rewrite_module
class URL:
    # Don't derive from str
    # follow pathlib.Path design
    # probably URL will not suffer from pathlib problems:
    # it's intended for libraries like aiohttp,
    # not to be passed into standard library functions like os.open etc.

    # URL grammar (RFC 3986)
    # pct-encoded = "%" HEXDIG HEXDIG
    # reserved    = gen-delims / sub-delims
    # gen-delims  = ":" / "/" / "?" / "#" / "[" / "]" / "@"
    # sub-delims  = "!" / "$" / "&" / "'" / "(" / ")"
    #             / "*" / "+" / "," / ";" / "="
    # unreserved  = ALPHA / DIGIT / "-" / "." / "_" / "~"
    # URI         = scheme ":" hier-part [ "?" query ] [ "#" fragment ]
    # hier-part   = "//" authority path-abempty
    #             / path-absolute
    #             / path-rootless
    #             / path-empty
    # scheme      = ALPHA *( ALPHA / DIGIT / "+" / "-" / "." )
    # authority   = [ userinfo "@" ] host [ ":" port ]
    # userinfo    = *( unreserved / pct-encoded / sub-delims / ":" )
    # host        = IP-literal / IPv4address / reg-name
    # IP-literal = "[" ( IPv6address / IPvFuture  ) "]"
    # IPvFuture  = "v" 1*HEXDIG "." 1*( unreserved / sub-delims / ":" )
    # IPv6address =                            6( h16 ":" ) ls32
    #             /                       "::" 5( h16 ":" ) ls32
    #             / [               h16 ] "::" 4( h16 ":" ) ls32
    #             / [ *1( h16 ":" ) h16 ] "::" 3( h16 ":" ) ls32
    #             / [ *2( h16 ":" ) h16 ] "::" 2( h16 ":" ) ls32
    #             / [ *3( h16 ":" ) h16 ] "::"    h16 ":"   ls32
    #             / [ *4( h16 ":" ) h16 ] "::"              ls32
    #             / [ *5( h16 ":" ) h16 ] "::"              h16
    #             / [ *6( h16 ":" ) h16 ] "::"
    # ls32        = ( h16 ":" h16 ) / IPv4address
    #             ; least-significant 32 bits of address
    # h16         = 1*4HEXDIG
    #             ; 16 bits of address represented in hexadecimal
    # IPv4address = dec-octet "." dec-octet "." dec-octet "." dec-octet
    # dec-octet   = DIGIT                 ; 0-9
    #             / %x31-39 DIGIT         ; 10-99
    #             / "1" 2DIGIT            ; 100-199
    #             / "2" %x30-34 DIGIT     ; 200-249
    #             / "25" %x30-35          ; 250-255
    # reg-name    = *( unreserved / pct-encoded / sub-delims )
    # port        = *DIGIT
    # path          = path-abempty    ; begins with "/" or is empty
    #               / path-absolute   ; begins with "/" but not "//"
    #               / path-noscheme   ; begins with a non-colon segment
    #               / path-rootless   ; begins with a segment
    #               / path-empty      ; zero characters
    # path-abempty  = *( "/" segment )
    # path-absolute = "/" [ segment-nz *( "/" segment ) ]
    # path-noscheme = segment-nz-nc *( "/" segment )
    # path-rootless = segment-nz *( "/" segment )
    # path-empty    = 0<pchar>
    # segment       = *pchar
    # segment-nz    = 1*pchar
    # segment-nz-nc = 1*( unreserved / pct-encoded / sub-delims / "@" )
    #               ; non-zero-length segment without any colon ":"
    # pchar         = unreserved / pct-encoded / sub-delims / ":" / "@"
    # query       = *( pchar / "/" / "?" )
    # fragment    = *( pchar / "/" / "?" )
    # URI-reference = URI / relative-ref
    # relative-ref  = relative-part [ "?" query ] [ "#" fragment ]
    # relative-part = "//" authority path-abempty
    #               / path-absolute
    #               / path-noscheme
    #               / path-empty
    # absolute-URI  = scheme ":" hier-part [ "?" query ]
    __slots__ = (
        "_cache",
        "_scheme",
        "_netloc",
        "_path",
        "_query",
        "_fragment",
        "_empty",
        "_mode",
    )

    _cache: _InternalURLCache
    _scheme: str
    _netloc: str
    _path: str
    _query: str
    _fragment: str
    # EMPTY_AUTHORITY, EMPTY_QUERY and EMPTY_FRAGMENT bits for components
    # that are present but empty, e.g. the query of "http://h/?"
    _empty: int
    _mode: Mode

    def __new__(
        cls,
        val: "str | SplitResult | URL | UndefinedType" = UNDEFINED,
        *,
        encoded: bool = False,
        strict: bool | None = None,
        # Internally ``None`` stands for ``Mode.WHATWG``; it is not a
        # documented value. It is the default rather than the enum member
        # because ``mode is None`` compares against a constant, while
        # ``mode is Mode.WHATWG`` (or a module-level alias) needs a
        # global lookup; on the cached ``URL(str)`` hot path that lookup alone
        # was measured at about 3% of the whole call (CodSpeed). The
        # ``== "whatwg"`` test then matches both the string and the enum
        # member without calling ``_to_mode()``.
        mode: ModeType = None,  # type: ignore[assignment]
    ) -> "URL":
        if strict is not None:  # pragma: no cover
            warnings.warn("strict parameter is ignored")
        if type(val) is str:
            if mode is None or mode == "whatwg":  # type: ignore[redundant-expr]
                return pre_encoded_url(val) if encoded else encode_url(val)
            _to_mode(mode)  # reject unknown values; the rest is RFC
            return pre_encoded_url_rfc(val) if encoded else encode_url_rfc(val)
        mode = _WHATWG if mode is None else _to_mode(mode)  # type: ignore[redundant-expr]
        if type(val) is cls:
            if val._mode is mode:
                return val
            return _moved_url(val, val._scheme, mode)
        if type(val) is SplitResult:
            if not encoded:
                raise ValueError("Cannot apply decoding to SplitResult")
            if val.path and val.scheme and not val.netloc:
                _check_special_authority_path(val.scheme, val.path, mode)
            return from_parts(*val, mode)
        if isinstance(val, str):
            return URL(str(val), encoded=encoded, mode=mode)
        if val is UNDEFINED:
            # Special case for UNDEFINED since it might be unpickling and we do
            # not want to cache as the `__set_state__` call would mutate the URL
            # object in the `pre_encoded_url` or `encoded_url` caches.
            self = object.__new__(URL)
            self._scheme = self._netloc = self._path = self._query = self._fragment = ""
            self._empty = 0
            self._cache = {}
            self._mode = mode
            return self
        raise TypeError("Constructor parameter should be str")

    @classmethod
    def build(
        cls,
        *,
        scheme: str = "",
        authority: str = "",
        user: str | None = None,
        password: str | None = None,
        host: str = "",
        port: int | None = None,
        path: str = "",
        query: Query | None = None,
        query_string: str = "",
        fragment: str = "",
        encoded: bool = False,
        # Internally ``None`` stands for ``Mode.WHATWG``, as in ``URL()``.
        mode: ModeType = None,  # type: ignore[assignment]
    ) -> "URL":
        """Creates and returns a new URL"""
        mode = _WHATWG if mode is None else _to_mode(mode)  # type: ignore[redundant-expr]

        if authority and (user or password or host or port is not None):
            raise ValueError(
                'Can\'t mix "authority" with "user", "password", "host" or "port".'
            )
        if port is not None and not isinstance(port, int):
            raise TypeError(f"The port is required to be int, got {type(port)!r}.")
        if port is not None and not host:
            raise ValueError('Can\'t build URL with "port" but without "host".')
        if query and query_string:
            raise ValueError('Only one of "query" or "query_string" should be passed')
        if (
            scheme is None  # type: ignore[redundant-expr]
            or authority is None  # type: ignore[redundant-expr]
            or host is None  # type: ignore[redundant-expr]
            or path is None  # type: ignore[redundant-expr]
            or query_string is None  # type: ignore[redundant-expr]
            or fragment is None
        ):
            raise TypeError(
                'NoneType is illegal for "scheme", "authority", "host", "path", '
                '"query_string", and "fragment" args, use empty string instead.'
            )

        if query:
            # WHATWG mode keeps "\\" in the query and the fragment, as the
            # parser does.
            query_string = (get_str_query_whatwg if mode is _WHATWG else get_str_query)(
                query
            ) or ""

        if encoded:
            return build_pre_encoded_url(
                scheme,
                authority,
                user,
                password,
                host,
                port,
                path,
                query_string,
                fragment,
                mode,
            )

        if scheme == "file" and mode is _WHATWG:
            # As the parser does, see _whatwg_file_drive() and
            # normalize_drive_letter().
            if is_drive_letter(authority) and path[:1] in ("", "/"):
                path = _whatwg_file_drive(authority, path)
                authority = ""
            if "|" in path:
                path = normalize_drive_letter(path)

        self = object.__new__(URL)
        self._scheme = scheme
        self._empty = 0
        _host: str | None = None
        if authority:
            if mode is _WHATWG:
                user, password, _host, port = split_netloc(authority)
            else:
                _check_rfc_authority(authority)
                user, password, _host, port = split_netloc_rfc(authority)
            if not _host:
                _check_missing_host(scheme, mode)
            if (
                _host
                and scheme not in SPECIAL_SCHEMES
                and mode is _WHATWG
                and _is_opaque_host(scheme, _host)
            ):
                _host = _encode_opaque_host(_host)
            elif _host:
                if "%" in _host and ":" in _host and _host[0] != "[":
                    check_zone_id(_host)
                encoded_host, whatwg_host, not_rfc = _encode_host(
                    _host, validate_host=False
                )
                if not_rfc and mode is not _WHATWG:
                    raise ValueError(_rfc_host_error(_host))
                _host = encoded_host
                if (
                    whatwg_host is not _host
                    and mode is _WHATWG
                    and (scheme in SPECIAL_SCHEMES or _host[0] == "[")
                ):
                    _host = _whatwg_special_host(_host, whatwg_host)
            else:
                _host = ""
                if port is None and user is None:
                    # As the parser does, see _encode_url().
                    self._empty = EMPTY_AUTHORITY
        elif (
            host
            and scheme not in SPECIAL_SCHEMES
            and mode is _WHATWG
            and _is_opaque_host(scheme, host)
        ):
            _host = _encode_opaque_host(host)
        elif host:
            _host, whatwg_host, not_rfc = _encode_host(host, validate_host=True)
            if not_rfc and mode is not _WHATWG:
                raise ValueError(_rfc_host_error(host))
            if (
                whatwg_host is not _host
                and mode is _WHATWG
                and (scheme in SPECIAL_SCHEMES or _host[0] == "[")
            ):
                _host = _whatwg_special_host(_host, whatwg_host)
        else:
            self._netloc = ""

        if _host is not None:
            if port is not None:
                port = None if port == DEFAULT_PORTS.get(scheme) else port
            if user is None and password is None:
                self._netloc = _host if port is None else f"{_host}:{port}"
            else:
                if not password and mode is _WHATWG:
                    # As the parser does, see _encode_url().
                    password = None
                if not user and mode is _WHATWG:
                    # An empty user is None, see make_netloc().
                    user = None
                self._netloc = make_netloc(
                    user, password, _host, port, True, mode is _WHATWG
                )

        path = PATH_QUOTER(path) if path else path
        self._cache = {}
        if path and (self._netloc or self._empty):
            if "." in path:
                path = _normalize_path(path, scheme, mode)
            if path[0] != "/":
                msg = (
                    "Path in a URL with authority should "
                    "start with a slash ('/') if set"
                )
                raise ValueError(msg)
        elif path and scheme and mode is not _WHATWG and "." in path:
            # Without an authority, as the parser does in RFC 3986 mode.
            path = remove_dot_segments(path)
        elif path and scheme == "file" and mode is _WHATWG:
            # A file URL has an authority in WHATWG mode, also an empty one,
            # and its path is absolute. As a reference the path is relative
            # to the path of a file base, as for the parser, see
            # _encode_url().
            if path[0] != "/":
                self._cache["_join_path"] = path
                path = f"/{path}"
                self._empty = EMPTY_AUTHORITY
            if "." in path:
                path = normalize_file_path(path)
        elif path and scheme and mode is _WHATWG:
            # A special scheme other than "file" needs an authority, which
            # the path would be written out as, see
            # _check_special_authority_path().
            _check_special_authority_path(scheme, path, mode)

        if path and not self._scheme and not self._netloc and ":" in path:
            path = _encode_relative_colon(path, mode)
        self._path = path
        if not query and query_string:
            query_string = (WHATWG_QUERY_QUOTER if mode is _WHATWG else QUERY_QUOTER)(
                query_string
            )
        self._query = query_string
        if fragment:
            fragment = (WHATWG_FRAGMENT_QUOTER if mode is _WHATWG else FRAGMENT_QUOTER)(
                fragment
            )
        self._fragment = fragment
        self._mode = mode
        if scheme == "file" and mode is _WHATWG:
            if self._netloc:
                # As the parser does, see _check_whatwg_file_authority(). The
                # path was checked and normalized as one with an authority
                # above.
                _check_whatwg_file_authority(authority or self._netloc)
                if _host == "localhost":
                    self._netloc = ""
                    self._empty = EMPTY_AUTHORITY
            if not path:
                # A file URL has an authority and a path in WHATWG mode, the
                # path is "/" at least.
                self._path = "/"
                if not self._netloc:
                    self._empty = EMPTY_AUTHORITY
        return self

    def __init_subclass__(cls) -> NoReturn:
        raise TypeError(f"Inheriting a class {cls!r} from URL is forbidden")

    def __str__(self) -> str:
        if self._empty or not self._netloc:
            # Rare: empty components, or no authority, which a special
            # scheme in WHATWG mode still prints as "//".
            return self._str_with_empty()
        if (
            not self._path
            and (self._query or self._fragment)
            and (
                self._scheme in SPECIAL_SCHEMES
                or not self._scheme
                or self._scheme.lower() in SPECIAL_SCHEMES
            )
        ):
            # A special scheme has the path "/" at least, so "http://h?q" is
            # "http://h/?q". A non-special URL keeps its empty path, as
            # RFC 3986 and WHATWG write it: "sc://h?q". A relative reference
            # has no scheme to tell, and keeps the "/". URL.build() keeps
            # the scheme as given, hence lower().
            path = "/"
        else:
            path = self._path
        if (port := self.explicit_port) is not None and port == DEFAULT_PORTS.get(
            self._scheme
        ):
            # port normalization - using None for default ports to remove from rendering
            # https://datatracker.ietf.org/doc/html/rfc3986.html#section-6.2.3
            host = self.host_subcomponent
            netloc = make_netloc(self.raw_user, self.raw_password, host, None)
        else:
            netloc = self._netloc
        return unsplit_result(self._scheme, netloc, path, self._query, self._fragment)

    def _str_with_empty(self) -> str:
        """Render a URL with empty components or without an authority."""
        if (
            not self._path
            and self._netloc
            and (
                self._scheme in SPECIAL_SCHEMES
                or not self._scheme
                or self._scheme.lower() in SPECIAL_SCHEMES
            )
        ):
            # As in __str__(), "sc://h?" keeps its empty path.
            path = "/"
        else:
            path = self._path
        if (port := self.explicit_port) is not None and port == DEFAULT_PORTS.get(
            self._scheme
        ):
            host = self.host_subcomponent
            netloc = make_netloc(self.raw_user, self.raw_password, host, None)
        else:
            netloc = self._netloc
        empty = self._str_empty if not netloc else self._empty
        if not empty:
            return unsplit_result(
                self._scheme, netloc, path, self._query, self._fragment
            )
        return unsplit_result_empty(
            self._scheme, netloc, path, self._query, self._fragment, empty
        )

    def __repr__(self) -> str:
        # A string literal, so that eval(repr(url)) == url also for "'"
        # and for "\\", which WHATWG mode keeps outside a special path.
        val = repr(str(self))
        if self._mode is Mode.WHATWG:
            return f"{self.__class__.__name__}({val})"
        return f"{self.__class__.__name__}({val}, mode='{self._mode}')"

    def __bytes__(self) -> bytes:
        return str(self).encode("ascii")

    def __eq__(self, other: object) -> bool:
        if type(other) is not URL:
            return NotImplemented

        path1 = "/" if not self._path and self._netloc else self._path
        path2 = "/" if not other._path and other._netloc else other._path
        return (
            self._scheme == other._scheme
            and self._netloc == other._netloc
            and path1 == path2
            and self._query == other._query
            and self._fragment == other._fragment
            and (
                self._empty == other._empty
                if self._netloc
                else self._cmp_empty == other._cmp_empty
            )
        )

    def __hash__(self) -> int:
        if (ret := self._cache.get("hash")) is None:
            path = "/" if not self._path and self._netloc else self._path
            if (self._empty or not self._netloc) and (cmp_empty := self._cmp_empty):
                ret = hash(
                    (
                        self._scheme,
                        self._netloc,
                        path,
                        self._query,
                        self._fragment,
                        cmp_empty,
                    )
                )
            else:
                ret = hash(
                    (self._scheme, self._netloc, path, self._query, self._fragment)
                )
            self._cache["hash"] = ret
        return ret

    def __le__(self, other: object) -> bool:
        if type(other) is not URL:
            return NotImplemented
        return self._order_key <= other._order_key

    def __lt__(self, other: object) -> bool:
        if type(other) is not URL:
            return NotImplemented
        return self._order_key < other._order_key

    def __ge__(self, other: object) -> bool:
        if type(other) is not URL:
            return NotImplemented
        return self._order_key >= other._order_key

    def __gt__(self, other: object) -> bool:
        if type(other) is not URL:
            return NotImplemented
        return self._order_key > other._order_key

    def __truediv__(self, name: str) -> "URL":
        if not isinstance(name, str):
            return NotImplemented
        return self._make_child((str(name),))

    def __mod__(self, query: Query) -> "URL":
        return self.update_query(query)

    def __bool__(self) -> bool:
        return bool(
            self._netloc or self._path or self._query or self._fragment or self._empty
        )

    def __getstate__(
        self,
    ) -> tuple[SplitURLType, str, int] | tuple[SplitURLType, str, int, str]:
        # Return a plain tuple rather than a ``SplitResult``. Constructing a
        # ``SplitResult`` via ``tuple.__new__`` skips its ``__init__`` and on
        # Python 3.15+ leaves ``_keep_empty`` unset, which breaks pickling: the
        # new ``SplitResult.__getstate__`` indexes a state that ends up as
        # ``None`` (gh-1632). ``__setstate__`` already unpacks both shapes, so
        # pickles produced by older yarl releases (which embed a real
        # ``SplitResult``) still load correctly. The compatibility mode goes
        # second and the mask of empty components third; older releases
        # ignore trailing items of the state. What join() reads for "http:g"
        # (see _special_authority_url()) or for a relative reference with
        # "\\" (see _backslashes()) goes last, when there is one.
        if (join_path := self._cache.get("_join_path")) is not None:
            return (self._val, self._mode.value, self._empty, join_path)
        return (self._val, self._mode.value, self._empty)

    def __setstate__(
        self,
        # ``(val,)`` or ``(val, mode)`` from older releases,
        # ``(val, mode, empty)``, ``(val, mode, empty, join_path)``, or the
        # legacy default style
        # ``(None, {"_val": val})``.
        state: tuple[Any, ...],
    ) -> None:
        mode = Mode.WHATWG
        empty = 0
        cache: _InternalURLCache = {}
        if state[0] is None and isinstance(state[1], dict):
            # default style pickle
            val = state[1]["_val"]
        else:
            val, *rest = state
            if rest:
                mode = Mode(rest[0])
                if rest[1:]:
                    empty = rest[1]
                    if rest[2:]:
                        cache["_join_path"] = rest[2]
        self._scheme, self._netloc, self._path, self._query, self._fragment = val
        self._empty = empty
        self._cache = cache
        self._mode = mode

    def _keep_join_path(self, url: "URL") -> None:
        """Give url, a copy of self with another query or fragment, what
        join() reads instead of self's path: the path of "http:g" (see
        _special_authority_url()) or, for a relative reference without an
        authority, the reference with "\\" read as "/" (see _backslashes()).

        url must be a new URL, not one shared through the from_parts() cache.
        """
        url._cache["_join_path"] = self._cache["_join_path"]

    def _cache_netloc(self) -> None:
        """Cache the netloc parts of the URL."""
        c = self._cache
        if self._mode is _WHATWG:
            split_loc = split_netloc(self._netloc)
        else:
            # An empty username is "" in RFC 3986 mode, see split_netloc_rfc().
            split_loc = split_netloc_rfc(self._netloc)
        c["raw_user"], c["raw_password"], c["raw_host"], c["explicit_port"] = split_loc

    def is_absolute(self) -> bool:
        """A check for absolute URLs.

        Return True for absolute ones (having scheme or starting
        with //), False otherwise.

        It is preferred to call the .absolute property instead
        as it is cached.
        """
        return self.absolute

    def is_default_port(self) -> bool:
        """A check for default port.

        Return True if port is default for specified scheme,
        e.g. 'http://python.org' or 'http://python.org:80', False
        otherwise.

        Return False for relative URLs.

        """
        if (explicit := self.explicit_port) is None:
            # If the explicit port is None, then the URL must be
            # using the default port unless its a relative URL
            # which does not have an implicit port / default port
            return self._netloc != ""
        return explicit == DEFAULT_PORTS.get(self._scheme)

    def origin(self) -> "URL":
        """Return an URL with scheme, host and port parts only.

        user, password, path, query and fragment are removed.

        """
        # TODO: add a keyword-only option for keeping user/pass maybe?
        return self._origin

    @property
    def _cmp_empty(self) -> int:
        """The mask of empty components that matters for comparisons.

        It follows what str() writes out: in WHATWG mode a file URL always
        prints "//", so "file:/p" and "file:///p" are the same URL there,
        while RFC mode prints and compares them differently.
        """
        if not self._netloc and self._mode is _WHATWG and self._scheme == "file":
            return self._empty | EMPTY_AUTHORITY
        return self._empty

    @property
    def _str_empty(self) -> int:
        """The mask of empty components that str() writes out.

        In WHATWG mode a file URL always has an authority, so "//" is
        written even when it is missing. Other special schemes need a host;
        without one the URL is a reference to a base, such as "http:?q".
        """
        if self._mode is _WHATWG and self._scheme == "file":
            return self._empty | EMPTY_AUTHORITY
        return self._empty

    @cached_property
    def _val(self) -> SplitURLType:
        return (self._scheme, self._netloc, self._path, self._query, self._fragment)

    @cached_property
    def _order_key(self) -> tuple[str, str, str, str, str, int]:
        """The value the ordering compares, which follows __eq__.

        An empty path is "/" when there is an authority, as in __eq__ and
        __hash__, so that equal URLs are never ordered apart.
        """
        return (
            self._scheme,
            self._netloc,
            self.raw_path,
            self._query,
            self._fragment,
            self._cmp_empty,
        )

    @cached_property
    def _origin(self) -> "URL":
        """Return an URL with scheme, host and port parts only.

        user, password, path, query and fragment are removed.
        """
        if not (netloc := self._netloc):
            raise ValueError("URL should be absolute")
        if not (scheme := self._scheme):
            raise ValueError("URL should have scheme")
        if "@" in netloc:
            # The host is None for an authority without one ("user@:8080").
            encoded_host = self.host_subcomponent or ""
            netloc = make_netloc(None, None, encoded_host, self.explicit_port)
        elif not self._path and not self._query and not self._fragment:
            if not self._empty:
                return self
        return from_parts(scheme, netloc, "", "", "", self._mode)

    def relative(self) -> "URL":
        """Return a relative part of the URL.

        scheme, user, password, host and port are removed.

        """
        if not self._netloc:
            raise ValueError("URL should be absolute")
        return from_parts(
            "", "", self._path, self._query, self._fragment, self._mode, self._empty
        )

    @cached_property
    def absolute(self) -> bool:
        """A check for absolute URLs.

        Return True for absolute ones (having scheme or starting
        with //), False otherwise.

        """
        # `netloc`` is an empty string for relative URLs
        # Checking `netloc` is faster than checking `hostname`
        # because `hostname` is a property that does some extra work
        # to parse the host from the `netloc`
        return self._netloc != ""

    @cached_property
    def scheme(self) -> str:
        """Scheme for absolute URLs.

        Empty string for relative URLs or URLs starting with //

        """
        return self._scheme

    @cached_property
    def raw_authority(self) -> str:
        """Encoded authority part of URL.

        Empty string for relative URLs.

        """
        return self._netloc

    @cached_property
    def authority(self) -> str:
        """Decoded authority part of URL.

        Empty string for relative URLs.

        """
        if (host := self.host) is None and self._netloc:
            # An authority without a host, e.g. "user@:8080" in RFC mode.
            host = ""
        return make_netloc(self.user, self.password, host, self.port)

    @cached_property
    def raw_user(self) -> str | None:
        """Encoded user part of URL.

        None if user is missing.

        """
        # not .username
        self._cache_netloc()
        return self._cache["raw_user"]

    @cached_property
    def user(self) -> str | None:
        """Decoded user part of URL.

        None if user is missing.

        """
        if (raw_user := self.raw_user) is None:
            return None
        return UNQUOTER(raw_user)

    @cached_property
    def raw_password(self) -> str | None:
        """Encoded password part of URL.

        None if password is missing.

        """
        self._cache_netloc()
        return self._cache["raw_password"]

    @cached_property
    def password(self) -> str | None:
        """Decoded password part of URL.

        None if password is missing.

        """
        if (raw_password := self.raw_password) is None:
            return None
        return UNQUOTER(raw_password)

    @property
    def mode(self) -> Mode:
        """Standard the URL follows: RFC 3986 or the WHATWG URL Standard."""
        return self._mode

    @cached_property
    def raw_host(self) -> str | None:
        """Encoded host part of URL.

        None for relative URLs.

        When working with IPv6 addresses, use the `host_subcomponent` property instead
        as it will return the host subcomponent with brackets.
        """
        # Use host instead of hostname for sake of shortness
        # May add .hostname prop later
        self._cache_netloc()
        return self._cache["raw_host"]

    @cached_property
    def host(self) -> str | None:
        """Decoded host part of URL.

        None for relative URLs.

        For IPv6 hosts that carry an RFC 6874 zone identifier, the
        ``%25`` zone separator is decoded back to ``%`` and the zone
        identifier is percent-decoded; the encoded form is still
        available via :attr:`raw_host` and :attr:`host_subcomponent`.

        The opaque host of a non-special URL in WHATWG mode has its
        non-ASCII characters percent-decoded, the rest stays as it is.

        """
        if (raw := self.raw_host) is None:
            return None
        if (
            self._scheme not in SPECIAL_SCHEMES
            and self._mode is _WHATWG
            and _is_opaque_host(self._scheme, raw)
        ):
            return _decode_opaque_host(raw)
        if raw and (raw[-1].isdigit() or raw[-1] == "]") or ":" in raw:
            # IP addresses are never IDNA encoded. The RFC 6874 zone
            # separator "%25" of an IPv6 address decodes to "%"; the zone
            # identifier is decoded except for "%", the delimiters of an
            # authority and octets that are not UTF-8, so that passing
            # the result to with_host() gives the same URL back.
            if "%25" in raw:
                if ":" not in raw:
                    return raw.replace("%25", "%")
                address, _, zone = raw.partition("%25")
                return f"{address}%{ZONE_ID_UNQUOTER(zone)}"
            return raw
        return _idna_decode(raw)

    @cached_property
    def host_subcomponent(self) -> str | None:
        """Return the host subcomponent part of URL.

        None for relative URLs.

        https://datatracker.ietf.org/doc/html/rfc3986#section-3.2.2

        `IP-literal = "[" ( IPv6address / IPvFuture  ) "]"`

        Examples:
        - `http://example.com:8080` -> `example.com`
        - `http://example.com:80` -> `example.com`
        - `https://127.0.0.1:8443` -> `127.0.0.1`
        - `https://[::1]:8443` -> `[::1]`
        - `http://[::1]` -> `[::1]`

        """
        if (raw := self.raw_host) is None:
            return None
        # An IPvFuture address keeps its brackets in the raw host.
        return f"[{raw}]" if ":" in raw and raw[-1] != "]" else raw

    @cached_property
    def host_port_subcomponent(self) -> str | None:
        """Return the host and port subcomponent part of URL.

        Trailing dots are removed from the host part.

        This value is suitable for use in the Host header of an HTTP request.

        None for relative URLs.

        https://datatracker.ietf.org/doc/html/rfc3986#section-3.2.2
        `IP-literal = "[" ( IPv6address / IPvFuture  ) "]"`
        https://datatracker.ietf.org/doc/html/rfc3986#section-3.2.3
        port        = *DIGIT

        Examples:
        - `http://example.com:8080` -> `example.com:8080`
        - `http://example.com:80` -> `example.com`
        - `http://example.com.:80` -> `example.com`
        - `https://127.0.0.1:8443` -> `127.0.0.1:8443`
        - `https://[::1]:8443` -> `[::1]:8443`
        - `http://[::1]` -> `[::1]`

        """
        if (raw := self.raw_host) is None:
            return None
        if raw and raw[-1] == ".":
            # Remove all trailing dots from the netloc as while
            # they are valid FQDNs in DNS, TLS validation fails.
            # See https://github.com/aio-libs/aiohttp/issues/3636.
            # To avoid string manipulation we only call rstrip if
            # the last character is a dot.
            raw = raw.rstrip(".")
        if ":" in raw and raw[-1] != "]":
            raw = f"[{raw}]"
        port = self.explicit_port
        if port is None or port == DEFAULT_PORTS.get(self._scheme):
            return raw
        return f"{raw}:{port}"

    @cached_property
    def port(self) -> int | None:
        """Port part of URL, with scheme-based fallback.

        None for relative URLs or URLs without explicit port and
        scheme without default port substitution.

        """
        if (explicit_port := self.explicit_port) is not None:
            return explicit_port
        return DEFAULT_PORTS.get(self._scheme)

    @cached_property
    def explicit_port(self) -> int | None:
        """Port part of URL, without scheme-based fallback.

        None for relative URLs or URLs without explicit port.

        """
        self._cache_netloc()
        return self._cache["explicit_port"]

    @cached_property
    def raw_path(self) -> str:
        """Encoded path of URL.

        / for absolute URLs without path part.

        """
        return self._path if self._path or not self._netloc else "/"

    @cached_property
    def path(self) -> str:
        """Decoded path of URL.

        / for absolute URLs without path part.

        """
        return UNQUOTER(self._path) if self._path else "/" if self._netloc else ""

    @cached_property
    def path_safe(self) -> str:
        """Decoded path of URL.

        / for absolute URLs without path part.

        / (%2F) and % (%25) are not decoded

        """
        if self._path:
            return PATH_SAFE_UNQUOTER(self._path)
        return "/" if self._netloc else ""

    @cached_property
    def _parsed_query(self) -> list[tuple[str, str]]:
        """Parse query part of URL."""
        return query_to_pairs(self._query)

    @cached_property
    def query(self) -> "MultiDictProxy[str]":
        """A MultiDictProxy representing parsed query parameters in decoded
        representation.

        Empty value if URL has no query part.

        """
        return MultiDictProxy(MultiDict(self._parsed_query))

    @cached_property
    def raw_query_string(self) -> str:
        """Encoded query part of URL.

        Empty string if query is missing.

        """
        return self._query

    @cached_property
    def query_string(self) -> str:
        """Decoded query part of URL.

        Empty string if query is missing.

        """
        return QS_UNQUOTER(self._query) if self._query else ""

    @cached_property
    def path_qs(self) -> str:
        """Decoded path of URL with query."""
        if q := self.query_string:
            return f"{self.path}?{q}"
        if (empty := self._empty) and empty & EMPTY_QUERY:
            return f"{self.path}?"
        return self.path

    @cached_property
    def raw_path_qs(self) -> str:
        """Encoded path of URL with query."""
        if q := self._query:
            return f"{self._path}?{q}" if self._path or not self._netloc else f"/?{q}"
        if (empty := self._empty) and empty & EMPTY_QUERY:
            return f"{self._path}?" if self._path or not self._netloc else "/?"
        return self._path if self._path or not self._netloc else "/"

    @cached_property
    def raw_fragment(self) -> str:
        """Encoded fragment part of URL.

        Empty string if fragment is missing.

        """
        return self._fragment

    @cached_property
    def fragment(self) -> str:
        """Decoded fragment part of URL.

        Empty string if fragment is missing.

        """
        return UNQUOTER(self._fragment) if self._fragment else ""

    @cached_property
    def raw_parts(self) -> tuple[str, ...]:
        """A tuple containing encoded *path* parts.

        ('/',) for absolute URLs if *path* is missing.

        """
        path = self._path
        if self._netloc or self._empty & EMPTY_AUTHORITY:
            return ("/", *path[1:].split("/")) if path else ("/",)
        if path and path[0] == "/":
            return ("/", *path[1:].split("/"))
        return tuple(path.split("/"))

    @cached_property
    def parts(self) -> tuple[str, ...]:
        """A tuple containing decoded *path* parts.

        ('/',) for absolute URLs if *path* is missing.

        """
        return tuple(UNQUOTER(part) for part in self.raw_parts)

    @cached_property
    def parent(self) -> "URL":
        """A new URL with last part of path removed and cleaned up query and
        fragment.

        """
        path = self._path
        authority_empty = self._empty & EMPTY_AUTHORITY
        if not path or path == "/":
            if self._fragment or self._query or self._empty & ~EMPTY_AUTHORITY:
                return from_parts(
                    self._scheme,
                    self._netloc,
                    path,
                    "",
                    "",
                    self._mode,
                    authority_empty,
                )
            return self
        parts = path.split("/")
        if not (path := "/".join(parts[:-1])) and self._scheme == "file":
            # A file URL has a path in WHATWG mode, "/" at least.
            path = _empty_path(self._scheme, self._mode)
        elif self._mode is _WHATWG and _is_opaque_path(
            self._scheme, self._netloc, path, authority_empty
        ):
            # "sc:a /b" has the parent "sc:a %20".
            path = _derived_opaque_path(path)
        return from_parts(
            self._scheme,
            self._netloc,
            path,
            "",
            "",
            self._mode,
            authority_empty,
        )

    @cached_property
    def raw_name(self) -> str:
        """The last part of raw_parts."""
        parts = self.raw_parts
        if not self._netloc:
            return parts[-1]
        parts = parts[1:]
        return parts[-1] if parts else ""

    @cached_property
    def name(self) -> str:
        """The last part of parts."""
        return UNQUOTER(self.raw_name)

    @cached_property
    def raw_suffix(self) -> str:
        name = self.raw_name
        i = name.rfind(".")
        return name[i:] if 0 < i < len(name) - 1 else ""

    @cached_property
    def suffix(self) -> str:
        return UNQUOTER(self.raw_suffix)

    @cached_property
    def raw_suffixes(self) -> tuple[str, ...]:
        name = self.raw_name
        if name.endswith("."):
            return ()
        name = name.lstrip(".")
        return tuple("." + suffix for suffix in name.split(".")[1:])

    @cached_property
    def suffixes(self) -> tuple[str, ...]:
        return tuple(UNQUOTER(suffix) for suffix in self.raw_suffixes)

    def _make_child(self, paths: "Sequence[str]", encoded: bool = False) -> "URL":
        """
        add paths to self._path, accounting for absolute vs relative paths,
        keep existing, but do not create new, empty segments
        """
        parsed: list[str] = []
        needs_normalize: bool = False
        if (
            self._scheme == "file"
            and self._mode is _WHATWG
            and self._path in ("", "/")
            and paths
            and not encoded
        ):
            # The first segment of a file URL can be a drive letter, see
            # normalize_drive_letter().
            paths = [normalize_drive_letter(paths[0]), *paths[1:]]
        for idx, path in enumerate(reversed(paths)):
            # empty segment of last is not removed
            last = idx == 0
            if path and path[0] == "/":
                raise ValueError(
                    f"Appending path {path!r} starting from slash is forbidden"
                )
            # We need to quote the path if it is not already encoded
            # This cannot be done at the end because the existing
            # path is already quoted and we do not want to double quote
            # the existing path.
            path = path if encoded else PATH_QUOTER(path)
            needs_normalize |= "." in path
            segments = path.split("/")
            segments.reverse()
            # remove trailing empty segment for all but the last path
            parsed += segments[1:] if not last and segments[0] == "" else segments

        if (path := self._path) and (old_segments := path.split("/")):
            # If the old path ends with a slash, the last segment is an empty string
            # and should be removed before adding the new path segments.
            old = old_segments[:-1] if old_segments[-1] == "" else old_segments
            old.reverse()
            parsed += old

        # If the netloc is present, inject a leading slash when adding a
        # path to an absolute URL where there was none before.
        netloc = self._netloc
        authority_empty = self._empty & EMPTY_AUTHORITY
        # A file URL has an authority in WHATWG mode, also an empty one.
        has_authority = (
            netloc
            or authority_empty
            or (self._scheme == "file" and self._mode is _WHATWG)
        )
        if has_authority and parsed and parsed[-1] != "":
            parsed.append("")

        parsed.reverse()
        if not has_authority or not needs_normalize:
            path = "/".join(parsed)
            if not netloc and self._scheme:
                _check_special_authority_path(self._scheme, path, self._mode)
            if needs_normalize and self._scheme and self._mode is not _WHATWG:
                # Without an authority, as the parser does in RFC 3986 mode.
                path = remove_dot_segments(path)
            return from_parts(
                self._scheme,
                netloc,
                path,
                "",
                "",
                self._mode,
                authority_empty,
            )

        if self._scheme == "file" and self._mode is _WHATWG:
            # Keep the drive letter, as the parser does.
            path = normalize_file_path("/".join(parsed))
        else:
            path = "/".join(normalize_path_segments(parsed))
        # If normalizing the path segments removed the leading slash, add it back.
        if path and path[0] != "/":
            path = f"/{path}"
        if not netloc and self._scheme:
            _check_special_authority_path(self._scheme, path, self._mode)
        return from_parts(
            self._scheme, netloc, path, "", "", self._mode, authority_empty
        )

    def with_scheme(self, scheme: str) -> "URL":
        """Return a new URL with scheme replaced."""
        # N.B. doesn't cleanup query/fragment
        if not isinstance(scheme, str):
            raise TypeError("Invalid scheme type")
        lower_scheme = scheme.lower()
        netloc = self._netloc
        if not netloc and lower_scheme in SCHEME_REQUIRES_HOST:
            msg = (
                "scheme replacement is not allowed for "
                f"relative URLs for the {lower_scheme} scheme"
            )
            raise ValueError(msg)
        if lower_scheme == "file" or (self._scheme not in SPECIAL_SCHEMES and netloc):
            # A special scheme in WHATWG mode had its host parsed already, but
            # only for a file URL is "localhost" dropped, and the path of a
            # file URL is not empty.
            return _moved_url(self, lower_scheme, self._mode)
        if (
            not lower_scheme
            and self._mode is _WHATWG
            and _is_opaque_path(self._scheme, netloc, self._path, self._empty)
        ):
            # A relative reference has no opaque path, see _is_opaque_path().
            return from_parts(
                "",
                netloc,
                _WHATWG_OPAQUE_ONLY_RE.sub(_pct_encode_match, self._path),
                self._query,
                self._fragment,
                self._mode,
                self._empty,
            )
        return from_parts(
            lower_scheme,
            netloc,
            self._path,
            self._query,
            self._fragment,
            self._mode,
            self._empty,
        )

    def with_user(self, user: str | None) -> "URL":
        """Return a new URL with user replaced.

        Autoencode user if needed.

        Clear user/password if user is None.

        """
        # N.B. doesn't cleanup query/fragment
        if user:
            if not isinstance(user, str):
                raise TypeError("Invalid user type")
            user = QUOTER(user)
            if (";" in user or "=" in user) and self._mode is _WHATWG:
                # Inlined quote_userinfo(), with_user() is a benchmarked path.
                user = user.replace(";", "%3B").replace("=", "%3D")
            password = self.raw_password
        elif user is None:
            password = None
        elif isinstance(user, str):
            # An empty user keeps the empty userinfo in RFC 3986 mode,
            # "http://@h"; WHATWG has none, see make_netloc().
            if self._mode is _WHATWG:
                user = None
            password = self.raw_password
        else:
            raise TypeError("Invalid user type")
        if not (netloc := self._netloc):
            raise ValueError("user replacement is not allowed for relative URLs")
        encoded_host = self.host_subcomponent or ""
        netloc = make_netloc(user, password, encoded_host, self.explicit_port)
        if self._scheme == "file" and self._mode is _WHATWG:
            _check_whatwg_file_authority(netloc)
        return from_parts(
            self._scheme,
            netloc,
            self._path,
            self._query,
            self._fragment,
            self._mode,
            self._empty,
        )

    def with_password(self, password: str | None) -> "URL":
        """Return a new URL with password replaced.

        Autoencode password if needed.

        Clear password if argument is None.

        """
        # N.B. doesn't cleanup query/fragment
        if password is None:
            pass
        elif isinstance(password, str):
            if password:
                password = QUOTER(password)
                if (";" in password or "=" in password) and self._mode is _WHATWG:
                    # Inlined quote_userinfo(), as in with_user().
                    password = password.replace(";", "%3B").replace("=", "%3D")
            elif self._mode is _WHATWG:
                # WHATWG has no empty password, see _encode_url().
                password = None
        else:
            raise TypeError("Invalid password type")
        if not (netloc := self._netloc):
            raise ValueError("password replacement is not allowed for relative URLs")
        encoded_host = self.host_subcomponent or ""
        port = self.explicit_port
        netloc = make_netloc(self.raw_user, password, encoded_host, port)
        if self._scheme == "file" and self._mode is _WHATWG:
            _check_whatwg_file_authority(netloc)
        return from_parts(
            self._scheme,
            netloc,
            self._path,
            self._query,
            self._fragment,
            self._mode,
            self._empty,
        )

    def with_host(self, host: str) -> "URL":
        """Return a new URL with host replaced.

        Autoencode host if needed.

        Changing host for relative URLs is not allowed, use .join()
        instead.

        """
        # N.B. doesn't cleanup query/fragment
        if not isinstance(host, str):
            raise TypeError("Invalid host type")
        if not (netloc := self._netloc):
            raise ValueError("host replacement is not allowed for relative URLs")
        if not host:
            raise ValueError("host removing is not allowed")
        if (
            self._scheme not in SPECIAL_SCHEMES
            and self._mode is _WHATWG
            and _is_opaque_host(self._scheme, host)
        ):
            encoded_host = _encode_opaque_host(host)
        else:
            encoded_host, whatwg_host, not_rfc = _encode_host(host, validate_host=True)
            if not_rfc and self._mode is not _WHATWG:
                raise ValueError(_rfc_host_error(host))
            if (
                whatwg_host is not encoded_host
                and self._mode is _WHATWG
                and (self._scheme in SPECIAL_SCHEMES or encoded_host[0] == "[")
            ):
                encoded_host = _whatwg_special_host(encoded_host, whatwg_host)
        port = self.explicit_port
        netloc = make_netloc(self.raw_user, self.raw_password, encoded_host, port)
        if self._scheme == "file" and self._mode is _WHATWG:
            # As the parser does, see _check_whatwg_file_authority().
            _check_whatwg_file_authority(netloc)
            if encoded_host == "localhost":
                return from_parts(
                    self._scheme,
                    "",
                    self._path or "/",
                    self._query,
                    self._fragment,
                    self._mode,
                    self._empty | EMPTY_AUTHORITY,
                )
        return from_parts(
            self._scheme,
            netloc,
            self._path,
            self._query,
            self._fragment,
            self._mode,
            self._empty,
        )

    def with_port(self, port: int | None) -> "URL":
        """Return a new URL with port replaced.

        Clear port to default if None is passed.

        """
        # N.B. doesn't cleanup query/fragment
        if port is not None:
            if isinstance(port, bool) or not isinstance(port, int):
                raise TypeError(f"port should be int or None, got {type(port)}")
            if not (0 <= port <= 65535):
                raise ValueError(f"port must be between 0 and 65535, got {port}")
        if not (netloc := self._netloc):
            raise ValueError("port replacement is not allowed for relative URLs")
        encoded_host = self.host_subcomponent or ""
        netloc = make_netloc(self.raw_user, self.raw_password, encoded_host, port)
        if self._scheme == "file" and self._mode is _WHATWG:
            _check_whatwg_file_authority(netloc)
        return from_parts(
            self._scheme,
            netloc,
            self._path,
            self._query,
            self._fragment,
            self._mode,
            self._empty,
        )

    def with_path(
        self,
        path: str,
        *,
        encoded: bool = False,
        keep_query: bool = False,
        keep_fragment: bool = False,
    ) -> "URL":
        """Return a new URL with path replaced."""
        netloc = self._netloc
        if not encoded:
            if "|" in path and self._scheme == "file" and self._mode is _WHATWG:
                # As the parser does, see normalize_drive_letter().
                path = normalize_drive_letter(path)
            path = PATH_QUOTER(path)
            if netloc or (self._scheme == "file" and self._mode is _WHATWG):
                # A file URL has an authority in WHATWG mode, also an empty one.
                if "." in path:
                    path = _normalize_path(path, self._scheme, self._mode)
            elif self._scheme and self._mode is not _WHATWG and "." in path:
                # Without an authority, as the parser does in RFC 3986 mode.
                path = remove_dot_segments(path)
        if not path:
            path = _empty_path(self._scheme, self._mode)
        elif path[0] != "/":
            path = f"/{path}"
        if not netloc and self._scheme:
            _check_special_authority_path(self._scheme, path, self._mode)
        query = self._query if keep_query else ""
        fragment = self._fragment if keep_fragment else ""
        if empty := self._empty:
            empty &= _kept_empty(keep_query, keep_fragment)
            return from_parts(
                self._scheme, netloc, path, query, fragment, self._mode, empty
            )
        return from_parts(self._scheme, netloc, path, query, fragment, self._mode)

    @overload
    def with_query(self, query: Query) -> "URL": ...

    @overload
    def with_query(self, **kwargs: QueryVariable) -> "URL": ...

    def with_query(self, *args: Any, **kwargs: Any) -> "URL":
        """Return a new URL with query part replaced.

        Accepts any Mapping (e.g. dict, multidict.MultiDict instances)
        or str, autoencode the argument if needed.

        A sequence of (key, value) pairs is supported as well.

        It also can take an arbitrary number of keyword arguments.

        Clear query if None is passed.

        """
        # N.B. doesn't cleanup query/fragment
        query = (get_str_query_whatwg if self._mode is _WHATWG else get_str_query)(
            *args, **kwargs
        ) or ""
        url = from_parts_uncached(
            self._scheme,
            self._netloc,
            self._path,
            query,
            self._fragment,
            self._mode,
            self._empty and self._empty & ~EMPTY_QUERY,
        )
        if "_join_path" in self._cache:
            self._keep_join_path(url)
        return url

    @overload
    def extend_query(self, query: Query) -> "URL": ...

    @overload
    def extend_query(self, **kwargs: QueryVariable) -> "URL": ...

    def extend_query(self, *args: Any, **kwargs: Any) -> "URL":
        """Return a new URL with query part combined with the existing.

        This method will not remove existing query parameters.

        Example:
        >>> url = URL('http://example.com/?a=1&b=2')
        >>> url.extend_query(a=3, c=4)
        URL('http://example.com/?a=1&b=2&a=3&c=4')
        """
        if not (
            new_query := (
                get_str_query_whatwg if self._mode is _WHATWG else get_str_query
            )(*args, **kwargs)
        ):
            return self
        if query := self._query:
            # both strings are already encoded so we can use a simple
            # string join
            query += new_query if query[-1] == "&" else f"&{new_query}"
        else:
            query = new_query
        url = from_parts_uncached(
            self._scheme,
            self._netloc,
            self._path,
            query,
            self._fragment,
            self._mode,
            self._empty and self._empty & ~EMPTY_QUERY,
        )
        if "_join_path" in self._cache:
            self._keep_join_path(url)
        return url

    @overload
    def update_query(self, query: Query) -> "URL": ...

    @overload
    def update_query(self, **kwargs: QueryVariable) -> "URL": ...

    def update_query(self, *args: Any, **kwargs: Any) -> "URL":
        """Return a new URL with query part updated.

        This method will overwrite existing query parameters.

        Example:
        >>> url = URL('http://example.com/?a=1&b=2')
        >>> url.update_query(a=3, c=4)
        URL('http://example.com/?a=3&b=2&c=4')
        """
        in_query: (
            str
            | Mapping[str, QueryVariable]
            | Sequence[tuple[str | istr, SimpleQuery]]
            | None
        )
        if kwargs:
            if args:
                msg = "Either kwargs or single query parameter must be present"
                raise ValueError(msg)
            in_query = kwargs
        elif len(args) == 1:
            in_query = args[0]
        else:
            raise ValueError("Either kwargs or single query parameter must be present")

        if in_query is None:
            query = ""
        elif not in_query:
            query = self._query
        elif isinstance(in_query, Mapping):
            qm: MultiDict[QueryVariable] = MultiDict(self._parsed_query)
            qm.update(in_query)
            query = get_str_query_from_sequence_iterable(
                qm.items(),
                (
                    WHATWG_QUERY_PART_QUOTER
                    if self._mode is _WHATWG
                    else QUERY_PART_QUOTER
                ),
            )
        elif isinstance(in_query, str):
            qstr: MultiDict[str] = MultiDict(self._parsed_query)
            qstr.update(query_to_pairs(in_query))
            query = get_str_query_from_iterable(
                qstr.items(),
                (
                    WHATWG_QUERY_PART_QUOTER
                    if self._mode is _WHATWG
                    else QUERY_PART_QUOTER
                ),
            )
        elif isinstance(in_query, (bytes, bytearray, memoryview)):
            msg = "Invalid query type: bytes, bytearray and memoryview are forbidden"
            raise TypeError(msg)
        elif isinstance(in_query, Sequence):
            # We don't expect sequence values if we're given a list of pairs
            # already; only mappings like builtin `dict` which can't have the
            # same key pointing to multiple values are allowed to use
            # `_query_seq_pairs`.
            if TYPE_CHECKING:
                in_query = cast(Sequence[tuple[str | istr, SimpleQuery]], in_query)
            qs: MultiDict[SimpleQuery] = MultiDict(self._parsed_query)
            qs.update(in_query)
            query = get_str_query_from_iterable(
                qs.items(),
                (
                    WHATWG_QUERY_PART_QUOTER
                    if self._mode is _WHATWG
                    else QUERY_PART_QUOTER
                ),
            )
        else:
            raise TypeError(
                "Invalid query type: only str, mapping or "
                "sequence of (key, value) pairs is allowed"
            )
        # An empty query stays when nothing is added, "None" removes it.
        if (empty := self._empty) and (query or in_query is None):
            empty &= ~EMPTY_QUERY
        url = from_parts_uncached(
            self._scheme,
            self._netloc,
            self._path,
            query,
            self._fragment,
            self._mode,
            empty,
        )
        if "_join_path" in self._cache:
            self._keep_join_path(url)
        return url

    def without_query_params(self, *query_params: str) -> "URL":
        """Remove some keys from query part and return new URL."""
        params_to_remove = set(query_params) & self.query.keys()
        if not params_to_remove:
            return self
        return self.with_query(
            tuple(
                (name, value)
                for name, value in self.query.items()
                if name not in params_to_remove
            )
        )

    def with_fragment(self, fragment: str | None) -> "URL":
        """Return a new URL with fragment replaced.

        Autoencode fragment if needed.

        Clear fragment to default if None is passed.

        """
        # N.B. doesn't cleanup query/fragment
        if fragment is None:
            raw_fragment = ""
        elif not isinstance(fragment, str):
            raise TypeError("Invalid fragment type")
        else:
            raw_fragment = (
                WHATWG_FRAGMENT_QUOTER if self._mode is _WHATWG else FRAGMENT_QUOTER
            )(fragment)
        if empty := self._empty:
            if self._fragment == raw_fragment and not empty & EMPTY_FRAGMENT:
                return self
            empty &= ~EMPTY_FRAGMENT
        elif self._fragment == raw_fragment:
            return self
        if "_join_path" in self._cache:
            # from_parts() may return a shared URL, which must not get it.
            url = from_parts_uncached(
                self._scheme,
                self._netloc,
                self._path,
                self._query,
                raw_fragment,
                self._mode,
                empty,
            )
            self._keep_join_path(url)
            return url
        return from_parts(
            self._scheme,
            self._netloc,
            self._path,
            self._query,
            raw_fragment,
            self._mode,
            empty,
        )

    def with_name(
        self,
        name: str,
        *,
        keep_query: bool = False,
        keep_fragment: bool = False,
    ) -> "URL":
        """Return a new URL with name (last part of path) replaced.

        Query and fragment parts are cleaned up.

        Name is encoded if needed.

        """
        # N.B. DOES cleanup query/fragment
        if not isinstance(name, str):
            raise TypeError("Invalid name type")
        if "/" in name:
            raise ValueError("Slash in name is not allowed")
        name = PATH_QUOTER(name)
        if name in (".", ".."):
            raise ValueError(". and .. values are forbidden")
        parts = list(self.raw_parts)
        netloc = self._netloc
        if netloc or self._empty & EMPTY_AUTHORITY:
            if len(parts) == 1:
                parts.append(name)
            else:
                parts[-1] = name
            parts[0] = ""  # replace leading '/'
        else:
            parts[-1] = name
            if parts[0] == "/":
                parts[0] = ""  # replace leading '/'

        path = "/".join(parts)
        if not netloc and self._scheme:
            _check_special_authority_path(self._scheme, path, self._mode)
        query = self._query if keep_query else ""
        fragment = self._fragment if keep_fragment else ""
        if empty := self._empty:
            empty &= _kept_empty(keep_query, keep_fragment)
            return from_parts(
                self._scheme, netloc, path, query, fragment, self._mode, empty
            )
        return from_parts(self._scheme, netloc, path, query, fragment, self._mode)

    def with_suffix(
        self,
        suffix: str = "",
        *,
        keep_query: bool = False,
        keep_fragment: bool = False,
    ) -> "URL":
        """Return a new URL with suffix (file extension of name) replaced.

        If suffix is an empty string (the default), remove the suffix from the URL.

        Query and fragment parts are cleaned up.

        suffix is encoded if needed.
        """
        if not isinstance(suffix, str):
            raise TypeError("Invalid suffix type")
        if suffix:
            if suffix[0] != "." or suffix == "." or "/" in suffix:
                raise ValueError(f"Invalid suffix {suffix!r}")
        name = self.raw_name
        if not name:
            raise ValueError(f"{self!r} has an empty name")
        old_suffix = self.raw_suffix
        suffix = PATH_QUOTER(suffix)
        name = name + suffix if not old_suffix else name[: -len(old_suffix)] + suffix
        if name in (".", ".."):
            raise ValueError(". and .. values are forbidden")
        parts = list(self.raw_parts)
        netloc = self._netloc
        if netloc or self._empty & EMPTY_AUTHORITY:
            if len(parts) == 1:
                parts.append(name)
            else:
                parts[-1] = name
            parts[0] = ""  # replace leading '/'
        else:
            parts[-1] = name
            if parts[0] == "/":
                parts[0] = ""  # replace leading '/'

        path = "/".join(parts)
        if self._mode is _WHATWG and _is_opaque_path(
            self._scheme, netloc, path, self._empty
        ):
            # "sc:a .txt" without its suffix is "sc:a %20".
            path = _derived_opaque_path(path)
        query = self._query if keep_query else ""
        fragment = self._fragment if keep_fragment else ""
        if empty := self._empty:
            empty &= _kept_empty(keep_query, keep_fragment)
            return from_parts(
                self._scheme,
                netloc,
                path,
                query,
                fragment,
                self._mode,
                empty,
            )
        return from_parts(self._scheme, netloc, path, query, fragment, self._mode)

    def join(self, url: "URL") -> "URL":
        """Join URLs

        Construct a full (“absolute”) URL by combining a “base URL”
        (self) with another URL (url).

        Informally, this uses components of the base URL, in
        particular the addressing scheme, the network location and
        (part of) the path, to provide missing components in the
        relative URL.

        """
        if type(url) is not URL:
            raise TypeError("url should be URL")

        scheme = url._scheme or self._scheme
        # A reference with a scheme is used as is (RFC 3986 section 5.2.2).
        # In WHATWG mode "http:g" is still resolved against an http base, the
        # backward-compatible behavior RFC 3986 section 5.4.2 permits.
        if scheme != self._scheme or (
            url._scheme and (scheme not in USES_RELATIVE or self._mode is not _WHATWG)
        ):
            if (
                not url._netloc
                and self._mode is _WHATWG
                and scheme != self._scheme
                and scheme in SCHEME_REQUIRES_HOST
            ):
                # "http:" and "http:?q" are references to an http base only;
                # against any other base WHATWG reads them as absolute URLs
                # without a host and fails.
                raise ValueError(
                    f"Invalid URL: host is required for absolute urls"
                    f" with the {scheme} scheme"
                )
            # The result follows the base URL's compatibility mode.
            return url if url._mode is self._mode else URL(url, mode=self._mode)
        if self._mode is not _WHATWG and url._mode is _WHATWG:
            # RFC 3986 mode does not allow what WHATWG mode keeps as written.
            url = _rfc_reference(url)
        elif url._scheme and _is_opaque_path(
            url._scheme, url._netloc, url._path, url._empty
        ):
            # "svn:a b" against "svn://h/" is merged as "svn://h/a%20b".
            url = _hierarchical_reference(url)

        if (
            not self._netloc
            and self._mode is _WHATWG
            and not url._scheme
            and self._scheme
            and self._scheme not in SPECIAL_SCHEMES
            and not self._empty & EMPTY_AUTHORITY
            and self._path[:1] != "/"
            and (
                url._netloc
                or url._path
                or url._query
                or url._empty & ~EMPTY_FRAGMENT
                or not (url._fragment or url._empty & EMPTY_FRAGMENT)
            )
        ):
            # WHATWG resolves only a fragment against a base with an opaque
            # path, such as "sc:sd" or "mailto:a@b"; RFC 3986 section 5.2.2
            # merges the paths ("i" against "sc:sd" is "sc:i").
            raise ValueError(
                f"Invalid URL: cannot resolve {str(url)!r} against"
                f" {str(self)!r}, which has an opaque path"
            )

        if "_join_path" in url._cache:
            join_path = url._cache["_join_path"]
            if url._netloc and url._scheme:
                # "http:g" was parsed in WHATWG mode as "http://g/", but
                # against an http base it is the relative reference "g".
                url = from_parts(
                    scheme,
                    "",
                    join_path,
                    url._query,
                    url._fragment,
                    url._mode,
                    url._empty,
                )
            elif url._scheme:
                # "file:a/../b", a rootless file path with dot segments, or
                # "file:" and "file:?q" without a path, see _encode_url().
                url = from_parts(
                    scheme,
                    "",
                    join_path,
                    url._query,
                    url._fragment,
                    url._mode,
                    url._empty & ~EMPTY_AUTHORITY,
                )
            elif scheme == "file" and self._mode is _WHATWG:
                # WHATWG reads a reference against a file URL in the file
                # state, as it reads one with the "file:" scheme; there "C|"
                # is the drive letter "C:" and "//C:" is no authority.
                # "#" keeps a space before the query, which URL() would strip.
                ref = encode_url(f"file:{join_path}#")
                ref_path = ref._path
                ref_empty = ref._empty & EMPTY_AUTHORITY
                if (rootless := ref._cache.get("_join_path")) is not None:
                    # "C|" is "file:///C:", but as a reference its path is
                    # the rootless "C:", see _encode_url().
                    ref_path = rootless
                    ref_empty = 0
                url = from_parts(
                    scheme,
                    ref._netloc,
                    ref_path,
                    url._query,
                    url._fragment,
                    url._mode,
                    ref_empty | url._empty & ~EMPTY_AUTHORITY,
                )
            elif _is_pipe_drive_authority(join_path):
                raise ValueError(
                    f"Invalid URL: {join_path!r} has a drive letter for an"
                    f" authority, which only a file URL accepts"
                )
            elif url._empty & EMPTY_AUTHORITY and scheme in SCHEME_REQUIRES_HOST:
                # "///h/p" with "%" or "[" in it, see _encode_url().
                return self._join_empty_host(url, scheme, join_path)
            elif scheme in SPECIAL_SCHEMES and self._mode is _WHATWG:
                # A relative reference with "\\" (see _backslashes()); the
                # query and the fragment may have changed since it was parsed.
                ref = encode_url(join_path)
                if not ref._netloc and ref._empty & EMPTY_AUTHORITY:
                    # "/\\/h/p" is "///h/p", see _join_empty_host().
                    return self._join_empty_host(
                        url, scheme, ref._cache.get("_join_path", ref._path)
                    )
                url = from_parts(
                    ref._scheme,
                    ref._netloc,
                    ref._path,
                    url._query,
                    url._fragment,
                    url._mode,
                    ref._empty & EMPTY_AUTHORITY | url._empty,
                )

        if url._empty or self._empty:
            return self._join_with_empty(url, scheme)

        if join_netloc := url._netloc:
            join_path = url._path
            join_empty = 0
            if not url._scheme or url._mode is not _WHATWG:
                # A schemeless or RFC-mode reference had no WHATWG host check.
                join_netloc, join_path, join_empty = _moved_parts(
                    url, scheme, self._mode, 0
                )
            if "\\" in join_path:
                join_path = _reference_path(join_path, scheme, join_netloc, self._mode)
            return from_parts(
                scheme,
                join_netloc,
                join_path,
                url._query,
                url._fragment,
                self._mode,
                join_empty,
            )

        orig_path = self._path
        if join_path := url._path:
            if "\\" in join_path:
                join_path = _reference_path(join_path, scheme, self._netloc, self._mode)
            if scheme == "file" and self._mode is _WHATWG:
                path = _file_join_path(orig_path, join_path)
            else:
                if join_path[0] == "/":
                    path = join_path
                elif not orig_path:
                    path = f"/{join_path}" if self._netloc else join_path
                elif orig_path[-1] == "/":
                    path = f"{orig_path}{join_path}"
                else:
                    # Merge on the encoded base path, dropping its last
                    # segment, so percent-encoded delimiters in the base are
                    # kept as is.
                    path = orig_path[: orig_path.rfind("/") + 1] + join_path
                if "." in path:
                    path = (
                        normalize_path(path)
                        if self._netloc or self._mode is _WHATWG or not scheme
                        # RFC 3986 section 5.2.4, also for a path without a
                        # leading "/": "sd/../i" is "/i".
                        else remove_dot_segments(path)
                    )
                    if not self._netloc and self._mode is _WHATWG:
                        # "svn:.//a b/x" and "svn:d" give "svn:/a%20b/d".
                        path = _derived_opaque_path(path)
        else:
            path = orig_path

        if not self._netloc and scheme:
            _check_special_authority_path(scheme, path, self._mode)
        return from_parts(
            scheme,
            self._netloc,
            path,
            url._query if join_path or url._query else self._query,
            url._fragment,
            self._mode,
        )

    def _join_with_empty(self, url: "URL", scheme: str) -> "URL":
        """join() for URLs with empty components; the same algorithm as
        join() takes for other URLs, plus the empty component rules."""
        join_empty = url._empty
        if url._netloc or join_empty & EMPTY_AUTHORITY:
            if not url._netloc and scheme in SCHEME_REQUIRES_HOST:
                # A path edited after parsing, such as by with_name(), has
                # lost the authority as written, see _encode_url(); its "["
                # stays "%5B", which the host parser rejects.
                return self._join_empty_host(url, scheme, url._path)
            join_netloc = url._netloc
            join_path = url._path
            if not url._scheme or url._mode is not _WHATWG:
                join_netloc, join_path, join_empty = _moved_parts(
                    url, scheme, self._mode, join_empty
                )
            if "\\" in join_path:
                join_path = _reference_path(join_path, scheme, join_netloc, self._mode)
            return from_parts(
                scheme,
                join_netloc,
                join_path,
                url._query,
                url._fragment,
                self._mode,
                join_empty,
            )

        orig_path = self._path
        has_authority = self._netloc or self._empty & EMPTY_AUTHORITY
        if join_path := url._path:
            if "\\" in join_path:
                join_path = _reference_path(join_path, scheme, self._netloc, self._mode)
            if scheme == "file" and self._mode is _WHATWG:
                path = _file_join_path(orig_path, join_path)
            else:
                if join_path[0] == "/":
                    path = join_path
                elif not orig_path:
                    path = f"/{join_path}" if has_authority else join_path
                elif orig_path[-1] == "/":
                    path = f"{orig_path}{join_path}"
                else:
                    # Merge on the encoded base path, dropping its last
                    # segment, so percent-encoded delimiters in the base are
                    # kept as is.
                    path = orig_path[: orig_path.rfind("/") + 1] + join_path
                if "." in path:
                    path = (
                        normalize_path(path)
                        if has_authority or self._mode is _WHATWG or not scheme
                        # RFC 3986 section 5.2.4, also for a path without a
                        # leading "/": "sd/../i" is "/i".
                        else remove_dot_segments(path)
                    )
                    if not has_authority and self._mode is _WHATWG:
                        # "svn:.//a b/x" and "svn:d" give "svn:/a%20b/d".
                        path = _derived_opaque_path(path)
        else:
            path = orig_path

        # The query comes from the reference when it has a path or a query,
        # and the fragment always does, per RFC 3986 section 5.2.2.
        if join_path or url._query or join_empty & EMPTY_QUERY:
            query = url._query
            query_empty = join_empty & EMPTY_QUERY
        else:
            query = self._query
            query_empty = self._empty & EMPTY_QUERY
        if not self._netloc and scheme:
            _check_special_authority_path(scheme, path, self._mode)
        return from_parts(
            scheme,
            self._netloc,
            path,
            query,
            url._fragment,
            self._mode,
            self._empty & EMPTY_AUTHORITY | query_empty | join_empty & EMPTY_FRAGMENT,
        )

    def _join_empty_host(self, url: "URL", scheme: str, path: str) -> "URL":
        """join() for a reference with an empty authority, such as "///a",
        against a base whose scheme needs a host.

        RFC 3986 section 5.2.2 takes the empty authority of the reference,
        which RFC 9110 section 4.2.1 rejects for http, so RFC 3986 mode
        fails as it does on "http:///a". The WHATWG parser reads such a
        reference in the special authority ignore slashes state, where the
        host follows the slashes: "///a/b" is "http://a/b" and "//" fails.
        path is the path of the reference, as written when the path quoter
        would have changed its authority part, see _encode_url().
        """
        if self._mode is not _WHATWG:
            raise ValueError(
                f"Invalid URL: joining {str(url)!r} gives an empty host,"
                f" which the {scheme} scheme does not allow"
            )
        # "#" keeps a space before the query, which URL() would strip.
        joined = URL(f"{scheme}://{path.lstrip('/')}#")
        return from_parts(
            scheme,
            joined._netloc,
            joined._path,
            url._query,
            url._fragment,
            self._mode,
            url._empty & ~EMPTY_AUTHORITY,
        )

    def joinpath(self, *other: str, encoded: bool = False) -> "URL":
        """Return a new URL with the elements in other appended to the path."""
        return self._make_child(other, encoded=encoded)

    def human_repr(self) -> str:
        """Return decoded human readable string for URL representation."""
        user = human_quote(self.user, "#/:?@[]\\")
        password = human_quote(self.password, "#/:?@[]\\")
        if (host := self.host) and ":" in host and host[-1] != "]":
            # An IPv6 zone identifier stays percent-encoded, which is the
            # only form the parser accepts.
            host = f"[{self.raw_host}]" if "%" in host else f"[{host}]"
        elif (
            self._scheme not in SPECIAL_SCHEMES
            and host
            and host is not (raw_host := self.raw_host)
        ):
            # A decoded opaque host that the parser would reject, such as
            # "a\uff0fb", whose NFKC form has a "/", stays percent-encoded.
            try:
                _check_netloc(host)
            except ValueError:
                host = raw_host
        # A "\\" written as is and "%5C" both stay as they are, see
        # _keeps_backslash(), as do "[" and "%5B" and the others that WHATWG
        # mode keeps, see WHATWG_PATH_CHARS, and the escapes of reserved
        # characters, see _HUMAN_PATH_PCT_RE. An empty path stays empty where
        # str() keeps it so, see __str__().
        # An opaque path keeps " " and others as written, and their escapes
        # too, see WHATWG_OPAQUE_PATH_CHARS.
        path_pct_re = _HUMAN_PATH_PCT_RE
        if (
            "%" in self._path
            and self._mode is _WHATWG
            and _is_opaque_path(self._scheme, self._netloc, self._path, self._empty)
        ):
            path_pct_re = _HUMAN_OPAQUE_PATH_PCT_RE
        if (
            "%" in self._path
            and path_pct_re.search(self._path)
            or "\\" in self._path
            and _keeps_backslash(self._scheme, self._netloc, self._mode)
        ):
            path: str | None = _human_kept(self._path, "#?", path_pct_re)
        elif (
            self._path
            or self._scheme in SPECIAL_SCHEMES
            or not self._scheme
            or self._scheme.lower() in SPECIAL_SCHEMES
        ):
            path = human_quote(self.path, "#?\\")
        else:
            path = ""
        if TYPE_CHECKING:
            assert path is not None
        if not self._scheme and not self._netloc:
            path = _encode_relative_colon(path, self._mode)
        if not self._query:
            query_string = ""
        elif (
            "%" in self._query
            and ("%3" in self._query or _WHATWG_QUERY_PCT_RE.search(self._query))
            or ";" in self._query
        ):
            query_string = _human_query(self._query)
        else:
            # A name without "=" and an empty pair stay as they are written,
            # "?a&&b" is not "?a=&b=", see _human_query(). The query has
            # the pairs that are not empty, in order.
            pairs = iter(self.query.items())
            query_parts: list[str] = []
            for raw_pair in self._query.split("&"):
                if not raw_pair:
                    query_parts.append("")
                    continue
                k, v = next(pairs)
                if (equals := raw_pair.count("=")) > 1:
                    # "=" in a value stays as it is written, see _human_pair().
                    query_parts.append(_human_pair(raw_pair))
                    continue
                k = cast(str, human_quote(k, "#&+;="))
                if equals:
                    query_parts.append(f"{k}={human_quote(v, '#&+;=')}")
                else:
                    query_parts.append(k)
            query_string = "&".join(query_parts)
        if "%" in self._fragment and _WHATWG_FRAGMENT_PCT_RE.search(self._fragment):
            fragment: str | None = _human_kept(
                self._fragment, "", _WHATWG_FRAGMENT_PCT_RE
            )
        else:
            fragment = human_quote(self.fragment, "")
        if TYPE_CHECKING:
            assert fragment is not None
        if host is None and self._netloc:
            host = ""  # an authority without a host, e.g. "user@:8080"
        netloc = make_netloc(user, password, host, self.explicit_port)
        if empty := self._str_empty:
            human = unsplit_result_empty(
                self._scheme, netloc, path, query_string, fragment, empty
            )
        else:
            human = unsplit_result(self._scheme, netloc, path, query_string, fragment)
        if human and (human[-1] == " " or human[0] == " "):
            return _human_edge_spaces(self, human)
        return human

    if HAS_PYDANTIC:
        # Borrowed from https://docs.pydantic.dev/latest/concepts/types/#handling-third-party-types
        @classmethod
        def __get_pydantic_json_schema__(
            cls,
            core_schema: "CoreSchema",
            handler: "GetJsonSchemaHandler",
        ) -> "JsonSchemaValue":
            field_schema: dict[str, Any] = {}
            field_schema.update(type="string", format="uri")
            return field_schema

        @classmethod
        def __get_pydantic_core_schema__(
            cls,
            source_type: type[Self] | type[str],
            handler: "GetCoreSchemaHandler",
        ) -> "CoreSchema":
            # Lazy import: pulling in pydantic_core at module load time
            # increases yarl's import cost 3-7x for users who don't use
            # pydantic. Keep this import function-scoped.
            from pydantic_core import core_schema  # noqa: PLC0415

            from_str_schema = core_schema.chain_schema(
                [
                    core_schema.str_schema(),
                    core_schema.no_info_plain_validator_function(URL),
                ]
            )

            return core_schema.json_or_python_schema(
                json_schema=from_str_schema,
                python_schema=core_schema.union_schema(
                    [
                        # check if it's an instance first before doing any further work
                        core_schema.is_instance_schema(URL),
                        from_str_schema,
                    ]
                ),
                serialization=core_schema.plain_serializer_function_ser_schema(str),
            )


_DEFAULT_IDNA_SIZE = 256
_DEFAULT_ENCODE_SIZE = 512


@lru_cache(_DEFAULT_IDNA_SIZE)
def _idna_decode(raw: str) -> str:
    try:
        return idna.decode(raw.encode("ascii"))
    except UnicodeError:  # e.g. '::1'
        if _WHATWG_ONLY_HOST_RE.search(raw):
            # IDNA2008 rejects the whole host for one label with "{", see
            # _idna_encode_labels().
            return ".".join(map(_idna_decode_label, raw.split(".")))
        return raw.encode("ascii").decode("idna")


def _idna_decode_label(label: str) -> str:
    """Decode a label of a host that has '"', "`", "{" or "}".

    A label with them is decoded from Punycode without the IDNA checks, as
    _idna_encode_labels() encodes it; IDNA2003 would map "faß{b}" to
    "fass{b}" and fail to round-trip.
    """
    if not _WHATWG_ONLY_HOST_RE.search(label):
        return _idna_decode(label)
    if label[:4] == "xn--":
        try:
            return label[4:].encode("ascii").decode("punycode")
        except UnicodeError:
            pass
    return label


@lru_cache(_DEFAULT_IDNA_SIZE)
def _idna_encode(host: str) -> tuple[str, bool]:
    """Encode a host with IDNA2008 and UTS #46, or else with IDNA2003.

    The flag tells if the IDNA2003 fallback was needed, which RFC 3986 mode
    rejects.
    """
    try:
        return idna.encode(host, uts46=True).decode("ascii"), False
    except UnicodeError:
        try:
            mapped = idna.uts46_remap(host, std3_rules=False, transitional=False)
        except UnicodeError:
            mapped = ""
        if _WHATWG_ONLY_HOST_RE.search(mapped):
            return _idna_encode_labels(mapped), True
        return host.encode("idna").decode("ascii"), True


def _idna_encode_labels(mapped: str) -> str:
    """Encode a host mapped with UTS #46 that has '"', "`", "{" or "}".

    IDNA2008 rejects a label with them, which UTS #46 accepts without
    UseSTD3ASCIIRules, as WHATWG uses it. Such a label is encoded with
    Punycode, the other labels one by one; IDNA2003, the fallback for the
    whole host, would turn "faß" into "fass" where WHATWG has "xn--fa-hia".
    """
    return ".".join(
        label
        if label.isascii()
        else _idna_encode(label)[0]
        if not _WHATWG_ONLY_HOST_RE.search(label)
        else _punycode_label(label)
        for label in mapped.split(".")
    )


def _punycode_label(label: str) -> str:
    """Encode a label with Punycode after the checks UTS #46 makes.

    The label must not start with a combining mark and must follow the
    bidi rule of RFC 5893, as WHATWG has CheckBidi set: "x{א}" fails.
    """
    idna.check_initial_combiner(label)
    idna.check_bidi(label)
    return "xn--" + label.encode("punycode").decode("ascii")


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
# A host that ends in a number ends in one of these; most hosts do not.
_NUMERIC_HOST_TAIL = frozenset("0123456789abcdefxABCDEFX.")


# The characters that WHATWG mode keeps as written in each component and
# RFC 3986 mode does not allow, see WHATWG_PATH_CHARS, and their escapes in
# either case: encoded=True keeps "%5b".
_WHATWG_PATH_CHARS_RE = re.compile(f"[{re.escape(WHATWG_PATH_CHARS)}]")
_WHATWG_QUERY_CHARS_RE = re.compile(f"[{re.escape(WHATWG_QUERY_CHARS)}]")
_WHATWG_FRAGMENT_CHARS_RE = re.compile(f"[{re.escape(WHATWG_FRAGMENT_CHARS)}]")
# The path also keeps the escapes of the RFC 3986 reserved characters that
# it allows as written ("/", ":", "@" and the sub-delims): decoding one
# gives a different URL, as "a%2Fb" is a single segment and "a/b" two.
_HUMAN_PATH_PCT_RE = re.compile(
    "(%(?:2[146-9A-CF]|3[AB]|3D|40|5[B-D]|7C))", re.IGNORECASE
)
_WHATWG_QUERY_PCT_RE = re.compile("(%(?:5[B-E]|60|7[B-D]))", re.IGNORECASE)
# The escapes that human_repr() keeps in the query: those above, "%3B" and
# "%3D", whose decoded ";" and "=" would read as written ones.
_HUMAN_QUERY_PCT_RE = re.compile("(%(?:3[BD]|5[B-E]|60|7[B-D]))", re.IGNORECASE)
_WHATWG_FRAGMENT_PCT_RE = re.compile("(%(?:23|5[B-E]|7[B-D]))", re.IGNORECASE)
# An opaque path keeps more, see WHATWG_OPAQUE_PATH_CHARS; only an opaque
# path can have the characters _WHATWG_OPAQUE_ONLY_RE matches as written.
_WHATWG_OPAQUE_PATH_CHARS_RE = re.compile(f"[{re.escape(WHATWG_OPAQUE_PATH_CHARS)}]")
_WHATWG_OPAQUE_ONLY_RE = re.compile('[ "<>^`{}]')
# The escapes that human_repr() keeps in an opaque path: those above and
# the reserved ones that _HUMAN_PATH_PCT_RE keeps.
_HUMAN_OPAQUE_PATH_PCT_RE = re.compile(
    "(%(?:2[0-246-9A-CF]|3[A-E]|40|5[B-E]|60|7[B-D]))", re.IGNORECASE
)


def _pct_encode_match(match: "re.Match[str]") -> str:
    return f"%{ord(match[0]):02X}"


def _human_kept(
    raw: str,
    unsafe: str,
    pct_re: "re.Pattern[str]",
    unquoter: Callable[[str], str] = UNQUOTER,
) -> str:
    """Decode raw for human_repr(), keeping the escapes that pct_re matches.

    WHATWG mode keeps "[" and others as written and their escapes encoded
    (see WHATWG_PATH_CHARS), so decoding an escape would change the URL.
    """
    parts = pct_re.split(raw)
    parts[::2] = [cast(str, human_quote(unquoter(part), unsafe)) for part in parts[::2]]
    return "".join(parts)


# What the decoded spaces of human_repr() are written as in a raw URL.
_SPACE_TOKEN_RE = re.compile(r"%20|\+")


def _human_edge_spaces(url: "URL", human: str) -> str:
    """Write the spaces at either end of human as they are in url.

    The parser strips the spaces around a URL string, so the decoded "+" or
    "%20" at the end of the last component, and at the start of the path of
    a relative URL, stay as they are written. They are the last and the
    first of the "+" and "%20" in the component.
    """
    if count := len(human) - len(human.rstrip(" ")):
        tokens = _SPACE_TOKEN_RE.findall(url._fragment or url._query or url._path)
        human = human[:-count] + "".join(tokens[-count:])
    if count := len(human) - len(human.lstrip(" ")):
        tokens = _SPACE_TOKEN_RE.findall(url._path)
        human = "".join(tokens[:count]) + human[count:]
    return human


def _human_query(raw: str) -> str:
    """Return the query of human_repr() for a raw query with kept escapes.

    Kept are the escapes of WHATWG mode, see _WHATWG_QUERY_PCT_RE, and the
    escapes of "=" and ";", which stay apart from a literal "=" and ";".

    The pairs are split as query_to_pairs() does, see _human_kept(). A name
    without "=" and an empty pair stay as they are written, so that the
    query of human_repr() is the same query.
    """
    return "&".join(_human_pair(pair) for pair in raw.split("&"))


def _human_pair(raw: str) -> str:
    """Return a query pair of human_repr(), see _human_query().

    The pair is split at the first "=" as query_to_pairs() does. A literal
    "=" or ";" and the escapes "%3D" and "%3B" stay as they are written, as
    do the escapes that WHATWG mode keeps, so that the pair is the same pair.
    """
    return "=".join(
        _human_kept(part, "#&+", _HUMAN_QUERY_PCT_RE, UNQUOTER_PLUS)
        for part in raw.split("=", 1)
    )


def _rfc_reference(url: "URL") -> "URL":
    """Return url, a WHATWG mode URL, with the characters that only WHATWG
    mode keeps as written encoded, for join() into an RFC 3986 mode base.
    """
    path = (
        _WHATWG_OPAQUE_PATH_CHARS_RE
        if _is_opaque_path(url._scheme, url._netloc, url._path, url._empty)
        else _WHATWG_PATH_CHARS_RE
    ).sub(_pct_encode_match, url._path)
    query = _WHATWG_QUERY_CHARS_RE.sub(_pct_encode_match, url._query)
    fragment = _WHATWG_FRAGMENT_CHARS_RE.sub(_pct_encode_match, url._fragment)
    if path is url._path and query is url._query and fragment is url._fragment:
        return url
    ref = from_parts_uncached(
        url._scheme, url._netloc, path, query, fragment, url._mode, url._empty
    )
    if "_join_path" in url._cache:
        url._keep_join_path(ref)
    return ref


def _hierarchical_reference(url: "URL") -> "URL":
    """Return url, a WHATWG mode URL with an opaque path, with the characters
    that only an opaque path keeps as written encoded, for join() to merge
    its path with the path of the base.
    """
    path = _WHATWG_OPAQUE_ONLY_RE.sub(_pct_encode_match, url._path)
    if path is url._path:
        return url
    return from_parts_uncached(
        url._scheme, url._netloc, path, url._query, url._fragment, url._mode, url._empty
    )


def _keeps_backslash(scheme: str, netloc: str, mode: Mode) -> bool:
    """Tell if the path of a URL can have "\\" as written.

    Only WHATWG mode keeps it, in the path of a URL whose scheme is not
    special and of a relative reference without an authority. A special URL
    and a network-path reference read it as "/" (see _backslashes()), and
    RFC 3986 mode rejects it, so their paths have "%5C" instead.
    """
    return mode is _WHATWG and (scheme not in SPECIAL_SCHEMES if scheme else not netloc)


def _reference_path(path: str, scheme: str, netloc: str, mode: Mode) -> str:
    """Return the path of a reference joined into a URL, see join().

    A reference keeps "\\" as written, which the URL may read as "/" or
    reject, see _keeps_backslash().
    """
    if _keeps_backslash(scheme, netloc, mode):
        return path
    return path.replace("\\", "%5C")


def _moved_url(url: "URL", scheme: str, mode: Mode) -> "URL":
    """Return url moved under scheme and mode, see _moved_parts()."""
    opaque = url._mode is _WHATWG and _is_opaque_path(
        url._scheme, url._netloc, url._path, url._empty
    )
    netloc, path, empty = _moved_parts(url, scheme, mode, url._empty)
    query = url._query
    fragment = url._fragment
    if mode is not _WHATWG and url._mode is _WHATWG:
        # RFC 3986 mode does not allow what WHATWG mode keeps as written,
        # see WHATWG_PATH_CHARS and WHATWG_OPAQUE_PATH_CHARS.
        path = (_WHATWG_OPAQUE_PATH_CHARS_RE if opaque else _WHATWG_PATH_CHARS_RE).sub(
            _pct_encode_match, path
        )
        query = _WHATWG_QUERY_CHARS_RE.sub(_pct_encode_match, query)
        fragment = _WHATWG_FRAGMENT_CHARS_RE.sub(_pct_encode_match, fragment)
    else:
        if opaque and not _is_opaque_path(scheme, netloc, path, empty):
            # "sc:a b" moved to "file:///a%20b": only an opaque path keeps
            # " " as written.
            path = _WHATWG_OPAQUE_ONLY_RE.sub(_pct_encode_match, path)
        if "\\" in path and not _keeps_backslash(scheme, netloc, mode):
            path = path.replace("\\", "%5C")
    if (
        empty & EMPTY_AUTHORITY
        and url._path[:1] != "/"
        and not (url._netloc or url._empty & EMPTY_AUTHORITY)
    ):
        # "file:", "file:?q" and "file:a" became "file:///", "file:///?q"
        # and "file:///a" in WHATWG mode, but as a reference they keep the
        # path as written, relative to the path of a file base, as the
        # parsed ones do, see _encode_url(). The cache of a from_parts() URL
        # is shared, so this one gets its own.
        join_path = url._path
        if opaque:
            join_path = _WHATWG_OPAQUE_ONLY_RE.sub(_pct_encode_match, join_path)
        moved = from_parts_uncached(scheme, netloc, path, query, fragment, mode, empty)
        moved._cache["_join_path"] = normalize_drive_letter(join_path).replace(
            "\\", "%5C"
        )
        return moved
    if scheme == url._scheme and mode is url._mode and "_join_path" in url._cache:
        # "file:a" stays itself, also as a reference.
        moved = from_parts_uncached(scheme, netloc, path, query, fragment, mode, empty)
        url._keep_join_path(moved)
        return moved
    return from_parts(scheme, netloc, path, query, fragment, mode, empty)


def _moved_parts(
    url: "URL", scheme: str, mode: Mode, empty: int
) -> tuple[str, str, int]:
    """Return the netloc, path and empty mask of url moved under scheme and mode.

    with_scheme(), join() and a change of mode can move a host that was
    parsed under another scheme or mode into a special-scheme WHATWG URL,
    where the host is percent-decoded and lowercased and one that ends in a
    number is parsed as an IPv4 address. The opaque host of a non-special
    WHATWG URL is kept under another non-special scheme, and validated as a
    domain under a special one. An RFC 3986 mode URL moved into WHATWG mode
    also loses an empty password and an empty userinfo, see
    _drop_empty_password(). A file URL also loses "localhost" and must not
    have userinfo or a port, see _check_whatwg_file_authority(), and reads a
    drive letter in the authority as the start of the path.
    """
    netloc = url._netloc
    if mode is not _WHATWG:
        return netloc, url._path, empty
    if not netloc:
        if scheme == "file" and (
            url._path[:1] != "/" or "|" in url._path or "." in url._path
        ):
            # A file URL has an authority and an absolute path without dot
            # segments, "/" at least, as the parser gives for "file:",
            # "file:a", "file:C|/a" and "file:/a/..", see _encode_url().
            if (path := url._path)[:1] != "/":
                path = f"/{path}"
                empty |= EMPTY_AUTHORITY
            path = normalize_drive_letter(path)
            if "." in path:
                path = normalize_file_path(path)
            return "", path, empty
        if url._path and scheme:
            _check_special_authority_path(scheme, url._path, mode)
        return netloc, url._path, empty
    host = url.raw_host
    if (scheme in SPECIAL_SCHEMES or "[" in netloc) and host:
        # The WHATWG host is cached with the encoding of the host. An opaque
        # host was not checked as a domain, see _encode_opaque_host().
        encoded, whatwg_host, _ = _encode_host(
            host,
            url._mode is _WHATWG
            and url._scheme not in SPECIAL_SCHEMES
            and _is_opaque_host(url._scheme, host),
        )
        if whatwg_host is not encoded:
            host = _whatwg_special_host(encoded, whatwg_host)
            netloc = make_netloc(
                url.raw_user, url.raw_password, host, url.explicit_port
            )
        elif encoded != host and "[" not in netloc:
            # An opaque host is not lowercased, see _encode_opaque_host().
            host = encoded
            netloc = make_netloc(
                url.raw_user, url.raw_password, host, url.explicit_port
            )
    if url._mode is not _WHATWG and "@" in netloc:
        # The userinfo of RFC 3986 mode can have ";" and "=", which WHATWG
        # mode encodes, see _whatwg_requote_userinfo().
        userinfo, _, hostport = netloc.rpartition("@")
        user, colon, password = userinfo.partition(":")
        user = _whatwg_requote_userinfo(user)
        password = _whatwg_requote_userinfo(password)
        netloc = f"{user}{colon}{password}@{hostport}"
    if ":@" in netloc or netloc[0] == "@":
        netloc = _drop_empty_password(netloc)
    if scheme == "file":
        # The netloc as written: the host above is lowercased.
        if is_drive_letter(url._netloc):
            path = _whatwg_file_drive(url._netloc, url._path)
            if "." in path:
                path = normalize_file_path(path)
            return "", path, empty | EMPTY_AUTHORITY
        _check_whatwg_file_authority(netloc)
        if host == "localhost":
            return "", url._path or "/", empty | EMPTY_AUTHORITY
        return netloc, url._path or "/", empty
    return netloc, url._path, empty


def _drop_empty_password(netloc: str) -> str:
    """Drop an empty password from an authority, as WHATWG writes it.

    WHATWG writes ":" only before a password that is not empty, and "@" only
    after a username or a password that is not empty: "a:@h" is "a@h" and
    ":@h" and "@h" are "h".
    """
    userinfo, _, hostinfo = netloc.rpartition("@")
    user, _, password = userinfo.partition(":")
    if password:
        return netloc
    return f"{user}@{hostinfo}" if user else hostinfo


def _whatwg_special_host(host: str, whatwg_host: str | None) -> str:
    """Return the host WHATWG parses a special-scheme host as.

    The WHATWG URL Standard percent-decodes the host and parses a host whose
    last label is a number, like "0x7f.1" or "example.123", as an IPv4
    address. It fails when the decoded host is not a valid domain, a label
    is not a number or a number is out of range. RFC 3986 mode accepts all
    of them as a reg-name.
    """
    if whatwg_host is None:
        if host[0] == "[":
            raise ValueError(
                f"Host {host!r} is an IPvFuture address, which the WHATWG URL"
                " Standard does not have"
            )
        if "%" in host:
            raise ValueError(f"Host {host!r} is not a valid host once percent-decoded")
        raise ValueError(f"Host {host!r} ends in a number but is not an IPv4 address")
    return whatwg_host


# The forbidden host code points of the WHATWG URL Standard, which the
# opaque-host parser rejects.
_FORBIDDEN_HOST_RE = re.compile(r"[\x00\t\n\r #/:<>?@\[\\\]^|]")
# The C0 control percent-encode set, which the opaque-host parser encodes.
_C0_CONTROL_PERCENT_ENCODE_RE = re.compile(r"[^\x20-\x7e]+")
# The percent-encoded octets of a non-ASCII host, see _decode_opaque_host().
_NON_ASCII_ESCAPES_RE = re.compile(r"(?:%[89A-Fa-f][0-9A-Fa-f])+")


def _is_opaque_host(scheme: str, host: str) -> bool:
    """Tell if the WHATWG mode host of a URL whose scheme is not special is
    an opaque host.

    The WHATWG URL Standard parses the host of a non-special URL as an opaque
    host, unless it is an IPv6 address in brackets. A relative reference has
    no scheme yet, its host is encoded as a domain. The callers check that
    the scheme is not special first, which keeps the call off the hot path;
    URL.build() keeps the scheme as given, so "HTTP" is checked here.
    """
    return (
        scheme != ""
        and ":" not in host
        and host[:1] != "["
        and scheme.lower() not in SPECIAL_SCHEMES
    )


def _encode_opaque_host(host: str) -> str:
    """Encode a host with the WHATWG opaque-host parser.

    The host is neither lowercased nor encoded with IDNA: it is rejected if
    it has a forbidden host code point and its C0 controls and non-ASCII
    code points are percent-encoded, so "sc://Ñ" is "sc://%C3%91". A "%"
    that does not start a percent-encoded octet is kept. RFC 3986 mode and
    special schemes encode a domain instead, see _encode_host().
    """
    if invalid := _FORBIDDEN_HOST_RE.search(host):
        raise ValueError(
            f"Host {host!r} cannot contain {invalid.group()!r}"
            f" (at position {invalid.start()})"
        )
    if host.isascii() and host.isprintable():
        return host
    return _C0_CONTROL_PERCENT_ENCODE_RE.sub(
        lambda match: quote(match.group(), safe=""), host
    )


def _decode_opaque_host(raw: str) -> str:
    """Decode the non-ASCII code points of an opaque host.

    The percent-encoded ASCII characters stay encoded, as does an octet that
    is not UTF-8, so that passing the result to with_host() gives the same
    host back.
    """
    if "%" not in raw:
        return raw
    return _NON_ASCII_ESCAPES_RE.sub(lambda match: UNQUOTER(match.group()), raw)


# A number with more significant digits than this in its base is at least
# 2**32, out of range for any part of an IPv4 address. Checking the length
# first keeps int() away from huge labels, which Python refuses to convert.
_IPV4_MAX_DIGITS = {16: 8, 8: 11, 10: 10}
_IPV4_OUT_OF_RANGE = 2**32


def _ipv4_number(label: str) -> int | None:
    """Parse a WHATWG IPv4 number: decimal, 0x hex or 0 octal."""
    if label[:2] in ("0x", "0X"):
        digits, base = label[2:], 16
        if not all(c in _HEX_DIGITS for c in digits):
            return None
    elif label == "" or not label.isascii() or not label.isdigit():
        return None
    elif label[0] == "0" and len(label) > 1:
        digits, base = label[1:], 8
        if "8" in digits or "9" in digits:
            return None
    else:
        digits, base = label, 10
    digits = digits.lstrip("0")
    if len(digits) > _IPV4_MAX_DIGITS[base]:
        return _IPV4_OUT_OF_RANGE
    return int(digits, base) if digits else 0


def _whatwg_numeric_host(host: str) -> str | None:
    """Return host as WHATWG sees it for a special scheme.

    A host that does not end in a number is returned as is. One that does
    is run through the WHATWG IPv4 parser: the result is the dotted-quad
    serialization, or None when parsing fails. The host must not be
    percent-encoded; see _whatwg_decoded_host.
    """
    if host[-1] not in _NUMERIC_HOST_TAIL:
        return host
    labels = host.split(".")
    if labels[-1] == "" and len(labels) > 1:
        labels.pop()
    last = labels[-1]
    if not (last.isascii() and last.isdigit()) and _ipv4_number(last) is None:
        return host
    if len(labels) > 4:
        return None
    numbers = [_ipv4_number(label) for label in labels]
    *head, tail = numbers
    if tail is None or tail >= 256 ** (5 - len(numbers)):
        return None
    address = tail
    for i, number in enumerate(head):
        if number is None or number > 255:
            return None
        address += number << (8 * (3 - i))
    return ".".join(str(address >> shift & 255) for shift in (24, 16, 8, 0))


def _whatwg_decoded_host(host: str) -> str | None:
    """Return a percent-encoded host as WHATWG sees it for a special scheme.

    The WHATWG host parser percent-decodes the host, decodes the bytes as
    UTF-8 with U+FFFD for invalid sequences and runs domain to ASCII, so
    "%e2%98%83" is "xn--n3h" and "ho%00st" fails. The result goes on to
    the IPv4 parser like any other host. None means WHATWG fails, or gives
    a host that yarl rejects anyway, like one with a default-ignorable code
    point that UTS #46 does not ignore, see _uts46_not_ignored().
    """
    decoded = unquote_to_bytes(host).decode("utf-8", "replace")
    if not decoded.isascii() and _DEFAULT_IGNORABLE_RE.search(decoded):
        if _uts46_not_ignored(decoded) is not None:
            return None
        if not (decoded := _DEFAULT_IGNORABLE_RE.sub("", decoded)):
            return None
    if decoded.isascii():
        decoded = decoded.lower()
    else:
        try:
            decoded = _idna_encode(decoded)[0]
        except UnicodeError:
            return None
    if "%" in decoded or _NOT_WHATWG_DOMAIN_RE.search(decoded):
        return None
    return _whatwg_numeric_host(decoded)


def _uts46_not_ignored(host: str) -> re.Match[str] | None:
    """Find a default-ignorable code point that UTS #46 does not ignore.

    UTS #46 maps the code points with the "ignored" status, like the soft
    hyphen U+00AD or the zero width space U+200B, to nothing, and WHATWG
    domain to ASCII drops them. Others, like the zero width joiner U+200D or
    the bidi controls, are kept or disallowed. The status comes from the
    UTS #46 table of the ``idna`` package. None means that every
    default-ignorable code point of the host is ignored.
    """
    for match in _DEFAULT_IGNORABLE_RE.finditer(host):
        try:
            if idna.uts46_remap(match.group(), std3_rules=False) == "":
                continue
        except UnicodeError:
            pass
        return match
    return None


@lru_cache(_DEFAULT_ENCODE_SIZE)
def _encode_host(
    host: str, validate_host: bool, *, reject_empty_zone: bool = True
) -> tuple[str, str | None, bool]:
    """Encode host part of URL.

    Next to the encoded host, return the host WHATWG sees for a special
    scheme, which is the encoded host itself unless the host is
    percent-encoded (see _whatwg_decoded_host), ends in a number (see
    _whatwg_numeric_host) or is an IPv6 address not written compressed, and
    a flag that tells if RFC 3986 mode rejects the host: IDNA2008 could not
    encode it, or it has a character that a WHATWG domain can have and an
    RFC 3986 reg-name cannot, like "{". Both are computed here so that the
    checks are cached with the encoding.
    """
    # If the host ends with a digit or contains a colon, its likely
    # an IP address.
    if host and (host[-1].isdigit() or ":" in host):
        # RFC 6874 spells the IPv6 zone separator as the percent-encoded
        # ``%25``; the builders also take a bare ``%`` followed by the
        # decoded zone (e.g. ``with_host("fe80::1%1")``).
        part = "%25" if host.startswith("%25", host.find("%")) else "%"
        raw_ip, sep, zone = host.partition(part)
        # If it looks like an IP, we check with _ip_compressed_version
        # and fall-through if its not an IP address. This is a performance
        # optimization to avoid parsing IP addresses as much as possible
        # because it is orders of magnitude slower than almost any other
        # operation this library does.
        # Might be an IP address, check it
        #
        # IP Addresses can look like:
        # https://datatracker.ietf.org/doc/html/rfc3986#section-3.2.2
        # - 127.0.0.1 (last character is a digit)
        # - 2001:db8::ff00:42:8329 (contains a colon)
        # - 2001:db8::ff00:42:8329%eth0 (contains a colon)
        # - [2001:db8::ff00:42:8329] (contains a colon -- brackets should
        #                             have been removed before it gets here)
        # Rare IP Address formats are not supported per:
        # https://datatracker.ietf.org/doc/html/rfc3986#section-7.4
        #
        # IP parsing is slow, so its wrapped in an LRU
        try:
            ip = ip_address(raw_ip)
        except ValueError:
            pass
        else:
            if sep and validate_host:
                if ip.version == 6:
                    if sep == "%" and not _ZONE_ID_UNSAFE_RE.search(zone):
                        # A zone identifier given after a bare "%" is
                        # decoded, as host returns it; RFC 6874 writes it
                        # as "%25" followed by the percent-encoded zone.
                        # Percent-encoded octets are kept as they are.
                        zone = _ZONE_ID_REQUOTE_RE.sub(_quote_match, zone)
                        sep = "%25"
                    bad_zone = ZONE_ID_RE.fullmatch(zone) is None
                else:
                    bad_zone = _ZONE_ID_UNSAFE_RE.search(zone) is not None
                if bad_zone or (reject_empty_zone and not zone):
                    raise ValueError("Invalid characters in zone identifier")
            # These checks should not happen in the
            # LRU to keep the cache size small
            host = ip.compressed
            if ip.version == 6:
                # RFC 3986 keeps an IPv6 address as written, lowercased per
                # section 6.2.2.1; WHATWG serializes it compressed, which is
                # the WHATWG host here, see _whatwg_special_host().
                host = f"[{host}{sep}{zone}]" if sep else f"[{host}]"
                if (written := raw_ip.lower()) != ip.compressed:
                    return f"[{written}{sep}{zone}]", host, False
            elif sep:
                # WHATWG has no zone identifiers: "%" after an IPv4 address
                # is percent-encoding in the host.
                host = f"{host}{sep}{zone}"
                return host, _whatwg_decoded_host(host), False
            return host, host, False

    # IDNA encoding is slow, skip it for ASCII-only strings
    if host.isascii():
        # Check for invalid characters explicitly; _idna_encode() does this
        # for non-ascii host names.
        host = host.lower()
        if host[:2] == "[v":
            # Only an IPvFuture address keeps its brackets up to here, see
            # split_netloc(). WHATWG has no IPvFuture, hence None.
            end = len(host) - 1
            if host[end] != "]" or IP_FUTURE_RE.fullmatch(host, 1, end) is None:
                raise ValueError(f"IPvFuture address is invalid: {host!r}")
            return host, None, False
        not_rfc = False
        if validate_host and (invalid := NOT_REG_NAME.search(host)):
            if invalid := _NOT_WHATWG_DOMAIN_RE.search(host, invalid.start()):
                value, pos, extra = invalid.group(), invalid.start(), ""
                if value == "@" or (value == ":" and "@" in host[pos:]):
                    # this looks like an authority string
                    extra = (
                        ", if the value includes a username or password, "
                        "use 'authority' instead of 'host'"
                    )
                raise ValueError(
                    f"Host {host!r} cannot contain {value!r} (at position {pos}){extra}"
                ) from None
            # The WHATWG URL Standard keeps '"', "`", "{" and "}" in a
            # domain, RFC 3986 rejects them, see _rfc_host_error().
            not_rfc = True
        if "%" in host:
            return host, _whatwg_decoded_host(host), not_rfc
        return host, host and _whatwg_numeric_host(host), not_rfc

    # IDNA/UTS-46 mapping silently deletes default-ignorable code points, which
    # turns e.g. ``e<ZWSP>vil.com`` into ``evil.com``, a different host than
    # the string the caller supplied. The WHATWG URL Standard does exactly
    # that: domain to ASCII drops the code points UTS #46 ignores. They are
    # dropped here and the flag tells RFC 3986 mode to reject the host, see
    # _rfc_host_error(). Any other default-ignorable code point is rejected
    # on every path (this runs regardless of ``validate_host`` since the
    # plain ``URL(str)`` constructor encodes with ``validate_host=False``), as
    # are the hosts with nothing left once they are dropped and the hosts
    # with ":", an IPv6 address that WHATWG parses as written. The host left
    # is checked for forbidden characters whatever ``validate_host`` says,
    # as a non-ASCII host is below, unless it is percent-encoded: WHATWG
    # checks it once decoded, see _whatwg_decoded_host(). WHATWG
    # percent-decodes before domain to ASCII, so "%" followed by a dropped
    # code point does not start an escape: such a host is rejected for any
    # scheme, as WHATWG rejects the "%" left, and the WHATWG host is decoded
    # from the host as written.
    if invalid := _DEFAULT_IGNORABLE_RE.search(host):
        if ":" not in host:
            if (not_ignored := _uts46_not_ignored(host)) is not None:
                invalid = not_ignored
            elif stripped := _DEFAULT_IGNORABLE_RE.sub("", host):
                if "%" not in stripped:
                    return *_encode_host(stripped, True)[:2], True
                decoded = unquote_to_bytes(host).decode("utf-8", "replace")
                if "%" in decoded:
                    raise ValueError(
                        f"Host {host!r} is not a valid host once percent-decoded"
                    )
                encoded, _, _ = _encode_host(
                    stripped, validate_host, reject_empty_zone=reject_empty_zone
                )
                return encoded, _whatwg_decoded_host(host), True
        raise ValueError(
            f"Host {host!r} cannot contain {invalid.group()!r} "
            f"(at position {invalid.start()})"
        ) from None
    encoded, not_rfc = _idna_encode(host)
    # IDNA uses NFKC equivalence, so normalization can expand a non-ascii
    # character into an ASCII delimiter (e.g. the fullwidth solidus U+FF0F
    # becomes '/'). split_url's _check_netloc screens '/?#@:%' but not '[',
    # ']' or '\\', so a host like ``exa［mple`` (fullwidth '[') slips
    # through the parser and _idna_encode turns it into ``exa[mple``, a netloc
    # that str(url) then renders but yarl itself rejects on re-parse. Run the
    # check on every path (like the default-ignorable check above, which also
    # ignores validate_host) so the parsed host cannot diverge from what the
    # serialized URL means.
    if invalid := NOT_REG_NAME.search(encoded):
        if invalid := _NOT_WHATWG_DOMAIN_RE.search(encoded, invalid.start()):
            raise ValueError(
                f"Host {host!r} cannot contain {invalid.group()!r} "
                f"after IDNA normalization to {encoded!r}"
            ) from None
        not_rfc = True
    # The host can be percent-encoded next to the non-ASCII code points, or
    # IDNA can map a code point to "%", like the fullwidth percent sign
    # U+FF05, which WHATWG then rejects.
    if "%" in encoded:
        return encoded, _whatwg_decoded_host(host), not_rfc
    return encoded, _whatwg_numeric_host(encoded), not_rfc


@rewrite_module
def cache_clear() -> None:
    """Clear all LRU caches."""
    _idna_encode.cache_clear()
    _idna_decode.cache_clear()
    _encode_host.cache_clear()


@rewrite_module
def cache_info() -> CacheInfo:
    """Report cache statistics."""
    return {
        "idna_encode": _idna_encode.cache_info(),
        "idna_decode": _idna_decode.cache_info(),
        "ip_address": _encode_host.cache_info(),
        "host_validate": _encode_host.cache_info(),
        "encode_host": _encode_host.cache_info(),
    }


@rewrite_module
def cache_configure(
    *,
    idna_encode_size: int | None = _DEFAULT_IDNA_SIZE,
    idna_decode_size: int | None = _DEFAULT_IDNA_SIZE,
    ip_address_size: int | None | UndefinedType = UNDEFINED,
    host_validate_size: int | None | UndefinedType = UNDEFINED,
    encode_host_size: int | None | UndefinedType = UNDEFINED,
) -> None:
    """Configure LRU cache sizes."""
    global _idna_decode, _idna_encode, _encode_host
    # ip_address_size, host_validate_size are no longer
    # used, but are kept for backwards compatibility.
    if ip_address_size is not UNDEFINED or host_validate_size is not UNDEFINED:
        warnings.warn(
            "cache_configure() no longer accepts the "
            "ip_address_size or host_validate_size arguments, "
            "they are used to set the encode_host_size instead "
            "and will be removed in the future",
            DeprecationWarning,
            stacklevel=2,
        )

    if encode_host_size is not None:
        for size in (ip_address_size, host_validate_size):
            if size is None:
                encode_host_size = None
            elif encode_host_size is UNDEFINED:
                if size is not UNDEFINED:
                    encode_host_size = size
            elif size is not UNDEFINED:
                if TYPE_CHECKING:
                    assert isinstance(size, int)
                    assert isinstance(encode_host_size, int)
                encode_host_size = max(size, encode_host_size)
        if encode_host_size is UNDEFINED:
            encode_host_size = _DEFAULT_ENCODE_SIZE

    _encode_host = lru_cache(encode_host_size)(_encode_host.__wrapped__)
    _idna_decode = lru_cache(idna_decode_size)(_idna_decode.__wrapped__)
    _idna_encode = lru_cache(idna_encode_size)(_idna_encode.__wrapped__)
