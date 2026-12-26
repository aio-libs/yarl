# cython: freethreading_compatible = True
from cpython.exc cimport PyErr_NoMemory
from cpython.mem cimport PyMem_Free, PyMem_Malloc, PyMem_Realloc
from cpython.pyport cimport PY_SSIZE_T_MAX
from cpython.unicode cimport (
    Py_UCS1,
    Py_UCS2,
    PyUnicode_1BYTE_DATA,
    PyUnicode_DATA,
    PyUnicode_1BYTE_KIND,
    PyUnicode_2BYTE_KIND,
    PyUnicode_4BYTE_KIND,
    PyUnicode_FindChar,
    PyUnicode_FromKindAndData,
    PyUnicode_GET_LENGTH,
    PyUnicode_KIND,
    PyUnicode_New,
    PyUnicode_READ,
)
from libc.stdint cimport int8_t, uint8_t, uint64_t
from libc.string cimport memcpy, memset

from string import ascii_letters, digits


cdef str SUB_DELIMS_WITHOUT_QS = "!$'()*,"
cdef str UNRESERVED = ascii_letters + digits + '-._~'
cdef str ALLOWED = UNRESERVED + SUB_DELIMS_WITHOUT_QS
cdef str QS = '+&=;'

cdef enum:
    # Output buffer on the stack for _Quoter, longer inputs use the heap
    BUF_SIZE = 8 * 1024  # 8KiB
    BYTE_TABLE_SIZE = 256  # one entry per Py_UCS1 code point

    ASCII_LIMIT = 0x80  # code points below this are ASCII
    # Bitmaps with one bit per ASCII character
    BYTE_BITS_SHIFT = 3  # log2 of the 8 bits in a byte
    BYTE_BIT_MASK = (1 << BYTE_BITS_SHIFT) - 1
    ASCII_TABLE_SIZE = ASCII_LIMIT >> BYTE_BITS_SHIFT
    HEX_DIGIT_BITS = 4
    HEX_DIGIT_MASK = (1 << HEX_DIGIT_BITS) - 1
    HEX_LETTER_VALUE = 10  # value of the hex digit A

    # UTF-8, see table 3-7 of the Unicode standard
    UTF8_2BYTE_LIMIT = 0x800  # code points below these limits use 2, 3 bytes
    UTF8_3BYTE_LIMIT = 0x10000
    MAX_CODE_POINT = 0x10FFFF
    SURROGATE_MIN = 0xD800
    SURROGATE_MAX = 0xDFFF
    UTF8_CONT_MARKER = 0x80  # 10xxxxxx
    UTF8_LEAD2_MARKER = 0xC0  # 110xxxxx
    UTF8_LEAD3_MARKER = 0xE0  # 1110xxxx
    UTF8_LEAD4_MARKER = 0xF0  # 11110xxx
    UTF8_CONT_BITS = 6
    UTF8_CONT_PAYLOAD = (1 << UTF8_CONT_BITS) - 1

    # Unquoter output buffer on the stack, longer inputs use the heap
    UCS4_BUF_SIZE = 256
    PCT_HEX_LEN = 2  # the XX in %XX
    PCT_ESCAPE_LEN = 3  # %XX

    # UTF-8 decoding, as strict as CPython's decoder
    UTF8_MAX_BYTES = 4
    UTF8_CONT_MIN = UTF8_CONT_MARKER  # continuation bytes are 10xxxxxx
    UTF8_CONT_MAX = UTF8_CONT_MARKER | UTF8_CONT_PAYLOAD
    UTF8_LEAD2_MIN = 0xC2  # 0xC0 and 0xC1 only start overlong encodings
    UTF8_LEAD2_MAX = 0xDF
    UTF8_LEAD2_PAYLOAD = 0x1F
    UTF8_LEAD3_MIN = UTF8_LEAD3_MARKER
    UTF8_LEAD3_MAX = 0xEF
    UTF8_LEAD3_PAYLOAD = 0x0F
    UTF8_LEAD4_MIN = UTF8_LEAD4_MARKER
    UTF8_LEAD4_MAX = 0xF4  # higher lead bytes encode past U+10FFFF
    UTF8_LEAD4_PAYLOAD = 0x07
    # Lead bytes that narrow the range of the byte right after them
    UTF8_LEAD_E0 = UTF8_LEAD3_MIN
    UTF8_E0_CONT_MIN = 0xA0  # E0 80..9F would be overlong
    UTF8_LEAD_ED = 0xED
    UTF8_ED_CONT_MAX = 0x9F  # ED A0..BF would be a surrogate
    UTF8_LEAD_F0 = UTF8_LEAD4_MIN
    UTF8_F0_CONT_MIN = 0x90  # F0 80..8F would be overlong
    UTF8_LEAD_F4 = UTF8_LEAD4_MAX
    UTF8_F4_CONT_MAX = 0x8F  # F4 90..BF would be past U+10FFFF
    REPLACEMENT_CHARACTER = 0xFFFD


