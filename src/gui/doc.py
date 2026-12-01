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
import sys
import struct
import base64
import zlib
import copy
import pickle
import xml.dom.minidom
import os.path
import re
import time
import numpy
import wx
from typing import Any

# load modules
from . import config
from . import differences
from . import session
from . import undo
import mspy

# DOCUMENT STRUCTURE
# ------------------

# scan metadata stored for every scan of an LC-MS run in .msd files, with the
# type each value is read back as
MSD_SCAN_ATTRIBUTES = {
    "scanNumber": int,
    "parentScanNumber": int,
    "msLevel": int,
    "polarity": int,
    "retentionTime": float,
    "lowMZ": float,
    "highMZ": float,
    "basePeakMZ": float,
    "basePeakIntensity": float,
    "totIonCurrent": float,
    "precursorMZ": float,
    "precursorIntensity": float,
    "precursorCharge": int,
    "pointsCount": int,
    "spectrumType": str,
    "filterString": str,
    "instrumentConfigurationRef": str,
    "title": str,
}


# fragment spectra whose precursors lie closer than this (Da) are spectra of
# one precursor: DDA picks the same ion again and again at slightly different
# m/z, and an isolation window is at least about 1 Da wide
PRECURSOR_TOLERANCE = 0.5


def traceKey(meta):
    """Key of the chromatogram trace a scan belongs to.

    MS1 scans are split by acquisition (mspy.acquisitionkey). Fragment spectra
    are split by MS level, polarity and how they were acquired but not by
    precursor: every precursor of a DDA run is fragmented the same way, and one
    trace per precursor would be one trace per handful of scans. The precursor
    m/z and range are taken out of the filter string for that
    ("ITMS + c ESI d Full ms2 810.79@cid35.00 [210.00-1635.00]" ->
    "ITMS + c ESI d Full ms2 @cid35.00").
    """

    key = mspy.acquisitionkey(meta)
    if key[0] <= 1:
        return key

    acquisition = re.sub(r"\[[^\]]*\]", "", key[2])
    acquisition = re.sub(r"\d+(\.\d+)?@", "@", acquisition)
    acquisition = re.sub(r"\s+", " ", acquisition).strip()
    return (key[0], key[1], acquisition, None)


def makeChromatograms(scanlist, msn=False):
    """Build TIC/BPC traces (retention time in minutes) from a scan index.

    Returns {"traces": [{"label", "key", "msLevel", "scans", "tic", "bpc"}, ...]},
    one trace per way the MS1 scans were acquired (see mspy.acquisitionkey). A
    run that interleaves two kinds of full scan -- an Orbitrap and an ion trap
    one, say -- would otherwise alternate between their very different ion
    currents in a single trace, which draws as a zigzag. The label names the
    acquisition ("FTMS", "ITMS", ...) and is empty when the run has only one;
    "key" is the trace key (see traceKey) and "scans" the IDs of the trace's
    scans in retention order.

    With msn, fragment spectra get traces too, one per MS level and way of
    acquisition ("MS2", or "MS2 ITMS" when there are several), after the MS1
    ones. Their points are single events of different precursors, not a
    chromatogram.
    """

    groups = {}
    for scanID, meta in scanlist.items():
        msLevel = meta.get("msLevel") or 1
        if msLevel > 1 and not msn:
            continue
        rt = meta.get("retentionTime")
        if rt is None:
            continue
        key = traceKey(meta)
        if key not in groups:
            groups[key] = {"tic": [], "bpc": [], "scans": []}
        group = groups[key]
        group["scans"].append((rt, scanID))
        if meta.get("totIonCurrent") is not None:
            group["tic"].append((rt / 60.0, meta["totIonCurrent"]))
        if meta.get("basePeakIntensity") is not None:
            group["bpc"].append((rt / 60.0, meta["basePeakIntensity"]))

    survey = [key for key in groups if key[0] <= 1]
    fragments = sorted((key for key in groups if key[0] > 1), key=lambda key: key[0])

    labels = _acquisitionLabels(survey)
    for key in survey:
        if len(survey) == 1:
            labels[key] = "MS1" if fragments else ""
    for level in sorted({key[0] for key in fragments}):
        keys = [key for key in fragments if key[0] == level]
        names = _acquisitionLabels(keys)
        for key in keys:
            labels[key] = "MS%d" % level
            if len(keys) > 1:
                labels[key] += " " + names[key]

    traces = []
    for key in survey + fragments:
        group = groups[key]
        traces.append(
            {
                "label": labels[key],
                "key": key,
                "msLevel": key[0],
                "scans": [scanID for _rt, scanID in sorted(group["scans"], key=lambda item: item[0])],
                "tic": sorted(group["tic"]),
                "bpc": sorted(group["bpc"]),
            }
        )

    return {"traces": traces}


def _acquisitionLabels(keys):
    """Short names telling acquisition keys apart in a chromatogram legend.

    The analyser token of the filter string ("FTMS + p ESI Full ms [...]" ->
    "FTMS") when that alone tells the keys apart, then the whole filter string
    (or instrument configuration), then that with the polarity added.
    """

    def _polarity(key):
        return {1: "+", -1: "-"}.get(key[1], "")

    candidates = (
        lambda key: key[2].split(" ")[0],
        lambda key: key[2],
        lambda key: ("%s %s" % (key[2], _polarity(key))).strip(),
    )
    labels = {}
    for name in candidates:
        labels = {key: name(key) for key in keys}
        if len(set(labels.values())) == len(keys):
            break
    return labels


def scansInRange(scanlist, key, start, end):
    """IDs of the scans of one trace within a retention time range.

    key is a trace key (see traceKey), start and end are in seconds. The IDs
    come in retention order.
    """

    found = []
    for scanID, meta in scanlist.items():
        rt = meta.get("retentionTime")
        if rt is None or not start <= rt <= end:
            continue
        if traceKey(meta) == key:
            found.append((rt, scanID))

    return [scanID for _rt, scanID in sorted(found, key=lambda item: item[0])]


def precursorGroups(scanlist, scanIDs, tolerance=PRECURSOR_TOLERANCE):
    """Split fragment spectra into groups of one precursor each.

    Precursors are sorted and split wherever the next one is more than
    `tolerance` (Da) away, and scans of the same m/z but different known
    charges are kept apart. Returns [(precursor m/z, [scan IDs]), ...] in order
    of m/z, the m/z being the mean of the group's; scans without a precursor
    form a group with m/z None.
    """

    known = []
    unknown = []
    for scanID in scanIDs:
        meta = scanlist.get(scanID) or {}
        if meta.get("precursorMZ") is None:
            unknown.append(scanID)
        else:
            known.append((float(meta["precursorMZ"]), meta.get("precursorCharge"), scanID))

    groups = []
    for charge in sorted({item[1] for item in known}, key=lambda value: (value is None, value or 0)):
        items = sorted(item for item in known if item[1] == charge)
        current = []
        for item in items:
            if current and item[0] - current[-1][0] > tolerance:
                groups.append(current)
                current = []
            current.append(item)
        if current:
            groups.append(current)

    # a scan of unknown charge goes with a group of known charge at its m/z
    merged = []
    for group in groups:
        if group[0][1] is None:
            for other in merged:
                if other[0][1] is not None and abs(other[0][0] - group[0][0]) <= tolerance:
                    other.extend(group)
                    break
            else:
                merged.append(group)
        else:
            merged.append(group)

    result = []
    for group in sorted(merged, key=lambda items: items[0][0]):
        order = [scanID for scanID in scanIDs if scanID in {item[2] for item in group}]
        result.append((sum(item[0] for item in group) / len(group), order))
    if unknown:
        result.append((None, unknown))

    return result


def scansText(count):
    """ "1 scan", "4 scans"."""

    return "%d scan%s" % (count, "" if count == 1 else "s")


def combinationText(combination, source=""):
    """Describe what a combined spectrum was made of, for document notes."""

    scans = combination.get("scans") or []
    what = "Averaged" if combination.get("mode") != "sum" else "Summed"
    text = "%s spectrum of %s" % (what, scansText(len(scans)))
    if source:
        text += " of %s" % source
    text += ".\n"
    if combination.get("acquisition"):
        text += "Acquisition: %s\n" % combination["acquisition"]
    if combination.get("precursorMZ") is not None:
        text += "Precursor m/z: %.4f\n" % combination["precursorMZ"]
    rtRange = combination.get("rtRange")
    if rtRange:
        text += "Retention time: %.2f-%.2f min\n" % (rtRange[0] / 60.0, rtRange[1] / 60.0)
    text += "Scans: %s\n" % ", ".join(str(scanID) for scanID in scans)
    return text


# a combined spectrum stands in for the scan shown; the key difference rulers
# drawn on it are filed under
COMBINED_SCAN_ID = "combined"


def undoLimits():
    """(steps, bytes) the undo history of every document is kept within."""

    steps = config.main.get("undoSteps", undo.DEFAULT_STEPS)
    memory = config.main.get("undoMemory", undo.DEFAULT_MEMORY)
    return steps, memory * 1024**2


