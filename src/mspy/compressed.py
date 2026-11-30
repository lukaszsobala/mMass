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

"""Data files that may be gzip compressed, as repositories serve them.

PRIDE and MassIVE offer mzML (and MGF) downloads as .mzML.gz; such a file
is read as it is, without unpacking it first. A file is gunzipped when it
starts with the gzip signature, whatever its name; its name ("run.mzML.gz")
gives the format and the title ("run").
"""

import gzip
import io
import os.path

GZIP_EXTENSION = ".gz"
GZIP_MAGIC = b"\x1f\x8b"

# formats read from gzip files, by the extension under .gz
GZIP_FORMATS = (".mzml", ".mzxml", ".mzdata", ".xml", ".mgf")


def isGzip(path):
    """Whether the file at path is gzip compressed."""

    try:
        with open(path, "rb") as f:
            return f.read(2) == GZIP_MAGIC
    except OSError:
        return False


def openData(path):
    """A binary file of path's contents, gunzipped when it is gzip."""

    if isGzip(path):
        return gzip.GzipFile(path, "rb")
    return open(path, "rb")


def openText(path, encoding="utf-8", errors="ignore"):
    """A text file of path's contents, gunzipped when it is gzip."""

    return io.TextIOWrapper(openData(path), encoding=encoding, errors=errors)


def splitName(fileName):
    """(base name, lowercase extension) of a file name, under any .gz.

    "run.mzML.gz" gives ("run", ".mzml"), "run.mzML" gives ("run", ".mzml").
    """

    base, extension = os.path.splitext(fileName)
    if extension.lower() == GZIP_EXTENSION:
        base, extension = os.path.splitext(base)
    return base, extension.lower()


def isGzipName(fileName):
    """Whether a file name ends with .gz."""

    return fileName.lower().endswith(GZIP_EXTENSION)
