"""Zstd compressed mzML binary arrays: plain (MS:1003780) and byte-shuffled (MS:1003781).

pyOpenMS >= 3.6 (setZstdCompression) and msconvert --zstd write numeric arrays
byte-shuffled and then zstd compressed; the shuffle puts byte p of every value
first, for p in 0..size-1, the way OpenMS's Shuffle does. These tests need only
mspy.
"""

import base64

import numpy
import pytest
import zstandard

import mspy
from mspy import numpress

ZSTD = ("MS:1003780", "zstd compression")
SHUFFLED_ZSTD = ("MS:1003781", "byte-shuffled zstd compression")
DICT_ZSTD = ("MS:1003782", "dictionary-encoded zstd compression")
NUMPRESS_ZSTD = ("MS:1003783", "MS-Numpress linear prediction compression followed by zstd compression")

# numpress payloads written by the reference implementation (MSNumpress.cpp,
# through pyOpenMS), each with what it decodes to; zstd-compressed here
NUMPRESS_REFERENCE = [
    ("linear", "QTXUrQAAAACUE4cIi1iHCBfN9NyQXbojBVgq7zBYvruuDtebVdCiwU73",
     [100.0, 100.01234010460607, 250.50000034947902, 250.5000101348919, 999.9999902145871,
      1500.1234569627056, 1500.1999998602084, 3000.0]),
    ("pic", "hxf2AW/0//8wQk8Iff//cA==",
     [0.0, 1.0, 15.0, 16.0, 255.0, 65535.0, 1000000.0, 2147483000.0]),
    ("slof", "QLcZAAAAAAAAAAMQHjyTn/n/",
     [0.0, 1.0001423089183041, 12.50067556477337, 999.9209439132842, 65002.20015514358]),
]


def _shuffleBytes(raw, size):
    """The MS:1003781/2 byte shuffle of raw bytes, as OpenMS writes it."""

    data = numpy.frombuffer(raw, dtype=numpy.uint8).reshape(-1, size)
    return numpy.ascontiguousarray(data.T).tobytes()


def _shuffle(values, precision):
    """The MS:1003781 byte shuffle of a float array, as OpenMS writes it."""

    dtype = "<f4" if precision == 32 else "<f8"
    return _shuffleBytes(numpy.asarray(values, dtype=dtype).tobytes(), precision // 8)


def _dict_encode(values, precision, oneByteAt256=False):
    """The MS:1003782 dictionary encoding of a float array, as OpenMS writes it.

    oneByteAt256 writes one-byte indices for exactly 256 distinct values, the
    boundary convention of mzdata instead of OpenMS's two-byte one.
    """

    size = precision // 8
    dtype = "<f4" if precision == 32 else "<f8"
    values = numpy.asarray(values, dtype=dtype)
    distinct = numpy.unique(values)
    count = len(distinct)
    if oneByteAt256:
        width = 1 if count <= 1 << 8 else 2 if count <= 1 << 16 else 4 if count <= 1 << 32 else 8
    else:
        width = 1 if count < 1 << 8 else 2 if count < 1 << 16 else 4 if count < 1 << 32 else 8
    indices = numpy.searchsorted(distinct, values).astype(
        {1: "<u1", 2: "<u2", 4: "<u4", 8: "<u8"}[width]
    )
    header = numpy.array([16 + count * size, count], dtype="<u8").tobytes()
    return _zstd(header + _shuffle(distinct, precision) + _shuffleBytes(indices.tobytes(), width))


def _zstd(raw):
    return zstandard.ZstdCompressor().compress(raw)


def _b64(raw):
    return base64.b64encode(raw).decode()


# ---------------------------------------------------------------------------
# compression terms
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "terms, expected",
    [
        ([], None),
        (["no compression"], None),
        (["zlib compression"], "zlib"),
        (["zstd compression"], "zstd"),
        (["byte-shuffled zstd compression"], "zstd-shuffle"),
        (["dictionary-encoded zstd compression"], "zstd-dict"),
        # by accession, with any name
        (["MS:1003780"], "zstd"),
        (["MS:1003781"], "zstd-shuffle"),
        (["MS:1003782"], "zstd-dict"),
        # numpress followed by zstd (MS:1003783-85)
        (["MS-Numpress linear prediction compression followed by zstd compression"], "linear+zstd"),
        (["MS-Numpress positive integer compression followed by zstd compression"], "pic+zstd"),
        (["MS-Numpress short logged float compression followed by zstd compression"], "slof+zstd"),
        (["MS:1003783"], "linear+zstd"),
        (["MS:1003784"], "pic+zstd"),
        (["MS:1003785"], "slof+zstd"),
        # older writers: two terms, numpress and zstd separately, in either order
        (["MS-Numpress linear prediction compression", "zstd compression"], "linear+zstd"),
        (["zstd compression", "MS-Numpress positive integer compression"], "pic+zstd"),
    ],
)
def test_zstd_compression_terms_combine(terms, expected):
    compression = None
    for term in terms:
        compression = numpress.addCompression(compression, term)

    assert compression == expected