class document:
    """Document object definition."""

    def __init__(self):

        self.format: str = "mSD"
        self.title: str = ""
        self.path: str = ""

        self.date: str = ""
        self.operator: str = ""
        self.contact: str = ""
        self.institution: str = ""
        self.instrument: str = ""
        self.notes: str = ""

        self.spectrum: Any = mspy.scan()
        self.annotations = []
        self.sequences = []
        self.rulers = []

        # LC-MS / chromatogram support
        # When a multi-scan file is opened as a single browsable run, the
        # document keeps the whole scan index plus a cache of already-loaded
        # scans so navigating the chromatogram restores each scan (and any
        # peaks picked on it). 'spectrum' always mirrors the current scan.
        self.scanlist: Any = None  # {scanNumber: metadata dict} or None
        self.scanCache: dict[Any, Any] = {}  # {scanNumber: mspy.scan}
        self.currentScanID: Any = None  # scanNumber currently shown
        # {"traces": [{"label": str, "tic": [(rt, ai)..], "bpc": [..]}, ..]}
        self.chromatograms: dict[str, list] = {}
        # (path, format) of the raw file scans not yet in scanCache are read
        # from; None once every scan is held in the document (e.g. a run
        # reopened from .msd)
        self.scanSource: Any = None
        # a spectrum combined from several scans of the run, shown in place of
        # a scan: what it was made of (see showCombined), or None. It is
        # volatile -- never cached or saved with the run -- and currentScanID
        # is None while it is shown.
        self.combined: Any = None

        # undo history of the spectrum shown, by shownScanKey(): every scan of
        # an LC-MS run keeps its own
        self._histories: dict[Any, undo.History] = {}

        # unsaved changes (see dirty): where the undo histories were when the
        # document was saved, and whether it was changed beyond them since
        self._savedPosition: dict[Any, int] = {}
        self._unsaved = False

        self.colour = (0, 0, 255)
        self.style = wx.SOLID  # type: ignore[attr-defined]
        self.dirty = False
        self.visible = True
        self.flipped = False
        self.offset = [0, 0]

    # ----

    @property
    def dirty(self):
        """Whether the document has changes that are not saved.

        It has when its undo histories are not where they were at the last
        save -- undoing every change since makes it clean again -- or when it
        was changed in a way they do not hold (an edit that cannot be undone,
        or steps forgotten).
        """

        return self._unsaved or self._position() != self._savedPosition

    @dirty.setter
    def dirty(self, value):
        """True after an edit, False once the document is saved as it is."""

        if not value:
            self._unsaved = False
            self._savedPosition = self._position()
        elif self._position() == self._savedPosition:
            # changed, but no undo step tells: only saving makes it clean
            self._unsaved = True

    def _position(self):
        """{history key: position} of the histories holding steps."""

        position = {}
        for key, history in self._histories.items():
            serial = history.position()
            if serial:
                position[key] = serial
        return position

    def _signature(self):
        return {key: history.signature() for key, history in self._histories.items()}

    def _alterHistory(self, change, keys=None, clean=None):
        """Run change, which forgets steps; keep the dirty state true to it.

        A clean document stays clean (forgetting steps does not change its
        content). One with unsaved changes can no longer be made clean by
        undoing them, once steps it would need are altered. keys limits this
        to the histories named (the others are changed by the caller), and
        clean says whether the document was clean before the caller began.
        """

        def watched():
            return {
                key: history.signature()
                for key, history in self._histories.items()
                if keys is None or key in keys
            }

        if clean is None:
            clean = not self.dirty
        before = watched()
        result = change()
        if clean:
            position = self._position()
            saved = self._savedPosition
            for key in set(position) | set(saved):
                if keys is not None and key not in keys:
                    continue
                if key in position:
                    saved[key] = position[key]
                else:
                    saved.pop(key, None)
        elif watched() != before:
            self._unsaved = True
        return result

    def _cannotUndo(self):
        """The edit about to be made leaves no undo step: only saving makes
        the document clean again, whatever is undone meanwhile."""

        self._unsaved = True

    # ----

    def islcms(self):
        """Return True if this document is a browsable multi-scan LC-MS run."""
        return bool(self.scanlist) and len(self.scanlist) > 1

    # ----

    def showsRunScan(self):
        """Return True if this is an LC-MS run showing one of its own scans."""
        return self.islcms() and not self.combined

    # ----

    def shownScanKey(self):
        """What the shown spectrum is filed under in a run (e.g. by rulers).

        The scan ID, COMBINED_SCAN_ID for a combined spectrum, or None when the
        document is not an LC-MS run.
        """

        if not self.islcms():
            return None
        if self.combined:
            return COMBINED_SCAN_ID
        return self.currentScanID

    # ----

    def shownRulers(self):
        """The difference labels drawn on the spectrum shown: in an LC-MS run
        those of the scan shown, and any filed under no scan."""

        scanID = self.shownScanKey()
        return [ruler for ruler in self.rulers if ruler.scanID is None or ruler.scanID == scanID]

    # ----

    def lastScanID(self):
        """The scan shown, or the one a combined spectrum replaced."""

        if self.combined:
            return self.combined.get("anchor")
        return self.currentScanID

    # ----

    def showScan(self, scanID, scan):
        """Show a scan of the run, dropping a combined spectrum.

        The scan shown until now stays cached with its edits, so returning to it
        restores them, and so does its undo history (see _leaveShown).
        """

        self._leaveShown()
        if self.combined:
            self._dropCombined()
        elif self.currentScanID is not None:
            self.scanCache[self.currentScanID] = self.spectrum

        self.spectrum = scan
        self.currentScanID = scanID

    # ----

    def showCombined(self, spectrum, combination, key=None):
        """Show a spectrum combined from scans of the run in place of a scan.

        combination (dict) - what the spectrum was made of: "mode" ("average"
            or "sum"), "scans" (scan IDs), "rtRange" (seconds) and "acquisition"
            (filter string or instrument configuration); kept with the spectrum
            as its "combination" attribute, which .msd files save
        key - acquisition key of the combined scans (the chromatogram trace)

        The combined spectrum is volatile: showing a scan drops it, and it is not
        saved with the run.
        """

        anchor = self.lastScanID()
        self._leaveShown()
        if self.combined:
            self._dropCombined()
        elif self.currentScanID is not None:
            self.scanCache[self.currentScanID] = self.spectrum

        spectrum.attributes["combination"] = dict(combination)
        self.combined = dict(combination, anchor=anchor, key=key)
        self.spectrum = spectrum
        self.currentScanID = None

    # ----

    def _leaveShown(self):
        """Keep the undo history of the spectrum shown for when it is shown
        again, as far as it concerns that spectrum alone.

        Steps on the whole document (annotations, sequences, information) are
        forgotten: undone later, they would throw away what was done to it on
        other scans meanwhile. A combined spectrum is not kept, nor its history.
        """

        key = self.shownScanKey()
        history = self._histories.get(key)
        if history is None:
            return

        def leave():
            if key == COMBINED_SCAN_ID or not self.islcms():
                self._histories.pop(key).clear()
            else:
                history.strip(undo.DOCUMENT_ITEMS)
                if not history:
                    del self._histories[key]

        self._alterHistory(leave)

    # ----

    def _dropCombined(self):
        """Forget the combined spectrum and the rulers drawn on it."""

        self.combined = None
        self.rulers[:] = [item for item in self.rulers if item.scanID != COMBINED_SCAN_ID]

    # ----

    def history(self):
        """The undo history of the spectrum shown."""

        key = self.shownScanKey()
        history = self._histories.get(key)
        if history is None:
            history = self._histories[key] = undo.History()
        return history

    # ----

    @property
    def undo(self):
        """The parts the next undo changes, or None."""

        history = self._histories.get(self.shownScanKey())
        return history.undoSteps[-1].items if history and history.undoSteps else None

    @property
    def redo(self):
        """The parts the next redo changes, or None."""

        history = self._histories.get(self.shownScanKey())
        return history.redoSteps[-1].items if history and history.redoSteps else None

    def undoLabel(self):
        """What the next undo undoes, or None."""

        history = self._histories.get(self.shownScanKey())
        return history.undoSteps[-1].label if history and history.undoSteps else None

    def redoLabel(self):
        """What the next redo redoes, or None."""

        history = self._histories.get(self.shownScanKey())
        return history.redoSteps[-1].label if history and history.redoSteps else None

    # ----

    def backup(self, items=None, label=None, coalesce=False, whole=False):
        """Record the current state of some parts as an undo step.

        items names the parts an edit is about to change: "spectrum",
        "annotations", "sequences", "notations" (annotations and sequence
        matches), "rulers", "doctitle" or "info". None clears the history of
        the spectrum shown, for edits that cannot be undone. label is what
        Undo and Redo say, e.g. "Peak Picking". With coalesce, a run of the
        same edit (typing in a field) makes one step: none is recorded while
        the last one is the same edit and nothing was undone since. A whole
        step is undone with all its parts or not at all: it is dropped rather
        than losing a part (see forgetSteps).
        """

        items = undo.normalizeItems(items)
        if not items:
            self.clearHistory()
            self._cannotUndo()
            return

        history = self.history()
        label = label or undo.defaultLabel(items)

        # a run of typing is one step, but not across a save: undoing it
        # must come back to the saved state
        saved = self._position() == self._savedPosition
        if coalesce and history.undoSteps and not history.redoSteps and not saved:
            last = history.undoSteps[-1]
            if last.items == items and last.label == label:
                return
        step = undo.Step(label, items, self._takeState(items, history), whole)

        clean = not self.dirty
        history.record(step)

        # the difference labels of every scan are stored together, so the
        # other scans' copies are out of date now; the new step itself is not
        # where the document was saved
        if "rulers" in items:
            others = [key for key, other in self._histories.items() if other is not history]

            def strip():
                for key in others:
                    self._histories[key].strip(("rulers",))

            self._alterHistory(strip, keys=others, clean=clean)
        undo.trim(history, *undoLimits())

    # ----

    def discardBackup(self):
        """Forget the last undo step, recorded for an edit that was cancelled."""

        history = self._histories.get(self.shownScanKey())
        if history is not None:
            history.discardLast()

    # ----

    def clearHistory(self, allScans=False):
        """Forget the undo history of the spectrum shown, or of every scan."""

        def clear():
            if allScans:
                for history in self._histories.values():
                    history.clear()
                self._histories.clear()
            else:
                history = self._histories.pop(self.shownScanKey(), None)
                if history is not None:
                    history.clear()

        self._alterHistory(clear)

    # ----

    def forgetSteps(self, items):
        """Forget the parts named in every undo step of the spectrum shown.

        For an edit that is not undoable itself: undoing an older step holding
        the same parts would quietly throw it away.
        """

        history = self._histories.get(self.shownScanKey())
        if history is not None:
            self._alterHistory(lambda: history.strip(undo.normalizeItems(items)))
        self._cannotUndo()

    # ----

    def forgetOtherScans(self):
        """Forget the undo history of every scan but the one shown.

        For edits made to scans that are not shown: undoing an older step of
        theirs would quietly throw such an edit away.
        """

        key = self.shownScanKey()

        def forget():
            for other in [other for other in self._histories if other != key]:
                self._histories.pop(other).clear()

        self._alterHistory(forget)
        self._cannotUndo()

    # ----

    def restore(self):
        """Undo the last step; returns the parts it changed, or False."""

        history = self._histories.get(self.shownScanKey())
        if not history or not history.undoSteps:
            return False

        step = history.popUndo()
        redo = undo.Step(
            step.label, step.items, self._takeState(step.items, history), step.whole
        )
        redo.serial = step.serial
        self._putState(step.state)
        history.redoSteps.append(redo)
        return step.items

    # ----

    def forward(self):
        """Redo the last undone step; returns the parts it changed, or False."""

        history = self._histories.get(self.shownScanKey())
        if not history or not history.redoSteps:
            return False

        step = history.popRedo()
        back = undo.Step(
            step.label, step.items, self._takeState(step.items, history), step.whole
        )
        back.serial = step.serial
        self._putState(step.state)
        history.undoSteps.append(back)
        return step.items

    # ----

    def dropUnchangedStep(self):
        """Forget the last step if what it records came to nothing.

        Typing that was typed back (or undone in its field) leaves a step
        whose state is the current one: undoing it would change nothing, and
        it would keep the document from being clean. Not for the spectrum,
        too large to compare. Returns whether the step was forgotten.
        """

        history = self._histories.get(self.shownScanKey())
        if not history or not history.undoSteps:
            return False
        step = history.undoSteps[-1]
        if "spectrum" in step.items:
            return False
        try:
            same = pickle.dumps(step.state) == pickle.dumps(
                self._takeState(step.items, history)
            )
        except Exception:
            return False
        if same:
            history.discardLast()
        return same

    # ----

    def _takeState(self, items, history):
        """A copy of the current state of the parts named."""

        state: dict[str, Any] = {}
        if "spectrum" in items:
            memo = {}
            profile = getattr(self.spectrum, "profile", None)
            shared = history.sharedProfile(profile)
            if shared is not None:
                # stored once; the history never changes its arrays
                memo[id(profile)] = shared
            state["spectrum"] = copy.deepcopy(self.spectrum, memo)
        if "annotations" in items or "notations" in items:
            state["annotations"] = copy.deepcopy(self.annotations)
        if "sequences" in items:
            state["sequences"] = copy.deepcopy(self.sequences)
        elif "notations" in items:
            state["matches"] = [copy.deepcopy(sequence.matches) for sequence in self.sequences]
        if "rulers" in items:
            state["rulers"] = copy.deepcopy(self.rulers)
        if "doctitle" in items:
            state["info"] = {"title": self.title}
        if "info" in items:
            state["info"] = {
                "title": self.title,
                "date": self.date,
                "operator": self.operator,
                "contact": self.contact,
                "institution": self.institution,
                "instrument": self.instrument,
                "notes": self.notes,
                "scanNumber": self.spectrum.scanNumber,
                "retentionTime": self.spectrum.retentionTime,
                "msLevel": self.spectrum.msLevel,
                "precursorMZ": self.spectrum.precursorMZ,
                "precursorCharge": self.spectrum.precursorCharge,
                "polarity": self.spectrum.polarity,
            }
        return state

    def _putState(self, state):
        """Put back a state taken by _takeState; the state is used up."""

        if "spectrum" in state:
            spectrum = state["spectrum"]
            # the profile may be shared with other steps, which must not see
            # the edits made to it from now on
            profile = getattr(spectrum, "profile", None)
            if isinstance(profile, numpy.ndarray):
                spectrum.profile = profile.copy()
            self.spectrum = spectrum
            if self.showsRunScan() and self.currentScanID is not None:
                self.scanCache[self.currentScanID] = spectrum
        if "annotations" in state:
            self.annotations[:] = state["annotations"]
        if "sequences" in state:
            self.sequences[:] = state["sequences"]
        if "matches" in state:
            for sequence, matches in zip(self.sequences, state["matches"], strict=False):
                sequence.matches[:] = matches
        if "rulers" in state:
            self.rulers[:] = state["rulers"]
        if "info" in state:
            info = state["info"]
            self.title = info["title"]
            if "date" in info:
                self.date = info["date"]
                self.operator = info["operator"]
                self.contact = info["contact"]
                self.institution = info["institution"]
                self.instrument = info["instrument"]
                self.notes = info["notes"]
                self.spectrum.scanNumber = info["scanNumber"]
                self.spectrum.retentionTime = info["retentionTime"]
                self.spectrum.msLevel = info["msLevel"]
                self.spectrum.precursorMZ = info["precursorMZ"]
                self.spectrum.precursorCharge = info["precursorCharge"]
                self.spectrum.polarity = info["polarity"]

    # ----

    def __deepcopy__(self, memo):
        """A copy of the document without its undo history."""

        result = self.__class__.__new__(self.__class__)
        memo[id(self)] = result
        for name, value in self.__dict__.items():
            if name not in ("_histories", "_savedPosition", "_unsaved"):
                setattr(result, name, copy.deepcopy(value, memo))
        result._histories = {}
        result._savedPosition = {}
        result._unsaved = self.dirty
        return result

    # ----

    def sortAnnotations(self):
        """Sort annotations by m/z."""

        buff = []
        for item in self.annotations:
            buff.append((item.mz, item))
        buff.sort(key=lambda x: x[0])

        # remove formula duplicates
        # formulas = []
        # del self.annotations[:]
        # for item in buff:
        #    if not item[1].formula in formulas:
        #        self.annotations.append(item[1])
        #        formulas.append(item[1].formula)

        del self.annotations[:]
        for item in buff:
            self.annotations.append(item[1])

    # ----

    def sortSequences(self):
        """Sort sequences by titles."""

        # get sequences
        sequences = []
        for sequence in self.sequences:
            sequences.append((sequence.title, sequence))
        sequences.sort(key=lambda x: x[0])

        # update document
        del self.sequences[:]
        for _title, sequence in sequences:
            self.sequences.append(sequence)

    # ----

    def sortSequenceMatches(self):
        """Sort sequence matches by m/z."""

        for sequence in self.sequences:

            buff = []
            for item in sequence.matches:
                buff.append((item.mz, item))
            buff.sort(key=lambda x: x[0])

            del sequence.matches[:]
            for item in buff:
                sequence.matches.append(item[1])

    # ----

    def msd(self):
        """Make mSD XML."""

        buff = '<?xml version="1.0" encoding="utf-8" ?>\n'
        buff += '<mSD version="2.2">\n\n'

        # format description
        buff += "  <description>\n"
        buff += "    <title>%s</title>\n" % self._escape(self.title)
        buff += '    <date value="%s" />\n' % self._escape(self.date)
        buff += '    <operator value="%s" />\n' % self._escape(self.operator)
        buff += '    <contact value="%s" />\n' % self._escape(self.contact)
        buff += '    <institution value="%s" />\n' % self._escape(self.institution)
        buff += '    <instrument value="%s" />\n' % self._escape(self.instrument)
        buff += "    <notes>%s</notes>\n" % self._escape(self.notes)
        buff += "  </description>\n\n"

        # a run showing a combined spectrum is saved as it was before: the
        # combined spectrum is volatile, the scan it replaced is the shown one
        spectrum = self.spectrum
        shownID = self.currentScanID
        if self.islcms() and self.combined:
            anchor = self.combined.get("anchor")
            if anchor in self.scanCache:
                spectrum = self.scanCache[anchor]
                shownID = anchor

        # format spectrum
        precision = config.main["dataPrecision"]
        endian = sys.byteorder
        points = spectrum.profile
        mzArray, intArray = self._convertSpectrum(points, precision)
        attributes = 'points="%s"' % len(points)
        if spectrum.scanNumber is not None:
            attributes += ' scanNumber="%s"' % spectrum.scanNumber
        if spectrum.msLevel is not None:
            attributes += ' msLevel="%s"' % spectrum.msLevel
        if spectrum.retentionTime is not None:
            attributes += ' retentionTime="%s"' % spectrum.retentionTime
        if spectrum.precursorMZ is not None:
            attributes += ' precursorMZ="%s"' % spectrum.precursorMZ
        if spectrum.precursorCharge is not None:
            attributes += ' precursorCharge="%s"' % spectrum.precursorCharge
        if spectrum.polarity is not None:
            attributes += ' polarity="%s"' % spectrum.polarity

        buff += "  <spectrum %s>\n" % attributes
        if len(points) > 0:
            buff += (
                '    <mzArray precision="%s" compression="zlib" endian="%s">%s</mzArray>\n'
                % (precision, endian, mzArray.decode("utf-8"))
            )
            buff += (
                '    <intArray precision="%s" compression="zlib" endian="%s">%s</intArray>\n'
                % (precision, endian, intArray.decode("utf-8"))
            )
        combination = spectrum.attributes.get("combination")
        if isinstance(combination, dict):
            buff += self._formatCombination(combination)
        buff += "  </spectrum>\n\n"

        # format peaklist
        if len(spectrum.peaklist):
            buff += "  <peaklist>\n"
            buff += self._formatPeaks(spectrum.peaklist, "    ")
            buff += "  </peaklist>\n\n"

        # format annotations
        if len(self.annotations):
            buff += "  <annotations>\n"
            for annot in self.annotations:
                attributes = (
                    'peakMZ="%.6f" peakIntensity="%.6f" peakBaseline="%.6f"'
                    % (annot.mz, annot.ai, annot.base)
                )
                if annot.charge is not None:
                    attributes += ' charge="%d"' % annot.charge
                if annot.radical:
                    attributes += ' radical="1"'
                if annot.theoretical is not None:
                    attributes += ' calcMZ="%.6f"' % annot.theoretical
                if annot.formula is not None:
                    attributes += ' formula="%s"' % annot.formula
                buff += "    <annotation %s>%s</annotation>\n" % (
                    attributes,
                    self._escape(annot.label),
                )
            buff += "  </annotations>\n\n"

        # format difference rulers (new in this release; older readers skip the
        # element, and no other format has anywhere to keep them)
        # (those drawn on a combined spectrum go with it)
        rulers = [item for item in self.rulers if item.scanID != COMBINED_SCAN_ID]
        if len(rulers):
            buff += "  <rulers>\n"
            for ruler in rulers:
                attributes = (
                    'mz1="%.6f" ai1="%.6f" mz2="%.6f" ai2="%.6f" charge="%d"'
                    % (ruler.mz1, ruler.ai1, ruler.mz2, ruler.ai2, ruler.charge)
                )
                if ruler.theoretical is not None:
                    attributes += ' calcDiff="%.6f"' % ruler.theoretical
                if ruler.height is not None:
                    attributes += ' height="%.6f"' % ruler.height
                if ruler.note:
                    attributes += ' note="%s"' % self._escape(ruler.note)
                if ruler.picked:
                    attributes += ' picked="1"'
                if ruler.colour:
                    attributes += ' colour="#%02x%02x%02x"' % tuple(ruler.colour)
                if ruler.scanID is not None:
                    attributes += ' scanID="%s"' % self._escape(str(ruler.scanID))
                buff += "    <ruler %s>%s</ruler>\n" % (
                    attributes,
                    self._escape(ruler.label),
                )
            buff += "  </rulers>\n\n"

        # format sequences
        if len(self.sequences):
            buff += "  <sequences>\n\n"
            for index, sequence in enumerate(self.sequences):
                buff += '    <sequence index="%s">\n' % index
                buff += "      <title>%s</title>\n" % self._escape(sequence.title)
                buff += "      <accession>%s</accession>\n" % self._escape(
                    sequence.accession
                )

                attributes = 'type="%s"' % sequence.chainType
                if sequence.cyclic:
                    attributes += ' cyclic="1"'
                buff += "      <seq %s>%s</seq>\n" % (attributes, sequence.format("S"))

                # save monomers for custom sequences
                if sequence.chainType != "aminoacids":
                    buff += "      <monomers>\n"
                    savedMonomers = []
                    for abbr in sequence.chain:
                        if abbr not in savedMonomers:
                            savedMonomers.append(abbr)
                            formula = mspy.monomers[abbr].formula
                            buff += '        <monomer abbr="%s" formula="%s" />\n' % (
                                abbr,
                                formula,
                            )
                    buff += "      </monomers>\n"

                # format modifications
                if len(sequence.modifications):
                    buff += "      <modifications>\n"
                    for mod in sequence.modifications:
                        gainFormula = mspy.modifications[mod[0]].gainFormula
                        lossFormula = mspy.modifications[mod[0]].lossFormula
                        modtype = "fixed"
                        if mod[2] == "v":
                            modtype = "variable"
                        buff += (
                            '        <modification name="%s" position="%s" type="%s" gainFormula="%s" lossFormula="%s" />\n'
                            % (mod[0], mod[1], modtype, gainFormula, lossFormula)
                        )
                    buff += "      </modifications>\n"

                # format matches
                if len(sequence.matches):
                    buff += "      <matches>\n"
                    for match in sequence.matches:
                        attributes = (
                            'peakMZ="%.6f" peakIntensity="%.6f" peakBaseline="%.6f"'
                            % (match.mz, match.ai, match.base)
                        )
                        if match.charge is not None:
                            attributes += ' charge="%d"' % match.charge
                        if match.radical:
                            attributes += ' radical="1"'
                        if match.theoretical is not None:
                            attributes += ' calcMZ="%.6f"' % match.theoretical
                        if match.formula is not None:
                            attributes += ' formula="%s"' % match.formula
                        if match.sequenceRange is not None:
                            attributes += ' sequenceRange="%d-%d"' % tuple(
                                match.sequenceRange
                            )
                        if match.fragmentSerie is not None:
                            attributes += ' fragmentSerie="%s"' % match.fragmentSerie
                        if match.fragmentIndex is not None:
                            attributes += ' fragmentIndex="%s"' % match.fragmentIndex
                        buff += "        <match %s>%s</match>\n" % (
                            attributes,
                            self._escape(match.label),
                        )
                    buff += "      </matches>\n"

                buff += "    </sequence>\n\n"
            buff += "  </sequences>\n\n"

        # format chromatogram (all scans of an LC-MS run)
        if self.islcms():
            buff += self._formatChromatogram(shownID)

        buff += "</mSD>\n"

        return buff

    # ----

    def _formatPeaks(self, peaklist, indent):
        """Format peaks (with their envelopes) as mSD <peak> elements."""

        buff = ""
        for peak in peaklist:
            attributes = 'mz="%.6f" intensity="%.6f" baseline="%.6f"' % (
                peak.mz,
                peak.ai,
                peak.base,
            )
            if peak.sn is not None:
                attributes += ' sn="%.3f"' % peak.sn
            if peak.charge is not None:
                attributes += ' charge="%d"' % peak.charge
            if peak.isotope is not None:
                attributes += ' isotope="%d"' % peak.isotope
            if peak.fwhm is not None:
                attributes += ' fwhm="%.6f"' % peak.fwhm
            if peak.group:
                attributes += ' group="%s"' % self._escape(peak.group)
            if hasattr(peak, "attributes") and peak.attributes.get("_fwhmLocked"):
                attributes += ' fwhmLocked="1"'
            # the finer acquisition's m/z a guided peak was matched to
            if hasattr(peak, "attributes") and peak.attributes.get("referenceMz") is not None:
                attributes += ' referenceMz="%.6f"' % float(peak.attributes["referenceMz"])
            envelope = None
            if hasattr(peak, "attributes"):
                envelope = peak.attributes.get("envelope")

            if envelope and isinstance(envelope, dict):
                buff += "%s<peak %s>\n" % (indent, attributes)

                envAttributes = []
                area = envelope.get("area")
                if area is not None:
                    envAttributes.append('area="%.12g"' % float(area))
                sumint = envelope.get("sumint")
                if sumint is not None:
                    envAttributes.append('sumint="%.12g"' % float(sumint))
                # one-sigma uncertainty of the area
                areaError = envelope.get("areaError")
                if areaError is not None:
                    envAttributes.append('areaError="%.12g"' % float(areaError))
                fwhm = envelope.get("fwhm")
                if fwhm is not None:
                    envAttributes.append('fwhm="%.12g"' % float(fwhm))
                shape = envelope.get("shape")
                if shape is not None:
                    envAttributes.append('shape="%s"' % self._escape(str(shape)))
                # how many leading isotopes were real DETECTED peaks. The
                # isotope peaks themselves are consumed by the conversion, so
                # without this a reload can only fall back on the theoretical
                # extent -- which either drops a genuinely measured isotope or
                # keeps an over-long tail (see mod_peakpicking, "detected").
                detected = envelope.get("detected")
                if detected is not None:
                    envAttributes.append('detected="%d"' % int(detected))
                averagine = envelope.get("averagineType")
                if averagine is not None:
                    envAttributes.append(
                        'averagine="%s"' % self._escape(str(averagine))
                    )

                if envAttributes:
                    buff += "%s  <envelope %s>\n" % (indent, " ".join(envAttributes))
                else:
                    buff += "%s  <envelope>\n" % indent

                for isotope in envelope.get("isotopes", []):
                    try:
                        isoMZ = float(isotope[0])
                        isoIntensity = float(isotope[1])
                    except (TypeError, ValueError, IndexError):
                        continue
                    buff += '%s    <isotope mz="%.12g" intensity="%.12g" />\n' % (
                        indent,
                        isoMZ,
                        isoIntensity,
                    )

                # the local pedestal the area was measured above, so the reloaded
                # envelope is drawn where it was fitted
                for point in envelope.get("pedestal") or []:
                    try:
                        pedMZ = float(point[0])
                        pedLevel = float(point[1])
                    except (TypeError, ValueError, IndexError):
                        continue
                    buff += '%s    <pedestal mz="%.12g" level="%.12g" />\n' % (
                        indent,
                        pedMZ,
                        pedLevel,
                    )

                buff += "%s  </envelope>\n" % indent
                buff += "%s</peak>\n" % indent
            else:
                buff += "%s<peak %s />\n" % (indent, attributes)

        return buff

    # ----

    def _formatCombination(self, combination):
        """Format what a combined spectrum was made of (mSD <combination>)."""

        attributes = 'mode="%s"' % ("sum" if combination.get("mode") == "sum" else "average")
        scans = " ".join(str(scanID) for scanID in combination.get("scans") or [])
        attributes += ' scans="%s"' % self._escape(scans)
        rtRange = combination.get("rtRange")
        if rtRange:
            attributes += ' rtStart="%s" rtEnd="%s"' % (rtRange[0], rtRange[1])
        if combination.get("acquisition"):
            attributes += ' acquisition="%s"' % self._escape(combination["acquisition"])
        if combination.get("precursorMZ") is not None:
            attributes += ' precursorMZ="%.6f"' % float(combination["precursorMZ"])
        if combination.get("source"):
            attributes += ' source="%s"' % self._escape(combination["source"])
        if combination.get("aligned"):
            attributes += ' aligned="1"'

        return "    <combination %s />\n" % attributes

    # ----

    def _formatChromatogram(self, shownID):
        """Format every scan of an LC-MS run as the mSD <chromatogram> element.

        Older readers look each mSD section up by tag name anywhere in the file,
        so nothing in here reuses <spectrum>, <peaklist>, <annotations> or
        <sequences>: a reader that does not know the element opens the file as
        the single scan stored in <spectrum> -- the one that was shown -- and
        skips the rest. That shown scan is not stored a second time; its <scan>
        entry carries metadata only.

        Every scan must already be loaded into scanCache. shownID is the scan
        stored in <spectrum>.
        """

        precision = config.main["dataPrecision"]
        endian = sys.byteorder

        buff = '  <chromatogram scans="%d"' % len(self.scanlist)
        if shownID is not None:
            buff += ' currentScan="%s"' % self._escape(str(shownID))
        buff += ">\n"

        for scanID, meta in self.scanlist.items():
            attributes = 'id="%s"' % self._escape("" if scanID is None else str(scanID))
            for name in MSD_SCAN_ATTRIBUTES:
                value = meta.get(name)
                if value is None or value == "":
                    continue
                attributes += ' %s="%s"' % (name, self._escape(str(value)))

            scan = self.scanCache.get(scanID)
            if scanID == shownID:
                buff += "    <scan %s current=\"1\" />\n" % attributes
                continue
            if scan is None:
                buff += "    <scan %s missing=\"1\" />\n" % attributes
                continue

            buff += "    <scan %s>\n" % attributes
            if len(scan.profile):
                mzArray, intArray = self._convertSpectrum(scan.profile, precision)
                buff += (
                    '      <mzArray precision="%s" compression="zlib" endian="%s" points="%d">%s</mzArray>\n'
                    % (precision, endian, len(scan.profile), mzArray.decode("utf-8"))
                )
                buff += (
                    '      <intArray precision="%s" compression="zlib" endian="%s">%s</intArray>\n'
                    % (precision, endian, intArray.decode("utf-8"))
                )
            if len(scan.peaklist):
                buff += "      <scanPeaklist>\n"
                buff += self._formatPeaks(scan.peaklist, "        ")
                buff += "      </scanPeaklist>\n"
            buff += "    </scan>\n"

        buff += "  </chromatogram>\n\n"

        return buff

    # ----

    def report(self, image=None):
        """Get HTML report."""

        mzFormat = "%0." + repr(config.main["mzDigits"]) + "f"
        intFormat = "%0." + repr(config.main["intDigits"]) + "f"
        ppmFormat = "%0." + repr(config.main["ppmDigits"]) + "f"

        # add header
        buff = REPORT_HEADER

        # add basic file info
        scanNumber = ""
        retentionTime = ""
        msLevel = ""
        precursorMZ = ""
        polarity = "unknown"
        points = len(self.spectrum.profile)
        peaks = len(self.spectrum.peaklist)

        basePeak = self.spectrum.peaklist.basepeak
        if basePeak:
            basePeak = basePeak.intensity

        if self.spectrum.scanNumber is not None:
            scanNumber = self.spectrum.scanNumber
        if self.spectrum.retentionTime is not None:
            retentionTime = self.spectrum.retentionTime
        if self.spectrum.msLevel is not None:
            msLevel = self.spectrum.msLevel
        if self.spectrum.precursorMZ is not None:
            precursorMZ = self.spectrum.precursorMZ

        if self.spectrum.polarity == 1:
            polarity = "positive"
        elif self.spectrum.polarity == -1:
            polarity = "negative"

        buff += "  <h1>mMass Report: <span>%s</span></h1>\n" % self.title
        buff += '  <table id="tableMainInfo">\n'
        buff += "    <tbody>\n"
        buff += (
            "      <tr><th>Date</th><td>%s</td><th>Scan Number</th><td>%s</td></tr>\n"
            % (self.date, scanNumber)
        )
        buff += (
            "      <tr><th>Operator</th><td>%s</td><th>Retention Time</th><td>%s</td></tr>\n"
            % (self.operator, retentionTime)
        )
        buff += (
            "      <tr><th>Contact</th><td>%s</td><th>MS Level</th><td>%s</td></tr>\n"
            % (self.contact, msLevel)
        )
        buff += (
            "      <tr><th>Institution</th><td>%s</td><th>Precursor m/z</th><td>%s</td></tr>\n"
            % (self.institution, precursorMZ)
        )
        buff += (
            "      <tr><th>Instrument</th><td>%s</td><th>Polarity</th><td>%s</td></tr>\n"
            % (self.instrument, polarity)
        )
        buff += (
            "      <tr><th>&nbsp;</th><td>&nbsp;</td><th>Spectrum Points</th><td>%s</td></tr>\n"
            % (points)
        )
        buff += (
            "      <tr><th>&nbsp;</th><td>&nbsp;</td><th>Peak List</th><td>%s</td></tr>\n"
            % (peaks)
        )
        buff += "    </tbody>\n"
        buff += "  </table>\n"

        # show spectrum
        if image:
            mimeType = "image/svg+xml" if image.lower().endswith(".svg") else "image/png"
            with open(image, "rb") as image_handle:
                image_src = "data:%s;base64,%s" % (
                    mimeType,
                    base64.b64encode(image_handle.read()).decode("ascii"),
                )
            buff += (
                '  <div id="spectrum"><img src="%s" alt="Mass Spectrum" style="max-width: 100%%; height: auto;" /></div>\n'
                % image_src
            )

        # notes
        if self.notes:
            notes = self.notes.replace("\n", "<br />")
            buff += "  <h2>Notes</h2>\n"
            buff += '  <p id="notes">%s</p>\n' % notes

        # annotations
        if self.annotations:
            tableID = "tableAnnotations1"
            buff += "  <h2>Annotations</h2>\n"
            buff += '  <table id="tableAnnotations">\n'
            buff += "    <thead>\n"
            buff += "      <tr>\n"
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 0);" title="Sort by">Meas.&nbsp;m/z</a></th>\n'
            )
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 1);" title="Sort by">Calc.&nbsp;m/z</a></th>\n'
            )
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 2);" title="Sort by">&delta;&nbsp;(Da)</a></th>\n'
            )
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 3);" title="Sort by">&delta;&nbsp;(ppm)</a></th>\n'
            )
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 4);" title="Sort by">Int.</a></th>\n'
            )
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 5);" title="Sort by">Rel.&nbsp;Int.&nbsp;(%)</a></th>\n'
            )
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 6);" title="Sort by">z</a></th>\n'
            )
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 7);" title="Sort by">Annotation</a></th>\n'
            )
            buff += (
                '        <th><a href="" onclick="return sortTable(\''
                + tableID
                + '\', 8);" title="Sort by">Formula</a></th>\n'
            )
            buff += "      </tr>\n"
            buff += "    </thead>\n"
            buff += '    <tbody id="%s">\n' % tableID
            for annot in self.annotations:
                mz = mzFormat % annot.mz
                absIntensity = intFormat % (annot.ai - annot.base)
                relIntensity = ""
                theoretical = ""
                charge = ""
                deltaDa = ""
                deltaPpm = ""
                formula = ""
                label = self._replaceLabelIDs("compounds", annot.label)

                if basePeak:
                    relIntensity = "%0.2f" % (
                        ((annot.ai - annot.base) / basePeak) * 100
                    )
                if annot.theoretical:
                    theoretical = mzFormat % annot.theoretical
                    deltaDa = mzFormat % annot.delta("Da")
                    deltaPpm = ppmFormat % annot.delta("ppm")
                if annot.formula:
                    formula = annot.formula
                if annot.charge:
                    charge = annot.charge
                if annot.radical:
                    charge = str(annot.charge) + " &bull;"

                buff += (
                    '      <tr><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="center nowrap">%s</td><td>%s</td><td class="nowrap">%s</td></tr>\n'
                    % (
                        mz,
                        theoretical,
                        deltaDa,
                        deltaPpm,
                        absIntensity,
                        relIntensity,
                        charge,
                        label,
                        formula,
                    )
                )
            buff += "    </tbody>\n"
            buff += "  </table>\n"

        # difference rulers
        if self.rulers:
            tableID = "tableRulers1"
            buff += "  <h2>Difference Labels</h2>\n"
            buff += '  <table id="tableRulers">\n'
            buff += "    <thead>\n"
            buff += "      <tr>\n"
            for col, title in enumerate(
                (
                    "m/z&nbsp;1",
                    "m/z&nbsp;2",
                    "&Delta;&nbsp;m/z",
                    "z",
                    "Match",
                    "Calc.&nbsp;&Delta;&nbsp;(Da)",
                    "&delta;&nbsp;(Da)",
                    "Note",
                )
            ):
                buff += (
                    '        <th><a href="" onclick="return sortTable(\'%s\', %d);" title="Sort by">%s</a></th>\n'
                    % (tableID, col, title)
                )
            buff += "      </tr>\n"
            buff += "    </thead>\n"
            buff += '    <tbody id="%s">\n' % tableID
            for ruler in self.rulers:
                theoretical = ""
                error = ""
                if ruler.theoretical is not None:
                    theoretical = mzFormat % ruler.theoretical
                    error = mzFormat % (
                        ruler.diff * max(1, abs(ruler.charge)) - ruler.theoretical
                    )
                buff += (
                    '      <tr><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="center nowrap">%s</td><td>%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td>%s</td></tr>\n'
                    % (
                        mzFormat % ruler.mz1,
                        mzFormat % ruler.mz2,
                        mzFormat % ruler.diff,
                        ruler.charge if abs(ruler.charge) > 1 else "",
                        self._escape(ruler.label),
                        theoretical,
                        error,
                        self._escape(
                            differences.expandNote(
                                ruler.note,
                                ruler.label,
                                ruler.diff,
                                ruler.charge,
                                ruler.theoretical,
                                (ruler.mz1, ruler.mz2),
                                config.differenceRuler["units"],
                                config.main["mzDigits"],
                                config.main["ppmDigits"],
                            )
                            or ""
                        ),
                    )
                )
            buff += "    </tbody>\n"
            buff += "  </table>\n"

        # sequences
        if self.sequences:
            for x, sequence in enumerate(self.sequences):
                accession = self._replaceLabelIDs("sequences", sequence.accession)
                mass = sequence.mass()
                moMass = mzFormat % mass[0]
                avMass = mzFormat % mass[1]
                chain = self._formatSequence(sequence)
                coverage = self._getSequenceCoverage(sequence)
                matchedInt = self._getMatchedIntensity(
                    self.spectrum.peaklist, sequence.matches
                )
                tableID = "tableSequenceMatches%d" % x

                cyclic = ""
                if sequence.cyclic:
                    cyclic = " (Cyclic)"

                if accession:
                    buff += "  <h2>Sequence - <span>%s</span> - [%s]</h2>\n" % (
                        sequence.title,
                        accession,
                    )
                else:
                    buff += "  <h2>Sequence - <span>%s</span></h2>\n" % sequence.title

                buff += '  <table id="tableSequenceInfo">\n'
                buff += "    <thead>\n"
                buff += "      <tr><th>Accession</th><th>Length</th><th>Mo. Mass</th><th>Av. Mass</th><th>Coverage</th><th>Matched Int.</th></tr>\n"
                buff += "    </thead>\n"
                buff += "    <tbody>\n"
                buff += (
                    '      <tr><td class="right">%s</td><td class="right">%s%s</td><td class="right">%s</td><td class="right">%s</td><td class="right">%s</td><td class="right">%s</td></tr>\n'
                    % (
                        accession,
                        len(sequence),
                        cyclic,
                        moMass,
                        avMass,
                        coverage,
                        matchedInt,
                    )
                )
                buff += (
                    '      <tr><td colspan="6" class="sequence">%s</td></tr>\n' % chain
                )
                buff += "    </tbody>\n"
                buff += "  </table>\n"

                if sequence.modifications:
                    buff += '  <table id="tableSequenceModifications">\n'
                    buff += "    <thead>\n"
                    buff += "      <tr><th>Position</th><th>Modification</th><th>Type</th><th>Mo.&nbsp;Mass</th><th>Av.&nbsp;Mass</th><th>Formula</th></tr>\n"
                    buff += "    </thead>\n"
                    buff += "    <tbody>\n"
                    for mod in self._formatModifications(sequence):
                        buff += (
                            '      <tr><td class="nowrap">%s</td><td>%s</td><td>%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="nowrap">%s</td></tr>\n'
                            % mod
                        )
                    buff += "    </tbody>\n"
                    buff += "  </table>\n"

                if sequence.matches:
                    buff += '  <table id="tableSequenceMatches">\n'
                    buff += "    <thead>\n"
                    buff += "      <tr>\n"
                    buff += (
                        '        <th><a href="" onclick="return sortTable(\''
                        + tableID
                        + '\', 0);" title="Sort by">Meas.&nbsp;m/z</a></th>\n'
                    )
                    buff += (
                        '        <th><a href="" onclick="return sortTable(\''
                        + tableID
                        + '\', 1);" title="Sort by">Calc.&nbsp;m/z</a></th>\n'
                    )
                    buff += (
                        '        <th><a href="" onclick="return sortTable(\''
                        + tableID
                        + '\', 2);" title="Sort by">&delta;&nbsp;(Da)</a></th>\n'
                    )
                    buff += (
                        '        <th><a href="" onclick="return sortTable(\''
                        + tableID
                        + '\', 3);" title="Sort by">&delta;&nbsp;(ppm)</a></th>\n'
                    )
                    buff += (
                        '        <th><a href="" onclick="return sortTable(\''
                        + tableID
                        + '\', 4);" title="Sort by">Rel.&nbsp;Int.&nbsp;(%)</a></th>\n'
                    )
                    buff += (
                        '        <th><a href="" onclick="return sortTable(\''
                        + tableID
                        + '\', 5);" title="Sort by">z</a></th>\n'
                    )
                    buff += (
                        '        <th><a href="" onclick="return sortTable(\''
                        + tableID
                        + '\', 6);" title="Sort by">Annotation</a></th>\n'
                    )
                    buff += (
                        '        <th><a href="" onclick="return sortTable(\''
                        + tableID
                        + '\', 7);" title="Sort by">Formula</a></th>\n'
                    )
                    buff += "      </tr>\n"
                    buff += "    </thead>\n"
                    buff += '    <tbody id="%s">\n' % tableID
                    for m in sequence.matches:
                        mz = mzFormat % m.mz
                        relIntensity = ""
                        theoretical = ""
                        charge = ""
                        deltaDa = ""
                        deltaPpm = ""
                        formula = ""

                        if basePeak:
                            relIntensity = "%0.2f" % (
                                ((m.ai - m.base) / basePeak) * 100
                            )
                        if m.theoretical:
                            theoretical = mzFormat % m.theoretical
                            deltaDa = mzFormat % m.delta("Da")
                            deltaPpm = ppmFormat % m.delta("ppm")
                        if m.formula:
                            formula = m.formula
                        if m.charge:
                            charge = m.charge
                        if m.radical:
                            charge = str(m.charge) + " &bull;"

                        buff += (
                            '      <tr><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="right nowrap">%s</td><td class="center nowrap">%s</td><td>%s</td><td class="nowrap">%s</td></tr>\n'
                            % (
                                mz,
                                theoretical,
                                deltaDa,
                                deltaPpm,
                                relIntensity,
                                charge,
                                m.label,
                                formula,
                            )
                        )
                    buff += "    </tbody>\n"
                    buff += "  </table>\n"

        # add footer
        buff += '  <p id="footer">Generated by mMass &bull; Open Source Mass Spectrometry Tool &bull; <a href="https://github.com/lukaszsobala/mMass" title="mMass homepage">https://github.com/lukaszsobala/mMass</a></p>\n'
        buff += "</body>\n"
        buff += "</html>"

        return buff

    # ----

    def _escape(self, text):
        """Clear special characters such as <> etc."""

        text = text.strip()
        search = ("&", '"', "'", "<", ">")
        replace = ("&amp;", "&quot;", "&#39;", "&lt;", "&gt;")
        for x, item in enumerate(search):
            text = text.replace(item, replace[x])

        return text

    # ----

    def _convertSpectrum(self, spectrum, precision="f"):
        """Convert spectrum data to compressed binary format coded by base64."""

        # get precision
        if precision == 32:
            precision = "f"
        elif precision == 64:
            precision = "d"

        # convert data to binary
        if len(spectrum) > 0:
            arr = numpy.asarray(spectrum)
            mzArray = arr[:, 0].astype(precision).tobytes()
            intArray = arr[:, 1].astype(precision).tobytes()
        else:
            mzArray = b""
            intArray = b""

        # compress data by gz
        mzArray = zlib.compress(mzArray)
        intArray = zlib.compress(intArray)

        # convert to ascii by base64
        mzArray = base64.b64encode(mzArray)
        intArray = base64.b64encode(intArray)

        return mzArray, intArray

    # ----

    def _formatSequence(self, sequence):
        """Format sequence for report."""

        # get coverage
        coverage = len(sequence) * [0]
        for m in sequence.matches:
            if m.sequenceRange:
                for i in range(m.sequenceRange[0] - 1, m.sequenceRange[1]):
                    coverage[i] = 1

        # format sequence
        buff = ""
        for x, monomer in enumerate(sequence):
            attributes = ""

            if sequence.ismodified(x, True):
                attributes += "modified "
            if coverage[x]:
                attributes += "matched "

            if attributes:
                buff += '<span class="%s">%s</span>' % (attributes, monomer)
            else:
                buff += monomer

            if sequence.chainType != "aminoacids" and (x + 1) != len(sequence):
                buff += " | "
            elif not (x + 1) % 10:
                buff += " "

        return buff

    # ----

    def _formatModifications(self, sequence):
        """Format sequence modifications for report."""

        buff = []

        format = "%0." + repr(config.main["mzDigits"]) + "f"
        for mod in sequence.modifications:
            name = mod[0]

            # format position
            if isinstance(mod[1], int):
                position = "%s %s" % (sequence[mod[1]], mod[1] + 1)
            elif mod[1] == "nTerm":
                position = "N-terminus"
            elif mod[1] == "cTerm":
                position = "C-terminus"
            else:
                position = "All " + mod[1]

            # format type
            if mod[2] == "f":
                modtype = "fixed"
            else:
                modtype = "variable"

            # format masses
            modification: Any = mspy.modifications[name]
            mass = modification.mass
            massMo = format % mass[0]
            massAv = format % mass[1]

            # format formula
            formula = mspy.modifications[name].gainFormula
            if mspy.modifications[name].lossFormula:
                formula += " - " + mspy.modifications[name].lossFormula

            # append data
            buff.append((position, name, modtype, massMo, massAv, formula))

        return buff

    # ----

    def _getSequenceCoverage(self, sequence):
        """Get sequence coverage from matches."""

        # get ranges
        ranges = []
        for m in sequence.matches:
            if m.sequenceRange is not None:
                ranges.append(m.sequenceRange)

        # get coverage
        coverage = mspy.coverage(ranges, len(sequence))
        coverage = "%.1f " % coverage
        coverage += "%"

        return coverage

    # ----

    def _getMatchedIntensity(self, peaklist, matches):
        """Get total matched intensity."""

        # get total intensity
        totalInt = 0
        buff = {}
        for peak in peaklist:
            totalInt += peak.intensity
            buff[round(peak.mz, 6)] = peak.intensity

        # get matched intensity
        matchedInt = 0
        for item in matches:
            mz = round(item.mz, 6)
            if mz in buff:
                matchedInt += buff[mz]
                del buff[mz]

        # get percentage
        matched = "0.0"
        if totalInt:
            matched = "%.1f" % (100 * matchedInt / totalInt)
        matched += " %"

        return matched

    # ----

    def _replaceLabelIDs(self, section, label):
        """Replace IDs with links in annotations."""

        # replace IDs
        for name in config.replacements[section]:
            self._currentReplacement = (section, name)
            label = re.sub(
                config.replacements[section][name]["pattern"], self._replaceIDs, label
            )

        return label

    # ----

    def _replaceIDs(self, matchobj):
        """Replace IDs to links."""

        section, name = self._currentReplacement
        url = config.replacements[section][name]["url"] % matchobj.group(1)
        return '<a href="%s" title="More information...">%s</a>' % (
            url,
            matchobj.group(0),
        )

    # ----


