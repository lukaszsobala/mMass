"""Reading spectra from text (files and clipboard) and from MGF.

Text exports come from spreadsheets, R, instrument software and other mass
spectrometry programs, each with its own header, separator, decimal mark and
encoding. All of them must read the same, and what cannot be read must say
which line is wrong.
"""

import codecs
import os
import sys

import numpy
import pytest

import mspy

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gui import doc  # noqa: E402
from mmass_app import cli, convert  # noqa: E402

POINTS = [[100.0, 200.0], [101.5, 300.0]]


def _parsed(value):
    assert value is not False and value is not None  # parsers return False on failure
    return value


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "100.0 200\n101.5 300\n",
        "100.0\t200\n101.5\t300\n",
        "100.0,200\n101.5,300\n",
        "100.0;200\n101.5;300\n",
        "100.0 , 200\n101.5 300\n",  # separators mixed, as older files have
        "1.0e2 2e2\n1.015E+02 3.0e2\n",
        "100.0 200\r\n101.5 300\r\n\r\n",
        # headers: column names, quoted ones (R's write.csv), instrument lines
        "m/z intensity\n100.0 200\n101.5 300\n",
        "Mass\tIntensity\n100.0\t200\n101.5\t300\n",
        '"mass","intensity"\n"100.0","200"\n"101.5","300"\n',
        "Instrument: TOF\nDate: today\n\nX,Y\n100.0,200\n101.5,300\n",
        "# comment\n100.0 200\n# another\n101.5 300\n",
        # columns after the second are ignored
        "100.0\t200\t5.1\n101.5\t300\t6.2\n",
        "100.0,200,1,2\n101.5,300,3,4\n",
        # decimal commas, as spreadsheets write them in many locales
        "100,0;200\n101,5;300\n",
        "100,0\t200\n101,5\t300\n",
        "100\t200\n101,5\t300\n",  # the first line holds no decimal mark
        "100,0 200\n101,5 300\n",
    ],
)
def test_text_layouts_read_alike(text):
    assert mspy.parseXYText(text) == POINTS


@pytest.mark.parametrize(
    "text, line",
    [
        ("100.0 200\n101.5 300\nEnd of data\n", 3),
        ("x y\n100.0 200\n101.5\n", 3),
        ("100,5;200\n101,5\n", 2),
    ],
)
def test_a_bad_line_is_named(text, line):
    with pytest.raises(mspy.XYFormatError, match="line %d:" % line):
        mspy.parseXYText(text)


@pytest.mark.parametrize("text", ["", "\n\n", "Mass Intensity\nno numbers here\n", "100.0\n101.5\n"])
def test_text_without_data_is_refused(text):
    with pytest.raises(mspy.XYFormatError, match="no m/z and intensity"):
        mspy.parseXYText(text)


def test_a_comma_is_never_a_separator_once_it_was_a_decimal_mark():
    # "101,5" would otherwise read as m/z 101, intensity 5
    with pytest.raises(mspy.XYFormatError, match="line 2:"):
        mspy.parseXYText("100,5\t200\n101,5\n")


@pytest.mark.parametrize(
    "raw",
    [
        "100.0 200\n101.5 300\n".encode("utf-8"),
        codecs.BOM_UTF8 + "100.0 200\n101.5 300\n".encode("utf-8"),
        "# 5 µg\n100.0 200\n101.5 300\n".encode("latin-1"),
        "# 5 µg\n100.0 200\n101.5 300\n".encode("utf-8"),
        "100.0\t200\n101.5\t300\n".encode("utf-16"),  # with a BOM
        "100.0\t200\n101.5\t300\n".encode("utf-16-le"),
        "100.0\t200\n101.5\t300\n".encode("utf-16-be"),
    ],
)
def test_text_encodings(tmp_path, raw):
    path = tmp_path / "spectrum.txt"
    path.write_bytes(raw)

    scan = _parsed(mspy.parseXY(str(path)).scan())

    numpy.testing.assert_allclose(scan.profile, POINTS)


@pytest.mark.parametrize("extension", [".xy", ".txt", ".asc", ".csv", ".tsv", ".CSV"])
def test_text_extensions_are_recognised(tmp_path, extension):
    path = tmp_path / ("spectrum" + extension)
    path.write_text("100.0,200\n101.5,300\n")

    assert doc.documentType(str(path)) == "XY"
    numpy.testing.assert_allclose(_parsed(doc.readDocument(str(path), "XY")).spectrum.profile, POINTS)


def test_reading_a_malformed_file_says_why(tmp_path):
    path = tmp_path / "spectrum.csv"
    path.write_text("m/z,intensity\n100.0,200\n101.5,abc\n")

    with pytest.raises(mspy.XYFormatError) as raised:
        doc.readDocument(str(path), "XY")

    assert doc.readErrorMessage(raised.value) == 'line 3: expected m/z and intensity columns, found "101.5,abc"'


def test_read_error_messages():
    assert doc.readErrorMessage(ValueError("bad value")) == "ValueError: bad value"
    assert doc.readErrorMessage(KeyError()) == "KeyError"
    decode = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    assert doc.readErrorMessage(decode) == "the file is not text in a known encoding (invalid start byte)"