cdef char HEX_PAIRS[BYTE_TABLE_SIZE * PCT_HEX_LEN]
cdef int8_t HEX_VALUE[ASCII_LIMIT]
cdef uint8_t ALLOWED_TABLE[ASCII_TABLE_SIZE]
cdef uint8_t ALLOWED_NOTQS_TABLE[ASCII_TABLE_SIZE]
cdef uint8_t ALLOWED_BYTES[BYTE_TABLE_SIZE]
cdef uint8_t ALLOWED_NOTQS_BYTES[BYTE_TABLE_SIZE]


cdef inline Py_UCS4 _to_hex(uint8_t v) noexcept:
    if v < HEX_LETTER_VALUE:
        return <Py_UCS4>(v + ord('0'))
    return <Py_UCS4>(v - HEX_LETTER_VALUE + ord('A'))


cdef inline int _from_hex(Py_UCS4 v) noexcept:
    if v < ASCII_LIMIT:
        return HEX_VALUE[v]
    return -1


cdef inline int _is_lower_hex(Py_UCS4 v) noexcept:
    return 'a' <= v <= 'f'


cdef inline bint _is_surrogate(Py_UCS4 ch) noexcept:
    return SURROGATE_MIN <= ch <= SURROGATE_MAX


cdef inline Py_ssize_t _skip_surrogates(
    int kind, const void *data, Py_ssize_t idx, Py_ssize_t length
) noexcept:
    # Advance past lone surrogates; they cannot be UTF-8 encoded and are
    # dropped, so they must not break up a percent escape during requoting.
    while idx < length and _is_surrogate(PyUnicode_READ(kind, data, idx)):
        idx += 1
    return idx


cdef inline long _restore_ch(Py_UCS4 d1, Py_UCS4 d2) noexcept:
    cdef int digit1 = _from_hex(d1)
    if digit1 < 0:
        return -1
    cdef int digit2 = _from_hex(d2)
    if digit2 < 0:
        return -1
    return digit1 << HEX_DIGIT_BITS | digit2


cdef inline bint bit_at(uint8_t array[], uint64_t ch) noexcept:
    return array[ch >> BYTE_BITS_SHIFT] & (1 << (ch & BYTE_BIT_MASK))


cdef inline void set_bit(uint8_t array[], uint64_t ch) noexcept:
    array[ch >> BYTE_BITS_SHIFT] |= (1 << (ch & BYTE_BIT_MASK))


memset(HEX_VALUE, -1, sizeof(HEX_VALUE))
for i in range(10):
    HEX_VALUE[ord('0') + i] = i
for i in range(6):
    HEX_VALUE[ord('A') + i] = i + HEX_LETTER_VALUE
    HEX_VALUE[ord('a') + i] = i + HEX_LETTER_VALUE

cdef const char *HEX_CHARS = "0123456789ABCDEF"
for i in range(BYTE_TABLE_SIZE):
    HEX_PAIRS[i * PCT_HEX_LEN] = HEX_CHARS[i >> HEX_DIGIT_BITS]
    HEX_PAIRS[i * PCT_HEX_LEN + 1] = HEX_CHARS[i & HEX_DIGIT_MASK]

memset(ALLOWED_TABLE, 0, sizeof(ALLOWED_TABLE))
memset(ALLOWED_NOTQS_TABLE, 0, sizeof(ALLOWED_NOTQS_TABLE))
memset(ALLOWED_BYTES, 0, sizeof(ALLOWED_BYTES))
memset(ALLOWED_NOTQS_BYTES, 0, sizeof(ALLOWED_NOTQS_BYTES))

for i in range(ASCII_LIMIT):
    if chr(i) in ALLOWED:
        set_bit(ALLOWED_TABLE, i)
        set_bit(ALLOWED_NOTQS_TABLE, i)
        ALLOWED_BYTES[i] = 1
        ALLOWED_NOTQS_BYTES[i] = 1
    if chr(i) in QS:
        set_bit(ALLOWED_NOTQS_TABLE, i)
        ALLOWED_NOTQS_BYTES[i] = 1

