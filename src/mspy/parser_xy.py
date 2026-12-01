# -------------------------------------------------------------------------
#     Copyright (C) 2005-2013 Martin Strohalm <www.mmass.org>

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

# load libs
import codecs
import math
import os.path

# load objects
from . import obj_peak
from . import obj_peaklist
from . import obj_scan

# PARSE SIMPLE ASCII XY
# ---------------------

# column separators, in the order they are tried; whitespace (None) comes last
# because "100.5, 200" holds both a comma and a space
_SEPARATORS = ("\t", ";", ",", None)

# lines starting with these are comments wherever they are
_COMMENTS = ("#", ";", "!", "%", "//")


class XYFormatError(ValueError):
    """Text that cannot be read as m/z and intensity columns."""


# a text file of fewer lines is more likely a peak list than a profile, as
# for MGF spectra (parser_mgf)
PEAKLIST_LINES = 3000


def guessDataType(path):
    """"peaklist" or "profile": which a text file more likely holds.

    Text says nothing about it, so this only counts the lines, cheaply; the
    user is asked, and this is the suggested answer. Lines end in LF, CRLF or
    CR alone, mixed too, as parseXYText reads them, and a last line may have
    no end.
    """

    def pairs(data):
        # CRLF, also in UTF-16 (0D 00 0A in either byte order)
        return data.count(b"\r\n") + data.count(b"\r\x00\n")

    try:
        with open(path, "rb") as document:
            breaks = 0
            carry = b""  # the end of the last block, for a CRLF split by it
            last = b""
            for block in iter(lambda: document.read(1 << 20), b""):
                breaks += block.count(b"\n") + block.count(b"\r")
                breaks -= pairs(carry + block) - pairs(carry)
                carry = block[-2:]
                # the last byte that is not a zero of UTF-16
                text = block.rstrip(b"\x00")
                if text:
                    last = text[-1:]
                if breaks >= PEAKLIST_LINES:
                    return "profile"
    except OSError:
        return "profile"
    lines = breaks + (1 if last and last not in b"\r\n" else 0)
    return "profile" if lines >= PEAKLIST_LINES else "peaklist"


def decodeText(raw):
    """Text of a file in UTF-8 (with or without BOM), UTF-16 or Latin-1."""

    if raw.startswith(codecs.BOM_UTF8):
        return raw[len(codecs.BOM_UTF8):].decode("utf-8", errors="replace")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")

    # UTF-16 without a BOM: every other byte of ASCII text is zero, the
    # second of each pair in little-endian order, the first in big-endian
    head = raw[:200]
    if head and head.count(0) * 3 > len(head):
        evenZeros = head[0::2].count(0)
        oddZeros = head[1::2].count(0)
        encoding = "utf-16-be" if evenZeros > oddZeros else "utf-16-le"
        return raw.decode(encoding, errors="replace")

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        # an instrument export with a stray "µ" in its header, say
        return raw.decode("latin-1")


def _number(text, decimalComma):
    """A finite float from one column, or None."""

    text = text.strip().strip("\"'").strip()
    if decimalComma:
        if "." in text:
            return None
        text = text.replace(",", ".")
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _point(line, separator, decimalComma=(False, True)):
    """m/z, intensity and whether a decimal comma was read, or None.

    The first two columns are read. A comma is taken for the decimal point
    when it cannot be the separator ("100,5;2000" or "100,5<tab>2000", as
    spreadsheets write in many locales).
    """

    parts = line.split(separator) if separator else line.split()
    if len(parts) < 2:
        return None

    # each column on its own: "100,5;200.0" holds both marks
    point = []
    usedComma = False
    for part in parts[:2]:
        for comma in decimalComma if separator != "," else (False,):
            value = _number(part, comma)
            if value is not None:
                point.append(value)
                usedComma = usedComma or comma
                break
        else:
            return None
    return point, usedComma


def parseXYText(text):
    """Read m/z and intensity columns from text, as a list of [mz, intensity].

    Lines before the first data line are a header and skipped (column names,
    instrument settings); comment lines are skipped anywhere. Columns are
    separated by tabs, semicolons, commas or spaces; columns after the second
    are ignored. Raises XYFormatError, naming the line, for anything else.
    """

    separator = False  # not known until the first data line
    decimalComma = False  # seen in any data line
    data = []

    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith(_COMMENTS):
            continue

        # the file's separator first (set by the first data line), then the
        # others, as lines of older files mix them ("100.0, 200" and
        # "101.0 300"); never a comma once commas were decimal points
        candidates = [separator] if separator is not False else []
        candidates += [c for c in _SEPARATORS if c != separator]
        found = None
        for candidate in candidates:
            if candidate is not None and candidate not in line:
                continue
            if candidate == "," and decimalComma:
                continue
            found = _point(line, candidate)
            if found is not None:
                if separator is False:
                    separator = candidate
                break

        if found is not None:
            point, comma = found
            decimalComma = decimalComma or comma
            data.append(point)

        # lines before the first data line are a header
        elif data:
            shown = line if len(line) <= 40 else line[:37] + "..."
            raise XYFormatError(
                'line %d: expected m/z and intensity columns, found "%s"' % (number, shown)
            )

    if not data:
        raise XYFormatError("no m/z and intensity columns found")

    return data


class parseXY:
    """Parse data from ASCII XY."""

    def __init__(self, path):
        self.path = path

        # check path
        if not os.path.exists(path):
            raise IOError("File not found! --> " + self.path)

    # ----

    def info(self):
        """Get document info."""

        data = {
            "title": "",
            "operator": "",
            "contact": "",
            "institution": "",
            "date": "",
            "instrument": "",
            "notes": "",
        }

        return data

    # ----

    def scan(self, dataType="continuous"):
        """Get spectrum from document.

        dataType "peaklist" (or "discrete") reads the points as peaks, anything
        else as a profile. Raises XYFormatError when the text holds no m/z and
        intensity columns.
        """

        # parse file
        data = self._parseData()

        # check data
        if not data:
            return False

        # return scan
        return self._makeScan(data, dataType)

    # ----

    def _parseData(self):
        """Parse data."""

        # open document
        try:
            with open(self.path, "rb") as document:
                raw = document.read()
        except IOError:
            return False

        return parseXYText(decodeText(raw))

    # ----
    def _makeScan(self, scanData, dataType):
        """Make scan object from raw data."""

        # parse data as peaklist (discrete points)
        if dataType in ("peaklist", "discrete"):
            buff = []
            for point in scanData:
                buff.append(obj_peak.peak(point[0], point[1]))
            scan = obj_scan.scan(peaklist=obj_peaklist.peaklist(buff))

        # parse data as spectrum (continuous line)
        else:
            scan = obj_scan.scan(profile=scanData)

        return scan

    # ----
