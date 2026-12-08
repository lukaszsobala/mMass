# -------------------------------------------------------------------------
#     This program is free software; you can redistribute it and/or modify
#     it under the terms of the GNU General Public License as published by
#     the Free Software Foundation; either version 3 of the License, or
#     (at your option) any later version.

#     This program is distributed in the hope that it will be useful,
#     but WITHOUT ANY WARRANTY; without even the implied warranty of
#     MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#     GNU General Public License for more details.

#     Complete text of GNU GPL can be found in the file LICENSE.TXT in the
#     main directory of the program.
# -------------------------------------------------------------------------

"""Decoding of MS-Numpress compressed mzML binary arrays.

MS-Numpress (Teleman et al., Mol Cell Proteomics 2014) packs m/z values by
linear prediction, and intensities as positive integers ("pic") or as short
logged floats ("slof"); msconvert writes it with --numpress*, often followed
by zlib. This follows the reference implementation, MSNumpress.cpp: a fixed
point stored as a big-endian double, then either little-endian integers or a
stream of half-byte coded integers (high half first).

Numeric arrays written by pyOpenMS >= 3.6 or msconvert --zstd are zstd
compressed, byte-shuffled first (MS:1003781 "byte-shuffled zstd compression";
plain zstd is MS:1003780) or dictionary-encoded (MS:1003782 "dictionary-encoded
zstd compression": sorted distinct values plus an index per value, each part
byte-shuffled). The transforms are undone after decompression, so they need
the array's precision, which decompress() takes as an argument.

The binary array cvParams of an mzML file are folded into one compression
description by addCompression() and decoded by decompress().
"""

import zlib

import numpy
import zstandard
from numba import njit

# compression cvParams, by name and by accession: (numpress kind, codec after)
_CV_TERMS = {
    "MS-Numpress linear prediction compression": ("linear", ""),
    "MS-Numpress positive integer compression": ("pic", ""),
    "MS-Numpress short logged float compression": ("slof", ""),
    "MS-Numpress linear prediction compression followed by zlib compression": ("linear", "zlib"),
    "MS-Numpress positive integer compression followed by zlib compression": ("pic", "zlib"),
    "MS-Numpress short logged float compression followed by zlib compression": ("slof", "zlib"),
    "MS-Numpress linear prediction compression followed by zstd compression": ("linear", "zstd"),
    "MS-Numpress positive integer compression followed by zstd compression": ("pic", "zstd"),
    "MS-Numpress short logged float compression followed by zstd compression": ("slof", "zstd"),
    "zlib compression": (None, "zlib"),
    "no compression": (None, ""),
    "zstd compression": (None, "zstd"),
    "byte-shuffled zstd compression": (None, "zstd-shuffle"),
    "dictionary-encoded zstd compression": (None, "zstd-dict"),
    "MS:1002312": ("linear", ""),
    "MS:1002313": ("pic", ""),
    "MS:1002314": ("slof", ""),
    "MS:1002746": ("linear", "zlib"),
    "MS:1002747": ("pic", "zlib"),
    "MS:1002748": ("slof", "zlib"),
    "MS:1003783": ("linear", "zstd"),
    "MS:1003784": ("pic", "zstd"),
    "MS:1003785": ("slof", "zstd"),
    "MS:1000574": (None, "zlib"),
    "MS:1000576": (None, ""),
    "MS:1003780": (None, "zstd"),
    "MS:1003781": (None, "zstd-shuffle"),
    "MS:1003782": (None, "zstd-dict"),
}

# codecs a compression description may carry after the numpress kind
_CODECS = ("zlib", "zstd", "zstd-shuffle", "zstd-dict")

# lossy truncation that leaves plain floats, zlib compressed
_ZLIB_ONLY = ("truncation and zlib compression", "MS:1003088")


def compressionTerm(name, accession=""):
    """Whether a binary array cvParam describes its compression.

    Returns (numpressKind, codec) for a known term -- codec is "", "zlib",
    "zstd", "zstd-shuffle" or "zstd-dict" -- the string "unsupported" for a
    compression mMass cannot decode, or None for any other cvParam.
    """

    for key in (accession, name):
        if key in _CV_TERMS:
            return _CV_TERMS[key]
        if key in _ZLIB_ONLY:
            return (None, "zlib")
    if "compression" in name.lower():
        return "unsupported"
    return None


def addCompression(current, name, accession=""):
    """Fold one cvParam into an array's compression description.

    The description is None (no compression), a codec ("zlib", "zstd",
    "zstd-shuffle", "zstd-dict"), a numpress kind ("linear", "pic", "slof"), a
    kind followed by "+" and a codec, or "unsupported: <term>". Returns
    current unchanged for other cvParams.
    """

    term = compressionTerm(name, accession)
    if term is None:
        return current
    if term == "unsupported":
        return "unsupported: " + name
    if current is not None and current.startswith("unsupported"):
        return current

    kind, codec = term
    if kind is None and not codec:  # "no compression"
        return current
    currentKind, currentCodec = _split(current)
    kind = kind or currentKind
    codec = codec or currentCodec
    if kind is None:
        return codec or None
    return kind + "+" + codec if codec else kind


