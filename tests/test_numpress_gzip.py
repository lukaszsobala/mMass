"""MS-Numpress compressed mzML arrays, and gzip compressed data files.

The numpress strings below were written by the reference implementation
(MSNumpress.cpp, through pyOpenMS 3.6.0's MSNumpressCoder), each with what it
decodes them to; mMass must decode them to exactly the same values.
"""

import base64
import gzip
import os
import shutil
import sys

import numpy
import pytest

import mspy
from mspy import numpress

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gui import doc  # noqa: E402
from mmass_app import cli, convert  # noqa: E402

# (values, numpress kind, zlib after, base64, decoded by the reference)
REFERENCE = [
    ("linear", False, "QTXUrQAAAACUE4cIi1iHCBfN9NyQXbojBVgq7zBYvruuDtebVdCiwU73",
     [100.0, 100.01234010460607, 250.50000034947902, 250.5000101348919, 999.9999902145871,
      1500.1234569627056, 1500.1999998602084, 3000.0]),
    ("linear", True, "eJxzNL2ylgEIpgi3c3RHtHOIn/1yZ0LsLmXWCK33BhH7dq/juz479MKig37fAVRUEpA=",
     [100.0, 100.01234010460607, 250.50000034947902, 250.5000101348919, 999.9999902145871,
      1500.1234569627056, 1500.1999998602084, 3000.0]),
    # values going down: negative prediction errors (leading 0xf half-bytes)
    ("linear", False, "QQ3JIAAAAAAgB7hIEFJ0AQCFPP9wx41S2Ab8NrVg", [5000.0, 100.0, 4000.0, 3.0, 2999.5]),
    ("linear", True, "eJxz5D2pwAAECuw7PASCShgZWm3+FxzvDbrB9sdsawIAeZIKMQ==", [5000.0, 100.0, 4000.0, 3.0, 2999.5]),
    # one and two values: no half-byte stream at all
    ("linear", False, "QVJnbgAAAABU/v9/", [445.11999990050793]),
    ("linear", True, "eJxzDErPYwCCkH//6wEVSQQ5", [445.11999990050793]),
    ("linear", False, "QVJnUwAAAACMQv9///7/fw==", [445.12000009949435, 445.12999990050565]),
    ("linear", True, "eJxzDEoPZgCCHqf/9f///a8HACrdBxU=", [445.12000009949435, 445.12999990050565]),
    ("pic", False, "hxf2AW/0//8wQk8Iff//cA==",
     [0.0, 1.0, 15.0, 16.0, 255.0, 65535.0, 1000000.0, 2147483000.0]),
    ("pic", True, "eJxrF//GmP/l/38DJ3+O2v//CwBGpgir",
     [0.0, 1.0, 15.0, 16.0, 255.0, 65535.0, 1000000.0, 2147483000.0]),
    ("slof", False, "QLcZAAAAAAAAAAMQHjyTn/n/",
     [0.0, 1.0001423089183041, 12.50067556477337, 999.9209439132842, 65002.20015514358]),
    ("slof", True, "eJxz2C7JAAHMAnI2k+f//A8AG8sEqA==",
     [0.0, 1.0001423089183041, 12.50067556477337, 999.9209439132842, 65002.20015514358]),
]


def _values(raw, compression):
    values = numpress.decompress(raw, compression)
    assert isinstance(values, numpy.ndarray)  # bytes are for plain arrays
    return values


def _parsed(value):
    assert value is not False and value is not None  # parsers return False on failure
    return value


@pytest.mark.parametrize("kind, withZlib, encoded, expected", REFERENCE)
def test_numpress_decodes_as_the_reference(kind, withZlib, encoded, expected):
    compression = kind + "+zlib" if withZlib else kind

    values = _values(base64.b64decode(encoded), compression)

    assert values.tolist() == expected


@pytest.mark.parametrize("kind", ["linear", "pic", "slof"])
def test_an_empty_numpress_array(kind):
    assert _values(b"", kind).tolist() == []
    assert _values(b"", kind + "+zlib").tolist() == []


# the linear ones of one or two values have no half-byte stream to cut into
@pytest.mark.parametrize(
    "kind, encoded",
    [(k, e) for k, z, e, _ in REFERENCE if not z and (k != "linear" or len(base64.b64decode(e)) > 16)],
)
def test_truncated_numpress_data_is_refused(kind, encoded):
    raw = base64.b64decode(encoded)
    cut = raw[:-3] if kind != "slof" else raw[:-1]

    with pytest.raises(ValueError):
        numpress.decompress(cut, kind)