# ----------------- writer ---------------------------

cdef struct Writer:
    char *buf
    bint heap_allocated_buf
    Py_ssize_t size
    Py_ssize_t pos
    bint changed


cdef inline void _init_writer(Writer* writer, char* buf) noexcept:
    writer.buf = buf
    writer.heap_allocated_buf = False
    writer.size = BUF_SIZE
    writer.pos = 0
    writer.changed = 0


cdef inline void _release_writer(Writer* writer) noexcept:
    if writer.heap_allocated_buf:
        PyMem_Free(writer.buf)


cdef inline bint _completes_kept_pct(Writer* writer, Py_UCS4 ch) noexcept:
    # A kept '%' followed by the decoded hex digit ch would read as a
    # '%XX' escape that was not in the input
    if _from_hex(ch) == -1:
        return False
    if writer.pos >= 1 and writer.buf[writer.pos - 1] == b'%':
        return True
    return (
        writer.pos >= 2
        and writer.buf[writer.pos - 2] == b'%'
        and _from_hex(<Py_UCS4><uint8_t>writer.buf[writer.pos - 1]) != -1
    )


cdef int _writer_grow(Writer* writer, Py_ssize_t extra) except -1:
    cdef char *buf
    cdef Py_ssize_t needed
    cdef Py_ssize_t new_size

    if extra > PY_SSIZE_T_MAX - writer.pos:
        PyErr_NoMemory()
        return -1
    needed = writer.pos + extra
    if writer.size <= PY_SSIZE_T_MAX // 2 and writer.size * 2 > needed:
        new_size = writer.size * 2
    else:
        new_size = needed

    if not writer.heap_allocated_buf:
        buf = <char*>PyMem_Malloc(new_size)
        if buf == NULL:
            PyErr_NoMemory()
            return -1
        if writer.pos > 0:
            memcpy(buf, writer.buf, writer.pos)
        writer.heap_allocated_buf = True
    else:
        buf = <char*>PyMem_Realloc(writer.buf, new_size)
        if buf == NULL:
            PyErr_NoMemory()
            return -1
    writer.buf = buf
    writer.size = new_size
    return 0


cdef inline int _writer_reserve(Writer* writer, Py_ssize_t extra) except -1:
    if writer.size - writer.pos < extra:
        return _writer_grow(writer, extra)
    return 0


cdef inline void _write_byte_unchecked(Writer* writer, char ch) noexcept:
    writer.buf[writer.pos] = ch
    writer.pos += 1


cdef inline void _write_pct_unchecked(Writer* writer, uint8_t ch) noexcept:
    cdef char *out = writer.buf + writer.pos
    cdef Py_ssize_t offset = (<Py_ssize_t>ch) * PCT_HEX_LEN
    out[0] = b'%'
    memcpy(out + 1, HEX_PAIRS + offset, PCT_HEX_LEN)
    writer.pos += PCT_ESCAPE_LEN


cdef inline Py_ssize_t _find_unsafe(
    const uint8_t *safe_table,
    int kind,
    const void *data,
    Py_ssize_t idx,
    Py_ssize_t length,
) noexcept:
    cdef const Py_UCS1 *p1
    cdef const Py_UCS2 *p2
    cdef const Py_UCS4 *p4
    cdef Py_UCS4 ch

    if kind == PyUnicode_1BYTE_KIND:
        p1 = <const Py_UCS1*>data
        while idx + 4 <= length and (
            safe_table[p1[idx]]
            & safe_table[p1[idx + 1]]
            & safe_table[p1[idx + 2]]
            & safe_table[p1[idx + 3]]
        ):
            idx += 4
        while idx < length and safe_table[p1[idx]]:
            idx += 1
        return idx
    if kind == PyUnicode_2BYTE_KIND:
        p2 = <const Py_UCS2*>data
        while idx < length:
            ch = p2[idx]
            if ch >= ASCII_LIMIT or not safe_table[ch]:
                break
            idx += 1
        return idx
    p4 = <const Py_UCS4*>data
    while idx < length:
        ch = p4[idx]
        if ch >= ASCII_LIMIT or not safe_table[ch]:
            break
        idx += 1
    return idx