# ---------------------------------------------------------------------------
# decompress()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("precision", [32, 64])
def test_a_byte_shuffled_zstd_array_decodes(precision):
    # an odd count, so a wrongly transposed shuffle cannot pass
    values = numpy.linspace(100.0, 2000.0, 257) ** 1.5
    raw = _zstd(_shuffle(values, precision))

    out = numpress.decompress(raw, "zstd-shuffle", precision)

    dtype = "<f4" if precision == 32 else "<f8"
    assert isinstance(out, bytes)
    numpy.testing.assert_array_equal(numpy.frombuffer(out, dtype=dtype), values.astype(dtype))


def test_a_plain_zstd_array_decodes():
    values = numpy.linspace(50.0, 500.0, 64)
    raw = _zstd(values.astype("<f8").tobytes())

    out = numpress.decompress(raw, "zstd")

    assert out == values.astype("<f8").tobytes()


def test_byte_shuffled_zstd_without_the_precision_is_refused():
    raw = _zstd(_shuffle(numpy.arange(10.0), 64))

    with pytest.raises(ValueError, match="precision"):
        numpress.decompress(raw, "zstd-shuffle")


def test_damaged_zstd_data_is_refused():
    with pytest.raises(ValueError, match="zstd compressed data is damaged"):
        numpress.decompress(b"not a zstd frame", "zstd")
    with pytest.raises(ValueError, match="zstd compressed data is damaged"):
        numpress.decompress(_zstd(_shuffle(numpy.arange(10.0), 64))[:-4], "zstd-shuffle", 64)


def test_concatenated_zstd_frames_all_decode():
    # several frames are valid zstd data (RFC 8878 §3.1) and all count
    first = numpy.linspace(1.0, 100.0, 64).astype("<f8").tobytes()
    second = numpy.linspace(101.0, 200.0, 64).astype("<f8").tobytes()

    assert numpress.decompress(_zstd(first) + _zstd(second), "zstd") == first + second

    values = numpy.linspace(1.0, 300.0, 128)
    shuffled = _shuffle(values, 64)
    out = numpress.decompress(_zstd(shuffled[:512]) + _zstd(shuffled[512:]), "zstd-shuffle", 64)
    numpy.testing.assert_array_equal(numpy.frombuffer(out, dtype="<f8"), values)


def test_a_truncated_second_zstd_frame_is_refused():
    frames = _zstd(numpy.arange(8.0).tobytes()) + _zstd(numpy.arange(8.0).tobytes())[:-4]

    with pytest.raises(ValueError, match="zstd compressed data is damaged"):
        numpress.decompress(frames, "zstd")


def test_a_shuffled_array_whose_length_is_not_a_whole_number_of_values_is_refused():
    raw = _zstd(_shuffle(numpy.arange(10.0), 64) + b"x")

    with pytest.raises(ValueError, match="whole number of values"):
        numpress.decompress(raw, "zstd-shuffle", 64)


def test_empty_zstd_arrays_decode_as_empty():
    # encoders write no zstd frame at all for an empty array
    assert numpress.decompress(b"", "zstd") == b""
    assert numpress.decompress(b"", "zstd-shuffle", 64) == b""
    assert numpress.decompress(b"", "zstd-dict", 64) == b""


@pytest.mark.parametrize("precision", [32, 64])
def test_a_dictionary_encoded_zstd_array_decodes(precision):
    distinct = numpy.linspace(100.0, 900.0, 37)
    values = distinct[(numpy.arange(1000) * 7) % 37]
    raw = _dict_encode(values, precision)

    out = numpress.decompress(raw, "zstd-dict", precision)

    dtype = "<f4" if precision == 32 else "<f8"
    assert isinstance(out, bytes)
    numpy.testing.assert_array_equal(numpy.frombuffer(out, dtype=dtype), values.astype(dtype))