@pytest.mark.parametrize(
    "terms, expected",
    [
        ([], None),
        (["no compression"], None),
        (["zlib compression"], "zlib"),
        (["MS-Numpress linear prediction compression"], "linear"),
        (["MS-Numpress linear prediction compression followed by zlib compression"], "linear+zlib"),
        # older msconvert: two terms, in either order
        (["MS-Numpress positive integer compression", "zlib compression"], "pic+zlib"),
        (["zlib compression", "MS-Numpress short logged float compression"], "slof+zlib"),
        (["64-bit float", "m/z array"], None),
        (["truncation and zlib compression"], "zlib"),
        (["truncation, linear prediction and zlib compression"],
         "unsupported: truncation, linear prediction and zlib compression"),
    ],
)
def test_compression_terms_combine(terms, expected):
    compression = None
    for term in terms:
        compression = numpress.addCompression(compression, term)

    assert compression == expected


def test_compression_terms_by_accession():
    assert numpress.addCompression(None, "", "MS:1002747") == "pic+zlib"
    assert numpress.addCompression(None, "renamed", "MS:1000574") == "zlib"


# ---------------------------------------------------------------------------
# mzML with numpress arrays
# ---------------------------------------------------------------------------

MZ = REFERENCE[0]
INTENSITY = REFERENCE[8]


def _array(encoded, terms, kind):
    params = "".join('<cvParam cvRef="MS" accession="" name="%s"/>' % term for term in terms)
    accession = "MS:1000514" if kind == "m/z array" else "MS:1000515"
    return (
        '<binaryDataArray encodedLength="%d"><cvParam cvRef="MS" accession="MS:1000523" '
        'name="64-bit float"/>%s<cvParam cvRef="MS" accession="%s" name="%s"/>'
        "<binary>%s</binary></binaryDataArray>" % (len(encoded), params, accession, kind, encoded)
    )


def _mzml(path, mzTerms, mzEncoded, intTerms, intEncoded, count=8):
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<mzML xmlns="http://psi.hupo.org/ms/mzml" version="1.1.0"><run id="r"><spectrumList count="1">'
        '<spectrum index="0" id="scan=1" defaultArrayLength="%d">'
        '<cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="1"/>'
        '<cvParam cvRef="MS" accession="MS:1000128" name="profile spectrum"/>'
        '<binaryDataArrayList count="2">%s%s</binaryDataArrayList>'
        "</spectrum></spectrumList></run></mzML>\n"
        % (count, _array(mzEncoded, mzTerms, "m/z array"), _array(intEncoded, intTerms, "intensity array"))
    )
    return str(path)


@pytest.mark.parametrize(
    "mzTerms, intTerms, mz, intensity",
    [
        (["MS-Numpress linear prediction compression"], ["MS-Numpress positive integer compression"],
         MZ, INTENSITY),
        (["MS-Numpress linear prediction compression followed by zlib compression"],
         ["MS-Numpress positive integer compression followed by zlib compression"],
         REFERENCE[1], REFERENCE[9]),
        (["zlib compression", "MS-Numpress linear prediction compression"],
         ["MS-Numpress positive integer compression", "zlib compression"],
         REFERENCE[1], REFERENCE[9]),
    ],
)
def test_a_numpress_mzml_spectrum(tmp_path, mzTerms, intTerms, mz, intensity):
    path = _mzml(tmp_path / "numpress.mzML", mzTerms, mz[2], intTerms, intensity[2])

    scan = mspy.parseMZML(path).scan()

    assert scan is not False
    numpy.testing.assert_array_equal(scan.profile, numpy.column_stack([mz[3], intensity[3]]))


def test_an_unsupported_compression_is_refused_not_misread(tmp_path):
    path = _mzml(
        tmp_path / "truncated.mzML",
        ["truncation, linear prediction and zlib compression"], MZ[2],
        ["no compression"], base64.b64encode(numpy.ones(8).tobytes()).decode(),
    )

    with pytest.raises(ValueError, match="unsupported compression: truncation, linear prediction"):
        mspy.parseMZML(path).scan()


# ---------------------------------------------------------------------------
# gzip
# ---------------------------------------------------------------------------


def _scan(height=100.0, rt=None):
    x = numpy.linspace(400.0, 410.0, 200)
    scan = mspy.scan(profile=numpy.column_stack([x, height * numpy.exp(-0.5 * ((x - 405.0) / 0.05) ** 2)]))
    scan.msLevel = 1
    if rt is not None:
        scan.retentionTime = rt
    return scan