cdef inline int _write_ascii_slice(
    Writer* writer,
    int kind,
    const void *data,
    Py_ssize_t start,
    Py_ssize_t end,
) except -1:
    cdef Py_ssize_t run_len = end - start
    cdef char *out
    cdef Py_ssize_t i
    cdef const Py_UCS1 *src1
    cdef const Py_UCS2 *src2
    cdef const Py_UCS4 *src4

    _writer_reserve(writer, run_len)
    out = writer.buf + writer.pos
    if kind == PyUnicode_1BYTE_KIND:
        src1 = <const Py_UCS1*>data + start
        if run_len < 16:
            for i in range(run_len):
                out[i] = <char>src1[i]
        else:
            memcpy(out, src1, run_len)
    elif kind == PyUnicode_2BYTE_KIND:
        src2 = <const Py_UCS2*>data + start
        for i in range(run_len):
            out[i] = <char>src2[i]
    else:
        src4 = <const Py_UCS4*>data + start
        for i in range(run_len):
            out[i] = <char>src4[i]
    writer.pos += run_len
    return 0


cdef inline str _ascii_from_buffer(const char *buf, Py_ssize_t length):
    cdef str res = PyUnicode_New(length, ASCII_LIMIT - 1)
    if length > 0:
        memcpy(PyUnicode_1BYTE_DATA(res), buf, length)
    return res


cdef inline int _write_utf8(Writer* writer, Py_UCS4 symbol) except -1:
    cdef uint64_t utf = <uint64_t> symbol

    if utf < ASCII_LIMIT:
        _writer_reserve(writer, PCT_ESCAPE_LEN)
        _write_pct_unchecked(writer, <uint8_t>utf)
        writer.changed = 1
        return 0
    if utf < UTF8_2BYTE_LIMIT:
        _writer_reserve(writer, 2 * PCT_ESCAPE_LEN)
        _write_pct_unchecked(
            writer, <uint8_t>(UTF8_LEAD2_MARKER | (utf >> UTF8_CONT_BITS))
        )
        _write_pct_unchecked(
            writer, <uint8_t>(UTF8_CONT_MARKER | (utf & UTF8_CONT_PAYLOAD))
        )
        writer.changed = 1
        return 0
    if _is_surrogate(symbol):
        # lone surrogate; invalid in UTF-8 so it is dropped, matching the
        # pure-Python quoter's errors="ignore" encode. Mark the writer as
        # changed so _do_quote returns the surrogate-free buffer rather than
        # the untouched input string.
        writer.changed = 1
        return 0
    if utf < UTF8_3BYTE_LIMIT:
        _writer_reserve(writer, 3 * PCT_ESCAPE_LEN)
        _write_pct_unchecked(
            writer, <uint8_t>(UTF8_LEAD3_MARKER | (utf >> 2 * UTF8_CONT_BITS))
        )
        _write_pct_unchecked(
            writer,
            <uint8_t>(UTF8_CONT_MARKER | ((utf >> UTF8_CONT_BITS) & UTF8_CONT_PAYLOAD)),
        )
        _write_pct_unchecked(
            writer, <uint8_t>(UTF8_CONT_MARKER | (utf & UTF8_CONT_PAYLOAD))
        )
        writer.changed = 1
        return 0
    if utf > MAX_CODE_POINT:
        # symbol is too large
        return 0
    _writer_reserve(writer, 4 * PCT_ESCAPE_LEN)
    _write_pct_unchecked(
        writer, <uint8_t>(UTF8_LEAD4_MARKER | (utf >> 3 * UTF8_CONT_BITS))
    )
    _write_pct_unchecked(
        writer,
        <uint8_t>(
            UTF8_CONT_MARKER | ((utf >> 2 * UTF8_CONT_BITS) & UTF8_CONT_PAYLOAD)
        ),
    )
    _write_pct_unchecked(
        writer,
        <uint8_t>(UTF8_CONT_MARKER | ((utf >> UTF8_CONT_BITS) & UTF8_CONT_PAYLOAD)),
    )
    _write_pct_unchecked(
        writer, <uint8_t>(UTF8_CONT_MARKER | (utf & UTF8_CONT_PAYLOAD))
    )
    writer.changed = 1
    return 0


# --------------------- end writer --------------------------