# ANNOTATION OBJECT
# -----------------


class annotation:
    """Annotation object definition."""

    def __init__(
        self,
        label,
        mz,
        ai,
        base=0.0,
        charge=None,
        radical=None,
        theoretical=None,
        formula=None,
    ):

        self.label = label
        self.mz = mz
        self.ai = ai
        self.base = base
        self.charge = charge
        self.radical = radical
        self.theoretical = theoretical
        self.formula = formula
        self.peakIndex: int | None = None

    # ----

    def delta(self, units):
        """Get error in specified units."""

        if self.theoretical is not None:
            return mspy.delta(self.mz, self.theoretical, units)
        else:
            return None

    # ----


# DIFFERENCE RULER OBJECT
# -----------------------


class ruler:
    """Difference ruler between two peaks.

    Kept in real m/z and intensity (no offset, normalization or flipping). The
    label holds the names of the differences it matched when it was drawn ("" if
    none), so a later change to the difference lists does not silently relabel
    a saved document; the text shown is made from it by differences.rulerText.
    charge is the charge the match was made at, and theoretical the neutral
    mass difference of the closest match (None when unmatched), which the label
    can show the error against. scanID ties a ruler to the scan of an LC-MS run
    it was drawn on; None for single scans. height is the intensity the bar
    was put at by hand, or None to draw it just above the peaks. note is text
    the user wrote to show instead of the one made from the match, or None;
    picked tells the label names the one match the user chose among several,
    which matching again keeps while it still matches. colour is the label's
    own (r, g, b), or None for the one set for all.
    """

    def __init__(
        self,
        mz1,
        ai1,
        mz2,
        ai2,
        label="",
        charge=1,
        scanID=None,
        theoretical=None,
        height=None,
        note=None,
        picked=False,
        colour=None,
    ):

        # keep the lower m/z first
        if mz2 < mz1:
            mz1, ai1, mz2, ai2 = mz2, ai2, mz1, ai1

        # plain floats: canvas positions arrive as numpy scalars
        self.mz1 = float(mz1)
        self.ai1 = float(ai1)
        self.mz2 = float(mz2)
        self.ai2 = float(ai2)
        self.label = label
        self.charge = int(charge)
        self.scanID = scanID
        self.theoretical = None if theoretical is None else float(theoretical)
        self.height = None if height is None else float(height)
        self.note = note or None
        self.picked = bool(picked)
        self.colour = None if not colour else tuple(int(c) for c in colour[:3])

    # ----

    @property
    def diff(self):
        """m/z difference."""
        return self.mz2 - self.mz1

    # ----


