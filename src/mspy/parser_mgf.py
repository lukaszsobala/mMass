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
import re
import os.path
from copy import deepcopy

# load objects
from . import obj_peak
from . import obj_peaklist
from . import obj_scan

# PARSE MGF DATA
# --------------


class parseMGF:
    """Parse data from MGF."""

    def __init__(self, path):
        self.path = path
        self._scans = None
        self._scanlist = None

        # check path
        if not os.path.exists(path):
            raise IOError("File not found! --> " + self.path)

    # ----

    def load(self):
        """Load all scans into memory."""
        self._parseData()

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

    def scanlist(self):
        """Get list of all scans in the document."""

        # use preloaded data if available
        if self._scanlist:
            return self._scanlist

        # parse data
        self._parseData()

        return self._scanlist

    # ----

    def scan(self, scanID=None, dataType=None):
        """Get spectrum from document."""

        # parse file
        if not self._scans:
            self._parseData()

        # check data
        if not self._scans:
            return False

        # check selected scan
        if scanID in self._scans:
            data = self._scans[scanID]
        else:
            data = self._scans[0]

        # return scan
        return self._makeScan(data, dataType)

    # ----

    def _parseData(self):
        """Parse data."""

        # clear buffers
        scans: dict = {}
        self._scans = scans
        self._scanlist = None

        # open document
        try:
            with open(self.path, "r", encoding="utf-8", errors="ignore") as document:
                rawData = document.readlines()
        except IOError:
            return False

        headerPattern = re.compile("^([A-Za-z_]+)=(.*)")
        pointPattern = re.compile(r"[ \t]+")
        numberPattern = re.compile(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?")
        currentID = None  # the ion block being read; None between blocks
        loose = None  # data points outside any ion block, as one spectrum
        looseTitle = None  # a TITLE outside the blocks names only that one
        defaults = {}  # parameters before the first block apply to every block

        def newScan():
            scanID = len(scans)
            scans[scanID] = {
                "title": "",
                "scanNumber": scanID,
                "parentScanNumber": None,
                "msLevel": None,
                "pointsCount": 0,
                "polarity": None,
                "retentionTime": None,
                "lowMZ": None,
                "highMZ": None,
                "basePeakMZ": None,
                "basePeakIntensity": None,
                "totIonCurrent": None,
                "precursorMZ": None,
                "precursorIntensity": None,
                "precursorCharge": None,
                "spectrumType": "unknown",
                "data": [],
            }
            return scanID

        def readParameter(name, value, target):
            if name == "TITLE":
                target["title"] = value.strip()
            elif name == "PEPMASS":
                try:
                    target["precursorMZ"] = float(pointPattern.split(value.strip())[0])
                except ValueError:
                    pass
            elif name == "CHARGE":
                charge = value.strip()
                if charge and charge[-1] in ("+", "-"):
                    charge = charge[-1] + charge[:-1]
                try:
                    target["precursorCharge"] = int(charge)
                except ValueError:
                    pass
            elif name == "RTINSECONDS":
                # a single time ("1e-05" too) or a range ("12.5-14.0"): the start
                start = numberPattern.match(value.strip())
                if start:
                    target["retentionTime"] = float(start.group(0))

        # parse each line
        for line in rawData:
            line = line.strip()

            # discard comments
            if not line or line[0] in ("#", ";", "!", "/"):
                continue

            # ion blocks
            if line == "BEGIN IONS":
                currentID = newScan()
                scans[currentID].update(defaults)
                continue
            if line == "END IONS":
                currentID = None
                continue

            # get header data: of the block, or for every block when outside
            parts = headerPattern.match(line)
            if parts:
                name = parts.group(1).upper()
                if currentID is None:
                    readParameter(name, parts.group(2), defaults)
                    looseTitle = defaults.pop("title", looseTitle)
                    if loose is not None:
                        readParameter(name, parts.group(2), scans[loose])
                else:
                    readParameter(name, parts.group(2), scans[currentID])
                continue

            # append datapoint
            parts = pointPattern.split(line)
            point = [0, 100.0]
            try:
                point[0] = float(parts[0])
            except ValueError:
                continue
            try:
                point[1] = float(parts[1])
            except (ValueError, IndexError):
                pass
            if currentID is None:
                if loose is None:
                    loose = newScan()
                    scans[loose].update(defaults)
                    if looseTitle is not None:
                        scans[loose]["title"] = looseTitle
                scanID = loose
            else:
                scanID = currentID
            scans[scanID]["data"].append(point)
            scans[scanID]["pointsCount"] += 1

        # make scanlist
        if self._scans:
            self._scanlist = deepcopy(self._scans)
            for scanNumber in self._scanlist:
                del self._scanlist[scanNumber]["data"]

    # ----

    def _makeScan(self, scanData, dataType):
        """Make scan object from raw data."""

        # parse data as peaklist (discrete points)
        if dataType == "peaklist" or (
            dataType is None and len(scanData["data"]) < 3000
        ):
            buff = []
            for point in scanData["data"]:
                buff.append(obj_peak.peak(point[0], point[1]))
            scan = obj_scan.scan(peaklist=obj_peaklist.peaklist(buff))

        # parse data as spectrum (continuous line)
        else:
            scan = obj_scan.scan(profile=scanData["data"])

        # set metadata
        scan.title = scanData["title"]
        scan.scanNumber = scanData["scanNumber"]
        scan.parentScanNumber = scanData["parentScanNumber"]
        scan.msLevel = scanData["msLevel"]
        scan.polarity = scanData["polarity"]
        scan.retentionTime = scanData["retentionTime"]
        scan.totIonCurrent = scanData["totIonCurrent"]
        scan.basePeakMZ = scanData["basePeakMZ"]
        scan.basePeakIntensity = scanData["basePeakIntensity"]
        scan.precursorMZ = scanData["precursorMZ"]
        scan.precursorIntensity = scanData["precursorIntensity"]
        scan.precursorCharge = scanData["precursorCharge"]

        return scan

    # ----