cdef class _Quoter:
    cdef bint _qs
    cdef bint _requote
    cdef bint _keep_invalid_pct

    # Entries 128..255 stay 0 so Py_UCS1 bytes can index directly without a
    # range check.
    cdef uint8_t _safe_table[BYTE_TABLE_SIZE]
    cdef uint8_t _protected_table[ASCII_LIMIT]

    def __init__(
            self, *, str safe='', str protected='', bint qs=False, bint requote=True,
            bint keep_invalid_pct=False,
    ):
        cdef Py_UCS4 ch

        if keep_invalid_pct and not requote:
            raise ValueError("keep_invalid_pct requires requote")
        self._qs = qs
        self._requote = requote
        # A '%' that does not start a '%XX' escape is kept as is, as the
        # WHATWG URL Standard does, instead of being encoded as '%25'
        self._keep_invalid_pct = keep_invalid_pct

        if not self._qs:
            memcpy(self._safe_table,
                   ALLOWED_NOTQS_BYTES,
                   sizeof(self._safe_table))
        else:
            memcpy(self._safe_table,
                   ALLOWED_BYTES,
                   sizeof(self._safe_table))
        for ch in safe:
            if ord(ch) >= ASCII_LIMIT:
                raise ValueError("Only safe symbols with ORD < 128 are allowed")
            self._safe_table[ch] = 1

        memset(self._protected_table, 0, sizeof(self._protected_table))
        for ch in protected:
            if ord(ch) >= ASCII_LIMIT:
                raise ValueError("Only safe symbols with ORD < 128 are allowed")
            self._safe_table[ch] = 1
            self._protected_table[ch] = 1

        # Protected characters are in the safe table too. A safe '%' would be
        # left alone while requoting decodes '%XX', and a safe ' ' would be
        # left alone while qs turns it into '+'
        if self._requote and self._safe_table[c'%']:
            raise ValueError(
                "safe and protected cannot contain '%' when requote is enabled"
            )
        if self._qs and self._safe_table[c' ']:
            raise ValueError(
                "safe and protected cannot contain ' ' when qs is enabled"
            )

    def __call__(self, val):
        if val is None:
            return None
        if type(val) is not str:
            if not isinstance(val, str):
                raise TypeError("Argument should be str")
            # derived from str
            val = str(val)
        return self._do_quote_or_skip(<str>val)

    cdef str _do_quote_or_skip(self, str val):
        cdef Py_ssize_t length = PyUnicode_GET_LENGTH(val)
        cdef int kind = PyUnicode_KIND(val)
        cdef const void *data = PyUnicode_DATA(val)
        cdef Py_ssize_t idx = _find_unsafe(self._safe_table, kind, data, 0, length)

        # If everything in the string is in the safe
        # table and all ASCII, we can skip quoting
        if idx == length:
            return val

        return self._do_quote(val, length, kind, data, idx)

    cdef str _do_quote(
        self,
        str val,
        Py_ssize_t length,
        int kind,
        const void *data,
        Py_ssize_t idx,
    ):
        cdef char[BUF_SIZE] buffer
        cdef Writer writer
        cdef Py_UCS4 ch
        cdef Py_UCS4 d1
        cdef Py_UCS4 d2
        cdef long chl
        cdef bint surrogate_skipped
        cdef Py_ssize_t pos1
        cdef Py_ssize_t pos2
        cdef Py_ssize_t run_end
        cdef const Py_UCS1 *p1 = (
            <const Py_UCS1*>data if kind == PyUnicode_1BYTE_KIND else NULL
        )

        _init_writer(&writer, &buffer[0])
        try:
            if length > BUF_SIZE:
                _writer_reserve(&writer, length)
            if idx > 0:
                _write_ascii_slice(&writer, kind, data, 0, idx)

            while idx < length:
                if p1 != NULL:
                    ch = p1[idx]
                else:
                    ch = PyUnicode_READ(kind, data, idx)
                idx += 1
                if ch == '%' and self._requote:
                    if p1 != NULL:
                        if idx + 1 < length:
                            d1 = p1[idx]
                            d2 = p1[idx + 1]
                            chl = _restore_ch(d1, d2)
                        else:
                            chl = -1
                        surrogate_skipped = False
                        pos2 = idx + 1
                    else:
                        # Lone surrogates are dropped (see _skip_surrogates), so look
                        # through them for the two hex digits of the "%XX" escape; this
                        # keeps the C quoter consistent with the pure-Python backend,
                        # which strips surrogates before scanning.
                        pos1 = _skip_surrogates(kind, data, idx, length)
                        pos2 = _skip_surrogates(kind, data, pos1 + 1, length)
                        if pos2 < length:
                            d1 = PyUnicode_READ(kind, data, pos1)
                            d2 = PyUnicode_READ(kind, data, pos2)
                            chl = _restore_ch(d1, d2)
                        else:
                            chl = -1
                        surrogate_skipped = pos1 != idx or pos2 != pos1 + 1
                    if chl != -1:
                        ch = <Py_UCS4>chl
                        idx = pos2 + 1
                        if (
                            ch < ASCII_LIMIT
                            and not self._protected_table[ch]
                            and self._safe_table[ch]
                            and not (
                                self._keep_invalid_pct
                                and _completes_kept_pct(&writer, ch)
                            )
                        ):
                            _writer_reserve(&writer, 1)
                            _write_byte_unchecked(&writer, <char>ch)
                            writer.changed = 1
                        else:
                            _writer_reserve(&writer, PCT_ESCAPE_LEN)
                            _write_pct_unchecked(&writer, <uint8_t>ch)
                            if (
                                surrogate_skipped
                                or _is_lower_hex(d1)
                                or _is_lower_hex(d2)
                            ):
                                writer.changed = 1
                    elif self._keep_invalid_pct:
                        _writer_reserve(&writer, 1)
                        _write_byte_unchecked(&writer, b'%')
                    else:
                        _writer_reserve(&writer, PCT_ESCAPE_LEN)
                        _write_pct_unchecked(&writer, b'%')
                        writer.changed = 1
                elif self._qs and ch == ' ':
                    _writer_reserve(&writer, 1)
                    _write_byte_unchecked(&writer, b'+')
                    writer.changed = 1
                else:
                    _write_utf8(&writer, ch)

                if idx < length:
                    if p1 != NULL:
                        if self._safe_table[p1[idx]]:
                            run_end = _find_unsafe(
                                self._safe_table,
                                PyUnicode_1BYTE_KIND,
                                data,
                                idx + 1,
                                length,
                            )
                            _write_ascii_slice(
                                &writer, PyUnicode_1BYTE_KIND, data, idx, run_end
                            )
                            idx = run_end
                    else:
                        run_end = _find_unsafe(
                            self._safe_table, kind, data, idx, length
                        )
                        if run_end > idx:
                            _write_ascii_slice(&writer, kind, data, idx, run_end)
                            idx = run_end

            if not writer.changed:
                return val
            return _ascii_from_buffer(writer.buf, writer.pos)
        finally:
            _release_writer(&writer)


