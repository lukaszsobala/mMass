"""A real msconvert --zstd --dictZstd file (pwiz 4.0.26337) read by mMass.

The mzML below was produced by `msconvert tiny.mzML --mzML --zstd --dictZstd`
from a synthetic input of three centroid spectra: 300, 256 and 8 peaks, with
m/z = 100 + 3.7*i (resp. 100 + 2.9*i, 200 + 5*i) and float32 intensities
1000/(i%7+1), float(i%5), 500. The m/z arrays are dictionary-encoded zstd
(MS:1003782, 64-bit), the intensity arrays plain zstd (MS:1003780, 32-bit).
Every array is decoded and compared exactly with the input values.
"""

import base64
import xml.etree.ElementTree as ET

import numpy
import pytest

import mspy
from mspy import numpress

MSCONVERT_DICT_ZSTD = r"""<?xml version="1.0" encoding="utf-8"?>
<indexedmzML xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="http://psi.hupo.org/ms/mzml http://psidev.info/files/ms/mzML/xsd/mzML1.1.2_idx.xsd" xmlns="http://psi.hupo.org/ms/mzml">
  <mzML xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="http://psi.hupo.org/ms/mzml http://psidev.info/files/ms/mzML/xsd/mzML1.1.0.xsd" id="tiny" version="1.1.0">
    <cvList count="2">
      <cv id="MS" fullName="Proteomics Standards Initiative Mass Spectrometry Ontology" version="4.1.257" URI="http://purl.obolibrary.org/obo/ms/psi-ms.obo" />
      <cv id="UO" fullName="Unit Ontology" version="releases/2026-01-16" URI="http://purl.obolibrary.org/obo/uo.obo" />
    </cvList>
    <fileDescription>
      <fileContent />
      <sourceFileList count="1">
        <sourceFile id="tiny.mzML" name="tiny.mzML" location="file:///D:\git\mMass-nelie">
          <cvParam cvRef="MS" accession="MS:1000569" name="SHA-1" value="5fa457c2ad86d50d5a0428836e63ebaf2e8779fe" />
        </sourceFile>
      </sourceFileList>
    </fileDescription>
    <softwareList count="1">
      <software id="pwiz_4.0.26337" version="4.0.26337">
        <cvParam cvRef="MS" accession="MS:1000615" name="ProteoWizard software" value="" />
      </software>
    </softwareList>
    <dataProcessingList count="1">
      <dataProcessing id="pwiz_Reader_conversion">
        <processingMethod order="0" softwareRef="pwiz_4.0.26337">
          <cvParam cvRef="MS" accession="MS:1000544" name="Conversion to mzML" value="" />
          <cvParam cvRef="MS" accession="MS:1001885" name="command-line parameters" value="tiny.mzML --mzML --zstd --dictZstd -o out/" />
        </processingMethod>
      </dataProcessing>
    </dataProcessingList>
    <run id="tiny">
      <spectrumList count="3" defaultDataProcessingRef="pwiz_Reader_conversion">
        <spectrum index="0" id="scan=1" defaultArrayLength="300">
          <cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="1" />
          <cvParam cvRef="MS" accession="MS:1000127" name="centroid spectrum" value="" />
          <binaryDataArrayList count="2">
            <binaryDataArray encodedLength="1152">
              <cvParam cvRef="MS" accession="MS:1000523" name="64-bit float" value="" />
              <cvParam cvRef="MS" accession="MS:1003782" name="dictionary-encoded zstd compression" value="" />
              <cvParam cvRef="MS" accession="MS:1000514" name="m/z array" value="" />
              <binary>KLUv/WDICq0aANQvcAkALAEAzZpmMwDNmjOaAGbNNGdnzZrNADRmM2c0NM1mAJpnAJozNM2aZjRnM8yZZjOZAGbMmcwAM2YzzGYAmezZxrOgjHkzqSCWDIP5cOZc00nANqwjmRCG/HPpYNZMwzmwJpwTiQB27DFsqOMeWZTQC0aBvPgzbqnkIFuW0QxIg775NHCr5iFcmNMOSYTA+zZxrOgjXpnUEEuGwfw4c67pJGCb1hFMiMP+OXSw6xMwTmyJp8TiAB07WHaUsc/sCihFY4CevNn3FDJQbYuoxuQBHzxaeJWz0O4MKUdkgqC92/gWNFFvjKrI5QMgPlx5l7TS8A0rSGaEob/c+hg1U3COrMnnBCJAXXuYttTxDyxKaIWjwN78GTdUcpCty+gGJEFffJq41fMQLkxph6TC4P0bOFZ0ka/M6gQSITA/TlxreomYprXE0+Lw/w4dLDpJWGd2hJOiscDO3ez7ChgnNkVUYnGAj56su8rZWVlaW1xdXl9gYGFhYmJiY2NkZGVlZmZnZ2hoaGlpampra2xsbW1ubm9vb3BwcHBxcXFxcnJycnJzc3NzdHR0dHV1dXV1dnZ2dnd3d3d4eHh4eHl5eXl6enp6e3t7e3t8fHx8fX19fX5+fn5+f39/f4CAgYGCgoODhISFhYaGh4eIiImJioqLi4yMjY2Ojo+PkJCRkZKSQEAAAQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyAhIiMkJSYnKCkqKywtLi8wMTIzNDU2Nzg5Ojs8PT4/QEFCQ0RFRkdISUpLTE1OT1BRUlNUVVZXWGFiY2RlZmdoaWprbG1ub3BxcnN0dXZ3eHl6e3x9fn+AgYKDhIWGh4iJiouMjY6PkJGSk5SVlpeYmZqbnJ2en6ChoqOkpaanqKmqq6ytrq+wsbKztLW2t7i5uru8vb6/wMHCw8TFxsfIycrLzM3Oz9DR0tPU1dbX2Nna29zd3t/g4eLj5OXm5+jp6uvs7e7v8PHy8/T19vf4+fr7/P3+/wABLCCAw6bSBoApfJC6nwakkWzWe06q7Wi7hprRcpPbaLnNbTS55Xa03OQ2mtwit53hMHpfVLGI0M/AIKUr6aLX8eE1/byKiKI7VnWDrWWW+RQo0oyLDwE=</binary>
            </binaryDataArray>
            <binaryDataArray encodedLength="64">
              <cvParam cvRef="MS" accession="MS:1000521" name="32-bit float" value="" />
              <cvParam cvRef="MS" accession="MS:1003780" name="zstd compression" value="" />
              <cvParam cvRef="MS" accession="MS:1000515" name="intensity array" value="" />
              <binary>KLUv/WCwAy0BANgAAHpEAAD6Q6uqpkMAAHpDAABIQ6uqJkNu2w4CAI78fPCwcww=</binary>
            </binaryDataArray>
          </binaryDataArrayList>
        </spectrum>
        <spectrum index="1" id="scan=2" defaultArrayLength="256">
          <cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="1" />
          <cvParam cvRef="MS" accession="MS:1000127" name="centroid spectrum" value="" />
          <binaryDataArrayList count="2">
            <binaryDataArray encodedLength="992">
              <cvParam cvRef="MS" accession="MS:1000523" name="64-bit float" value="" />
              <cvParam cvRef="MS" accession="MS:1003782" name="dictionary-encoded zstd compression" value="" />
              <cvParam cvRef="MS" accession="MS:1000514" name="m/z array" value="" />
              <binary>KLUv/WAQCeUWAKQnEAgAAQCaM81mzZpmM8zNmZoAZswzmQBmzZrMADNmmc0AmTPMZsyZmQC5cyzmoFkTzIYgfNk2k/BMqQZjwBx51jOQ7EmmA2C8GXbTMIzpRqMAXLkWc9AsieZDoPxZtgk4ZpTD8SBOfKvZCDZkk8HwHkx7qdgGNGORwO4cS3mo1gQzYZC+7BtJeKbUAzFgjrzrGUh2pNMBMF6Mu+kYRnSj0QAuXIu56BZEc6HQ/ixbibjmFENxoM78FSxEW3KJoLjP5v0ULENacYigt87l/BQrQllwiJ+2zeT8EypBWHCHnrXM5PsSKUBYb4adtMzj+hEoQFduhZy0y+L5ECg/Vm2EnLPK4fgQJz5VbISbssng+A8mPVRsg5qxyOD3DiU8VGuCmbDI3/YNJDxZWVpbW1xdXl5fYGBgYWFhYmJjY2NkZGRlZWVmZmdnZ2hoaGlpaWpqa2trbGxsbW1tbm5ub29wcHFyc3R1dnd4eXp7fH1+f4CBgoOEhYaHiImKiopAAAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8gISIjJCUmJygpKissLS4vMDEyMzQ1Njc4OTo7PD0+P0BBQkNERUZHSElKS0xNTk9QUVJTVFVWV1hZWl9gYWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXp7fH1+f4CBgoOEhYaHiImKi4yNjo+QkZKTlJWWl5iZmpucnZ6foKGio6SlpqeoqaqrrK2ur7CxsrO0tba3uLm6u7y9vr/AwcLDxMXGx8jJysvMzc7P0NHS09TV1tfY2drb3N3e3+Dh4uPk5ebn6Onq6+zt7u/w8fLz9PX29/j5+vv8/f7/AEaokW2kYv+PDtBDpjES4IJ6gtMIzwg/JQ6FEw32Ij4kddPCP18tN1GxGoASTCDoQDwDcgYnq8QYl7Z9mfCGw7hK06pBmRRPQv0/8vmzGcGDk08Vhn87kwKwywUz4P3mDA==</binary>
            </binaryDataArray>
            <binaryDataArray encodedLength="52">
              <cvParam cvRef="MS" accession="MS:1000521" name="32-bit float" value="" />
              <cvParam cvRef="MS" accession="MS:1003780" name="zstd compression" value="" />
              <cvParam cvRef="MS" accession="MS:1000515" name="intensity array" value="" />
              <binary>KLUv/WAAA+UAAIgAAIA/AAAAQAAAQEAAAIBAAAMA428WALquoA0=</binary>
            </binaryDataArray>
          </binaryDataArrayList>
        </spectrum>
        <spectrum index="2" id="scan=3" defaultArrayLength="8">
          <cvParam cvRef="MS" accession="MS:1000511" name="ms level" value="1" />
          <cvParam cvRef="MS" accession="MS:1000127" name="centroid spectrum" value="" />
          <binaryDataArrayList count="2">
            <binaryDataArray encodedLength="64">
              <cvParam cvRef="MS" accession="MS:1000523" name="64-bit float" value="" />
              <cvParam cvRef="MS" accession="MS:1003782" name="dictionary-encoded zstd compression" value="" />
              <cvParam cvRef="MS" accession="MS:1000514" name="m/z array" value="" />
              <binary>KLUv/SBYLQEA4FAACACgQOCAIMBgaWlqamtsbG1AAAECAwQFBgcDEACyRcQDFg==</binary>
            </binaryDataArray>
            <binaryDataArray encodedLength="28">
              <cvParam cvRef="MS" accession="MS:1000521" name="32-bit float" value="" />
              <cvParam cvRef="MS" accession="MS:1003780" name="zstd compression" value="" />
              <cvParam cvRef="MS" accession="MS:1000515" name="intensity array" value="" />
              <binary>KLUv/SAgVQAAIAAA+kMBADOOCA==</binary>
            </binaryDataArray>
          </binaryDataArrayList>
        </spectrum>
      </spectrumList>
    </run>
  </mzML>
  <indexList count="2">
    <index name="spectrum">
      <offset idRef="scan=1">1922</offset>
      <offset idRef="scan=2">4276</offset>
      <offset idRef="scan=3">6457</offset>
    </index>
    <index name="chromatogram" />
  </indexList>
  <indexListOffset>7719</indexListOffset>
  <fileChecksum>0aac85f7424954ad2db8080a2bca057c15aca7e6</fileChecksum>
</indexedmzML>
"""

