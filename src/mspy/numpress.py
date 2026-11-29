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

The binary array cvParams of an mzML file are folded into one compression
description by addCompression() and decoded by decompress().
"""

import zlib

import numpy
from numba import njit

# compression cvParams, by name and by accession: (numpress kind, zlib after)
_CV_TERMS = {
    "MS-Numpress linear prediction compression": ("linear", False),
    "MS-Numpress positive integer compression": ("pic", False),
    "MS-Numpress short logged float compression": ("slof", False),
    "MS-Numpress linear prediction compression followed by zlib compression": ("linear", True),
    "MS-Numpress positive integer compression followed by zlib compression": ("pic", True),
    "MS-Numpress short logged float compression followed by zlib compression": ("slof", True),
    "zlib compression": (None, True),
    "no compression": (None, False),
    "MS:1002312": ("linear", False),
    "MS:1002313": ("pic", False),
    "MS:1002314": ("slof", False),
    "MS:1002746": ("linear", True),
    "MS:1002747": ("pic", True),
    "MS:1002748": ("slof", True),
    "MS:1000574": (None, True),
    "MS:1000576": (None, False),
}

# lossy truncation that leaves plain floats, zlib compressed
_ZLIB_ONLY = ("truncation and zlib compression", "MS:1003088")


def compressionTerm(name, accession=""):
    """Whether a binary array cvParam describes its compression.

    Returns (numpressKind, zlib) for a known term, the string "unsupported"
    for a compression mMass cannot decode, or None for any other cvParam.
    """

    for key in (accession, name):
        if key in _CV_TERMS:
            return _CV_TERMS[key]
        if key in _ZLIB_ONLY:
            return (None, True)
    if "compression" in name.lower():
        return "unsupported"
    return None


def addCompression(current, name, accession=""):
    """Fold one cvParam into an array's compression description.

    The description is None (no compression), "zlib", a numpress kind
    ("linear", "pic", "slof"), a kind followed by "+zlib", or
    "unsupported: <term>". Returns current unchanged for other cvParams.
    """

    term = compressionTerm(name, accession)
    if term is None:
        return current
    if term == "unsupported":
        return "unsupported: " + name
    if current is not None and current.startswith("unsupported"):
        return current

    kind, withZlib = term
    if kind is None and not withZlib:  # "no compression"
        return current
    currentKind, currentZlib = _split(current)
    kind = kind or currentKind
    withZlib = withZlib or currentZlib
    if kind is None:
        return "zlib" if withZlib else None
    return kind + "+zlib" if withZlib else kind


def _split(compression):
    """(numpress kind or None, zlib) of a compression description."""

    if not compression:
        return None, False
    parts = compression.split("+")
    kind = None if parts[0] == "zlib" else parts[0]
    return kind, "zlib" in parts


def isNumpress(compression):
    """Whether a compression description involves numpress."""

    return _split(compression)[0] is not None


def decompress(raw, compression):
    """Bytes of an array after zlib; float64 values for numpress.

    raw is the base64-decoded content. Returns bytes when the array is not
    numpress-coded (the caller reads them at the array's precision).
    Raises ValueError for an unsupported or damaged array.
    """

    if compression and compression.startswith("unsupported"):
        raise ValueError("binary data uses an %s" % compression.replace(": ", " compression: ", 1))

    kind, withZlib = _split(compression)
    if kind is not None and not raw:  # an empty array, as encoders write it
        return numpy.empty(0)
    if withZlib:
        raw = zlib.decompress(raw)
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