def _split(compression):
    """(numpress kind or None, codec) of a compression description."""

    if not compression:
        return None, ""
    kind, sep, codec = compression.partition("+")
    if sep:
        return kind, codec
    if compression in _CODECS:
        return None, compression
    return compression, ""


def isNumpress(compression):
    """Whether a compression description involves numpress."""

    return _split(compression)[0] is not None


def decompress(raw, compression, precision=None, count=None):
    """Bytes of an array after its codec; float64 values for numpress.

    raw is the base64-decoded content. Returns bytes when the array is not
    numpress-coded (the caller reads them at the array's precision).
    precision (32 or 64) is needed to undo the byte shuffle of a
    byte-shuffled zstd array. count, the array's expected element count
    (the spectrum's defaultArrayLength), fixes the index width of a
    dictionary-encoded zstd array. Raises ValueError for an unsupported
    or damaged array.
    """

    if compression and compression.startswith("unsupported"):
        raise ValueError("binary data uses an %s" % compression.replace(": ", " compression: ", 1))

    kind, codec = _split(compression)
    if kind is not None and not raw:  # an empty array, as encoders write it
        return numpy.empty(0)
    if not raw and codec.startswith("zstd"):  # encoders write no frame at all
        return raw
    if codec == "zlib":
        raw = zlib.decompress(raw)
    elif codec == "zstd":
        raw = _zstdDecompress(raw)
    elif codec == "zstd-shuffle":
        if precision is None:
            raise ValueError("byte-shuffled zstd data needs the array's precision")
        raw = _unshuffle(_zstdDecompress(raw), precision // 8)
    elif codec == "zstd-dict":
        if precision is None:
            raise ValueError("dictionary-encoded zstd data needs the array's precision")
        raw = _dictDecode(_zstdDecompress(raw), precision // 8, count)
    if kind is None:
        return raw

    data = numpy.frombuffer(raw, dtype=numpy.uint8)
    if kind == "linear":
        return decodeLinear(data)
    if kind == "pic":
        return decodePic(data)
    return decodeSlof(data)


# DECODERS
# --------

def _zstdDecompress(raw):
    # a valid zstd stream may hold several concatenated frames (RFC 8878 §3.1)
    out = []
    data = raw
    while data:
        decompressor = zstandard.ZstdDecompressor().decompressobj()
        try:
            out.append(decompressor.decompress(data))
        except zstandard.ZstdError as error:
            raise ValueError("zstd compressed data is damaged") from error
        if not decompressor.eof:  # the frame ends before its last block
            raise ValueError("zstd compressed data is damaged")
        data = decompressor.unused_data
    return b"".join(out)

def _unshuffle(raw, size):
    """Undo the MS:1003781 byte shuffle: byte p of every value first, p = 0..size-1."""

    count, rest = divmod(len(raw), size)
    if rest:
        raise ValueError("byte-shuffled zstd data is not a whole number of values")
    data = numpy.frombuffer(raw, dtype=numpy.uint8).reshape(size, count)
    return numpy.ascontiguousarray(data.T).tobytes()


_INDEX_DTYPES = {1: "<u1", 2: "<u2", 4: "<u4", 8: "<u8"}


def _dictDecode(raw, size, count=None):
    """Array bytes of a dictionary-encoded zstd buffer (MS:1003782).

    The zstd-decompressed buffer holds a little-endian uint64 offset of the
    index array, a little-endian uint64 count of distinct values, the sorted
    distinct values byte-shuffled, then one index per array value,
    byte-shuffled. size is the byte size of one value. count, the array's
    expected element count, fixes the index width: encoders disagree at the
    256/65536-value boundaries, so with count known the width is the index
    region length divided by count, validated against the dictionary size.
    """

    if len(raw) < 16:
        raise ValueError("dictionary-encoded zstd data is too short for its header")
    offset, nValues = map(int, numpy.frombuffer(raw[:16], dtype="<u8"))
    if not 16 <= offset <= len(raw):
        raise ValueError("dictionary-encoded zstd data has a damaged dictionary")
    valuesBytes, indexBytes = offset - 16, len(raw) - offset
    if valuesBytes % size or valuesBytes // size != nValues:
        raise ValueError("dictionary-encoded zstd data has a damaged dictionary")
    if count is not None:
        if not count:
            if indexBytes:
                raise ValueError("dictionary-encoded zstd data has a damaged index array")
            return b""
        if indexBytes % count:
            raise ValueError("dictionary-encoded zstd data has a damaged index array")
        width = indexBytes // count
        if width not in _INDEX_DTYPES or nValues > (1 << (8 * width)):
            raise ValueError("dictionary-encoded zstd data has a damaged index array")
    else:
        # without the element count, the smallest width that can hold the
        # dictionary and divides the index region
        width = 0
        for candidate in (1, 2, 4, 8):
            if nValues < (1 << (8 * candidate)) and indexBytes % candidate == 0:
                width = candidate
                break
        if not width:
            raise ValueError("dictionary-encoded zstd data has a damaged index array")
    values = numpy.frombuffer(
        _unshuffle(raw[16:offset], size), dtype="<f4" if size == 4 else "<f8"
    )
    indices = numpy.frombuffer(_unshuffle(raw[offset:], width), dtype=_INDEX_DTYPES[width])
    if (indices >= nValues).any():
        raise ValueError("dictionary-encoded zstd data is damaged")
    return values[indices].tobytes()


def _fixedPoint(data):
    if len(data) < 8:
        raise ValueError("numpress data too short for its fixed point")
    return float(numpy.frombuffer(data[:8].tobytes(), dtype=">f8")[0])


def decodeLinear(data):
    """Values of linear prediction coded bytes (uint8 array)."""

    if len(data) == 8:
        return numpy.empty(0)
    fixedPoint = _fixedPoint(data)
    if len(data) < 12 or (len(data) > 12 and len(data) < 16):
        raise ValueError("numpress linear data is truncated")
    result, count = _decodeLinear(data, fixedPoint)
    if count < 0:
        raise ValueError("numpress linear data is damaged")
    return result[:count]


def decodePic(data):
    """Values of positive integer coded bytes (uint8 array)."""

    result, count = _decodePic(data)
    if count < 0:
        raise ValueError("numpress positive integer data is damaged")
    return result[:count]


def decodeSlof(data):
    """Values of short logged float coded bytes (uint8 array)."""

    fixedPoint = _fixedPoint(data)
    if len(data) == 8:  # an empty array: the header alone, its fixed point 0
        return numpy.empty(0)
    if (len(data) - 8) % 2:
        raise ValueError("numpress short logged float data is truncated")
    if fixedPoint == 0:
        raise ValueError("numpress short logged float data is damaged")
    values = numpy.frombuffer(data[8:].tobytes(), dtype="<u2").astype(numpy.float64)
    return numpy.exp(values / fixedPoint) - 1.0


# Both integer codings store each value as half-bytes: a head h, then 8 - n
# half-bytes of the value, lowest first. h <= 8 means n = h leading zero
# half-bytes; h > 8 means n = h - 8 leading 0xf half-bytes (a negative
# number). _nextInt returns the value as a signed 32-bit integer, the next
# position, or -1 as position when the data ends inside a value.


@njit
def _halfByte(data, position):
    byte = numpy.int64(data[position >> 1])
    if position & 1:
        return byte & 0xF
    return byte >> 4


@njit
def _nextInt(data, position, end):
    if position >= end:
        return 0, -1
    head = _halfByte(data, position)
    position += 1
    value = 0
    if head <= 8:
        n = head
    else:
        n = head - 8
        for i in range(n):
            value |= 0xF << (28 - 4 * i)
    for i in range(8 - n):
        if position >= end:
            return 0, -1
        value |= _halfByte(data, position) << (4 * i)
        position += 1
    if value >= 0x80000000:
        value -= 0x100000000
    return value, position


@njit
def _decodeLinear(data, fixedPoint):
    size = len(data)
    result = numpy.empty(2 + 2 * max(size - 16, 0))
    first = 0
    for i in range(4):
        first |= numpy.int64(data[8 + i]) << (8 * i)
    result[0] = first / fixedPoint
    if size == 12:
        return result, 1
    second = 0
    for i in range(4):
        second |= numpy.int64(data[12 + i]) << (8 * i)
    result[1] = second / fixedPoint

    count = 2
    position = 32  # half-bytes, after the first 16 bytes
    end = 2 * size
    previous = numpy.int64(first)
    current = numpy.int64(second)
    while position < end:
        # the last byte is padded with a zero low half
        if position == end - 1 and _halfByte(data, position) == 0:
            break
        diff, position = _nextInt(data, position, end)
        if position < 0:
            return result, -1
        value = 2 * current - previous + diff
        result[count] = value / fixedPoint
        count += 1
        previous = current
        current = value
    return result, count


@njit
def _decodePic(data):
    end = 2 * len(data)
    result = numpy.empty(end)
    count = 0
    position = 0
    while position < end:
        if position == end - 1 and _halfByte(data, position) == 0:
            break
        value, position = _nextInt(data, position, end)
        if position < 0:
            return result, -1
        if value < 0:  # stored unsigned
            value += 0x100000000
        result[count] = value
        count += 1
    return result, count