NS = "{http://psi.hupo.org/ms/mzml}"

# the synthetic input the file was converted from
EXPECTED_MZ = {1: 100.0 + 3.7 * numpy.arange(300), 2: 100.0 + 2.9 * numpy.arange(256), 3: 200.0 + 5.0 * numpy.arange(8)}
EXPECTED_INT = {
    1: numpy.array([1000.0 / (i % 7 + 1) for i in range(300)], dtype="<f4"),
    2: numpy.array([float(i % 5) for i in range(256)], dtype="<f4"),
    3: numpy.full(8, 500.0, dtype="<f4"),
}


@pytest.fixture
def mzml_path(tmp_path):
    path = tmp_path / "tiny_dict.mzML"
    path.write_text(MSCONVERT_DICT_ZSTD)
    return str(path)


def _spectra(path):
    root = ET.parse(path).getroot()
    return {int(s.get("id").split("=")[1]): s for s in root.iter(NS + "spectrum")}


def _arrays(spectrum):
    # the base64 text is kept; tests decode it through _decoded()
    out = {}
    for bda in spectrum.iter(NS + "binaryDataArray"):
        cvs = {c.get("accession") for c in bda.iter(NS + "cvParam")}
        kind = "mz" if "MS:1000514" in cvs else "int"
        out[kind] = {"cvParams": cvs, "precision": 64 if "MS:1000523" in cvs else 32,
                     "text": bda.find(NS + "binary").text}
    return out