def test_a_csv_written_by_convert_reads_back(tmp_path):
    x = numpy.linspace(400.0, 410.0, 50)
    source = tmp_path / "single.mzML"
    mspy.writeMZML(mspy.scan(profile=numpy.column_stack([x, x * 2.0])), {"title": "t"}).write(str(source))
    target = tmp_path / "single.csv"
    again = tmp_path / "again.msd"

    assert convert.run(cli.parse_convert_args([str(source), "-o", str(target)])) == 0
    assert convert.run(cli.parse_convert_args([str(target), "-o", str(again)])) == 0

    profile = _parsed(doc.readDocument(str(again), "mSD")).spectrum.profile
    numpy.testing.assert_allclose(profile, numpy.column_stack([x, x * 2.0]), rtol=1e-6)


def test_convert_names_the_bad_line(tmp_path, capsys):
    source = tmp_path / "broken.txt"
    source.write_text("100.0 200\noops\n")

    status = convert.run(cli.parse_convert_args([str(source), "-o", str(tmp_path / "out.msd")]))

    assert status == 1
    assert 'line 2: expected m/z and intensity columns, found "oops"' in capsys.readouterr().err


# ---------------------------------------------------------------------------
# MGF
# ---------------------------------------------------------------------------


def _mgf(tmp_path, text):
    path = tmp_path / "spectra.mgf"
    path.write_text(text)
    return mspy.parseMGF(str(path))


def test_mgf_parameters_before_the_first_block_are_no_spectrum(tmp_path):
    parser = _mgf(
        tmp_path,
        "COM=search\nMASS=Monoisotopic\nCHARGE=2+\n\n"
        "BEGIN IONS\nTITLE=a\nPEPMASS=500.2 1000\n100 10\n200 20\nEND IONS\n\n"
        "BEGIN IONS\nTITLE=b\nPEPMASS=600.3\nCHARGE=3+\n150 5\nEND IONS\n",
    )

    scanlist = _parsed(parser.scanlist())

    assert [meta["title"] for meta in scanlist.values()] == ["a", "b"]
    assert [meta["pointsCount"] for meta in scanlist.values()] == [2, 1]
    # the global charge applies to every block that names none
    assert [meta["precursorCharge"] for meta in scanlist.values()] == [2, 3]
    assert _parsed(parser.scan(0)).precursorCharge == 2


def test_mgf_retention_time(tmp_path):
    parser = _mgf(
        tmp_path,
        "BEGIN IONS\nRTINSECONDS=60.5\n100 10\nEND IONS\n"
        "BEGIN IONS\nRTINSECONDS=70.0-72.5\n100 10\nEND IONS\n"
        "BEGIN IONS\n100 10\nEND IONS\n",
    )

    assert [meta["retentionTime"] for meta in _parsed(parser.scanlist()).values()] == [60.5, 70.0, None]
    assert _parsed(parser.scan(0)).retentionTime == 60.5


def test_mgf_points_outside_blocks_are_one_spectrum(tmp_path):
    parser = _mgf(tmp_path, "CHARGE=1+\n100 10\n200 20\n")

    scanlist = _parsed(parser.scanlist())

    assert list(scanlist) == [0]
    assert scanlist[0]["pointsCount"] == 2
    assert scanlist[0]["precursorCharge"] == 1


def test_mgf_of_parameters_only_holds_no_spectrum(tmp_path):
    parser = _mgf(tmp_path, "COM=nothing\nCHARGE=2+\n")

    assert parser.scan() is False


def test_mgf_retention_time_survives_convert(tmp_path):
    x = numpy.linspace(400.0, 410.0, 50)
    scan = mspy.scan(profile=numpy.column_stack([x, x]))
    scan.retentionTime = 123.5
    scan.setpeaklist(mspy.peaklist([mspy.peak(mz=405.0, ai=10.0)]))
    source = tmp_path / "single.mzML"
    mspy.writeMZML(scan, {"title": "t"}).write(str(source))
    target = tmp_path / "single.mgf"

    assert convert.run(cli.parse_convert_args([str(source), "-o", str(target)])) == 0

    assert _parsed(mspy.parseMGF(str(target)).scan()).retentionTime == pytest.approx(123.5)


@pytest.mark.parametrize(
    "name, text, separator",
    [
        ("b.tsv", "mass\tintensity\n100.0\t200\n101.5\t300\n", "\t"),
        ("a.csv", "mass;intensity\n100,0;200\n101,5;300\n", ";"),
    ],
)
def test_text_is_processed_in_place(tmp_path, name, text, separator):
    path = tmp_path / name
    path.write_text(text)
    options = cli.parse_convert_args(
        [str(path), "--in-place", "--math", "multiply", "--set", "math.multiplier=2"],
        command=cli.PROCESS_COMMAND,
    )

    assert convert.run(options) == 0

    lines = path.read_text().splitlines()
    assert all(line.count(separator) == 1 for line in lines)
    assert mspy.parseXYText(path.read_text()) == [[100.0, 400.0], [101.5, 600.0]]