def _gzip(path, target=None):
    target = target or path + ".gz"
    with open(path, "rb") as source, gzip.GzipFile(target, "wb") as packed:
        shutil.copyfileobj(source, packed)
    os.remove(path)
    return target


@pytest.mark.parametrize("writer, extension, docType", [
    (mspy.writeMZML, ".mzML", "mzML"),
    (mspy.writeMZXML, ".mzXML", "mzXML"),
])
def test_a_gzip_spectrum_reads_as_the_plain_one(tmp_path, writer, extension, docType):
    plain = str(tmp_path / ("plain" + extension))
    packed = str(tmp_path / ("run" + extension))
    writer(_scan(), {"title": ""}).write(plain)
    writer(_scan(), {"title": ""}).write(packed)
    packed = _gzip(packed)

    assert doc.documentType(packed) == docType
    document = doc.readDocument(packed, docType)
    assert document is not None
    assert document.title == "run"
    numpy.testing.assert_array_equal(
        document.spectrum.profile, _parsed(doc.readDocument(plain, docType)).spectrum.profile
    )


def test_a_gzip_run_lists_its_scans(tmp_path):
    run = []
    for index in range(3):
        scan = _scan(height=50.0 + 25 * index, rt=60.0 + 10 * index)
        scan.scanNumber = index + 1
        run.append(scan)
    plain = str(tmp_path / "plain.mzML")
    path = str(tmp_path / "run.mzML")
    mspy.writeMZML(run, {"title": "run"}).write(plain)
    mspy.writeMZML(run, {"title": "run"}).write(path)
    path = _gzip(path)

    parser = mspy.parseMZML(path)

    scanlist = parser.scanlist()
    assert scanlist == mspy.parseMZML(plain).scanlist()
    assert isinstance(scanlist, dict) and len(scanlist) == 3
    for scanID in scanlist:
        packedScan = parser.scan(scanID)
        plainScan = mspy.parseMZML(plain).scan(scanID)
        assert isinstance(packedScan, mspy.scan) and isinstance(plainScan, mspy.scan)
        numpy.testing.assert_array_equal(packedScan.profile, plainScan.profile)


def test_a_gzip_mgf(tmp_path):
    path = tmp_path / "spectra.mgf.gz"
    with gzip.open(path, "wt") as f:
        f.write("BEGIN IONS\nTITLE=a\n150.0 10.0\nEND IONS\nBEGIN IONS\nTITLE=b\n250.0 20.0\nEND IONS\n")

    assert doc.documentType(str(path)) == "MGF"
    scanlist = mspy.parseMGF(str(path)).scanlist()
    assert scanlist and [meta["title"] for meta in scanlist.values()] == ["a", "b"]


def test_a_gzip_xml_is_sniffed(tmp_path):
    path = str(tmp_path / "export.xml")
    mspy.writeMZML(_scan(), {"title": ""}).write(path)

    assert doc.documentType(_gzip(path)) == "mzML"


def test_a_gzip_file_without_the_extension_reads(tmp_path):
    path = str(tmp_path / "run.mzML")
    mspy.writeMZML(_scan(), {"title": ""}).write(path)
    _gzip(path, path + ".tmp")
    os.rename(path + ".tmp", path)

    assert mspy.parseMZML(path).scan() is not False


@pytest.mark.parametrize("name", ["peaks.msd.gz", "spectrum.txt.gz", "archive.gz"])
def test_other_gzip_files_are_not_claimed(tmp_path, name):
    path = tmp_path / name
    with gzip.GzipFile(path, "wb") as f:
        f.write(b"100 200\n")

    assert doc.documentType(str(path)) is False


def test_convert_names_outputs_without_gz(tmp_path):
    path = str(tmp_path / "run.mzML")
    mspy.writeMZML(_scan(), {"title": ""}).write(path)
    path = _gzip(path)

    status = convert.run(cli.parse_convert_args([path, "-f", "msd", "-d", str(tmp_path / "out")]))

    assert status == 0
    assert os.listdir(tmp_path / "out") == ["run.msd"]


def test_a_gzip_file_is_not_rewritten_in_place(tmp_path, capsys):
    path = tmp_path / "spectra.mgf.gz"
    with gzip.open(path, "wt") as f:
        f.write("BEGIN IONS\n150.0 10.0\nEND IONS\n")
    before = path.read_bytes()

    status = convert.run(
        cli.parse_convert_args([str(path), "--in-place", "--math", "normalize"], command=cli.PROCESS_COMMAND)
    )

    assert status == 1
    assert "does not write them" in capsys.readouterr().err
    assert path.read_bytes() == before