cdef inline Py_ssize_t _utf8_sequence_length(uint8_t lead) noexcept:
    if UTF8_LEAD2_MIN <= lead <= UTF8_LEAD2_MAX:
        return 2
    if UTF8_LEAD3_MIN <= lead <= UTF8_LEAD3_MAX:
        return 3
    if UTF8_LEAD4_MIN <= lead <= UTF8_LEAD4_MAX:
        return 4
    return 0


cdef inline bint _utf8_is_continuation(
    uint8_t lead, Py_ssize_t pos, Py_UCS4 byte
) noexcept:
    if pos == 1:
        if lead == UTF8_LEAD_E0:
            return UTF8_E0_CONT_MIN <= byte <= UTF8_CONT_MAX
        if lead == UTF8_LEAD_ED:
            return UTF8_CONT_MIN <= byte <= UTF8_ED_CONT_MAX
        if lead == UTF8_LEAD_F0:
            return UTF8_F0_CONT_MIN <= byte <= UTF8_CONT_MAX
        if lead == UTF8_LEAD_F4:
            return UTF8_CONT_MIN <= byte <= UTF8_F4_CONT_MAX
    return UTF8_CONT_MIN <= byte <= UTF8_CONT_MAX


cdef inline Py_UCS4 _utf8_decode(const uint8_t *buf, Py_ssize_t length) noexcept:
    if length == 2:
        return (
            (buf[0] & UTF8_LEAD2_PAYLOAD) << UTF8_CONT_BITS
            | (buf[1] & UTF8_CONT_PAYLOAD)
        )
    if length == 3:
        return (
            (buf[0] & UTF8_LEAD3_PAYLOAD) << 2 * UTF8_CONT_BITS
            | (buf[1] & UTF8_CONT_PAYLOAD) << UTF8_CONT_BITS
            | (buf[2] & UTF8_CONT_PAYLOAD)
        )
    return (
        (buf[0] & UTF8_LEAD4_PAYLOAD) << 3 * UTF8_CONT_BITS
        | (buf[1] & UTF8_CONT_PAYLOAD) << 2 * UTF8_CONT_BITS
        | (buf[2] & UTF8_CONT_PAYLOAD) << UTF8_CONT_BITS
        | (buf[3] & UTF8_CONT_PAYLOAD)
    )


# Output buffer for _Unquoter, holding code points instead of bytes. Unquoting
# never makes a string longer (escapes are decoded, written back as escapes of
# the same length or copied as is), so the buffer is sized to the input once and
# writes need no capacity checks.
cdef struct UCS4Writer:
    Py_UCS4 *buf
    bint heap_allocated_buf
    Py_ssize_t pos