# SEQUENCE MATCH OBJECT
# ---------------------


class match:
    """Match object definition."""

    def __init__(
        self,
        label,
        mz,
        ai,
        base=0.0,
        charge=None,
        radical=None,
        theoretical=None,
        formula=None,
    ):

        self.label = label
        self.mz = mz
        self.ai = ai
        self.base = base
        self.charge = charge
        self.radical = radical
        self.theoretical = theoretical
        self.formula = formula

        self.peakIndex: int | None = None
        self.sequenceRange = None
        self.fragmentSerie = None
        self.fragmentIndex = None

    # ----

    def delta(self, units):
        """Get error in specified units."""

        if self.theoretical is not None:
            return mspy.delta(self.mz, self.theoretical, units)
        else:
            return None

    # ----


# MSD FORMAT PARSER
# -----------------


class parseMSD:
    """Parse data from mSD files."""

    def __init__(self, path):

        self.path = path
        self.errors = []
        self._version = None
        self._parsedData: Any = None

        # init new document
        self.document = document()
        self.document.format = "mSD"
        self.document.path = path

    # ----

    def getDocument(self):
        """Get document."""

        self.errors = []

        # parse data
        if not self._parsedData:
            try:
                self._parsedData = xml.dom.minidom.parse(self.path)
                self._version = self._getVersion()
            except Exception:
                return False

        # get data
        if self._version == "1.0":
            self.handleDescription()
            self.handleSpectrum()
            self.handlePeaklist_10()
            self.handleSequences_10()
            dirName, fileName = os.path.split(self.path)
            self.document.title = fileName[:-4]
        else:
            self.handleDescription()
            self.handleSpectrum()
            self.handlePeaklist()
            self.handleAnnotations()
            self.handleRulers()
            self.handleSequences()
            self.handleChromatogram()

        return self.document

    # ----

    def getSequences(self):
        """Get list of available sequences."""

        self.errors = []

        # parse data
        if not self._parsedData:
            try:
                self._parsedData = xml.dom.minidom.parse(self.path)
                self._version = self._getVersion()
            except Exception:
                return False

        # set handler
        if self._version == "1.0":
            handler = self.handleSequence_10
        else:
            handler = self.handleSequence

        # get sequence
        data = []
        sequenceTags = self._parsedData.getElementsByTagName("sequence")
        if sequenceTags:
            for sequenceTag in sequenceTags:
                sequence = handler(sequenceTag)
                if sequence:
                    data.append(sequence)

        return data

    # ----

    # CURRENT HANDLERS

    def handleDescription(self):
        """Get document info."""

        # get description
        descriptionTags = self._parsedData.getElementsByTagName("description")
        if descriptionTags:

            titleTags = descriptionTags[0].getElementsByTagName("title")
            if titleTags:
                self.document.title = self._getNodeText(titleTags[0])

            dateTags = descriptionTags[0].getElementsByTagName("date")
            if dateTags:
                self.document.date = dateTags[0].getAttribute("value")

            operatorTags = descriptionTags[0].getElementsByTagName("operator")
            if operatorTags:
                self.document.operator = operatorTags[0].getAttribute("value")

            contactTags = descriptionTags[0].getElementsByTagName("contact")
            if contactTags:
                self.document.contact = contactTags[0].getAttribute("value")

            institutionTags = descriptionTags[0].getElementsByTagName("institution")
            if institutionTags:
                self.document.institution = institutionTags[0].getAttribute("value")

            instrumentTags = descriptionTags[0].getElementsByTagName("instrument")
            if instrumentTags:
                self.document.instrument = instrumentTags[0].getAttribute("value")

            notesTags = descriptionTags[0].getElementsByTagName("notes")
            if notesTags:
                self.document.notes = self._getNodeText(notesTags[0])

    # ----

    def handleSpectrum(self):
        """Get spectrum data."""

        # get spectrum
        spectrumTags = self._parsedData.getElementsByTagName("spectrum")
        if spectrumTags:

            # get metadata
            scanNumber = spectrumTags[0].getAttribute("scanNumber")
            if scanNumber:
                try:
                    self.document.spectrum.scanNumber = int(scanNumber)
                except ValueError:
                    pass

            msLevel = spectrumTags[0].getAttribute("msLevel")
            if msLevel:
                try:
                    self.document.spectrum.msLevel = int(msLevel)
                except ValueError:
                    pass

            retentionTime = spectrumTags[0].getAttribute("retentionTime")
            if retentionTime:
                try:
                    self.document.spectrum.retentionTime = float(retentionTime)
                except ValueError:
                    pass

            precursorMZ = spectrumTags[0].getAttribute("precursorMZ")
            if precursorMZ:
                try:
                    self.document.spectrum.precursorMZ = float(precursorMZ)
                except ValueError:
                    pass

            precursorCharge = spectrumTags[0].getAttribute("precursorCharge")
            if precursorCharge:
                try:
                    self.document.spectrum.precursorCharge = int(precursorCharge)
                except ValueError:
                    pass

            polarity = spectrumTags[0].getAttribute("polarity")
            if polarity:
                try:
                    self.document.spectrum.polarity = int(polarity)
                except ValueError:
                    pass

            # what a combined spectrum was made of
            combinationTags = spectrumTags[0].getElementsByTagName("combination")
            if combinationTags:
                self.handleCombination(combinationTags[0])

            # get mzArray
            mzData = None
            mzArrayTags = spectrumTags[0].getElementsByTagName("mzArray")
            if mzArrayTags:

                compression = False
                if mzArrayTags[0].hasAttribute("compression"):
                    compression = mzArrayTags[0].getAttribute("compression")

                precision = "f"
                if (
                    mzArrayTags[0].hasAttribute("precision")
                    and mzArrayTags[0].getAttribute("precision") == "64"
                ):
                    precision = "d"

                endian = "<"
                if mzArrayTags[0].getAttribute("endian") == "big":
                    endian = ">"

                mzData = self._getNodeText(mzArrayTags[0])
                mzData = self._convertDataPoints(mzData, compression, precision, endian)

            # get intArray
            intData = None
            intArrayTags = spectrumTags[0].getElementsByTagName("intArray")
            if intArrayTags:

                compression = False
                if intArrayTags[0].hasAttribute("compression"):
                    compression = intArrayTags[0].getAttribute("compression")

                precision = "f"
                if (
                    intArrayTags[0].hasAttribute("precision")
                    and intArrayTags[0].getAttribute("precision") == "64"
                ):
                    precision = "d"

                endian = "<"
                if intArrayTags[0].getAttribute("endian") == "big":
                    endian = ">"

                intData = self._getNodeText(intArrayTags[0])
                intData = self._convertDataPoints(
                    intData, compression, precision, endian
                )

            # mSD documents may store only a peaklist with an empty spectrum.
            # In such case, keep the profile empty and continue.
            if not mzArrayTags and not intArrayTags:
                return

            # check data
            if mzData is None or mzData is False:
                raise ValueError("mzData could not be handled")

            if intData is None or intData is False:
                raise ValueError("mzData could not be handled")

            if len(mzData) != len(intData):
                raise ValueError("m/z and intensity arrays have different lengths")

            # format data
            mzData = numpy.array(mzData)
            mzData = mzData.reshape(-1, 1)

            intData = numpy.array(intData)
            intData = intData.reshape(-1, 1)

            points = numpy.concatenate((mzData, intData), axis=1)
            points = points.astype(numpy.float64)

            # add to spectrum
            self.document.spectrum.setprofile(points)

    # ----

    def handleCombination(self, tag):
        """Get what a combined spectrum was made of (mSD <combination>)."""

        combination = {
            "mode": "sum" if tag.getAttribute("mode") == "sum" else "average",
            "scans": [self._convertScanID(item) for item in tag.getAttribute("scans").split()],
            "acquisition": tag.getAttribute("acquisition"),
            "source": tag.getAttribute("source"),
            "aligned": tag.getAttribute("aligned") == "1",
        }
        if tag.hasAttribute("precursorMZ"):
            try:
                combination["precursorMZ"] = float(tag.getAttribute("precursorMZ"))
            except ValueError:
                self.errors.append("Incorrect combination data.")
        if tag.hasAttribute("rtStart") and tag.hasAttribute("rtEnd"):
            try:
                combination["rtRange"] = (
                    float(tag.getAttribute("rtStart")),
                    float(tag.getAttribute("rtEnd")),
                )
            except ValueError:
                self.errors.append("Incorrect combination data.")

        self.document.spectrum.attributes["combination"] = combination

    # ----

    def handlePeaklist(self):
        """Get peaklist."""

        peaklist = []

        # get peaklist
        peaklistTags = self._parsedData.getElementsByTagName("peaklist")
        if peaklistTags:
            peaklist = self._parsePeaks(peaklistTags[0])

        # add peaklist to document
        peaklist = mspy.peaklist(peaklist)
        self.document.spectrum.setpeaklist(peaklist)

    # ----

    def _parsePeaks(self, peaklistTag):
        """Parse the <peak> elements (with their envelopes) of a peak list element."""

        peaklist = []

        # get peaks
        peakTags = peaklistTag.getElementsByTagName("peak")
        for peakTag in peakTags:

            # get data
            try:
                mz = float(peakTag.getAttribute("mz"))
                ai = float(peakTag.getAttribute("intensity"))

                base = 0.0
                sn = None
                charge = None
                isotope = None
                fwhm = None
                group = ""

                if peakTag.hasAttribute("baseline"):
                    base = float(peakTag.getAttribute("baseline"))
                if peakTag.hasAttribute("sn"):
                    sn = float(peakTag.getAttribute("sn"))
                if peakTag.hasAttribute("charge"):
                    charge = int(peakTag.getAttribute("charge"))
                if peakTag.hasAttribute("isotope"):
                    isotope = int(peakTag.getAttribute("isotope"))
                if peakTag.hasAttribute("fwhm"):
                    fwhm = float(peakTag.getAttribute("fwhm"))
                if peakTag.hasAttribute("group"):
                    group = peakTag.getAttribute("group")

            except ValueError:
                self.errors.append("Incorrect peak data.")
                continue

            # make peak
            peak = mspy.peak(
                mz=mz,
                ai=ai,
                base=base,
                sn=sn,
                charge=charge,
                isotope=isotope,
                fwhm=fwhm,
                group=group,
            )

            # Restore a user FWHM lock so a manually pinned width survives a
            # save/reload (see panel_peaklist's FWHM lock checkbox).
            if peakTag.getAttribute("fwhmLocked") in ("1", "true", "True"):
                peak.attributes["_fwhmLocked"] = True
            if peakTag.hasAttribute("referenceMz"):
                try:
                    peak.attributes["referenceMz"] = float(peakTag.getAttribute("referenceMz"))
                except ValueError:
                    pass

            # Restore optional envelope metadata saved in mSD.
            envelopeTags = peakTag.getElementsByTagName("envelope")
            if envelopeTags:
                envelopeTag = envelopeTags[0]
                envelope = {
                    "area": 0.0,
                    "sumint": 0.0,
                    "fwhm": fwhm if fwhm is not None else 0.1,
                    "shape": "gaussian",
                    "isotopes": [],
                }

                try:
                    if envelopeTag.hasAttribute("area"):
                        envelope["area"] = float(envelopeTag.getAttribute("area"))
                    if envelopeTag.hasAttribute("sumint"):
                        envelope["sumint"] = float(
                            envelopeTag.getAttribute("sumint")
                        )
                    if envelopeTag.hasAttribute("fwhm"):
                        envelope["fwhm"] = float(envelopeTag.getAttribute("fwhm"))
                    # absent for envelopes fitted without a profile or saved by
                    # an older version: no uncertainty is shown for them
                    if envelopeTag.hasAttribute("areaError"):
                        envelope["areaError"] = float(
                            envelopeTag.getAttribute("areaError")
                        )
                except ValueError:
                    envelope = None

                if envelope is not None:
                    if envelopeTag.hasAttribute("shape"):
                        envelope["shape"] = envelopeTag.getAttribute("shape")
                    if envelopeTag.hasAttribute("averagine"):
                        envelope["averagineType"] = envelopeTag.getAttribute(
                            "averagine"
                        )
                    # absent for envelopes saved before the count existed:
                    # leaving the key out is what marks them as unverifiable,
                    # so they are measured against the theoretical extent
                    if envelopeTag.hasAttribute("detected"):
                        try:
                            envelope["detected"] = max(
                                1, int(envelopeTag.getAttribute("detected"))
                            )
                        except ValueError:
                            pass

                    isotopeTags = envelopeTag.getElementsByTagName("isotope")
                    for isotopeTag in isotopeTags:
                        try:
                            isoMZ = float(isotopeTag.getAttribute("mz"))
                            isoIntensity = float(isotopeTag.getAttribute("intensity"))
                        except ValueError:
                            continue
                        envelope["isotopes"].append((isoMZ, isoIntensity))

                    # absent in older files: the envelope is then drawn from zero,
                    # as its area was measured
                    pedestal = []
                    for pedestalTag in envelopeTag.getElementsByTagName("pedestal"):
                        try:
                            pedestal.append(
                                (
                                    float(pedestalTag.getAttribute("mz")),
                                    float(pedestalTag.getAttribute("level")),
                                )
                            )
                        except ValueError:
                            continue
                    if pedestal:
                        envelope["pedestal"] = pedestal

                    if envelope["isotopes"]:
                        peak.attributes["envelope"] = envelope

            peaklist.append(peak)

        return peaklist

    # ----

    def handleChromatogram(self):
        """Get all scans of an LC-MS run (the mSD <chromatogram> element)."""

        chromatogramTags = self._parsedData.getElementsByTagName("chromatogram")
        if not chromatogramTags:
            return

        scanlist = {}
        scanCache = {}
        currentID = None

        for scanTag in chromatogramTags[0].getElementsByTagName("scan"):

            # scan ID as the parsers use it (numeric scan numbers)
            scanID = self._convertScanID(scanTag.getAttribute("id"))

            meta = {}
            for name, kind in MSD_SCAN_ATTRIBUTES.items():
                meta[name] = None
                if scanTag.hasAttribute(name):
                    value = scanTag.getAttribute(name)
                    try:
                        meta[name] = kind(value)
                    except ValueError:
                        self.errors.append("Incorrect scan metadata.")
            if meta["title"] is None:
                meta["title"] = ""
            if meta["spectrumType"] is None:
                meta["spectrumType"] = "unknown"
            scanlist[scanID] = meta

            # the shown scan is the document's own spectrum
            if scanTag.getAttribute("current") in ("1", "true"):
                currentID = scanID
                continue
            if scanTag.getAttribute("missing") in ("1", "true"):
                continue

            scan = mspy.scan()
            profile = self._parseArrays(scanTag)
            if profile is not None:
                scan.setprofile(profile)
            peaklistTags = scanTag.getElementsByTagName("scanPeaklist")
            if peaklistTags:
                scan.setpeaklist(mspy.peaklist(self._parsePeaks(peaklistTags[0])))

            scan.title = meta["title"]
            scan.scanNumber = meta["scanNumber"]
            scan.parentScanNumber = meta["parentScanNumber"]
            scan.msLevel = meta["msLevel"]
            scan.polarity = meta["polarity"]
            scan.retentionTime = meta["retentionTime"]
            scan.totIonCurrent = meta["totIonCurrent"]
            scan.basePeakMZ = meta["basePeakMZ"]
            scan.basePeakIntensity = meta["basePeakIntensity"]
            scan.precursorMZ = meta["precursorMZ"]
            scan.precursorIntensity = meta["precursorIntensity"]
            scan.precursorCharge = meta["precursorCharge"]
            if meta["filterString"]:
                scan.attributes["filterString"] = meta["filterString"]

            scanCache[scanID] = scan

        if len(scanlist) < 2:
            return

        # the <chromatogram> attribute names the shown scan too
        if currentID is None and chromatogramTags[0].hasAttribute("currentScan"):
            currentID = self._convertScanID(chromatogramTags[0].getAttribute("currentScan"))
        if currentID not in scanlist:
            currentID = next(iter(scanlist))
        scanCache[currentID] = self.document.spectrum

        # <spectrum> holds only part of a scan's metadata; its <scan> entry the rest
        spectrum = self.document.spectrum
        meta = scanlist[currentID]
        for name in (
            "parentScanNumber",
            "totIonCurrent",
            "basePeakMZ",
            "basePeakIntensity",
            "precursorIntensity",
        ):
            if getattr(spectrum, name, None) is None and meta.get(name) is not None:
                setattr(spectrum, name, meta[name])
        if meta.get("filterString"):
            spectrum.attributes["filterString"] = meta["filterString"]

        self.document.scanlist = scanlist
        self.document.scanCache = scanCache
        self.document.currentScanID = currentID
        self.document.chromatograms = makeChromatograms(scanlist, msn=True)
        self.document.scanSource = None

    # ----

    def _convertScanID(self, value):
        """Scan ID read from an mSD attribute (int when numeric, None when empty)."""

        if value == "":
            return None
        try:
            return int(value)
        except ValueError:
            return value

    # ----

    def _parseArrays(self, tag):
        """Profile points from the <mzArray>/<intArray> children of an element."""

        mzArrayTags = tag.getElementsByTagName("mzArray")
        intArrayTags = tag.getElementsByTagName("intArray")
        if not mzArrayTags or not intArrayTags:
            return None

        arrays = []
        for arrayTag in (mzArrayTags[0], intArrayTags[0]):
            compression = arrayTag.getAttribute("compression") or False
            precision = "d" if arrayTag.getAttribute("precision") == "64" else "f"
            endian = ">" if arrayTag.getAttribute("endian") == "big" else "<"
            data = self._getNodeText(arrayTag)
            arrays.append(
                self._convertDataPoints(data, compression, precision, endian)
            )

        if len(arrays[0]) != len(arrays[1]):
            self.errors.append("m/z and intensity arrays have different lengths")
            return None

        return numpy.column_stack(arrays).astype(numpy.float64)

    # ----

    def handleAnnotations(self):
        """Get annotations."""

        # get annotations
        annotationsTags = self._parsedData.getElementsByTagName("annotations")
        if annotationsTags:

            # get annotation
            annotationTags = annotationsTags[0].getElementsByTagName("annotation")
            for annotationTag in annotationTags:

                # get data
                try:
                    label = self._getNodeText(annotationTag)
                    mz = float(annotationTag.getAttribute("peakMZ"))
                    ai = 0.0
                    base = 0.0
                    charge = None
                    radical = None
                    theoretical = None
                    formula = None

                    if annotationTag.hasAttribute("peakIntensity"):
                        ai = float(annotationTag.getAttribute("peakIntensity"))
                    if annotationTag.hasAttribute("peakBaseline"):
                        base = float(annotationTag.getAttribute("peakBaseline"))
                    if annotationTag.hasAttribute("charge"):
                        charge = int(annotationTag.getAttribute("charge"))
                    if annotationTag.hasAttribute("radical"):
                        radical = int(annotationTag.getAttribute("radical"))
                    if annotationTag.hasAttribute("calcMZ"):
                        theoretical = float(annotationTag.getAttribute("calcMZ"))
                    if annotationTag.hasAttribute("formula"):
                        formula = annotationTag.getAttribute("formula")

                    annot = annotation(
                        label=label,
                        mz=mz,
                        ai=ai,
                        base=base,
                        charge=charge,
                        radical=radical,
                        theoretical=theoretical,
                        formula=formula,
                    )

                except ValueError:
                    self.errors.append("Incorrect annotation data.")
                    continue

                # append annotation
                self.document.annotations.append(annot)

            # sort annotations by mz
            self.document.sortAnnotations()

    # ----

    def handleRulers(self):
        """Get difference rulers."""

        rulersTags = self._parsedData.getElementsByTagName("rulers")
        if not rulersTags:
            return

        for rulerTag in rulersTags[0].getElementsByTagName("ruler"):
            try:
                item = ruler(
                    mz1=float(rulerTag.getAttribute("mz1")),
                    ai1=float(rulerTag.getAttribute("ai1") or 0),
                    mz2=float(rulerTag.getAttribute("mz2")),
                    ai2=float(rulerTag.getAttribute("ai2") or 0),
                    label=self._getNodeText(rulerTag),
                    charge=int(rulerTag.getAttribute("charge") or 1),
                )
            except ValueError:
                self.errors.append("Incorrect difference label data.")
                continue

            if rulerTag.hasAttribute("scanID"):
                item.scanID = self._convertScanID(rulerTag.getAttribute("scanID"))
            if rulerTag.hasAttribute("calcDiff"):
                try:
                    item.theoretical = float(rulerTag.getAttribute("calcDiff"))
                except ValueError:
                    self.errors.append("Incorrect difference label data.")
            item.picked = rulerTag.getAttribute("picked") == "1"
            colour = rulerTag.getAttribute("colour")
            if len(colour) == 7 and colour.startswith("#"):
                try:
                    item.colour = tuple(int(colour[i : i + 2], 16) for i in (1, 3, 5))
                except ValueError:
                    self.errors.append("Incorrect difference label data.")
            if rulerTag.getAttribute("note"):
                item.note = rulerTag.getAttribute("note")
            if rulerTag.hasAttribute("height"):
                try:
                    item.height = float(rulerTag.getAttribute("height"))
                except ValueError:
                    self.errors.append("Incorrect difference label data.")

            self.document.rulers.append(item)

    # ----

    def handleSequences(self):
        """Get sequences."""

        # get sequences
        sequencesTags = self._parsedData.getElementsByTagName("sequences")
        if sequencesTags:
            sequenceTags = sequencesTags[0].getElementsByTagName("sequence")
            for sequenceTag in sequenceTags:
                sequence = self.handleSequence(sequenceTag)
                if sequence:
                    self.document.sequences.append(sequence)

    # ----

    def handleSequence(self, sequenceTag):
        """Get sequence."""

        # get title
        title = ""
        titleTags = sequenceTag.getElementsByTagName("title")
        if titleTags:
            title = self._getNodeText(titleTags[0])

        # get accession
        accession = ""
        accessionTags = sequenceTag.getElementsByTagName("accession")
        if accessionTags:
            accession = self._getNodeText(accessionTags[0])

        # get chain
        chain = ""
        chainType = "aminoacids"
        cyclic = False
        seqTags = sequenceTag.getElementsByTagName("seq")
        if seqTags:
            chain = self._getNodeText(seqTags[0])

            if seqTags[0].hasAttribute("type"):
                chainType = str(seqTags[0].getAttribute("type"))
            if seqTags[0].hasAttribute("cyclic"):
                try:
                    cyclic = bool(int(seqTags[0].getAttribute("cyclic")))
                except ValueError:
                    pass

        # get monomers
        monomerTags = sequenceTag.getElementsByTagName("monomer")
        for monomerTag in monomerTags:
            abbr = monomerTag.getAttribute("abbr")
            formula = monomerTag.getAttribute("formula")
            if abbr not in mspy.monomers:
                self._addMonomer(abbr, formula)

        # make sequence
        try:
            sequence: Any = mspy.sequence(
                chain,
                title=title,
                accession=accession,
                chainType=chainType,
                cyclic=cyclic,
            )
            sequence.matches = []
        except Exception:
            self.errors.append("Unknown monomers in sequence data.")
            return False

        # get modifications
        modificationTags = sequenceTag.getElementsByTagName("modification")
        for modificationTag in modificationTags:
            name = modificationTag.getAttribute("name")
            position = modificationTag.getAttribute("position")
            gainFormula = modificationTag.getAttribute("gainFormula")
            lossFormula = modificationTag.getAttribute("lossFormula")

            try:
                position = int(position)
            except Exception:
                pass

            modtype = "f"
            if modificationTag.getAttribute("type") == "variable":
                modtype = "v"

            if name in mspy.modifications:
                sequence.modify(name, position, modtype)
            else:
                if self._addModification(name, gainFormula, lossFormula):
                    sequence.modify(name, position, modtype)

        # get matches
        sequence.matches[:] = self.handleSequenceMatches(sequenceTag)

        return sequence

    # ----

    def handleSequenceMatches(self, sequenceTag):
        """Get sequence amtches."""

        # get matches
        matches = []
        matchTags = sequenceTag.getElementsByTagName("match")
        for matchTag in matchTags:
            try:
                label = self._getNodeText(matchTag)
                mz = float(matchTag.getAttribute("peakMZ"))

                ai = 0.0
                base = 0.0
                charge = None
                radical = None
                theoretical = None
                formula = None
                sequenceRange = None
                fragmentSerie = None
                fragmentIndex = None

                if matchTag.hasAttribute("peakIntensity"):
                    ai = float(matchTag.getAttribute("peakIntensity"))
                if matchTag.hasAttribute("peakBaseline"):
                    base = float(matchTag.getAttribute("peakBaseline"))
                if matchTag.hasAttribute("charge"):
                    charge = int(matchTag.getAttribute("charge"))
                if matchTag.hasAttribute("radical"):
                    radical = int(matchTag.getAttribute("radical"))
                if matchTag.hasAttribute("calcMZ"):
                    theoretical = float(matchTag.getAttribute("calcMZ"))
                if matchTag.hasAttribute("formula"):
                    formula = matchTag.getAttribute("formula")
                if matchTag.hasAttribute("sequenceRange"):
                    sequenceRange = [
                        int(x)
                        for x in matchTag.getAttribute("sequenceRange").split("-")
                    ]
                if matchTag.hasAttribute("fragmentSerie"):
                    fragmentSerie = matchTag.getAttribute("fragmentSerie")
                if matchTag.hasAttribute("fragmentIndex"):
                    fragmentIndex = int(matchTag.getAttribute("fragmentIndex"))

                m: Any = match(
                    label=label,
                    mz=mz,
                    ai=ai,
                    base=base,
                    charge=charge,
                    radical=radical,
                    theoretical=theoretical,
                    formula=formula,
                )
                m.sequenceRange = sequenceRange
                m.fragmentSerie = fragmentSerie
                m.fragmentIndex = fragmentIndex

                matches.append(m)

            except ValueError:
                self.errors.append("Incorrect sequence match data.")
                continue

        return matches

    # ----

    # OLDER VERSIONS

    def handlePeaklist_10(self):
        """Get peaklist from mSD version 1.0."""

        peaklist = []

        # get peaklist
        peaklistTags = self._parsedData.getElementsByTagName("peaklist")
        if peaklistTags:

            # get peaks
            peakTags = peaklistTags[0].getElementsByTagName("peak")
            for peakTag in peakTags:

                # get data
                try:
                    mz = float(peakTag.getAttribute("mass"))
                    ai = float(peakTag.getAttribute("intens"))
                    annot = peakTag.getAttribute("annots")
                except ValueError:
                    self.errors.append("Incorrect peak data.")
                    continue

                # make peak
                peak = mspy.peak(mz=mz, ai=ai)
                peaklist.append(peak)

                # make annotation
                if annot:
                    self.document.annotations.append(
                        annotation(label=annot, mz=mz, ai=ai)
                    )

        # add peaklist to document
        peaklist = mspy.peaklist(peaklist)
        self.document.spectrum.setpeaklist(peaklist)

    # ----

    def handleSequences_10(self):
        """Get sequences from mSD version 1.0."""

        # get sequences
        sequencesTags = self._parsedData.getElementsByTagName("sequences")
        if sequencesTags:
            sequenceTags = sequencesTags[0].getElementsByTagName("sequence")
            for sequenceTag in sequenceTags:
                sequence = self.handleSequence_10(sequenceTag)
                if sequence:
                    self.document.sequences.append(sequence)

    # ----

    def handleSequence_10(self, sequenceTag):
        """Get sequence from mSD version 1.0."""

        # get title
        title = ""
        titleTags = sequenceTag.getElementsByTagName("title")
        if titleTags:
            title = self._getNodeText(titleTags[0])

        # get sequence
        chain = ""
        seqTags = sequenceTag.getElementsByTagName("seq")
        if seqTags:
            chain = self._getNodeText(seqTags[0])

        # make sequence
        try:
            sequence: Any = mspy.sequence(chain, title=title)
            sequence.matches = []
        except Exception:
            self.errors.append("Unknown monomers in sequence data.")
            return False

        # get modifications
        modificationTags = sequenceTag.getElementsByTagName("modification")
        for modificationTag in modificationTags:
            name = modificationTag.getAttribute("name")
            amino = modificationTag.getAttribute("amino")
            position = modificationTag.getAttribute("position")
            gainFormula = modificationTag.getAttribute("gain")
            lossFormula = modificationTag.getAttribute("loss")

            if position:
                position = int(position) - 1
            else:
                position = amino

            if name in mspy.modifications:
                sequence.modify(name, position)
            else:
                if self._addModification(name, gainFormula, lossFormula):
                    sequence.modify(name, position)

        return sequence

    # ----

    # HELPERS

    def _convertDataPoints(self, data, compression, precision="f", endian="<"):
        """Convert spectrum data points."""

        # convert from base64
        data = base64.b64decode(data)

        # decompress
        if compression:
            data = zlib.decompress(data)

        # convert form binary
        data = numpy.frombuffer(data[: (len(data) // struct.calcsize(endian + precision)) * struct.calcsize(endian + precision)], dtype=endian + precision)

        return data

    # ----

    def _getVersion(self):
        """Get mSD format version."""

        # mSD document
        mSDTags = self._parsedData.getElementsByTagName("mSD")
        if mSDTags:
            return mSDTags[0].getAttribute("version")

        # mMassDoc document
        mMassDocTags = self._parsedData.getElementsByTagName("mMassDoc")
        if mMassDocTags:
            return mMassDocTags[0].getAttribute("version")

    # ----

    def _getNodeText(self, node):
        """Get text from node list."""

        # get text
        buff = ""
        for child in node.childNodes:
            if child.nodeType == child.TEXT_NODE:
                buff += child.data

        # replace back some characters
        search = ("&amp;", "&quot;", "&#39;", "&lt;", "&gt;")
        replace = ("&", '"', "'", "<", ">")
        for x, item in enumerate(search):
            buff = buff.replace(item, replace[x])

        return buff

    # ----

    def _addMonomer(self, abbr, formula, losses=None, name="", category=""):
        """Add monomer to library."""

        # check data
        if not abbr or not formula or not re.match(r"^[A-Za-z0-9\-_]*$", abbr):
            return False

        # add new monomer
        try:
            monomer = mspy.monomer(
                abbr=abbr, formula=formula, losses=losses, name=name, category=category
            )
            mspy.monomers[abbr] = monomer
            mspy.saveMonomers(config.getLibraryPath("monomers"))
            return True
        except Exception:
            return False

    # ----

    def _addModification(self, name, gainFormula, lossFormula, aminoSpecifity=""):
        """Add modification to library."""

        # check data
        if not name or not (gainFormula or lossFormula):
            return False

        # add new modification
        try:
            modification = mspy.modification(
                name=name,
                gainFormula=gainFormula,
                lossFormula=lossFormula,
                aminoSpecifity=aminoSpecifity,
            )
            mspy.modifications[name] = modification
            mspy.saveModifications(config.getLibraryPath("modifications"))
            return True
        except Exception:
            return False

    # ----


# READING DOCUMENTS
# -----------------

# multiscan formats opened as a single browsable LC-MS run
RUN_FORMATS = ("mzXML", "mzData", "mzML")


def documentType(path):
    """Get the type of document at path, or False if it is not recognised.

    Besides the spectrum formats this recognises "FASTA" sequences and
    "session" files, which are opened by their own code paths.
    """

    # get filename and extension (the one under .gz of a compressed file)
    fileName = os.path.split(path)[1]
    extension = mspy.compressed.splitName(fileName)[1]
    if (
        mspy.compressed.isGzipName(fileName)
        and extension not in mspy.compressed.GZIP_FORMATS
        and not os.path.isdir(path)  # a Bruker dataset folder may end in .gz
    ):
        return False
    fileName = fileName.lower()

    # get document type by filename or extension
    if extension == ".msd":
        return "mSD"
    elif fileName == "fid":
        return "bruker"
    elif extension == ".mzdata":
        return "mzData"
    elif extension == ".mzxml":
        return "mzXML"
    elif extension == ".mzml":
        return "mzML"
    elif extension == ".mgf":
        return "MGF"
    elif extension in (".xy", ".txt", ".asc", ".csv", ".tsv"):
        return "XY"
    elif extension in (".fa", ".fsa", ".faa", ".fasta"):
        return "FASTA"
    elif extension == session.SESSION_EXTENSION:
        return "session"

    # a Bruker flex dataset is a directory tree of fid files
    elif os.path.isdir(path):
        if mspy.findFIDs(path):
            return "bruker"

    # get document type for xml files
    if extension == ".xml":
        with mspy.compressed.openText(path, errors="replace") as document:
            data = document.read(500)
        if "<mzData" in data:
            return "mzData"
        elif "<mzXML" in data:
            return "mzXML"
        elif "<mzML" in data:
            return "mzML"

    # unknown document type
    return False


def makeScanParser(path, docType):
    """Make an mspy parser for a document holding several scans."""

    if docType == "mzData":
        return mspy.parseMZDATA(path)
    elif docType == "mzXML":
        return mspy.parseMZXML(path)
    elif docType == "mzML":
        return mspy.parseMZML(path)
    elif docType == "MGF":
        return mspy.parseMGF(path)
    elif docType == "bruker":
        return mspy.parseBruker(path)
    return None


def initialScanID(scanlist):
    """Pick the scan first shown when a run is opened (TIC apex MS1)."""

    best = None
    bestTIC = None
    firstMS1 = None
    for scanID, meta in scanlist.items():
        if meta.get("msLevel") not in (None, 1):
            continue
        if firstMS1 is None:
            firstMS1 = scanID
        tic = meta.get("totIonCurrent")
        if tic is not None and (bestTIC is None or tic > bestTIC):
            bestTIC = tic
            best = scanID

    if best is not None:
        return best
    if firstMS1 is not None:
        return firstMS1
    # no MS1 scans at all - use the first scan available
    return next(iter(scanlist), None)


def _applyInfo(document, info):
    """Copy the description a parser reads into a document."""

    if isinstance(info, dict):
        document.title = info["title"]
        document.operator = info["operator"]
        document.contact = info["contact"]
        document.institution = info["institution"]
        document.date = info["date"]
        document.instrument = info["instrument"]
        document.notes = info["notes"]


def _titleFromPath(path):
    """Make a document title from its file name."""

    dirName, fileName = os.path.split(path)
    baseName = mspy.compressed.splitName(fileName)[0]
    if baseName.lower() == "analysis":
        return os.path.split(dirName)[1]
    return baseName


def readErrorMessage(exc):
    """Why a document could not be read, in words for the user.

    A malformed text file says which line is wrong; anything else gives the
    exception's type and message (the traceback goes to the console).
    """

    if isinstance(exc, mspy.XYFormatError):
        return str(exc)
    if isinstance(exc, UnicodeDecodeError):
        return "the file is not text in a known encoding (%s)" % exc.reason
    if isinstance(exc, MemoryError):
        return "not enough memory to read the file"
    text = str(exc).strip()
    return "%s: %s" % (type(exc).__name__, text) if text else type(exc).__name__


# ----


def readDocument(path, docType, scan=None, dataType=None):
    """Read one spectrum document, or the given scan of a multiscan one.

    dataType "peaklist" reads a text file as a peak list; it is read as a
    profile otherwise. Returns the document, or None if it cannot be read; a
    malformed text file raises mspy.XYFormatError saying why (see
    readErrorMessage). Nothing here touches the GUI, so it is safe to call
    from worker threads.
    """

    # get data data
    spectrum = False
    if docType == "mSD":
        return parseMSD(path).getDocument() or None
    elif docType == "XY":
        parser = mspy.parseXY(path)
        spectrum = parser.scan("peaklist" if dataType == "peaklist" else "profile")
    else:
        parser = makeScanParser(path, docType)
        if parser is None:
            return None
        spectrum = parser.scan(scan)

    # a scan object is falsy without profile data (len() counts profile
    # points), yet a centroided scan is a perfectly good document
    if spectrum is None or spectrum is False:
        return None

    # init document
    docData = document()
    docData.format = docType
    docData.path = path
    docData.spectrum = spectrum

    # get info
    if isinstance(parser, mspy.parseBruker):
        # a Bruker path can hold many acquisitions, each with its own
        # operator, instrument and date - ask for this one's
        _applyInfo(docData, parser.info(scan))
    else:
        _applyInfo(docData, parser.info())

    # set date if empty
    if not docData.date:
        docData.date = time.ctime(os.path.getctime(path))

    # set title if empty
    if not docData.title:
        if docData.spectrum.title != "":
            docData.title = docData.spectrum.title
        else:
            docData.title = _titleFromPath(path)

    # add scan number to title - a Bruker title already names the dataset
    # and the spot, which identifies the acquisition better than its index
    # in the tree does
    if scan and docType != "bruker":
        docData.title += " [%s]" % scan

    return docData


def readRun(path, docType, scanlist):
    """Read a multiscan run as a browsable LC-MS document.

    Only the initially shown scan is loaded; the rest are read on demand from
    the scan source. Returns None if the run cannot be read.
    """

    parser = makeScanParser(path, docType)
    if parser is None:
        return None

    initialID = initialScanID(scanlist)
    if initialID is None:
        return None

    spectrum = parser.scan(initialID)
    if spectrum is None or spectrum is False:
        return None

    # init document
    docData = document()
    docData.format = docType
    docData.path = path
    docData.spectrum = spectrum

    # attach chromatogram / scan index
    docData.scanlist = scanlist
    docData.chromatograms = makeChromatograms(scanlist, msn=True)
    docData.currentScanID = initialID
    docData.scanCache = {initialID: spectrum}
    docData.scanSource = (path, docType)

    # get info
    _applyInfo(docData, parser.info())

    # set date and title if empty
    if not docData.date:
        docData.date = time.ctime(os.path.getctime(path))
    if not docData.title:
        docData.title = _titleFromPath(path)

    return docData


# PEAK LIST TEXT
# --------------


def _envelopeValue(peak, key):
    envelope = peak.attributes.get("envelope")
    if isinstance(envelope, dict):
        return envelope.get(key)
    return None


# peak list columns in the order the GUI exports them: {name: (header, value)}
PEAKLIST_COLUMNS = {
    "mz": ("m/z", lambda peak: peak.mz),
    "ai": ("a.i.", lambda peak: peak.ai),
    "base": ("base", lambda peak: peak.base),
    "int": ("int", lambda peak: peak.intensity),
    "rel": ("r.int.", lambda peak: peak.ri * 100),
    "sn": ("s/n", lambda peak: peak.sn),
    "z": ("z", lambda peak: peak.charge),
    "mass": ("mass", lambda peak: peak.mass()),
    "fwhm": ("fwhm", lambda peak: peak.fwhm),
    "resol": ("resol.", lambda peak: peak.resolution),
    "envarea": ("env. area", lambda peak: _envelopeValue(peak, "area")),
    "enverr": ("env. area err.", lambda peak: _envelopeValue(peak, "areaError")),
    "envint": ("sum. env. int.", lambda peak: _envelopeValue(peak, "sumint")),
    "group": ("group", lambda peak: peak.group),
}


def peaklistText(peaklist, columns, separator="\t", headers=False):
    """Format a peak list as text, one peak per line.

    Columns are PEAKLIST_COLUMNS names, written in the order given; values a
    peak does not have are left empty.
    """

    lines = []
    if headers:
        lines.append(separator.join(PEAKLIST_COLUMNS[name][0] for name in columns))

    for peak in peaklist:
        values = (PEAKLIST_COLUMNS[name][1](peak) for name in columns)
        lines.append(
            separator.join("" if value is None else str(value) for value in values)
        )

    return "".join(line.rstrip() + "\n" for line in lines)


# REPORT
# ------

REPORT_HEADER = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">

<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head>
  <meta http-equiv="content-type" content="text/html; charset=utf-8" />
  <meta name="author" content="Created by mMass - Open Source Mass Spectrometry Tool; https://github.com/lukaszsobala/mMass" />
  <title>mMass Report</title>
  <style type="text/css">
  <!--
    body{margin: 5%; font-size: 8.5pt; font-family: Arial, Verdana, Geneva, Helvetica, sans-serif;}
    h1{font-size: 1.5em; text-align: center; margin: 1em 0; border-bottom: 3px double #000;}
    h1 span{font-style: italic;}
    h2{font-size: 1.2em; text-align: left; margin: 2em 0 1em 0; border-bottom: 1px solid #000;}
    h2 span{font-style: italic;}
    table{border-collapse: collapse; margin: 1.5em auto; width: 100%; background-color: #fff;}
    thead{display: table-header-group;}
    th,td{font-size: .75em; border: 1px solid #aaa; padding: .3em; vertical-align: top; text-align: left;}
    html>body th, html>body td{font-size: .9em;}
    th{text-align: center; color: #000; background-color: #ccc;}
    th a{text-align: center; color: #000; background-color: #ccc; text-decoration: none;}
    #tableMainInfo th{text-align: right; width: 15%;}
    #tableMainInfo td{text-align: left;}
    #spectrum{text-align: center;}
    #footer{font-size: .8em; font-style: italic; text-align: center; color: #aaa; margin: 2em 0 1em 0; padding-top: 0.5em; border-top: 1px solid #000;}
    .left{text-align: left;}
    .right{text-align: right;}
    .center{text-align: center;}
    .nowrap{white-space:nowrap;}
    .sequence{font-size: 1.1em; font-family: monospace;}
    .modified{color: #f00; font-weight: bold;}
    .matched{text-decoration: underline;}
  -->
  </style>
  <script type="text/javascript">
    // This script was adapted from the original script by Mike Hall (www.brainjar.com)
    //<![CDATA[

    // for IE
    if (document.ELEMENT_NODE == null) {
      document.ELEMENT_NODE = 1;
      document.TEXT_NODE = 3;
    }

    // sort table
    function sortTable(id, col) {

      // get table
      var tblEl = document.getElementById(id);

      // init sorter
      if (tblEl.reverseSort == null) {
        tblEl.reverseSort = new Array();
      }

      // reverse sorting
      if (col == tblEl.lastColumn) {
        tblEl.reverseSort[col] = !tblEl.reverseSort[col];
      }

      // remember current column
      tblEl.lastColumn = col;

      // sort table
      var tmpEl;
      var i, j;
      var minVal, minIdx;
      var testVal;
      var cmp;

      for (i = 0; i < tblEl.rows.length - 1; i++) {
        minIdx = i;
        minVal = getTextValue(tblEl.rows[i].cells[col]);

        // walk in other rows
        for (j = i + 1; j < tblEl.rows.length; j++) {
          testVal = getTextValue(tblEl.rows[j].cells[col]);
          cmp = compareValues(minVal, testVal);

          // reverse sorting
          if (tblEl.reverseSort[col]) {
            cmp = -cmp;
          }

          // set new minimum
          if (cmp > 0) {
            minIdx = j;
            minVal = testVal;
          }
        }

        // move row before
        if (minIdx > i) {
          tmpEl = tblEl.removeChild(tblEl.rows[minIdx]);
          tblEl.insertBefore(tmpEl, tblEl.rows[i]);
        }
      }

      return false;
    }

    // get node text
    function getTextValue(el) {
      var i;
      var s;

      // concatenate values of text nodes
      s = "";
      for (i = 0; i < el.childNodes.length; i++) {
        if (el.childNodes[i].nodeType == document.TEXT_NODE) {
          s += el.childNodes[i].nodeValue;
        } else if (el.childNodes[i].nodeType == document.ELEMENT_NODE && el.childNodes[i].tagName == "BR") {
          s += " ";
        } else {
          s += getTextValue(el.childNodes[i]);
        }
      }

      return s;
    }

    // compare values
    function compareValues(v1, v2) {
      var f1, f2;

      // lowercase values
      v1 = v1.toLowerCase()
      v2 = v2.toLowerCase()

      // try to convert values to floats
      f1 = parseFloat(v1);
      f2 = parseFloat(v2);
      if (!isNaN(f1) && !isNaN(f2)) {
        v1 = f1;
        v2 = f2;
      }

      // compare values
      if (v1 == v2) {
        return 0;
      } else if (v1 > v2) {
        return 1;
      } else {
        return -1;
      }
    }

    //]]>
  </script>
</head>

<body>
"""