def _decoded(array):
    return base64.b64decode(array["text"])


def test_the_scanlist_lists_the_three_scans(mzml_path):
    scanlist = mspy.parseMZML(mzml_path).scanlist()

    assert sorted(scanlist) == [1, 2, 3]
    assert [scanlist[i]["pointsCount"] for i in (1, 2, 3)] == [300, 256, 8]
    assert all(scanlist[i]["msLevel"] == 1 and scanlist[i]["spectrumType"] == "discrete" for i in (1, 2, 3))


def test_the_arrays_are_declared_as_msconvert_wrote_them(mzml_path):
    for spectrum in _spectra(mzml_path).values():
        arrays = _arrays(spectrum)
        # m/z: dictionary-encoded zstd, 64-bit; intensity: plain zstd, 32-bit
        assert arrays["mz"]["cvParams"] >= {"MS:1000523", "MS:1003782", "MS:1000514"}
        assert arrays["mz"]["precision"] == 64
        assert arrays["int"]["cvParams"] >= {"MS:1000521", "MS:1003780", "MS:1000515"}
        assert arrays["int"]["precision"] == 32


@pytest.mark.parametrize("number", [1, 2, 3])
def test_every_scan_decodes_exactly_from_the_real_msconvert_arrays(mzml_path, number):
    scan = mspy.parseMZML(mzml_path).scan(number)

    assert scan is not False
    peaks = scan.peaklist
    assert len(peaks) == len(EXPECTED_MZ[number])
    numpy.testing.assert_array_equal([p.mz for p in peaks], EXPECTED_MZ[number])
    numpy.testing.assert_array_equal([p.ai for p in peaks], EXPECTED_INT[number].astype(numpy.float64))