cdef inline int _init_ucs4_writer(
    UCS4Writer* writer, Py_UCS4* stack_buf, Py_ssize_t length
) except -1:
    writer.pos = 0
    writer.heap_allocated_buf = False
    if length <= UCS4_BUF_SIZE:
        writer.buf = stack_buf
        return 0
    if <size_t>length > <size_t>PY_SSIZE_T_MAX // sizeof(Py_UCS4):
        writer.buf = NULL
        PyErr_NoMemory()
        return -1
    writer.buf = <Py_UCS4*>PyMem_Malloc(length * sizeof(Py_UCS4))
    if writer.buf == NULL:
        PyErr_NoMemory()
        return -1
    writer.heap_allocated_buf = True
    return 0


cdef inline void _release_ucs4_writer(UCS4Writer* writer) noexcept:
    if writer.heap_allocated_buf:
        PyMem_Free(writer.buf)


cdef inline void _ucs4_write_char(UCS4Writer* writer, Py_UCS4 ch) noexcept:
    writer.buf[writer.pos] = ch
    writer.pos += 1


ctypedef fused _narrow_ucs:
    Py_UCS1
    Py_UCS2


cdef inline void _widen_to_ucs4(
    Py_UCS4 *out, const _narrow_ucs *src, Py_ssize_t length
) noexcept:
    # No public API copies part of a str into a UCS4 buffer; CPython widens
    # with the same plain loop internally.
    cdef Py_ssize_t i
    for i in range(length):
        out[i] = src[i]


cdef inline void _ucs4_write_slice(
    UCS4Writer* writer,
    int kind,
    const void *data,
    Py_ssize_t start,
    Py_ssize_t end,
) noexcept:
    cdef Py_ssize_t length = end - start
    cdef Py_UCS4 *out
    if length <= 0:
        return
    out = writer.buf + writer.pos
    if kind == PyUnicode_1BYTE_KIND:
        _widen_to_ucs4(out, <const Py_UCS1*>data + start, length)
    elif kind == PyUnicode_2BYTE_KIND:
        _widen_to_ucs4(out, <const Py_UCS2*>data + start, length)
    else:
        memcpy(out, <const Py_UCS4*>data + start, length * sizeof(Py_UCS4))
    writer.pos += length


cdef inline void _ucs4_write_pct(UCS4Writer* writer, uint8_t byte) noexcept:
    _ucs4_write_char(writer, '%')
    _ucs4_write_char(writer, _to_hex(byte >> HEX_DIGIT_BITS))
    _ucs4_write_char(writer, _to_hex(byte & HEX_DIGIT_MASK))


cdef inline Py_ssize_t _find_percent(
    str val, Py_ssize_t start, Py_ssize_t end
) except -1:
    """Return the index of the next '%' in val[start:end], or end."""
    cdef Py_ssize_t found = PyUnicode_FindChar(val, '%', start, end, 1)
    return end if found == -1 else found