@pytest.mark.parametrize("count", [255, 256, 65535, 65536])
def test_dictionary_index_width_boundaries(count):
    # without the element count: 8-bit indices up to 255 distinct values, 16-bit from 256 on
    distinct = numpy.arange(count, dtype=numpy.float64)
    values = numpy.resize(distinct, count + 5)
    raw = _dict_encode(values, 64)

    out = numpress.decompress(raw, "zstd-dict", 64)

    numpy.testing.assert_array_equal(numpy.frombuffer(out, dtype="<f8"), values)


@pytest.mark.parametrize("oneByteAt256", [False, True])
def test_dictionary_width_at_the_256_boundary_comes_from_the_array_length(oneByteAt256):
    # 256 distinct values: OpenMS writes two-byte indices, mzdata one-byte;
    # with the element count known, both decode
    distinct = numpy.arange(256, dtype=numpy.float64)
    values = numpy.resize(distinct, 300)
    raw = _dict_encode(values, 64, oneByteAt256=oneByteAt256)

    out = numpress.decompress(raw, "zstd-dict", 64, count=len(values))

    numpy.testing.assert_array_equal(numpy.frombuffer(out, dtype="<f8"), values)


def test_dictionary_encoded_zstd_without_the_precision_is_refused():
    with pytest.raises(ValueError, match="precision"):
        numpress.decompress(_dict_encode(numpy.arange(10.0), 64), "zstd-dict")


def test_damaged_dictionary_encoded_zstd_is_refused():
    # a header cut short is refused, whichever of the two header checks fires
    with pytest.raises(ValueError, match="too short|damaged dictionary"):
        numpress.decompress(_zstd(b"\x00" * 8), "zstd-dict", 64)
    # one distinct value, but an index of 5 into a dictionary of one
    header = numpy.array([16 + 8, 1], dtype="<u8").tobytes()
    payload = header + _shuffle(numpy.array([1.0]), 64) + _shuffleBytes(numpy.array([5], dtype="<u1").tobytes(), 1)
    with pytest.raises(ValueError, match="damaged"):
        numpress.decompress(_zstd(payload), "zstd-dict", 64)


# ---------------------------------------------------------------------------
# numpress followed by zstd (MS:1003783-85)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind, encoded, expected", NUMPRESS_REFERENCE)
def test_numpress_followed_by_zstd_decodes_as_the_reference(kind, encoded, expected):
    raw = _zstd(base64.b64decode(encoded))

    values = numpress.decompress(raw, kind + "+zstd")

    assert isinstance(values, numpy.ndarray)  # numpress arrays decode to values
    assert values.tolist() == expected


@pytest.mark.parametrize("kind", ["linear", "pic", "slof"])
def test_an_empty_numpress_zstd_array(kind):
    assert numpress.decompress(b"", kind + "+zstd").tolist() == []


@pytest.mark.parametrize("kind", ["linear", "slof"])
def test_an_empty_numpress_zstd_array_as_the_reference_encoder_writes_it(kind):
    # MSNumpress.cpp writes the fixed point alone, as 0, for no values (pic has no header)
    assert numpress.decompress(_zstd(bytes(8)), kind + "+zstd").tolist() == []


# ---------------------------------------------------------------------------
# mzML with zstd arrays
# ---------------------------------------------------------------------------


def _array(encoded, precision, term, kind):
    accession, name = term
    precisionName = "64-bit float" if precision == 64 else "32-bit float"
    precisionAccession = "MS:1000523" if precision == 64 else "MS:1000522"
    arrayAccession = "MS:1000514" if kind == "m/z array" else "MS:1000515"
    return (
        '<binaryDataArray encodedLength="%d"><cvParam cvRef="MS" accession="%s" name="%s"/>'
        '<cvParam cvRef="MS" accession="%s" name="%s"/>'
        '<cvParam cvRef="MS" accession="%s" name="%s"/>'
        "<binary>%s</binary></binaryDataArray>"
        % (len(encoded), precisionAccession, precisionName, accession, name, arrayAccession, kind, encoded)
    )


