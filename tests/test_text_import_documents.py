"""Text spectra read through gui.doc and the command line.

gui.doc imports wx (though it needs no display), so this module skips where
wx is unavailable; the parsing itself is tested in test_text_import.py.
"""

import os
import sys

import numpy
import pytest

import mspy

pytest.importorskip("gui.doc", reason="GUI stack (wx) not available")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gui import doc  # noqa: E402
from mmass_app import cli, convert  # noqa: E402

POINTS = [[100.0, 200.0], [101.5, 300.0]]


def _parsed(value):
    assert value is not False and value is not None  # parsers return False on failure
    return value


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


def test_a_text_document_reads_as_a_peak_list_when_asked(tmp_path):
    path = tmp_path / "peaks.txt"
    path.write_text("100.0\t200\n101.5\t300\n")

    document = _parsed(doc.readDocument(str(path), "XY", dataType="peaklist"))
    assert not document.spectrum.hasprofile()
    assert [(p.mz, p.ai) for p in document.spectrum.peaklist] == [tuple(p) for p in POINTS]

    # a profile otherwise, as before
    document = _parsed(doc.readDocument(str(path), "XY"))
    assert document.spectrum.hasprofile() and not document.spectrum.haspeaks()