cdef class _Unquoter:
    # '+' means a space in query strings and in urllib.parse.unquote_plus
    cdef bint _plus_is_space
    # Write U+FFFD for escapes that are not valid UTF-8, like urllib does,
    # instead of keeping them as is
    cdef bint _replace_invalid
    # Decoded ASCII characters that are written back as their escape
    cdef uint8_t _keep_escaped[ASCII_TABLE_SIZE]

    def __init__(
        self,
        *,
        str ignore="",
        bint qs=False,
        bint plus=False,
        bint replace_invalid=False,
    ):
        cdef Py_UCS4 ch
        # These characters are never escaped by quoting, so they are always
        # decoded and cannot be ignored
        cdef uint8_t *decoded_anyway = ALLOWED_NOTQS_TABLE
        memset(self._keep_escaped, 0, sizeof(self._keep_escaped))
        if qs:
            decoded_anyway = ALLOWED_TABLE
            for ch in QS:
                set_bit(self._keep_escaped, ch)
        for ch in ignore:
            if ch >= ASCII_LIMIT:
                raise ValueError(f"ignore cannot contain {ch!r}, it is not ASCII")
            if bit_at(decoded_anyway, ch):
                raise ValueError(f"ignore cannot contain {ch!r}, it is decoded anyway")
            set_bit(self._keep_escaped, ch)
        self._replace_invalid = replace_invalid
        self._plus_is_space = qs or plus

    def __call__(self, val):
        if val is None:
            return None
        if type(val) is not str:
            if not isinstance(val, str):
                raise TypeError("Argument should be str")
            # derived from str
            val = str(val)
        return self._do_unquote(<str>val)

    cdef str _do_unquote(self, str val):
        cdef Py_ssize_t length = PyUnicode_GET_LENGTH(val)
        if length == 0:
            return val

        # A literal '+' never takes part in an escape sequence, so turning
        # every '+' into a space up front gives the same result as doing it
        # in the loop below.
        if self._plus_is_space and PyUnicode_FindChar(val, '+', 0, length, 1) != -1:
            val = val.replace('+', ' ')
        # Skip straight to the first '%'; most strings have none and are
        # returned as is.
        cdef Py_ssize_t idx = _find_percent(val, 0, length)
        if idx == length:
            return val

        cdef Py_UCS4 stack_buf[UCS4_BUF_SIZE]
        cdef UCS4Writer writer
        _init_ucs4_writer(&writer, stack_buf, length)
        try:
            return self._unquote_from(&writer, val, length, idx)
        finally:
            _release_ucs4_writer(&writer)

    cdef str _unquote_from(
        self, UCS4Writer* writer, str val, Py_ssize_t length, Py_ssize_t idx
    ):
        cdef uint8_t buffer[UTF8_MAX_BYTES]
        cdef Py_ssize_t buflen = 0
        cdef Py_ssize_t need = 0
        cdef Py_UCS4 ch
        cdef long chl
        cdef Py_ssize_t run_end
        cdef bint changed = 0
        cdef int kind = PyUnicode_KIND(val)
        cdef const void *data = PyUnicode_DATA(val)
        _ucs4_write_slice(writer, kind, data, 0, idx)
        while idx < length:
            ch = PyUnicode_READ(kind, data, idx)
            idx += 1
            if ch == '%' and idx <= length - PCT_HEX_LEN:
                chl = _restore_ch(
                    PyUnicode_READ(kind, data, idx),
                    PyUnicode_READ(kind, data, idx + 1)
                )
                if chl != -1:
                    changed = 1
                    ch = <Py_UCS4>chl
                    idx += PCT_HEX_LEN
                    if buflen:
                        if _utf8_is_continuation(buffer[0], buflen, ch):
                            buffer[buflen] = <uint8_t>ch
                            buflen += 1
                            if buflen == need:
                                _ucs4_write_char(writer, _utf8_decode(buffer, buflen))
                                buflen = 0
                            continue
                        # Not a valid sequence, write the pending escapes as invalid
                        # and start over from this byte.
                        self._write_invalid(
                            writer,
                            kind,
                            data,
                            idx - PCT_ESCAPE_LEN - buflen * PCT_ESCAPE_LEN,
                            idx - PCT_ESCAPE_LEN,
                        )
                        buflen = 0
                    if ch < ASCII_LIMIT:
                        if bit_at(self._keep_escaped, ch):
                            _ucs4_write_pct(writer, <uint8_t>ch)
                        else:
                            _ucs4_write_char(writer, ch)
                        continue
                    need = _utf8_sequence_length(<uint8_t>ch)
                    if need:
                        buffer[0] = <uint8_t>ch
                        buflen = 1
                    else:
                        self._write_invalid(
                            writer, kind, data, idx - PCT_ESCAPE_LEN, idx
                        )
                    continue

            if buflen:
                self._write_invalid(
                    writer, kind, data, idx - 1 - buflen * PCT_ESCAPE_LEN, idx - 1
                )
                buflen = 0

            # Copy everything up to the next '%' in one go.
            run_end = _find_percent(val, idx, length)
            _ucs4_write_slice(writer, kind, data, idx - 1, run_end)
            idx = run_end

        if not changed:
            return val

        if buflen:
            self._write_invalid(
                writer, kind, data, length - buflen * PCT_ESCAPE_LEN, length
            )

        return PyUnicode_FromKindAndData(
            PyUnicode_4BYTE_KIND, writer.buf, writer.pos
        )

    cdef inline void _write_invalid(
        self,
        UCS4Writer* writer,
        int kind,
        const void *data,
        Py_ssize_t start,
        Py_ssize_t end,
    ) noexcept:
        """Write the escapes in val[start:end] that are not valid UTF-8."""
        if self._replace_invalid:
            _ucs4_write_char(writer, REPLACEMENT_CHARACTER)
        else:
            _ucs4_write_slice(writer, kind, data, start, end)