def _mzml(path, mzEncoded, intEncoded, count, term=SHUFFLED_ZSTD, precision=64, intTerm=None):
    intTerm = intTerm or term
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<mzML xmlns="http://psi.hupo.org/ms/mzml" version="1.1.0"><run id="r"><spectrumList count="1">'
        '<spectrum index="0" id="scan=1" defaultArrayLength="%d">'
        '<cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="1"/>'
        '<cvParam cvRef="MS" accession="MS:1000128" name="profile spectrum"/>'
        '<binaryDataArrayList count="2">%s%s</binaryDataArrayList>'
        "</spectrum></spectrumList></run></mzML>\n"
        % (count, _array(mzEncoded, precision, term, "m/z array"), _array(intEncoded, precision, intTerm, "intensity array"))
    )
    return str(path)


@pytest.mark.parametrize("precision", [32, 64])
def test_a_byte_shuffled_zstd_mzml_spectrum(tmp_path, precision):
    mz = numpy.linspace(400.0, 410.0, 200)
    intensity = 1000.0 * numpy.exp(-0.5 * ((mz - 405.0) / 0.05) ** 2)
    path = _mzml(
        tmp_path / "shuffled.mzML",
        _b64(_zstd(_shuffle(mz, precision))),
        _b64(_zstd(_shuffle(intensity, precision))),
        len(mz),
        term=SHUFFLED_ZSTD,
        precision=precision,
    )

    scan = mspy.parseMZML(path).scan()

    assert scan is not False
    dtype = numpy.float32 if precision == 32 else numpy.float64
    numpy.testing.assert_array_equal(
        scan.profile, numpy.column_stack([mz, intensity]).astype(dtype).astype(numpy.float64)
    )


def test_a_plain_zstd_mzml_spectrum(tmp_path):
    mz = numpy.linspace(400.0, 410.0, 50)
    intensity = numpy.linspace(1.0, 100.0, 50)
    path = _mzml(
        tmp_path / "plain.mzML",
        _b64(_zstd(mz.astype("<f8").tobytes())),
        _b64(_zstd(intensity.astype("<f8").tobytes())),
        len(mz),
        term=ZSTD,
    )

    scan = mspy.parseMZML(path).scan()

    assert scan is not False
    numpy.testing.assert_array_equal(scan.profile, numpy.column_stack([mz, intensity]))


def test_a_dictionary_encoded_zstd_mzml_spectrum(tmp_path):
    mz = numpy.linspace(400.0, 410.0, 200)
    intensity = numpy.tile([100.0, 250.0, 900.0], 67)[:200]
    path = _mzml(
        tmp_path / "dict.mzML",
        _b64(_dict_encode(mz, 64)),
        _b64(_dict_encode(intensity, 64)),
        len(mz),
        term=DICT_ZSTD,
    )

    scan = mspy.parseMZML(path).scan()

    assert scan is not False
    numpy.testing.assert_array_equal(scan.profile, numpy.column_stack([mz, intensity]))


def test_a_numpress_followed_by_zstd_mzml_spectrum(tmp_path):
    mz, intensity = NUMPRESS_REFERENCE[0], NUMPRESS_REFERENCE[1]
    path = _mzml(
        tmp_path / "numpress-zstd.mzML",
        _b64(_zstd(base64.b64decode(mz[1]))),
        _b64(_zstd(base64.b64decode(intensity[1]))),
        8,
        term=NUMPRESS_ZSTD,
        intTerm=("MS:1003784", "MS-Numpress positive integer compression followed by zstd compression"),
    )

    scan = mspy.parseMZML(path).scan()

    assert scan is not False
    numpy.testing.assert_array_equal(scan.profile, numpy.column_stack([mz[2], intensity[2]]))


def test_a_dictionary_mzml_with_256_distinct_values_and_one_byte_indices(tmp_path):
    # mzdata's boundary convention: one-byte indices for 256 distinct values;
    # the parser passes defaultArrayLength so the width is unambiguous
    mz = numpy.linspace(400.0, 410.0, 256)
    intensity = numpy.arange(256, dtype=numpy.float64)
    path = _mzml(
        tmp_path / "dict256.mzML",
        _b64(_dict_encode(mz, 64)),
        _b64(_dict_encode(intensity, 64, oneByteAt256=True)),
        256,
        term=DICT_ZSTD,
    )

    scan = mspy.parseMZML(path).scan()

    assert scan is not False
    numpy.testing.assert_array_equal(scan.profile, numpy.column_stack([mz, intensity]))