@pytest.mark.parametrize(
    "number, distinct, width",
    [(1, 300, 2), (2, 256, 2), (3, 8, 1)],  # pwiz pads dictionaries, so 256 distinct -> 2-byte indices
)
def test_the_mz_dictionary_headers(mzml_path, number, distinct, width):
    array = _arrays(_spectra(mzml_path)[number])["mz"]
    raw = _decoded(array)
    plain = numpress._zstdDecompress(raw)
    offset, count = (int(v) for v in numpy.frombuffer(plain[:16], dtype="<u8"))

    assert count == distinct
    assert (len(plain) - offset) // len(EXPECTED_MZ[number]) == width

    out = numpress.decompress(raw, "zstd-dict", 64, count=len(EXPECTED_MZ[number]))
    numpy.testing.assert_array_equal(numpy.frombuffer(out, dtype="<f8"), EXPECTED_MZ[number])


def test_scan3_mz_dictionary_header(mzml_path):
    # covered for every scan by test_the_mz_dictionary_headers; here the raw
    # header of the smallest one, eight distinct values and one-byte indices
    raw = _decoded(_arrays(_spectra(mzml_path)[3])["mz"])
    plain = numpress._zstdDecompress(raw)
    offset, distinct = (int(v) for v in numpy.frombuffer(plain[:16], dtype="<u8"))

    assert distinct == 8
    assert (len(plain) - offset) // 8 == 1


@pytest.mark.parametrize("number", [1, 2, 3])
def test_the_plain_zstd_intensity_arrays_decode_to_the_input_values(mzml_path, number):
    raw = _decoded(_arrays(_spectra(mzml_path)[number])["int"])

    out = numpress.decompress(raw, "zstd")

    assert isinstance(out, bytes)
    numpy.testing.assert_array_equal(numpy.frombuffer(out, dtype="<f4"), EXPECTED_INT[number])