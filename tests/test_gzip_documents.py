"""Gzip compressed data files opened through gui.doc and the command line.

gui.doc imports wx (though it needs no display), so this module skips where
wx is unavailable; reading them is tested in test_numpress_gzip.py.
"""

import gzip
import os
import shutil
import sys

import numpy
import pytest

import mspy

pytest.importorskip("gui.doc", reason="GUI stack (wx) not available")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gui import doc  # noqa: E402
from mmass_app import cli, convert  # noqa: E402


def _parsed(value):
    assert value is not False and value is not None  # parsers return False on failure
    return value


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



def test_a_gzip_mgf_is_recognised(tmp_path):
    path = tmp_path / "spectra.mgf.gz"
    with gzip.open(path, "wt") as f:
        f.write("BEGIN IONS\n150.0 10.0\nEND IONS\n")

    assert doc.documentType(str(path)) == "MGF"


def test_a_gzip_xml_is_sniffed(tmp_path):
    path = str(tmp_path / "export.xml")
    mspy.writeMZML(_scan(), {"title": ""}).write(path)

    assert doc.documentType(_gzip(path)) == "mzML"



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


def test_a_bruker_dataset_folder_ending_in_gz_is_still_one(tmp_path):
    fid = tmp_path / "dataset.gz" / "0_A1" / "1" / "1SRef" / "fid"
    fid.parent.mkdir(parents=True)
    fid.write_bytes(b"")

    assert doc.documentType(str(tmp_path / "dataset.gz")) == "bruker"
