"""Reading spectra from text files and from MGF.

Text exports come from spreadsheets, R, instrument software and other mass
spectrometry programs, each with its own header, separator, decimal mark and
encoding. All of them must read the same, and what cannot be read must say
which line is wrong. These tests need only mspy; reading through gui.doc and
the command line is in test_text_import_documents.py.
"""

import codecs

import numpy
import pytest

import mspy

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
        # each column has its own decimal mark where the separator allows
        "100,0;200.0\n101.5;300,0\n",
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
        # the first character is no ASCII one, its high byte is not zero
        "Δm\t200\n100.0\t200\n101.5\t300\n".encode("utf-16-le"),
        "Δm\t200\n100.0\t200\n101.5\t300\n".encode("utf-16-be"),
    ],
)
def test_text_encodings(tmp_path, raw):
    path = tmp_path / "spectrum.txt"
    path.write_bytes(raw)

    scan = _parsed(mspy.parseXY(str(path)).scan())

    numpy.testing.assert_allclose(scan.profile, POINTS)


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



def test_mgf_retention_time_in_exponent_notation(tmp_path):
    parser = _mgf(tmp_path, "BEGIN IONS\nRTINSECONDS=1e-05\n100 10\nEND IONS\n"
                            "BEGIN IONS\nRTINSECONDS=1.5E+03-1.6E+03\n100 10\nEND IONS\n")

    assert [meta["retentionTime"] for meta in _parsed(parser.scanlist()).values()] == [1e-05, 1500.0]


def test_mgf_loose_spectrum_keeps_its_title_and_later_parameters(tmp_path):
    parser = _mgf(tmp_path, "TITLE=sample\n100 10\nCHARGE=2+\n200 20\n")

    scan = _parsed(parser.scan())

    assert scan.title == "sample"
    assert scan.precursorCharge == 2
    assert len(scan.peaklist) == 2


def test_mgf_loose_title_does_not_name_the_blocks(tmp_path):
    parser = _mgf(tmp_path, "TITLE=sample\n100 10\nBEGIN IONS\n150 5\nEND IONS\n")

    assert [meta["title"] for meta in _parsed(parser.scanlist()).values()] == ["sample", ""]


# PROFILE OR PEAK LIST
# --------------------


def test_text_reads_as_a_peak_list_when_asked(tmp_path):
    path = tmp_path / "peaks.csv"
    path.write_text("m/z,intensity\n1000.5,200\n1500.25,300\n")
    parser = mspy.parseXY(str(path))

    peaks = parser.scan("peaklist")
    assert isinstance(peaks, mspy.scan)
    assert not peaks.hasprofile()
    assert [(p.mz, p.ai) for p in peaks.peaklist] == [(1000.5, 200.0), (1500.25, 300.0)]

    # the older name of the same thing
    discrete = parser.scan("discrete")
    assert isinstance(discrete, mspy.scan)
    assert len(discrete.peaklist) == 2

    profile = parser.scan()
    assert isinstance(profile, mspy.scan)
    assert profile.hasprofile() and not profile.haspeaks()


def test_the_suggested_reading_of_text_follows_its_length(tmp_path):
    short = tmp_path / "short.txt"
    short.write_text("".join("%d 1\n" % (100 + i) for i in range(10)))
    long = tmp_path / "long.txt"
    long.write_text("".join("%d 1\n" % (100 + i) for i in range(mspy.parser_xy.PEAKLIST_LINES)))

    assert mspy.guessDataType(str(short)) == "peaklist"
    assert mspy.guessDataType(str(long)) == "profile"
    assert mspy.guessDataType(str(tmp_path / "missing.txt")) == "profile"


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_lines_are_counted_as_the_reader_reads_them(tmp_path, ending):
    # a last line without its end counts too
    rows = ["%d 1" % (100 + i) for i in range(mspy.parser_xy.PEAKLIST_LINES)]
    path = tmp_path / "spectrum.txt"
    path.write_bytes(ending.join(rows).encode())

    assert mspy.guessDataType(str(path)) == "profile"
    path.write_bytes(ending.join(rows[:-1]).encode())
    assert mspy.guessDataType(str(path)) == "peaklist"


def test_mixed_line_ends_are_all_counted(tmp_path):
    path = tmp_path / "spectrum.txt"
    half = mspy.parser_xy.PEAKLIST_LINES // 2
    path.write_bytes(b"100 1\r" * half + b"100 1\n" * half)

    assert mspy.guessDataType(str(path)) == "profile"


def test_a_crlf_split_between_blocks_is_one_line_end(tmp_path):
    # the file is read in blocks of 1 MiB; a CRLF across two must count once
    lines = mspy.parser_xy.PEAKLIST_LINES - 1
    row = b"100 1" + b" " * 395 + b"\r\n"
    first = b"100 1" + b" " * ((1 << 20) - 1 - 5) + b"\r\n"
    path = tmp_path / "spectrum.txt"
    path.write_bytes(first + row * (lines - 1))
    assert first.index(b"\r") == (1 << 20) - 1

    assert mspy.guessDataType(str(path)) == "peaklist"


def test_utf16_crlf_is_one_line_end(tmp_path):
    rows = ["%d 1" % (100 + i) for i in range(mspy.parser_xy.PEAKLIST_LINES - 1)]
    path = tmp_path / "spectrum.txt"
    for encoding in ("utf-16-le", "utf-16-be"):
        path.write_bytes(("\r\n".join(rows) + "\r\n").encode(encoding))
        assert mspy.guessDataType(str(path)) == "peaklist"
