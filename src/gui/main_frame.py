# type: ignore
#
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

# ruff: noqa: F403, F405
# pyright: reportGeneralTypeIssues=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportCallIssue=false

# load libs
import traceback
import sys
import time
import copy
import os
import os.path
import threading
import subprocess
import re
import random
from pathlib import Path
import mspy
import requests
import tempfile
import wx
import wx.aui

# load modules
from .ids import *
from . import mwx
from . import images
from . import config
from . import display_scale
from . import libs
from . import doc
from . import session
from . import differences
from . import processing as processingSteps
from . import shortcuts

from .panel_about import panelAbout
from .panel_calibration import panelCalibration
from .panel_compare_peaklists import panelComparePeaklists
from .panel_spectrum_similarity import panelSpectrumSimilarity
from .panel_compounds_search import panelCompoundsSearch
from .panel_document_info import panelDocumentInfo
from .panel_document_export import panelDocumentExport
from .panel_documents import panelDocuments
from .panel_envelope_fit import panelEnvelopeFit
from .panel_mascot import panelMascot
from .panel_mass_calculator import panelMassCalculator
from .panel_mass_filter import panelMassFilter
from .panel_mass_to_formula import panelMassToFormula
from .panel_mass_defect_plot import panelMassDefectPlot
from .panel_peak_differences import panelPeakDifferences
from .panel_periodic_table import panelPeriodicTable
from .panel_peaklist import panelPeaklist
from .panel_chromatogram import panelChromatogram
from .panel_processing import panelProcessing
from .panel_profound import panelProfound
from .panel_prospector import panelProspector
from .panel_sequence import panelSequence
from .panel_spectrum import panelSpectrum, dlgViewRange, dlgSpectrumOffset
from .panel_spectrum_generator import panelSpectrumGenerator

from .dlg_compounds_editor import dlgCompoundsEditor
from .dlg_enzymes_editor import dlgEnzymesEditor
from .dlg_mascot_editor import dlgMascotEditor
from .dlg_modifications_editor import dlgModificationsEditor
from .dlg_monomers_editor import dlgMonomersEditor
from .dlg_presets_editor import dlgPresetsEditor
from .dlg_references_editor import dlgReferencesEditor
from .dlg_differences_editor import dlgDifferencesEditor

from .dlg_error import dlgError
from .dlg_missing_documents import dlgMissingDocuments
from .dlg_text_data import dlgTextData
from .dlg_select_scans import dlgSelectScans
from .dlg_select_sequences import dlgSelectSequences

# MAIN FRAME
# ----------


def _scaledPaneSize(width, height):
    """Scale an AUI pane size tuple by the current UI scale factor."""
    scale = display_scale.get_ui_scale()
    return (
        display_scale.scale_metric(width, scale),
        display_scale.scale_metric(height, scale),
    )


# height the spectrum (with its toolbar) keeps however tall the bottom row is
SPECTRUM_MIN_HEIGHT = 250

# window layouts by the menu item choosing them
LAYOUT_IDS = {
    ID_windowLayout1: "default",
    ID_windowLayout2: "layout2",
    ID_windowLayout3: "layout3",
    ID_windowLayout4: "layout4",
}


class _BottomSashLimiter(wx.EvtHandler):
    """Stop the sash above the bottom row where the spectrum row would get
    too small.

    AUI limits a dragged sash only by the panes of its own dock, so the
    bottom row could be dragged up over the spectrum. The mouse events of a
    sash drag go to the frame, and this handler, pushed onto it after the AUI
    manager, sees them first: it holds the pointer back at the limit before
    AUI moves the sash there (live, where AUI resizes while dragging).
    """

    def __init__(self, frame):
        super().__init__()
        self.frame = frame
        self.offset = None  # where in the sash the drag took hold of it
        self.Bind(wx.EVT_LEFT_DOWN, self.onLeftDown)
        self.Bind(wx.EVT_MOTION, self.onMove)
        self.Bind(wx.EVT_LEFT_UP, self.onLeftUp)

    def onLeftDown(self, evt):
        self.offset = self.frame.bottomSashOffset(evt.GetY())
        evt.Skip()

    def onMove(self, evt):
        if self.offset is not None and evt.LeftIsDown():
            self._limit(evt)
        evt.Skip()

    def onLeftUp(self, evt):
        if self.offset is not None:
            self._limit(evt)
        self.offset = None
        evt.Skip()

    def _limit(self, evt):
        top = self.frame.spectrumPanel.GetPosition().y
        lowest = top + self.frame.spectrumMinHeight() + (self.offset or 0)
        if evt.GetY() < lowest:
            evt.SetY(lowest)


class mainFrame(wx.Frame):

    # Status-bar fallback for the link-URL hover hint (used on Wayland, where
    # the cursor tooltip can't map over native menus). Kept in place but
    # disabled for now -- flip to True to re-enable. To be decided later.
    _STATUS_BAR_FALLBACK = False

    # how long to wait after the main window is shown before the automatic
    # update notice pops up (ms)
    _UPDATE_NOTICE_DELAY = 750

    def __init__(self, parent, id, title):
        wx.Frame.__init__(
            self,
            parent,
            -1,
            title,
            size=(800, 500),
            style=wx.DEFAULT_FRAME_STYLE | wx.NO_FULL_REPAINT_ON_RESIZE,
        )

        # init error handler
        sys.excepthook = self.onError

        # init images
        images.loadImages()

        # set icon
        icons = wx.IconBundle()
        icons.AddIcon(images.lib["icon16"])
        icons.AddIcon(images.lib["icon32"])
        icons.AddIcon(images.lib["icon48"])
        icons.AddIcon(images.lib["icon128"])
        icons.AddIcon(images.lib["icon256"])
        self.SetIcons(icons)

        # init basics
        self.documents = []
        self.currentDocument = None
        self.currentDocumentXML = None
        self.currentSequence = None

        self.documentsSoloCurrent = None
        self.documentsSoloPrevious = {}
        self.usedColours = []

        self.bufferedScanlists = {}

        self.processingDocumentQueue = False
        self.tmpDocumentQueue = []

        # profile or peak list, for the rest of the text files being opened
        # together (see askTextData); False while not decided
        self.tmpTextData = False

        # batched document loading (see beginBatchDocumentLoad)
        self.batchDocumentLoad = 0
        self.batchDocumentLoaded = False
        self.batchDocumentSelect = False
        self.batchGauge = None

        self.tmpScanlist = None
        self.tmpSequenceList = None
        self.tmpLibrarySaved = None
        self.tmpParserError = None  # why the last reader thread failed, for the user

        # Link menu items advertise their destination URL on hover. A
        # cursor-following tooltip works on X11/Windows/macOS, but native
        # Wayland menus won't let such a popup map over them, so there we
        # fall back to showing the URL in the status bar.
        self._menuTipEnabled = not self._isWaylandSession()

        # how much larger than forced each pane came out of the last layout
        # (see onWindowLayout)
        self._paneSizeExtra = {}

        # whether the first layout at the frame's real size is done; before,
        # the panes are at their construction sizes, which are no one's choice
        self._layoutReady = False
        self._keepingSpectrumRoom = False

        # make GUI
        self.makeMenubar()
        self.SetMenuBar(self.menubar)

        # Ctrl+Shift+A ("Convert All to Envelopes", in every open document with
        # Alt) has no menu item: the router below runs it. A native accelerator
        # for it would also catch AltGr+Shift+A, a capital letter in Polish,
        # typed into a text field on Windows (where AltGr is Ctrl+Alt).
        self.Bind(
            wx.EVT_MENU,
            self.onConvertAllToEnvelopes,
            id=ID_processingConvertAllToEnvelopes,
        )
        self.Bind(
            wx.EVT_MENU,
            self.onConvertAllToEnvelopesInAllDocuments,
            id=ID_processingConvertAllToEnvelopesAllDocuments,
        )

        # every shortcut of the main window, first, from wherever the focus
        # is: its own controls and the tool windows (see gui.shortcuts)
        self.shortcutRouter = shortcuts.ShortcutRouter(
            self,
            extra={
                (wx.MOD_CONTROL | wx.MOD_SHIFT, ord("A")): ID_processingConvertAllToEnvelopes,
                (
                    wx.MOD_CONTROL | wx.MOD_ALT | wx.MOD_SHIFT,
                    ord("A"),
                ): ID_processingConvertAllToEnvelopesAllDocuments,
            },
            # Close in a tool window closes that window, with or without
            # a document (onDocumentClose)
            toolCommands=[ID_documentClose],
            onFront=self.updateCloseItem,
        )

        # keys reach no window while nothing in it has the focus, as after the
        # focused button is disabled or hidden: menu shortcuts still work then,
        # but the Ctrl+Shift+A above (no menu item) did nothing until a click
        self.Bind(wx.EVT_IDLE, self.onIdleFocus)

        # status bar: also where the URL fallback is shown on Wayland
        if not self._menuTipEnabled and self._STATUS_BAR_FALLBACK:
            self.CreateStatusBar()

        self.makeToolbar()
        self.SetToolBar(self.toolbar)
        self.toolbar.Realize()

        # Defunct external search services: keep their toolbar buttons greyed out.
        self.toolbar.EnableTool(ID_toolsMascot, False)
        self.toolbar.EnableTool(ID_toolsProfound, False)

        self.makeGUI()
        self.updateControls()

        # set size
        maximize = config.main["appMaximized"]
        self.SetSize(self._getStartupFrameSize())
        self.SetMinSize((855, 500))
        if maximize:
            self.Maximize()

        # bind events
        self.DragAcceptFiles(True)
        self.Bind(wx.EVT_CLOSE, self.onQuit)
        self.Bind(wx.EVT_SIZE, self.onSize)
        self.Bind(wx.EVT_DROP_FILES, self.onDocumentDropped)

        # follow a light/dark switch made while the app is running: the icons
        # are baked for one theme and several panels paint their own colours,
        # so the whole app has to be re-themed rather than just repainted
        mwx.watchThemeChanges(self)

        # hover tooltip showing the destination URL of link menu items
        # (Wayland uses the status bar instead, set up above)
        if self._menuTipEnabled:
            self._menuTip = None
            self._menuTipText = None
            self._menuTipItemId = None
            self._menuTipTimer = wx.Timer(self)
            self.Bind(wx.EVT_TIMER, self.onMenuTipTimer, self._menuTipTimer)
            self.Bind(wx.EVT_MENU_HIGHLIGHT_ALL, self.onMenuHighlight)
            self.Bind(wx.EVT_MENU_CLOSE, self.onMenuClosed)

        # show app
        self.Layout()
        self.Centre(wx.BOTH)
        self.Show(True)

        # Re-apply the layout once the frame has reached its real (possibly
        # maximized) size. The first pass runs inside makeGUI while the frame is
        # still at its tiny construction size, so AUI's dock-size constraint
        # clamps the side panes; redoing it here restores the saved widths.
        wx.CallAfter(self._initialLayout)

        # check for available updates
        self.checkVersions()

    # ----

    def _getStartupFrameSize(self):
        """Clamp startup frame size to active display work area.

        This only affects initial/restore size on app launch so users can
        still resize larger after moving to a bigger screen.
        """

        width = max(1, int(config.main["appWidth"]))
        height = max(1, int(config.main["appHeight"]))

        try:
            display_index = wx.Display.GetFromWindow(self)
            if display_index == wx.NOT_FOUND:
                display_index = wx.Display.GetFromPoint(wx.GetMousePosition())
            if display_index == wx.NOT_FOUND:
                display_index = 0

            work_area = wx.Display(display_index).GetClientArea()
            width = min(width, max(1, work_area.GetWidth()))
            height = min(height, max(1, work_area.GetHeight()))
        except Exception:
            pass

        return (width, height)

    # ----

    def makeMenubar(self):
        """Make main application menubar."""

        # init menubar
        self.menubar = wx.MenuBar()

        # map of menu items that open a webpage -> their config.links key
        self.linkTargets = {
            ID_helpHomepage: "mMassHomepage",
            ID_helpIssues: "mMassIssues",
            ID_helpCite: "mMassCite",
            ID_linksBiomedMSTools: "biomedmstools",
            ID_linksBLAST: "blast",
            ID_linksClustalW: "clustalw",
            ID_linksEMBLEBI: "emblebi",
            ID_linksExpasy: "expasy",
            ID_linksFASTA: "fasta",
            ID_linksMatrixScience: "matrixscience",
            ID_linksMUSCLE: "muscle",
            ID_linksNCBI: "ncbi",
            ID_linksPDB: "pdb",
            ID_linksPIR: "pir",
            ID_linksProspector: "prospector",
            ID_linksUniMod: "unimod",
            ID_linksUniProt: "uniprot",
        }

        # init recent documents
        self.menuRecent = wx.Menu()
        self.updateRecentFiles()

        # file
        document = wx.Menu()
        document.Append(ID_documentNew, "New" + HK_documentNew, "")
        document.Append(ID_documentOpen, "Open..." + HK_documentOpen, "")
        document.Append(
            ID_documentOpenBruker,
            "Open Folder...",
            "Open a Bruker flex-series dataset folder, or a folder of them",
        )
        document.Append(ID_sessionOpen, "Open Session...", "")
        document.Append(ID_documentRecent, "Open Recent", self.menuRecent)
        document.AppendSeparator()
        document.Append(ID_documentSave, "Save" + HK_documentSave, "")
        document.Append(ID_documentSaveAs, "Save As..." + HK_documentSaveAs, "")
        document.Append(ID_documentSaveAll, "Save All" + HK_documentSaveAll, "")
        document.Append(ID_sessionSave, "Save Session...", "")
        document.AppendSeparator()
        document.Append(ID_documentClose, "Close" + HK_documentClose, "")
        document.Append(ID_documentCloseAll, "Close All" + HK_documentCloseAll, "")
        document.AppendSeparator()
        document.Append(ID_documentExport, "Export..." + HK_documentExport, "")
        document.AppendSeparator()
        document.Append(
            ID_documentPrintSpectrum, "Print Spectrum..." + HK_documentPrintSpectrum, ""
        )
        document.Append(ID_documentReport, "Analysis Report..." + HK_documentReport, "")
        document.AppendSeparator()
        document.Append(ID_documentInfo, "Document Info..." + HK_documentInfo, "")
        # On macOS wx relocates wx.ID_PREFERENCES into the application menu as the
        # native "Preferences..." entry (Cmd+,); it opens the Canvas Properties
        # dialog, which is where the old Settings controls now live. Elsewhere the
        # View menu's "Canvas Properties..." already covers this, so skip it.
        if wx.Platform == "__WXMAC__":
            document.Append(wx.ID_PREFERENCES, "Preferences...\tCtrl+,", "")
        # Quit (wx.ID_EXIT) is relocated to the application menu on macOS, so its
        # preceding separator would be left dangling -- only add it elsewhere.
        if wx.Platform != "__WXMAC__":
            document.AppendSeparator()
        document.Append(ID_quit, "Quit" + HK_quit, "Quit mMass")

        self.Bind(wx.EVT_MENU, self.onDocumentNew, id=ID_documentNew)
        self.Bind(wx.EVT_MENU, self.onDocumentOpen, id=ID_documentOpen)
        self.Bind(wx.EVT_MENU, self.onDocumentOpenBruker, id=ID_documentOpenBruker)
        self.Bind(wx.EVT_MENU, self.onDocumentClose, id=ID_documentClose)
        self.Bind(wx.EVT_MENU, self.onDocumentCloseAll, id=ID_documentCloseAll)
        self.Bind(wx.EVT_MENU, self.onDocumentSave, id=ID_documentSave)
        self.Bind(wx.EVT_MENU, self.onDocumentSave, id=ID_documentSaveAs)
        self.Bind(wx.EVT_MENU, self.onDocumentSaveAll, id=ID_documentSaveAll)
        self.Bind(wx.EVT_MENU, self.onSessionOpen, id=ID_sessionOpen)
        self.Bind(wx.EVT_MENU, self.onSessionSave, id=ID_sessionSave)
        self.Bind(wx.EVT_MENU, self.onDocumentExport, id=ID_documentExport)
        self.Bind(wx.EVT_MENU, self.onDocumentInfo, id=ID_documentInfo)
        self.Bind(
            wx.EVT_MENU, self.onDocumentPrintSpectrum, id=ID_documentPrintSpectrum
        )
        self.Bind(wx.EVT_MENU, self.onDocumentReport, id=ID_documentReport)
        if wx.Platform == "__WXMAC__":
            self.Bind(
                wx.EVT_MENU, self.onViewCanvasProperties, id=wx.ID_PREFERENCES
            )
        self.Bind(wx.EVT_MENU, self.onQuit, id=ID_quit)

        self.menubar.Append(document, "File")

        # view
        view = wx.Menu()

        viewCanvas = wx.Menu()
        viewCanvas.Append(ID_viewLegend, "Legend", "", wx.ITEM_CHECK)
        viewCanvas.Append(ID_viewGrid, "Gridlines", "", wx.ITEM_CHECK)
        viewCanvas.Append(ID_viewMinorTicks, "Minor Ticks", "", wx.ITEM_CHECK)
        viewCanvas.Append(ID_viewDataPoints, "Data Points", "", wx.ITEM_CHECK)
        viewCanvas.AppendSeparator()
        viewCanvas.Append(
            ID_viewPosBars, "Position Bars" + HK_viewPosBars, "", wx.ITEM_CHECK
        )
        viewCanvas.AppendSeparator()
        viewCanvas.Append(ID_viewGel, "Gel View" + HK_viewGel, "", wx.ITEM_CHECK)
        viewCanvas.Append(ID_viewGelLegend, "Gel View Legend", "", wx.ITEM_CHECK)
        viewCanvas.AppendSeparator()
        viewCanvas.Append(ID_viewTracker, "Cursor Tracker", "", wx.ITEM_CHECK)
        viewCanvas.Append(ID_viewCheckLimits, "Check Limits", "", wx.ITEM_CHECK)
        view.Append(-1, "Spectrum Canvas", viewCanvas)

        viewLabels = wx.Menu()
        title = ("Show Labels", "Hide Labels")
        viewLabels.Append(
            ID_viewLabels,
            title[bool(config.spectrum["showLabels"])] + HK_viewLabels,
            "",
        )
        title = ("Show Ticks", "Hide Ticks")
        viewLabels.Append(
            ID_viewTicks, title[bool(config.spectrum["showTicks"])] + HK_viewTicks, ""
        )
        viewLabels.AppendSeparator()
        viewLabels.Append(ID_viewLabelCharge, "Charge", "", wx.ITEM_CHECK)
        viewLabels.Append(ID_viewLabelGroup, "Group", "", wx.ITEM_CHECK)
        viewLabels.Append(ID_viewLabelBgr, "Background", "", wx.ITEM_CHECK)
        viewLabels.AppendSeparator()
        title = ("Vertical Labels", "Horizontal Labels")
        viewLabels.Append(
            ID_viewLabelAngle,
            title[bool(config.spectrum["labelAngle"])] + HK_viewLabelAngle,
            "",
        )
        viewLabels.AppendSeparator()
        viewLabels.Append(
            ID_viewOverlapLabels,
            "Allow Overlapping" + HK_viewOverlapLabels,
            "",
            wx.ITEM_CHECK,
        )
        viewLabels.Append(
            ID_viewAllLabels,
            "Labels in All Documents" + HK_viewAllLabels,
            "",
            wx.ITEM_CHECK,
        )
        view.Append(-1, "Peak Labels", viewLabels)

        viewNotations = wx.Menu()
        title = ("Show Notations", "Hide Notations")
        viewNotations.Append(
            ID_viewNotations, title[bool(config.spectrum["showNotations"])], ""
        )
        viewNotations.AppendSeparator()
        viewNotations.Append(ID_viewNotationMarks, "Marks", "", wx.ITEM_CHECK)
        viewNotations.Append(ID_viewNotationLabels, "Labels", "", wx.ITEM_CHECK)
        viewNotations.Append(ID_viewNotationMz, "m/z", "", wx.ITEM_CHECK)
        view.Append(-1, "Notations", viewNotations)
        view.Append(ID_viewDiffLabels, "Difference Labels", "", wx.ITEM_CHECK)

        viewSpectrumRuler = wx.Menu()
        viewSpectrumRuler.Append(ID_viewSpectrumRulerMz, "m/z", "", wx.ITEM_CHECK)
        viewSpectrumRuler.Append(
            ID_viewSpectrumRulerDist, "Distance", "", wx.ITEM_CHECK
        )
        viewSpectrumRuler.Append(ID_viewSpectrumRulerPpm, "ppm", "", wx.ITEM_CHECK)
        viewSpectrumRuler.Append(ID_viewSpectrumRulerZ, "Charge", "", wx.ITEM_CHECK)
        viewSpectrumRuler.Append(
            ID_viewSpectrumRulerCursorMass, "Neutral Mass (Cursor)", "", wx.ITEM_CHECK
        )
        viewSpectrumRuler.Append(
            ID_viewSpectrumRulerParentMass, "Neutral Mass (Parent)", "", wx.ITEM_CHECK
        )
        viewSpectrumRuler.Append(ID_viewSpectrumRulerArea, "Area", "", wx.ITEM_CHECK)
        view.Append(-1, "Spectrum Ruler", viewSpectrumRuler)

        viewPeaklistColumns = wx.Menu()
        viewPeaklistColumns.Append(ID_viewPeaklistColumnMz, "m/z", "", wx.ITEM_CHECK)
        viewPeaklistColumns.Append(ID_viewPeaklistColumnAi, "a.i.", "", wx.ITEM_CHECK)
        viewPeaklistColumns.Append(
            ID_viewPeaklistColumnInt, "Intensity", "", wx.ITEM_CHECK
        )
        viewPeaklistColumns.Append(
            ID_viewPeaklistColumnBase, "Baseline", "", wx.ITEM_CHECK
        )
        viewPeaklistColumns.Append(
            ID_viewPeaklistColumnRel, "Rel. Intensity", "", wx.ITEM_CHECK
        )
        viewPeaklistColumns.Append(ID_viewPeaklistColumnSn, "s/n", "", wx.ITEM_CHECK)
        viewPeaklistColumns.Append(ID_viewPeaklistColumnZ, "Charge", "", wx.ITEM_CHECK)
        viewPeaklistColumns.Append(ID_viewPeaklistColumnMass, "Mass", "", wx.ITEM_CHECK)
        viewPeaklistColumns.Append(
            ID_viewPeaklistColumnEnvArea, "Env. Area", "", wx.ITEM_CHECK
        )
        viewPeaklistColumns.Append(
            ID_viewPeaklistColumnEnvErr, "Env. Area Uncertainty", "", wx.ITEM_CHECK
        )
        viewPeaklistColumns.Append(
            ID_viewPeaklistColumnEnvInt, "Summed Env. Intensity", "", wx.ITEM_CHECK
        )
        viewPeaklistColumns.Append(ID_viewPeaklistColumnFwhm, "FWHM", "", wx.ITEM_CHECK)
        viewPeaklistColumns.Append(
            ID_viewPeaklistColumnResol, "Resolution", "", wx.ITEM_CHECK
        )
        viewPeaklistColumns.Append(
            ID_viewPeaklistColumnGroup, "Group", "", wx.ITEM_CHECK
        )
        view.Append(-1, "Peak List Columns", viewPeaklistColumns)

        view.AppendSeparator()
        view.Append(
            ID_viewAutoscale,
            "Autoscale Intensity" + HK_viewAutoscale,
            "",
            wx.ITEM_CHECK,
        )
        view.Append(
            ID_viewNormalize,
            "Normalize Intensity" + HK_viewNormalize,
            "",
            wx.ITEM_CHECK,
        )
        view.AppendSeparator()
        view.Append(ID_viewRange, "Set Mass Range..." + HK_viewRange, "")
        view.AppendSeparator()
        view.Append(ID_documentFlip, "Flip Spectrum" + HK_documentFlip, "")
        view.Append(ID_documentOffset, "Offset Spectrum...", "")
        view.Append(ID_documentClearOffsets, "Clear All Offsets", "")
        view.AppendSeparator()
        view.Append(
            ID_documentMoveUp,
            "Move Spectrum Up" + HK_documentMoveUp,
            "Move current spectrum up in the spectra list",
        )
        view.Append(
            ID_documentMoveDown,
            "Move Spectrum Down" + HK_documentMoveDown,
            "Move current spectrum down in the spectra list",
        )
        view.AppendSeparator()
        view.Append(
            ID_viewCanvasProperties,
            "Canvas Properties..." + HK_viewCanvasProperties,
            "",
        )

        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewLegend)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewGrid)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewMinorTicks)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewDataPoints)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewPosBars)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewGel)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewGelLegend)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewTracker)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewCheckLimits)

        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewLabels)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewTicks)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewLabelCharge)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewLabelGroup)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewLabelBgr)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewLabelAngle)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewOverlapLabels)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewAllLabels)

        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewNotations)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewDiffLabels)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewNotationMarks)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewNotationLabels)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewNotationMz)

        self.Bind(wx.EVT_MENU, self.onViewSpectrumRuler, id=ID_viewSpectrumRulerMz)
        self.Bind(wx.EVT_MENU, self.onViewSpectrumRuler, id=ID_viewSpectrumRulerDist)
        self.Bind(wx.EVT_MENU, self.onViewSpectrumRuler, id=ID_viewSpectrumRulerPpm)
        self.Bind(wx.EVT_MENU, self.onViewSpectrumRuler, id=ID_viewSpectrumRulerZ)
        self.Bind(
            wx.EVT_MENU, self.onViewSpectrumRuler, id=ID_viewSpectrumRulerCursorMass
        )
        self.Bind(
            wx.EVT_MENU, self.onViewSpectrumRuler, id=ID_viewSpectrumRulerParentMass
        )
        self.Bind(wx.EVT_MENU, self.onViewSpectrumRuler, id=ID_viewSpectrumRulerArea)

        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnMz)
        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnAi)
        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnInt)
        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnBase)
        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnRel)
        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnSn)
        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnZ)
        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnMass)
        self.Bind(
            wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnEnvArea
        )
        self.Bind(
            wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnEnvErr
        )
        self.Bind(
            wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnEnvInt
        )
        self.Bind(wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnFwhm)
        self.Bind(
            wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnResol
        )
        self.Bind(
            wx.EVT_MENU, self.onViewPeaklistColumns, id=ID_viewPeaklistColumnGroup
        )

        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewAutoscale)
        self.Bind(wx.EVT_MENU, self.onView, id=ID_viewNormalize)
        self.Bind(wx.EVT_MENU, self.onViewRange, id=ID_viewRange)
        self.Bind(wx.EVT_MENU, self.onDocumentFlip, id=ID_documentFlip)
        self.Bind(wx.EVT_MENU, self.onDocumentOffset, id=ID_documentOffset)
        self.Bind(wx.EVT_MENU, self.onDocumentOffset, id=ID_documentClearOffsets)
        self.Bind(wx.EVT_MENU, self.onDocumentMoveUp, id=ID_documentMoveUp)
        self.Bind(wx.EVT_MENU, self.onDocumentMoveDown, id=ID_documentMoveDown)
        self.Bind(wx.EVT_MENU, self.onViewCanvasProperties, id=ID_viewCanvasProperties)

        self.menubar.Append(view, "View")

        self.menubar.Check(ID_viewLegend, bool(config.spectrum["showLegend"]))
        self.menubar.Check(ID_viewGrid, bool(config.spectrum["showGrid"]))
        self.menubar.Check(ID_viewMinorTicks, bool(config.spectrum["showMinorTicks"]))
        self.menubar.Check(ID_viewDataPoints, bool(config.spectrum["showDataPoints"]))
        self.menubar.Check(ID_viewPosBars, bool(config.spectrum["showPosBars"]))
        self.menubar.Check(ID_viewGel, bool(config.spectrum["showGel"]))
        self.menubar.Check(ID_viewGelLegend, bool(config.spectrum["showGelLegend"]))
        self.menubar.Check(ID_viewTracker, bool(config.spectrum["showTracker"]))
        self.menubar.Check(ID_viewCheckLimits, bool(config.spectrum["checkLimits"]))

        self.menubar.Check(ID_viewLabelCharge, bool(config.spectrum["labelCharge"]))
        self.menubar.Check(ID_viewLabelGroup, bool(config.spectrum["labelGroup"]))
        self.menubar.Check(ID_viewLabelBgr, bool(config.spectrum["labelBgr"]))
        self.menubar.Check(ID_viewOverlapLabels, bool(config.spectrum["overlapLabels"]))
        self.menubar.Check(ID_viewAllLabels, bool(config.spectrum["showAllLabels"]))

        self.menubar.Check(ID_viewNotationMarks, bool(config.spectrum["notationMarks"]))
        self.menubar.Check(
            ID_viewNotationLabels, bool(config.spectrum["notationLabels"])
        )
        self.menubar.Check(ID_viewNotationMz, bool(config.spectrum["notationMZ"]))

        self.menubar.Check(
            ID_viewSpectrumRulerMz, bool("mz" in config.main["cursorInfo"])
        )
        self.menubar.Check(
            ID_viewSpectrumRulerDist, bool("dist" in config.main["cursorInfo"])
        )
        self.menubar.Check(
            ID_viewSpectrumRulerPpm, bool("ppm" in config.main["cursorInfo"])
        )
        self.menubar.Check(
            ID_viewSpectrumRulerZ, bool("z" in config.main["cursorInfo"])
        )
        self.menubar.Check(
            ID_viewSpectrumRulerCursorMass, bool("cmass" in config.main["cursorInfo"])
        )
        self.menubar.Check(
            ID_viewSpectrumRulerParentMass, bool("pmass" in config.main["cursorInfo"])
        )
        self.menubar.Check(
            ID_viewSpectrumRulerArea, bool("area" in config.main["cursorInfo"])
        )

        self.menubar.Check(
            ID_viewPeaklistColumnMz, bool("mz" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnAi, bool("ai" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnBase, bool("base" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnInt, bool("int" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnRel, bool("rel" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnSn, bool("sn" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnZ, bool("z" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnMass, bool("mass" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnEnvArea,
            bool("envarea" in config.main["peaklistColumns"]),
        )
        self.menubar.Check(
            ID_viewPeaklistColumnEnvErr,
            bool("enverr" in config.main["peaklistColumns"]),
        )
        self.menubar.Check(
            ID_viewPeaklistColumnEnvInt,
            bool("envint" in config.main["peaklistColumns"]),
        )
        self.menubar.Check(
            ID_viewPeaklistColumnFwhm, bool("fwhm" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnResol, bool("resol" in config.main["peaklistColumns"])
        )
        self.menubar.Check(
            ID_viewPeaklistColumnGroup, bool("group" in config.main["peaklistColumns"])
        )

        self.menubar.Check(ID_viewAutoscale, bool(config.spectrum["autoscale"]))
        self.menubar.Check(ID_viewNormalize, bool(config.spectrum["normalize"]))
        self.menubar.Check(ID_viewDiffLabels, bool(config.differenceRuler["show"]))

        # processing
        processing = wx.Menu()
        processing.Append(ID_processingUndo, "Undo" + HK_processingUndo, "")
        processing.Append(ID_processingRedo, "Redo" + HK_processingRedo, "")
        processing.AppendSeparator()
        processing.Append(
            ID_processingSmoothing, "Smooth Spectrum..." + HK_processingSmoothing, ""
        )
        processing.Append(
            ID_processingBaseline, "Correct Baseline..." + HK_processingBaseline, ""
        )
        processing.Append(ID_processingCrop, "Crop...", "")
        processing.Append(ID_processingMath, "Math Operations...", "")
        processing.AppendSeparator()
        processing.Append(
            ID_processingPeakpicking, "Peak Picking..." + HK_processingPeakpicking, ""
        )
        processing.Append(
            ID_processingDeisotoping, "Deisotoping..." + HK_processingDeisotoping, ""
        )
        processing.Append(
            ID_processingDeconvolution,
            "Deconvolution..." + HK_processingDeconvolution,
            "",
        )
        processing.AppendSeparator()
        processing.Append(ID_processingBatch, "Batch Processing...", "")
        processing.Append(
            ID_toolsCalibration, "Calibration..." + HK_toolsCalibration, ""
        )

        self.Bind(wx.EVT_MENU, self.onToolsUndo, id=ID_processingUndo)
        self.Bind(wx.EVT_MENU, self.onToolsRedo, id=ID_processingRedo)
        self.Bind(wx.EVT_MENU, self.onToolsProcessing, id=ID_processingPeakpicking)
        self.Bind(wx.EVT_MENU, self.onToolsProcessing, id=ID_processingDeisotoping)
        self.Bind(wx.EVT_MENU, self.onToolsProcessing, id=ID_processingDeconvolution)
        self.Bind(wx.EVT_MENU, self.onToolsProcessing, id=ID_processingBaseline)
        self.Bind(wx.EVT_MENU, self.onToolsProcessing, id=ID_processingSmoothing)
        self.Bind(wx.EVT_MENU, self.onToolsProcessing, id=ID_processingCrop)
        self.Bind(wx.EVT_MENU, self.onToolsProcessing, id=ID_processingMath)
        self.Bind(wx.EVT_MENU, self.onToolsProcessing, id=ID_processingBatch)
        self.Bind(wx.EVT_MENU, self.onToolsCalibration, id=ID_toolsCalibration)

        self.menubar.Append(processing, "Processing")

        # sequence
        sequence = wx.Menu()
        sequence.Append(ID_sequenceNew, "New...", "")
        sequence.Append(ID_sequenceImport, "Import...", "")
        sequence.AppendSeparator()
        sequence.Append(ID_sequenceEditor, "Edit Sequence...", "")
        sequence.Append(ID_sequenceModifications, "Edit Modifications...", "")
        sequence.AppendSeparator()
        sequence.Append(ID_sequenceDigest, "Digest Protein...", "")
        sequence.Append(ID_sequenceFragment, "Fragment Peptide...", "")
        sequence.Append(ID_sequenceSearch, "Mass Search...", "")
        sequence.AppendSeparator()
        sequence.Append(ID_sequenceSendToMassCalculator, "Show Isotopic Pattern...", "")
        sequence.Append(ID_sequenceSendToEnvelopeFit, "Send to Envelope Fit...", "")
        sequence.AppendSeparator()
        sequence.Append(ID_sequenceMatchesCalibrateBy, "Calibrate by Matches...", "")
        sequence.AppendSeparator()
        sequence.Append(ID_sequenceMatchesDelete, "Delete All Matches", "")
        sequence.Append(ID_sequenceDelete, "Delete Sequence", "")
        sequence.AppendSeparator()
        sequence.Append(ID_sequenceSort, "Sort by Titles", "")

        self.Bind(wx.EVT_MENU, self.onSequenceNew, id=ID_sequenceNew)
        self.Bind(wx.EVT_MENU, self.onSequenceImport, id=ID_sequenceImport)
        self.Bind(wx.EVT_MENU, self.onToolsSequence, id=ID_sequenceEditor)
        self.Bind(wx.EVT_MENU, self.onToolsSequence, id=ID_sequenceModifications)
        self.Bind(wx.EVT_MENU, self.onToolsSequence, id=ID_sequenceDigest)
        self.Bind(wx.EVT_MENU, self.onToolsSequence, id=ID_sequenceFragment)
        self.Bind(wx.EVT_MENU, self.onToolsSequence, id=ID_sequenceSearch)
        self.Bind(
            wx.EVT_MENU,
            self.onSequenceSendToMassCalculator,
            id=ID_sequenceSendToMassCalculator,
        )
        self.Bind(
            wx.EVT_MENU,
            self.onSequenceSendToEnvelopeFit,
            id=ID_sequenceSendToEnvelopeFit,
        )
        self.Bind(
            wx.EVT_MENU,
            self.onSequenceMatchesCalibrateBy,
            id=ID_sequenceMatchesCalibrateBy,
        )
        self.Bind(
            wx.EVT_MENU, self.onSequenceMatchesDelete, id=ID_sequenceMatchesDelete
        )
        self.Bind(wx.EVT_MENU, self.onSequenceDelete, id=ID_sequenceDelete)
        self.Bind(wx.EVT_MENU, self.onSequenceSort, id=ID_sequenceSort)

        self.menubar.Append(sequence, "Sequence")

        # tools
        tools = wx.Menu()
        tools.Append(ID_toolsRuler, "Spectrum Ruler" + HK_toolsRuler, "", wx.ITEM_RADIO)
        tools.Append(
            ID_toolsDiffRuler,
            "Label Difference" + HK_toolsDiffRuler,
            "Drag between two peaks to mark and name their mass difference",
            wx.ITEM_RADIO,
        )
        tools.Append(
            ID_toolsLabelPeak,
            "Label Peak" + HK_toolsLabelPeak,
            "Drag over a peak to label it; Shift-drag to label the highest peak "
            "in the range in all visible spectra",
            wx.ITEM_RADIO,
        )
        tools.Append(
            ID_toolsLabelPoint, "Label Point" + HK_toolsLabelPoint, "", wx.ITEM_RADIO
        )
        tools.Append(
            ID_toolsLabelEnvelope,
            "Label Envelope" + HK_toolsLabelEnvelope,
            "",
            wx.ITEM_RADIO,
        )
        tools.Append(
            ID_toolsDeleteLabel, "Delete Label" + HK_toolsDeleteLabel, "", wx.ITEM_RADIO
        )
        tools.Append(ID_toolsOffset, "Offset Spectrum", "", wx.ITEM_RADIO)
        tools.Append(
            ID_toolsDiffRulerSettings,
            "Difference Label Settings...",
            "Lists, tolerance and text of difference labels",
        )
        tools.AppendSeparator()
        tools.Append(
            ID_toolsPeriodicTable, "Periodic Table" + HK_toolsPeriodicTable, ""
        )
        tools.Append(
            ID_toolsMassCalculator, "Mass Calculator" + HK_toolsMassCalculator, ""
        )
        tools.Append(
            ID_toolsMassToFormula, "Mass to Formula" + HK_toolsMassToFormula, ""
        )
        tools.Append(
            ID_toolsMassDefectPlot, "Mass Defect Plot" + HK_toolsMassDefectPlot, ""
        )
        tools.AppendSeparator()
        tools.Append(ID_toolsMassFilter, "Mass Filter" + HK_toolsMassFilter, "")
        tools.Append(
            ID_toolsCompoundsSearch, "Compounds Search" + HK_toolsCompoundsSearch, ""
        )
        tools.Append(
            ID_toolsPeakDifferences, "Peak Differences" + HK_toolsPeakDifferences, ""
        )
        tools.Append(
            ID_toolsComparePeaklists,
            "Compare Peak Lists" + HK_toolsComparePeaklists,
            "",
        )
        tools.Append(ID_toolsSpectrumSimilarity, "Spectrum Similarity", "")
        tools.Append(
            ID_toolsSpectrumGenerator,
            "Spectrum Generator" + HK_toolsSpectrumGenerator,
            "",
        )
        tools.AppendSeparator()
        tools.Append(ID_toolsEnvelopeFit, "Envelope Fit" + HK_toolsEnvelopeFit, "")
        tools.AppendSeparator()
        unavailableHelp = "Currently unavailable: the external search service is no longer reachable"
        tools.Append(ID_mascotPMF, "Mascot PMF", unavailableHelp)
        tools.Append(ID_mascotMIS, "Mascot MS/MS Search", unavailableHelp)
        tools.Append(ID_mascotSQ, "Mascot Sequence Query", unavailableHelp)
        tools.AppendSeparator()
        tools.Append(ID_toolsProfound, "ProFound Search", unavailableHelp)
        tools.AppendSeparator()
        tools.Append(ID_prospectorMSFit, "Protein Prospector MS-Fit", unavailableHelp)
        tools.Append(ID_prospectorMSTag, "Protein Prospector MS-Tag", unavailableHelp)

        # Greyed out for now: these rely on external web services (Mascot,
        # ProFound, Protein Prospector) whose public endpoints are defunct.
        for _disabledTool in (
            ID_mascotPMF,
            ID_mascotMIS,
            ID_mascotSQ,
            ID_toolsProfound,
            ID_prospectorMSFit,
            ID_prospectorMSTag,
        ):
            tools.Enable(_disabledTool, False)

        self.Bind(wx.EVT_MENU, self.onToolsSpectrum, id=ID_toolsRuler)
        self.Bind(wx.EVT_MENU, self.onToolsSpectrum, id=ID_toolsDiffRuler)
        self.Bind(
            wx.EVT_MENU,
            lambda evt: self.spectrumPanel.onDiffRulerSettings(),
            id=ID_toolsDiffRulerSettings,
        )
        self.Bind(wx.EVT_MENU, self.onToolsSpectrum, id=ID_toolsLabelPeak)
        self.Bind(wx.EVT_MENU, self.onToolsSpectrum, id=ID_toolsLabelPoint)
        self.Bind(wx.EVT_MENU, self.onToolsSpectrum, id=ID_toolsLabelEnvelope)
        self.Bind(wx.EVT_MENU, self.onToolsSpectrum, id=ID_toolsDeleteLabel)
        self.Bind(wx.EVT_MENU, self.onToolsSpectrum, id=ID_toolsOffset)
        self.Bind(wx.EVT_MENU, self.onToolsPeriodicTable, id=ID_toolsPeriodicTable)
        self.Bind(wx.EVT_MENU, self.onToolsMassCalculator, id=ID_toolsMassCalculator)
        self.Bind(wx.EVT_MENU, self.onToolsMassToFormula, id=ID_toolsMassToFormula)
        self.Bind(wx.EVT_MENU, self.onToolsMassDefectPlot, id=ID_toolsMassDefectPlot)
        self.Bind(wx.EVT_MENU, self.onToolsMassFilter, id=ID_toolsMassFilter)
        self.Bind(wx.EVT_MENU, self.onToolsCompoundsSearch, id=ID_toolsCompoundsSearch)
        self.Bind(wx.EVT_MENU, self.onToolsPeakDifferences, id=ID_toolsPeakDifferences)
        self.Bind(
            wx.EVT_MENU, self.onToolsComparePeaklists, id=ID_toolsComparePeaklists
        )
        self.Bind(
            wx.EVT_MENU, self.onToolsSpectrumSimilarity, id=ID_toolsSpectrumSimilarity
        )
        self.Bind(
            wx.EVT_MENU, self.onToolsSpectrumGenerator, id=ID_toolsSpectrumGenerator
        )
        self.Bind(wx.EVT_MENU, self.onToolsEnvelopeFit, id=ID_toolsEnvelopeFit)
        self.Bind(wx.EVT_MENU, self.onToolsMascot, id=ID_mascotPMF)
        self.Bind(wx.EVT_MENU, self.onToolsMascot, id=ID_mascotMIS)
        self.Bind(wx.EVT_MENU, self.onToolsMascot, id=ID_mascotSQ)
        self.Bind(wx.EVT_MENU, self.onToolsProfound, id=ID_toolsProfound)
        self.Bind(wx.EVT_MENU, self.onToolsProspector, id=ID_prospectorMSFit)
        self.Bind(wx.EVT_MENU, self.onToolsProspector, id=ID_prospectorMSTag)

        self.menubar.Append(tools, "Tools")

        self.menubar.Check(ID_toolsRuler, True)

        # libraries
        libraries = wx.Menu()
        libraries.Append(ID_libraryCompounds, "Compounds...", "")
        libraries.Append(ID_libraryModifications, "Modifications...", "")
        libraries.Append(ID_libraryMonomers, "Monomers...", "")
        libraries.Append(ID_libraryEnzymes, "Enzymes...", "")
        libraries.Append(ID_libraryReferences, "Reference Masses...", "")
        libraries.Append(ID_libraryDifferences, "Mass Differences...", "")
        libraries.Append(
            ID_libraryMascot,
            "Mascot Servers...",
            "Currently unavailable: the external search service is no longer reachable",
        )
        libraries.AppendSeparator()
        libraries.Append(ID_libraryPresets, "Presets...", "")

        self.Bind(wx.EVT_MENU, self.onLibraryEdit, id=ID_libraryCompounds)
        self.Bind(wx.EVT_MENU, self.onLibraryEdit, id=ID_libraryModifications)
        self.Bind(wx.EVT_MENU, self.onLibraryEdit, id=ID_libraryMonomers)
        self.Bind(wx.EVT_MENU, self.onLibraryEdit, id=ID_libraryEnzymes)
        self.Bind(wx.EVT_MENU, self.onLibraryEdit, id=ID_libraryReferences)
        self.Bind(wx.EVT_MENU, self.onLibraryEdit, id=ID_libraryDifferences)
        self.Bind(wx.EVT_MENU, self.onLibraryEdit, id=ID_libraryMascot)
        self.Bind(wx.EVT_MENU, self.onLibraryEdit, id=ID_libraryPresets)

        self.menubar.Append(libraries, "Libraries")

        # Defunct Mascot search service: keep its server-library editor greyed out.
        libraries.Enable(ID_libraryMascot, False)

        # links
        links = wx.Menu()

        linksMSTools = wx.Menu()
        linksMSTools.Append(ID_linksExpasy, "ExPASy", "")
        linksMSTools.Append(ID_linksMatrixScience, "Matrix Science", "")
        linksMSTools.Append(ID_linksProspector, "Protein Prospector", "")
        linksMSTools.Append(ID_linksBiomedMSTools, "Biomed MS Tools", "")
        links.Append(-1, "MS Tools", linksMSTools)

        linksModifications = wx.Menu()
        linksModifications.Append(ID_linksUniMod, "UniMod", "")
        links.Append(-1, "Modifications", linksModifications)

        linksSequenceDB = wx.Menu()
        linksSequenceDB.Append(ID_linksUniProt, "UniProt", "")
        linksSequenceDB.Append(ID_linksExpasy, "ExPASy", "")
        linksSequenceDB.Append(ID_linksEMBLEBI, "EMBL EBI", "")
        linksSequenceDB.Append(ID_linksPIR, "PIR", "")
        linksSequenceDB.Append(ID_linksNCBI, "NCBI", "")
        links.Append(-1, "Sequence Databases", linksSequenceDB)

        linksSequenceTools = wx.Menu()
        linksSequenceTools.Append(ID_linksBLAST, "BLAST", "")
        linksSequenceTools.Append(ID_linksClustalW, "Clustal Omega", "")
        linksSequenceTools.Append(ID_linksFASTA, "FASTA", "")
        linksSequenceTools.Append(ID_linksMUSCLE, "MUSCLE", "")
        links.Append(-1, "Sequence Tools", linksSequenceTools)

        linksStructures = wx.Menu()
        linksStructures.Append(ID_linksPDB, "RCSB PDB", "")
        links.Append(-1, "Protein Structures", linksStructures)

        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksExpasy)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksMatrixScience)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksProspector)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksBiomedMSTools)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksUniMod)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksUniProt)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksExpasy)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksEMBLEBI)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksPIR)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksNCBI)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksBLAST)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksClustalW)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksFASTA)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksMUSCLE)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_linksPDB)

        self.menubar.Append(links, "Links")

        # window
        window = wx.Menu()
        if wx.Platform != "__WXMAC__":
            window.Append(ID_windowMaximize, "Maximize", "")
            window.Append(ID_windowMinimize, "Minimize", "")
            window.AppendSeparator()

        window.Append(ID_windowLayout1, "Default" + HK_windowLayout1, "", wx.ITEM_RADIO)
        window.Append(
            ID_windowLayout2, "Documents Bottom" + HK_windowLayout2, "", wx.ITEM_RADIO
        )
        window.Append(
            ID_windowLayout3, "Peaklist Bottom" + HK_windowLayout3, "", wx.ITEM_RADIO
        )
        window.Append(
            ID_windowLayout4, "Wide Spectrum" + HK_windowLayout4, "", wx.ITEM_RADIO
        )

        self.Bind(wx.EVT_MENU, self.onWindowMaximize, id=ID_windowMaximize)
        self.Bind(wx.EVT_MENU, self.onWindowIconize, id=ID_windowMinimize)
        self.Bind(wx.EVT_MENU, self.onWindowLayout, id=ID_windowLayout1)
        self.Bind(wx.EVT_MENU, self.onWindowLayout, id=ID_windowLayout2)
        self.Bind(wx.EVT_MENU, self.onWindowLayout, id=ID_windowLayout3)
        self.Bind(wx.EVT_MENU, self.onWindowLayout, id=ID_windowLayout4)

        self.menubar.Append(window, "&Window")

        # help
        help = wx.Menu()
        help.Append(ID_helpUserGuide, "User's Guide..." + HK_helpUserGuide, "")
        help.AppendSeparator()
        help.Append(ID_helpHomepage, "Homepage...", "")
        help.Append(ID_helpIssues, "Report a Bug...", "")
        help.AppendSeparator()
        help.Append(ID_helpCite, "Papers to Cite...", "")
        help.AppendSeparator()
        help.Append(ID_helpCheckUpdates, "Check for Updates...", "")
        self.updatesEnabledItem = help.Append(
            ID_helpUpdatesEnabled,
            "Check for Updates Automatically",
            "",
            wx.ITEM_CHECK,
        )
        self.updatesEnabledItem.Check(bool(config.main["updatesEnabled"]))
        # About (wx.ID_ABOUT) moves to the application menu on macOS; keep the
        # separator before it only where About stays in this menu.
        if wx.Platform != "__WXMAC__":
            help.AppendSeparator()
        help.Append(ID_helpAbout, "About mMass", "")

        self.Bind(wx.EVT_MENU, self.onHelpUserGuide, id=ID_helpUserGuide)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_helpHomepage)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_helpIssues)
        self.Bind(wx.EVT_MENU, self.onLibraryLink, id=ID_helpCite)
        self.Bind(wx.EVT_MENU, self.onHelpCheckUpdates, id=ID_helpCheckUpdates)
        self.Bind(wx.EVT_MENU, self.onHelpUpdatesEnabled, id=ID_helpUpdatesEnabled)
        self.Bind(wx.EVT_MENU, self.onHelpAbout, id=ID_helpAbout)

        self.menubar.Append(help, "&Help")

        # advertise each link item's destination URL as its help string
        # (shown in the status bar on platforms that use the status-bar
        # fallback instead of the cursor tooltip)
        for itemID, linkKey in self.linkTargets.items():
            item = self.menubar.FindItemById(itemID)
            url = config.links.get(linkKey)
            if item is not None and url:
                item.SetHelp(url)

    # ----

    def makeToolbar(self):
        """Make main application toolbar."""

        # init toolbar
        self.toolbar = self.CreateToolBar(mwx.MAIN_TOOLBAR_STYLE)
        self.toolbar.SetToolBitmapSize(mwx.MAIN_TOOLBAR_TOOLSIZE)
        self.toolbar.SetFont(wx.SMALL_FONT)

        # document
        if wx.Platform != "__WXMAC__":
            self.toolbar.AddTool(
                ID_documentOpen,
                "Open",
                images.lib["toolsOpen"],
                wx.NullBitmap,
                shortHelp="Open document...",
                longHelp="Open document",
            )
            self.toolbar.AddTool(
                ID_documentSave,
                "Save",
                images.lib["toolsSave"],
                wx.NullBitmap,
                shortHelp="Save document",
                longHelp="Save current document",
            )
            self.toolbar.AddTool(
                ID_documentPrintSpectrum,
                "Print",
                images.lib["toolsPrint"],
                wx.NullBitmap,
                shortHelp="Print spectrum...",
                longHelp="Print spectrum",
            )

            self.toolbar.Bind(wx.EVT_TOOL, self.onDocumentOpen, id=ID_documentOpen)
            self.toolbar.Bind(wx.EVT_TOOL, self.onDocumentSave, id=ID_documentSave)
            self.toolbar.Bind(
                wx.EVT_TOOL, self.onDocumentPrintSpectrum, id=ID_documentPrintSpectrum
            )

            self.toolbar.AddSeparator()

        # tools
        self.toolbar.AddTool(
            ID_toolsProcessing,
            "Processing",
            images.lib["toolsProcessing"],
            wx.NullBitmap,
            shortHelp="Data processing...",
            longHelp="Mass spectrum processing",
        )
        self.toolbar.AddTool(
            ID_toolsCalibration,
            "Calibration",
            images.lib["toolsCalibration"],
            wx.NullBitmap,
            shortHelp="Re-calibrate data...",
            longHelp="Mass spectrum calibration",
        )

        if wx.Platform != "__WXMAC__":
            self.toolbar.AddSeparator()

        self.toolbar.AddTool(
            ID_toolsSequence,
            "Sequence",
            images.lib["toolsSequence"],
            wx.NullBitmap,
            shortHelp="Sequence editor...",
            longHelp="Sequence editor and tool",
        )

        if wx.Platform != "__WXMAC__":
            self.toolbar.AddSeparator()

        self.toolbar.AddTool(
            ID_toolsPeriodicTable,
            "Elements",
            images.lib["toolsPeriodicTable"],
            wx.NullBitmap,
            shortHelp="Periodic Table...",
            longHelp="Periodic table of elements",
        )
        self.toolbar.AddTool(
            ID_toolsMassCalculator,
            "Masscalc",
            images.lib["toolsMassCalculator"],
            wx.NullBitmap,
            shortHelp="Mass calculator...",
            longHelp="Calculate ion series and isotopic pattern",
        )
        self.toolbar.AddTool(
            ID_toolsMassToFormula,
            "Formulator",
            images.lib["toolsMassToFormula"],
            wx.NullBitmap,
            shortHelp="Mass to formula...",
            longHelp="Generate molecular formulae for specified mass",
        )
        self.toolbar.AddTool(
            ID_toolsMassDefectPlot,
            "Mass Defect",
            images.lib["toolsMassDefectPlot"],
            wx.NullBitmap,
            shortHelp="Mass defect plot...",
            longHelp="Show various mass defect plots for current peak list",
        )

        if wx.Platform != "__WXMAC__":
            self.toolbar.AddSeparator()

        self.toolbar.AddTool(
            ID_toolsMassFilter,
            "Mass Filter",
            images.lib["toolsMassFilter"],
            wx.NullBitmap,
            shortHelp="Mass filter...",
            longHelp="Filter spectrum contaminants",
        )
        self.toolbar.AddTool(
            ID_toolsCompoundsSearch,
            "Compounds",
            images.lib["toolsCompoundsSearch"],
            wx.NullBitmap,
            shortHelp="Compounds search...",
            longHelp="Search for compounds",
        )
        self.toolbar.AddTool(
            ID_toolsPeakDifferences,
            "Differences",
            images.lib["toolsPeakDifferences"],
            wx.NullBitmap,
            shortHelp="Peak differences...",
            longHelp="Calculate peak differences",
        )
        self.toolbar.AddTool(
            ID_toolsComparePeaklists,
            "Compare",
            images.lib["toolsComparePeaklists"],
            wx.NullBitmap,
            shortHelp="Compare peak lists...",
            longHelp="Compare multiple peaklists",
        )
        self.toolbar.AddTool(
            ID_toolsSpectrumSimilarity,
            "Similarity",
            images.lib["toolsSpectrumSimilarity"],
            wx.NullBitmap,
            shortHelp="Spectrum similarity...",
            longHelp="Group the visible spectra by similarity",
        )
        self.toolbar.AddTool(
            ID_toolsSpectrumGenerator,
            "Generator",
            images.lib["toolsSpectrumGenerator"],
            wx.NullBitmap,
            shortHelp="Generate mass spectrum...",
            longHelp="Generate mass spectrum from current peak list",
        )
        self.toolbar.AddTool(
            ID_toolsEnvelopeFit,
            "Envelope Fit",
            images.lib["toolsEnvelopeFit"],
            wx.NullBitmap,
            shortHelp="Calculate atom exchange...",
            longHelp="Calculate atom exchange from peak envelope",
        )

        if wx.Platform != "__WXMAC__":
            self.toolbar.AddSeparator()

        self.toolbar.AddTool(
            ID_toolsMascot,
            "Mascot",
            images.lib["toolsMascot"],
            wx.NullBitmap,
            shortHelp="Mascot search...",
            longHelp="Send data to Mascot server",
        )
        self.toolbar.AddTool(
            ID_toolsProfound,
            "ProFound",
            images.lib["toolsProfound"],
            wx.NullBitmap,
            shortHelp="ProFound search...",
            longHelp="Send data to ProFound server",
        )

        self.toolbar.Bind(wx.EVT_TOOL, self.onToolsProcessing, id=ID_toolsProcessing)
        self.toolbar.Bind(wx.EVT_TOOL, self.onToolsCalibration, id=ID_toolsCalibration)
        self.toolbar.Bind(wx.EVT_TOOL, self.onToolsSequence, id=ID_toolsSequence)
        self.toolbar.Bind(
            wx.EVT_TOOL, self.onToolsPeriodicTable, id=ID_toolsPeriodicTable
        )
        self.toolbar.Bind(
            wx.EVT_TOOL, self.onToolsMassCalculator, id=ID_toolsMassCalculator
        )
        self.toolbar.Bind(
            wx.EVT_TOOL, self.onToolsMassToFormula, id=ID_toolsMassToFormula
        )
        self.toolbar.Bind(
            wx.EVT_TOOL, self.onToolsMassDefectPlot, id=ID_toolsMassDefectPlot
        )
        self.toolbar.Bind(wx.EVT_TOOL, self.onToolsMassFilter, id=ID_toolsMassFilter)
        self.toolbar.Bind(
            wx.EVT_TOOL, self.onToolsCompoundsSearch, id=ID_toolsCompoundsSearch
        )
        self.toolbar.Bind(
            wx.EVT_TOOL, self.onToolsPeakDifferences, id=ID_toolsPeakDifferences
        )
        self.toolbar.Bind(
            wx.EVT_TOOL, self.onToolsComparePeaklists, id=ID_toolsComparePeaklists
        )
        self.toolbar.Bind(
            wx.EVT_TOOL,
            self.onToolsSpectrumSimilarity,
            id=ID_toolsSpectrumSimilarity,
        )
        self.toolbar.Bind(
            wx.EVT_TOOL, self.onToolsSpectrumGenerator, id=ID_toolsSpectrumGenerator
        )
        self.toolbar.Bind(wx.EVT_TOOL, self.onToolsEnvelopeFit, id=ID_toolsEnvelopeFit)
        self.toolbar.Bind(wx.EVT_TOOL, self.onToolsMascot, id=ID_toolsMascot)
        self.toolbar.Bind(wx.EVT_TOOL, self.onToolsProfound, id=ID_toolsProfound)

        if wx.Platform != "__WXMAC__":
            self.toolbar.AddSeparator()

        self.toolbar.AddTool(
            ID_toolsDocumentInfo,
            "Notes",
            images.lib["toolsDocumentInfo"],
            wx.NullBitmap,
            shortHelp="Document information and notes...",
            longHelp="Show document information and notes",
        )
        self.toolbar.AddTool(
            ID_toolsDocumentReport,
            "Report",
            images.lib["toolsDocumentReport"],
            wx.NullBitmap,
            shortHelp="Analysis report",
            longHelp="Make analysis report for current document",
        )
        self.toolbar.AddTool(
            ID_toolsDocumentExport,
            "Export",
            images.lib["toolsDocumentExport"],
            wx.NullBitmap,
            shortHelp="Export data...",
            longHelp="Export spectrum, peaklist or image",
        )

        self.toolbar.Bind(wx.EVT_TOOL, self.onDocumentInfo, id=ID_toolsDocumentInfo)
        self.toolbar.Bind(wx.EVT_TOOL, self.onDocumentReport, id=ID_toolsDocumentReport)
        self.toolbar.Bind(wx.EVT_TOOL, self.onDocumentExport, id=ID_toolsDocumentExport)

    # ----

    def makeGUI(self):
        """Init all gui elements."""

        # make documents panel
        self.documentsPanel = panelDocuments(self, self.documents)

        # make spectrum panel
        self.spectrumPanel = panelSpectrum(self, self.documents)
        self.spectrumPanel.Bind(wx.EVT_SIZE, self.onSpectrumPaneSize)

        # make peaklist panel
        self.peaklistPanel = panelPeaklist(self)

        # make chromatogram panel (LC-MS browsing)
        self.chromatogramPanel = panelChromatogram(self)

        # init other tools
        self.processingPanel = None
        self.calibrationPanel = None
        self.periodicTablePanel = None
        self.massCalculatorPanel = None
        self.massToFormulaPanel = None
        self.massDefectPlotPanel = None
        self.massFilterPanel = None
        self.compoundsSearchPanel = None
        self.peakDifferencesPanel = None
        self.comparePeaklistsPanel = None
        self.spectrumSimilarityPanel = None
        self.spectrumGeneratorPanel = None
        self.envelopeFitPanel = None
        self.sequencePanel = None
        self.mascotPanel = None
        self.profoundPanel = None
        self.prospectorPanel = None
        self.documentInfoPanel = None
        self.documentExportPanel = None

        # manage frames
        self.AUIManager = wx.aui.AuiManager()
        self.AUIManager.SetManagedWindow(self)
        self._sashLimiter = _BottomSashLimiter(self)
        self.PushEventHandler(self._sashLimiter)
        self.AUIManager.SetDockSizeConstraint(0.5, 0.5)

        self.AUIManager.AddPane(
            self.documentsPanel,
            wx.aui.AuiPaneInfo()
            .Name("documents")
            .Left()
            .MinSize(_scaledPaneSize(195, 100))
            .Caption("Opened Documents")
            .CaptionVisible(False)
            .Gripper(config.main["unlockGUI"])
            .GripperTop(True)
            .CloseButton(False)
            .PaneBorder(False),
        )

        self.AUIManager.AddPane(
            self.spectrumPanel,
            wx.aui.AuiPaneInfo()
            .Name("plot")
            .CentrePane()
            .MinSize((300, 100))
            .Caption("Spectrum Viewer")
            .CaptionVisible(False)
            .CloseButton(False)
            .PaneBorder(False),
        )

        self.AUIManager.AddPane(
            self.peaklistPanel,
            wx.aui.AuiPaneInfo()
            .Name("peaklist")
            .Right()
            .MinSize(_scaledPaneSize(195, 100))
            .Caption("Current Peak List")
            .CaptionVisible(False)
            .Gripper(config.main["unlockGUI"])
            .GripperTop(True)
            .CloseButton(False)
            .PaneBorder(False),
        )

        self.AUIManager.AddPane(
            self.chromatogramPanel,
            wx.aui.AuiPaneInfo()
            .Name("chromatogram")
            .Bottom()
            .Layer(0)
            .MinSize(_scaledPaneSize(300, 140))
            .BestSize(_scaledPaneSize(400, 170))
            .Caption("Chromatogram")
            .CaptionVisible(True)
            .Gripper(config.main["unlockGUI"])
            .GripperTop(True)
            .CloseButton(False)
            .PaneBorder(False)
            .Hide(),
        )

        # show panels
        self.documentsPanel.Show(True)
        self.spectrumPanel.Show(True)
        self.peaklistPanel.Show(True)

        # set frame manager properties
        artProvider = self.AUIManager.GetArtProvider()
        artProvider.SetColour(
            wx.aui.AUI_DOCKART_SASH_COLOUR, self.documentsPanel.GetBackgroundColour()
        )
        artProvider.SetColour(
            wx.aui.AUI_DOCKART_INACTIVE_CAPTION_COLOUR,
            self.documentsPanel.GetBackgroundColour(),
        )
        artProvider.SetMetric(wx.aui.AUI_DOCKART_SASH_SIZE, mwx.SASH_SIZE)
        artProvider.SetMetric(wx.aui.AUI_DOCKART_GRIPPER_SIZE, mwx.GRIPPER_SIZE)
        if mwx.SASH_COLOUR:
            self.SetOwnBackgroundColour(mwx.SASH_COLOUR)
            artProvider.SetColour(wx.aui.AUI_DOCKART_SASH_COLOUR, mwx.SASH_COLOUR)

        # set last layout
        self.onWindowLayout(layout=config.main["layout"])

    # ----

    # COMMON EVENTS

    def onQuit(self, evt):
        """Close all documents and quit application."""

        # close all documents
        if not self.onDocumentCloseAll():
            return

        # save panels' sizes (physical pixels, restored next launch)
        self.rememberPaneSizes()

        # save config
        config.saveConfig()

        # quit application
        evt.Skip()
        self.RemoveEventHandler(self._sashLimiter)
        self.AUIManager.UnInit()
        self.Destroy()

    # ----

    def onSize(self, evt):
        """Remember application frame size."""

        # get frame size
        config.main["appMaximized"] = int(self.IsMaximized())
        if not self.IsMaximized():
            size = self.GetSize()
            config.main["appWidth"] = size[0]
            config.main["appHeight"] = size[1]

        evt.Skip()

    # ----

    def onError(self, type, value, tb):
        """Catch exception and show error report."""

        # get exception
        exception = traceback.format_exception(type, value, tb)
        exception = "\n".join(exception)

        # show error message
        wx.Bell()
        dlg = dlgError(self, exception)
        dlg.ShowModal()
        dlg.Destroy()

    # ----

    # DOCUMENT

    def beginBatchDocumentLoad(self):
        """Defer the per-document GUI updates until the whole batch is loaded.

        Every onDocumentLoaded() redraws the spectrum canvas (which draws all
        visible spectra), selects the new document and re-feeds all open tool
        panels. Doing that once per document makes opening N spectra cost
        O(N^2) - each additional document is slower than the one before. While
        a batch is open the documents are only parsed and appended, and the
        display work is done once in endBatchDocumentLoad().

        Calls nest; each begin must be matched by an end.
        """

        self.batchDocumentLoad += 1
        if self.batchDocumentLoad == 1:
            self.batchDocumentLoaded = False
            self.batchDocumentSelect = False
            self.documentsPanel.Freeze()

    # ----

    def endBatchDocumentLoad(self):
        """Do the deferred GUI updates for a batch of loaded documents."""

        if not self.batchDocumentLoad:
            return

        self.batchDocumentLoad -= 1
        if self.batchDocumentLoad:
            return

        loaded = self.batchDocumentLoaded
        select = self.batchDocumentSelect
        self.batchDocumentLoaded = False
        self.batchDocumentSelect = False

        try:
            self.documentsPanel.Thaw()

            # nothing was loaded, the display is unchanged
            if not loaded:
                return

            # keep the gauge up while the spectra are drawn
            if self.batchGauge is not None:
                self.batchGauge.setLabel("Displaying spectra...")

            # select the last document (canvas is redrawn below)
            if select:
                self.documentsPanel.selectDocument(-1)

            # single redraw for the whole batch
            self.spectrumPanel.refresh(fullsize=True)

            # update the tool panels once
            self.updateDocumentsInPanels()
        finally:
            self.closeBatchGauge()

    # ----

    def showReadingGauge(self, label):
        """Show the progress gauge used while a document is being read.

        Within a batch the same gauge is reused for all the documents:
        creating and destroying a dialog per document costs far more than
        reading a typical spectrum file.
        """

        # reuse the batch gauge
        if self.batchDocumentLoad:
            if self.batchGauge is None:
                self.batchGauge = mwx.gaugePanel(self, label)
                self.batchGauge.show()
            else:
                self.batchGauge.setLabel(label)
            return self.batchGauge

        # own gauge for a single document
        gauge = mwx.gaugePanel(self, label)
        gauge.show()
        return gauge

    # ----

    def waitForParser(self, process, gauge):
        """Wait for a parser thread while animating the progress gauge.

        The gauge is pulsed at a fixed interval (50 ms), which is fine for a
        long parse but is pure overhead for a small file read in a few
        milliseconds - and it is paid once per document when a batch is
        opened. A short join first lets quick parses finish without a tick.
        """

        process.join(0.01)
        while process.is_alive():
            gauge.pulse()

    # ----

    def hideReadingGauge(self, gauge):
        """Close a gauge made by showReadingGauge, keeping the batch one."""

        if gauge is not None and gauge is not self.batchGauge:
            gauge.close()

    # ----

    def closeBatchGauge(self):
        """Close the shared batch gauge.

        Called at the end of a batch and before any dialog, so that the modal
        gauge never sits on top of a message box or the scan picker. The next
        showReadingGauge() call makes a new one.
        """

        if self.batchGauge is not None:
            gauge = self.batchGauge
            self.batchGauge = None
            gauge.close()

    # ----

    def makeReadingLabel(self, progress=None, scan=None):
        """Make the progress gauge label for a document being read."""

        # which file of a multi-file batch
        if progress:
            return "Reading document %d of %d..." % progress

        # which scan of a multiscan file
        if scan:
            return "Reading scan %d of %d..." % scan

        return "Reading data..."

    # ----

    def updateDocumentsInPanels(self):
        """Tell the open tool panels that the document list has changed."""

        # update compare panel
        if self.comparePeaklistsPanel:
            self.comparePeaklistsPanel.setData(self.documents)
        if self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel.setData(self.documents)

        # update processing panel
        if self.processingPanel:
            self.processingPanel.updateAvailableDocuments()

        # update mass defect plot panel
        if self.massDefectPlotPanel:
            self.massDefectPlotPanel.updateDocuments()

    # ----

    def onDocumentLoaded(self, select=True):
        """Update GUI after document loaded."""

        # clear visibility history
        self.documentsSoloCurrent = None
        self.documentsSoloPrevious = {}

        # append document (redrawing the canvas is deferred within a batch)
        self.spectrumPanel.appendLastSpectrum(refresh=not self.batchDocumentLoad)
        self.documentsPanel.appendLastDocument()

        # remember what the batch has to do once all documents are in
        if self.batchDocumentLoad:
            self.batchDocumentLoaded = True
            self.batchDocumentSelect = self.batchDocumentSelect or select
            return

        # select document
        if select:
            self.documentsPanel.selectDocument(-1)

        # update tool panels
        self.updateDocumentsInPanels()

    # ----

    def onTypingChanged(self, document):
        """After typing into a field of the document: typing typed back (or
        undone in its field) leaves nothing to undo, nor to save."""

        if document is None or not document.dropUnchangedStep():
            return
        if document in self.documents:
            self.documentsPanel.updateDocumentTitle(self.documents.index(document))
        self.updateAppTitle()
        self.updateControls()

    # ----

    def updateAppTitle(self, document=False):
        """Show the document (by default the current one) in the window title,
        with * while it has unsaved changes."""

        if document is False:
            document = (
                self.documents[self.currentDocument]
                if self.currentDocument is not None
                else None
            )
        if document is None:
            self.SetTitle("mMass")
        else:
            self.SetTitle("mMass - %s%s" % (document.title, " *" if document.dirty else ""))

    # ----

    def onDocumentSelected(self, docIndex):
        """Set current document."""

        # get document and application title
        docData = self.documents[docIndex] if docIndex is not None else None
        self.updateAppTitle(docData)

        # update panels
        if docIndex != self.currentDocument:

            # set current document
            self.currentDocument = docIndex
            self.currentSequence = None

            # update spectrum panel
            self.spectrumPanel.selectSpectrum(docIndex, refresh=False)

            # update peaklist panel
            self.peaklistPanel.setData(docData)

            # update chromatogram panel (LC-MS browsing)
            self.updateChromatogramPane(docData)

            # update processing panel
            if self.processingPanel:
                self.processingPanel.setData(docData)

            # update calibration panel
            if self.calibrationPanel:
                self.calibrationPanel.setData(docData)

            # update mass to formula panel
            if self.massToFormulaPanel:
                self.massToFormulaPanel.setData(docData)

            # update mass defect plot panel
            if self.massDefectPlotPanel:
                self.massDefectPlotPanel.setData(docData)

            # update mass filter panel
            if self.massFilterPanel:
                self.massFilterPanel.setData(docData)

            # update compounds panel
            if self.compoundsSearchPanel:
                self.compoundsSearchPanel.setData(docData)

            # update differences panel
            if self.peakDifferencesPanel:
                self.peakDifferencesPanel.setData(docData)

            # update spectrum generator panel
            if self.spectrumGeneratorPanel:
                self.spectrumGeneratorPanel.setData(docData)

            # update envelope fit panel
            if self.envelopeFitPanel:
                self.envelopeFitPanel.setData(docData)

            # update sequence panel
            if self.sequencePanel:
                self.sequencePanel.setData(None)

            # update mascot panel
            if self.mascotPanel:
                self.mascotPanel.setData(docData)

            # update profound panel
            if self.profoundPanel:
                self.profoundPanel.setData(docData)

            # update prospector panel
            if self.prospectorPanel:
                self.prospectorPanel.setData(docData)

            # update document info panel
            if self.documentInfoPanel:
                self.documentInfoPanel.setData(docData)

            # update menubar and toolbar
            self.updateControls()

        # keyboard shortcuts work right away (after the events of the opening
        # have settled, e.g. a file dialog closing)
        if docData is not None:
            wx.CallAfter(self._focusCanvasIfUnfocused)

    # ----

    def onIdleFocus(self, evt):
        """Give the canvas the focus when nothing in the window has it."""

        evt.Skip()
        if self.IsActive():
            self._focusCanvasIfUnfocused()

    # ----

    def warnUnreadableLibraries(self):
        """Tell the user which library files could not be read."""

        if not libs.unreadable:
            return
        files = "\n".join(sorted(libs.unreadable))
        dlg = mwx.dlgMessage(
            self,
            title="Some libraries could not be read.",
            message=(
                "These files were left as they are, and the default libraries "
                "are used instead:\n\n%s\n\nSaving changes to one of these "
                "libraries keeps a copy of the unreadable file beside it." % files
            ),
        )
        dlg.ShowModal()
        dlg.Destroy()

    # ----

    def _focusCanvasIfUnfocused(self):
        """Give the spectrum canvas the keyboard focus when nothing in the
        window has it.

        After a document is opened nothing does, and a key reaches no window
        then -- so Ctrl+Shift+A (Convert All to Envelopes, which has no menu
        item) did nothing until the user first clicked somewhere. A control the user is in keeps the focus,
        in a tool window too (the Mass Calculator opens a document and stays).
        """

        if not self or wx.Window.FindFocus() is not None:
            return
        self.spectrumPanel.spectrumCanvas.SetFocus()

    # ----

    def updateAveragineInfo(self):
        """Refresh the averagine model shown in the peaklist bottom bar."""

        self.peaklistPanel.updateAveragineInfo()

    # ----

    def onDocumentChanged(self, items=(), edited=True):
        """Document content has changed.

        edited is False when an undo or redo changed it: the document is then
        as clean or as dirty as its undo history says.
        """

        # check selection
        if self.currentDocument is None:
            return

        # callers often pass one name as ("spectrum"), which is a string; "in"
        # would then match substrings ("sequence" in "sequences")
        if isinstance(items, str):
            items = (items,)

        # update spectrum panel
        if "spectrum" in items:
            self.spectrumPanel.updateSpectrum(self.currentDocument)

        # update peaklist panel
        if "spectrum" in items:
            self.peaklistPanel.updatePeakList()

        # update title-dependent panels
        if "doctitle" in items:
            self.spectrumPanel.updateSpectrumProperties(self.currentDocument)

            # update processing panel
            if self.processingPanel:
                self.processingPanel.updateAvailableDocuments()

        # update documents panel
        if "notations" in items:
            self.documentsPanel.updateAnnotations(self.currentDocument)
            for seqIndex in range(len(self.documents[self.currentDocument].sequences)):
                self.documentsPanel.updateSequenceMatches(
                    self.currentDocument, seqIndex
                )
        if "annotations" in items:
            self.documentsPanel.updateAnnotations(self.currentDocument, expand=True)
        if "sequences" in items:
            self.documentsPanel.updateSequences(self.currentDocument)
        if "seqtitle" in items:
            self.documentsPanel.updateSequenceTitle(
                self.currentDocument, self.currentSequence
            )
        if "matches" in items:
            self.documentsPanel.updateSequenceMatches(
                self.currentDocument, self.currentSequence, expand=True
            )

        # update notation marks
        if (
            "notations" in items
            or "annotations" in items
            or "sequences" in items
            or "matches" in items
        ):
            self.updateNotationMarks()

        # update difference rulers
        if "rulers" in items and "spectrum" not in items:
            self.spectrumPanel.updateSpectrumProperties(
                self.currentDocument, keepScale=True
            )
        if "rulers" in items or "notations" in items:
            self.documentsPanel.updateRulers(self.currentDocument)

        # update data-dependent panels
        if "spectrum" in items:

            docData = self.documents[self.currentDocument]

            # update document info panel
            if self.documentInfoPanel:
                self.documentInfoPanel.setData(docData)

            # update mascot panel
            if self.mascotPanel:
                self.mascotPanel.setData(docData)

            # update profound panel
            if self.profoundPanel:
                self.profoundPanel.setData(docData)

            # update prospector panel
            if self.prospectorPanel:
                self.prospectorPanel.setData(docData)

            # update differences panel
            if self.peakDifferencesPanel:
                self.peakDifferencesPanel.setData(docData)

            # update spectrum generator panel
            if self.spectrumGeneratorPanel:
                self.spectrumGeneratorPanel.setData(docData)

            # update envelope fit panel
            if self.envelopeFitPanel:
                self.envelopeFitPanel.setData(docData)

            # update mass defect plot panel
            if self.massDefectPlotPanel:
                self.massDefectPlotPanel.setData(docData)

            # update sequence panel
            if self.sequencePanel:
                self.sequencePanel.clearMatches()

            # update compounds panel
            if self.compoundsSearchPanel:
                self.compoundsSearchPanel.clearMatches()

            # update mass filter panel
            if self.massFilterPanel:
                self.massFilterPanel.clearMatches()

        # update compare peaklists tool
        if (
            "spectrum" in items
            or "notations" in items
            or "annotations" in items
            or "sequences" in items
            or "matches" in items
        ):
            if self.comparePeaklistsPanel:
                self.comparePeaklistsPanel.setData(self.documents)
            if self.spectrumSimilarityPanel:
                self.spectrumSimilarityPanel.setData(self.documents)

        # an edited sequence must not come back by undoing an older step
        document = self.documents[self.currentDocument]
        if "sequence" in items:
            document.forgetSteps(("sequences", "notations"))

        # set document status
        if edited:
            document.dirty = True
        self.documentsPanel.updateDocumentTitle(self.currentDocument)
        self.updateAppTitle()

        # update controls
        self.updateControls()

    # ----

    def onDocumentChangedMulti(self, indexes=None, items=()):
        """Multiple documents content has changed (not all changes are covered!!!)."""

        # check selection
        if not indexes:
            return

        # drop anything out of range (a document may have been closed between
        # the change and this deferred call)
        indexes = [i for i in indexes if 0 <= i < len(self.documents)]
        if not indexes:
            return
        if isinstance(items, str):
            items = (items,)

        # set documents dirty
        for docIndex in indexes:
            self.documents[docIndex].dirty = True
            self.documentsPanel.updateDocumentTitle(docIndex)

        # update spectrum panel
        if "spectrum" in items:
            for docIndex in indexes:
                self.spectrumPanel.updateSpectrum(docIndex, refresh=False)

        # update documents panel
        if "notations" in items or "annotations" in items:
            for docIndex in indexes:
                self.documentsPanel.updateAnnotations(docIndex)
        if "notations" in items or "rulers" in items:
            for docIndex in indexes:
                self.documentsPanel.updateRulers(docIndex)
        if "notations" in items or "matches" in items:
            for docIndex in indexes:
                for seqIndex in range(len(self.documents[docIndex].sequences)):
                    self.documentsPanel.updateSequenceMatches(docIndex, seqIndex)

        # update compare peaklists panel
        if self.comparePeaklistsPanel:
            self.comparePeaklistsPanel.setData(self.documents)
        if self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel.setData(self.documents)

        # update current document
        if self.currentDocument in indexes:

            docData = self.documents[self.currentDocument]

            # update peaklist panel
            self.peaklistPanel.updatePeakList()

            # update document info panel
            if self.documentInfoPanel:
                self.documentInfoPanel.setData(docData)

            # update mascot panel
            if self.mascotPanel:
                self.mascotPanel.setData(docData)

            # update profound panel
            if self.profoundPanel:
                self.profoundPanel.setData(docData)

            # update prospector panel
            if self.prospectorPanel:
                self.prospectorPanel.setData(docData)

            # update differences panel
            if self.peakDifferencesPanel:
                self.peakDifferencesPanel.setData(docData)

            # update spectrum generator panel
            if self.spectrumGeneratorPanel:
                self.spectrumGeneratorPanel.setData(docData)

            # update envelope fit panel
            if self.envelopeFitPanel:
                self.envelopeFitPanel.setData(docData)

            # update mass defect plot panel
            if self.massDefectPlotPanel:
                self.massDefectPlotPanel.setData(docData)

            # update sequence panel
            if self.sequencePanel:
                self.sequencePanel.clearMatches()

            # update compounds panel
            if self.compoundsSearchPanel:
                self.compoundsSearchPanel.clearMatches()

            # update mass filter panel
            if self.massFilterPanel:
                self.massFilterPanel.clearMatches()

            # update notation marks
            self.updateNotationMarks(refresh=False)

            # update app title
            self.updateAppTitle()

            # update controls
            self.updateControls()

        # update spectrum
        self.spectrumPanel.refresh()

    # ----

    def onDocumentNew(self, evt=None, document=None, select=True):
        """Create blank document."""

        # make document
        if document is None:
            document = doc.document()
            document.title = "Blank Document"

        # set colour
        document.colour = self.getFreeColour()

        # append document
        self.documents.append(document)

        # update gui
        self.onDocumentLoaded(select)

    # ----

    def onDocumentDuplicate(self, evt=None):
        """Duplicate selected document."""

        # check document
        if self.currentDocument is None:
            wx.Bell()
            return False

        # get selected document
        docData = copy.deepcopy(self.documents[self.currentDocument])

        # update document
        docData.format = "mSD"
        docData.path = ""
        docData.dirty = True

        # append new document
        self.onDocumentNew(document=docData)

    # ----

    def onDocumentOpen(self, evt=None, path=None):
        """Open document."""

        # open dialog if no path specified
        paths = [path]
        if not path:
            lastDir = ""
            if os.path.exists(config.main["lastDir"]):
                lastDir = config.main["lastDir"]
            # a session opens like a document (see openPaths)
            wildcard = (
                "All supported formats|fid;*.msd;*.mzData;*.mzdata*;*.mzXML;*.mzxml;"
                "*.mzML;*.mzml;*.xml;*.XML;*.mgf;*.MGF;*.txt;*.xy;*.asc;*.csv;*.tsv;"
                "*.mzML.gz;*.mzXML.gz;*.mzData.gz;*.mgf.gz;*.xml.gz;"
                "*.fasta;*.fa;*.fsa;*.faa;*"
                + session.SESSION_EXTENSION
                + "|"
                + session.SESSION_WILDCARD
                + "|All files|*.*"
            )
            dlg = wx.FileDialog(
                self,
                "Open Document",
                lastDir,
                "",
                wildcard=wildcard,
                style=wx.FD_OPEN | wx.FD_MULTIPLE | wx.FD_FILE_MUST_EXIST,
            )
            if dlg.ShowModal() == wx.ID_OK:
                paths = list(dlg.GetPaths())
                dlg.Destroy()
            else:
                dlg.Destroy()
                return

        # import documents (a session among them opens as one)
        self.openPaths(paths)

    # ----

    def onDocumentOpenBruker(self, evt=None):
        """Open a Bruker flex-series dataset directory."""

        # a flex dataset is a directory tree (<dataset>/<spot>/<run>/1SRef/fid)
        # rather than a single file, so it needs a directory picker - the file
        # dialog can still be used to open one fid directly. The picker takes
        # one folder at a time, but the folder may be one holding several
        # datasets: every acquisition below it is offered in the scan picker.
        lastDir = ""
        if os.path.exists(config.main["lastDir"]):
            lastDir = config.main["lastDir"]
        dlg = wx.DirDialog(
            self,
            "Open Folder (a Bruker dataset, or a folder of datasets)",
            lastDir,
            style=wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST,
        )
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return

        path = dlg.GetPath()
        dlg.Destroy()

        # tell the user which folder to pick instead of failing with the
        # generic "format is probably unsupported" message
        if not mspy.findFIDs(path):
            wx.Bell()
            errDlg = mwx.dlgMessage(
                self,
                title="Unable to open the document.",
                message="No supported data was found in the selected folder.\nSelect a Bruker dataset folder containing fid files.",
            )
            errDlg.ShowModal()
            errDlg.Destroy()
            return

        self.tmpDocumentQueue.append(path)
        self.importDocumentQueue()

    # ----

    def onDocumentDropped(self, evt=None, paths=None):
        """Open dropped documents."""

        # get paths
        if evt is not None:
            paths = evt.GetFiles()

        # open documents
        if paths:
            wx.CallAfter(self.openPaths, list(paths))

    # ----

    def openPaths(self, paths):
        """Open documents, and a session among them, e.g. dropped together.

        A session replaces the open documents, so it is opened first and the
        other documents are added to it. It is never opened from within the
        document queue, whose batch it would otherwise restore itself into.
        """

        sessions = []
        documents = []
        for path in paths:
            if os.path.splitext(path)[1].lower() == session.SESSION_EXTENSION:
                sessions.append(path)
            else:
                documents.append(path)

        # only one session can be open
        if sessions:
            if self.processingDocumentQueue or len(sessions) > 1:
                wx.Bell()
            if not self.processingDocumentQueue:
                self.onSessionOpen(path=sessions[0])

        if documents:
            self.tmpDocumentQueue += documents
            self.importDocumentQueue()

    # ----

    def onDocumentRecent(self, evt):
        """Open recent document."""

        # get index
        indexes = {
            ID_documentRecent0: 0,
            ID_documentRecent1: 1,
            ID_documentRecent2: 2,
            ID_documentRecent3: 3,
            ID_documentRecent4: 4,
            ID_documentRecent5: 5,
            ID_documentRecent6: 6,
            ID_documentRecent7: 7,
            ID_documentRecent8: 8,
            ID_documentRecent9: 9,
        }

        # open file
        self.onDocumentOpen(path=config.recent[indexes[evt.GetId()]])

    # ----

    def onDocumentClearRecent(self, evt):
        """Clear recent items."""

        del config.recent[:]
        self.updateRecentFiles()

    # ----

    def onDocumentClose(
        self, evt=None, docIndex=None, review=True, selectPrevious=True
    ):
        """Close current document."""

        # Ctrl+W (Cmd+W) in a tool window closes that window, not the document
        # behind it
        tool = shortcuts.toolWindowOf(self, evt)
        if tool is not None:
            tool.Close()
            return False

        # check document
        if docIndex is None:
            docIndex = self.currentDocument
        if docIndex is None:
            wx.Bell()
            return False

        # save unsaved document
        if review and self.documents[docIndex].dirty:

            # ensure selected
            if docIndex != self.currentDocument:
                if not self.documents[docIndex].visible:
                    self.onDocumentEnable(docIndex)
                self.documentsPanel.selectDocument(docIndex)

            # ask to save
            title = (
                'Do you want to save the changes you made in\nthe document "%s"?'
                % self.documents[docIndex].title
            )
            message = "Your changes will be lost if you don't save them."
            buttons = [
                (ID_dlgDontSave, "Don't Save", 120, False, 40),
                (ID_dlgCancel, "Cancel", 80, False, 15),
                (ID_dlgSave, "Save", 80, True, 0),
            ]
            dlg = mwx.dlgMessage(self, title, message, buttons)
            ID = dlg.ShowModal()
            if ID == ID_dlgDontSave:
                pass
            elif ID == ID_dlgSave:
                if not self.onDocumentSave():
                    return False
            else:
                return False

        # unblock colour
        colour = self.documents[docIndex].colour
        if colour in self.usedColours:
            del self.usedColours[self.usedColours.index(colour)]

        # clear visibility history
        self.documentsSoloCurrent = None
        self.documentsSoloPrevious = {}

        # delete document
        self.documentsPanel.selectDocument(None)
        self.documentsPanel.deleteDocument(docIndex)
        self.spectrumPanel.deleteSpectrum(docIndex)
        # its undo history counts against the memory every document shares
        self.documents[docIndex].clearHistory(allScans=True)
        del self.documents[docIndex]

        # select previous visible document
        if selectPrevious:
            while docIndex > 0:
                docIndex -= 1
                if self.documents[docIndex].visible:
                    self.documentsPanel.selectDocument(docIndex)
                    break

        # update compare panel
        if self.comparePeaklistsPanel:
            try:
                self.comparePeaklistsPanel.setData(self.documents)
            except RuntimeError:
                pass
        if self.spectrumSimilarityPanel:
            try:
                self.spectrumSimilarityPanel.setData(self.documents)
            except RuntimeError:
                pass

        # update processing panel
        if self.processingPanel:
            try:
                self.processingPanel.updateAvailableDocuments()
            except RuntimeError:
                pass

        # update mass defect plot panel
        if self.massDefectPlotPanel:
            try:
                self.massDefectPlotPanel.updateDocuments()
            except RuntimeError:
                pass

        # update menubar and toolbar
        self.updateControls()

        # unchanged or saved document
        return True

    # ----

    def onDocumentMoveUp(self, evt=None):
        """Move current document one position up."""

        if self.currentDocument is None:
            wx.Bell()
            return False

        return self.onDocumentMove(self.currentDocument, self.currentDocument - 1)

    # ----

    def onDocumentMoveDown(self, evt=None):
        """Move current document one position down."""

        if self.currentDocument is None:
            wx.Bell()
            return False

        return self.onDocumentMove(self.currentDocument, self.currentDocument + 1)

    # ----

    def onDocumentMove(self, fromIndex, toIndex):
        """Move document to a new position in the documents list."""

        # check indexes
        if fromIndex is None or toIndex is None:
            return False
        if not 0 <= fromIndex < len(self.documents):
            return False
        if not 0 <= toIndex < len(self.documents) or toIndex == fromIndex:
            return False

        # reorder documents
        docData = self.documents.pop(fromIndex)
        self.documents.insert(toIndex, docData)

        # clear visibility history (it is stored by document index)
        self.documentsSoloCurrent = None
        self.documentsSoloPrevious = {}

        # update spectrum and documents panels (the current document keeps its
        # selection, it just moves with the document itself)
        self.spectrumPanel.moveSpectrum(fromIndex, toIndex)
        self.documentsPanel.moveDocument(toIndex)
        if self.currentDocument is not None:
            self.currentDocument = mwx.shiftIndex(
                self.currentDocument, fromIndex, toIndex
            )

        # update compare panel
        if self.comparePeaklistsPanel:
            self.comparePeaklistsPanel.setData(self.documents)
        if self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel.setData(self.documents)

        # update processing panel
        if self.processingPanel:
            self.processingPanel.updateAvailableDocuments()

        # update mass defect plot panel
        if self.massDefectPlotPanel:
            self.massDefectPlotPanel.updateDocuments()

        # update menubar and toolbar
        self.updateControls()

        return True

    # ----

    def onDocumentCloseAll(self, evt=None):
        """Close all documents."""

        # not from a tool window (Shift+Ctrl+W there, Cmd on macOS)
        if shortcuts.toolWindowOf(self, evt) is not None:
            wx.Bell()
            return False

        # close panels
        if self.processingPanel:
            self.processingPanel.Close()
        if self.calibrationPanel:
            self.calibrationPanel.Close()
        if self.periodicTablePanel:
            self.periodicTablePanel.Close()
        if self.massCalculatorPanel:
            self.massCalculatorPanel.Close()
        if self.massToFormulaPanel:
            self.massToFormulaPanel.Close()
        if self.massDefectPlotPanel:
            self.massDefectPlotPanel.Close()
        if self.massFilterPanel:
            self.massFilterPanel.Close()
        if self.compoundsSearchPanel:
            self.compoundsSearchPanel.Close()
        if self.peakDifferencesPanel:
            self.peakDifferencesPanel.Close()
        if self.comparePeaklistsPanel:
            self.comparePeaklistsPanel.Close()
        if self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel.Close()
        if self.spectrumGeneratorPanel:
            self.spectrumGeneratorPanel.Close()
        if self.envelopeFitPanel:
            self.envelopeFitPanel.Close()
        if self.sequencePanel:
            self.sequencePanel.Close()
        if self.mascotPanel:
            self.mascotPanel.Close()
        if self.profoundPanel:
            self.profoundPanel.Close()
        if self.prospectorPanel:
            self.prospectorPanel.Close()
        if self.documentInfoPanel:
            self.documentInfoPanel.Close()
        if self.documentExportPanel:
            self.documentExportPanel.Close()

        # get number of unsaved documents
        count = 0
        for document in self.documents:
            if document.dirty:
                count += 1

        # save unsaved documents
        review = True
        if count > 1:
            title = (
                "You have %d mMass documents with unsaved changes. Do you\nwant to review these changes before quitting?"
                % count
            )
            message = (
                "If you don't review your documents, all your changes will be lost."
            )
            buttons = [
                (ID_dlgDiscard, "Discard Changes", 150, False, 40),
                (ID_dlgCancel, "Cancel", 80, False, 15),
                (ID_dlgReview, "Review Changes...", 160, True, 0),
            ]
            dlg = mwx.dlgMessage(self, title, message, buttons)
            ID = dlg.ShowModal()
            if ID == ID_dlgDiscard:
                review = False
            elif ID == ID_dlgReview:
                review = True
            else:
                return False

        # close documents
        while self.documents:
            docIndex = len(self.documents) - 1
            if not self.onDocumentClose(
                docIndex=docIndex, review=review, selectPrevious=False
            ):
                return False

        return True

    # ----

    def onDocumentSave(self, evt=None, docIndex=None, recent=True):
        """Save current document.

        Returns True when saved, False when it could not be saved and None when
        the user cancelled the file dialog (falsy as well, so a caller that only
        asks whether it was saved needn't tell the two apart). recent=False
        keeps the document out of Open Recent (saved as part of a session).
        """

        # check document
        if docIndex is None:
            docIndex = self.currentDocument
        if docIndex is None:
            wx.Bell()
            return False

        # get document
        document = self.documents[docIndex]
        path = document.path

        # check doctype and ask to save
        if (
            not path
            or document.format != "mSD"
            or (evt and evt.GetId() == ID_documentSaveAs)
        ):

            # ask for name (default to the document's own folder, not a
            # globally shared last-used directory), showing which document
            # it is for
            fileName = document.title + ".msd"
            saveDir = mwx.saveDialogDir(document.path, config.main["lastDir"])
            restore = self.showDocumentWhileAsking(docIndex)
            try:
                dlg = wx.FileDialog(
                    self,
                    "Save",
                    saveDir,
                    fileName,
                    "mMass Spectrum Document|*.msd",
                    wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
                )
                if dlg.ShowModal() == wx.ID_OK:
                    path = dlg.GetPath()
                    config.main["lastDir"] = os.path.split(path)[0]
                    dlg.Destroy()
                else:
                    dlg.Destroy()
                    return None
            finally:
                restore()

            # files handed over by another launch are opened while the dialog
            # waits, and a session among them replaces the documents
            docIndex = self.indexOfDocument(document)
            if docIndex is None:
                return False

        # init processing gauge
        gauge = mwx.gaugePanel(self, "Formatting data...")
        gauge.show()

        # get document XML
        process = threading.Thread(
            target=self.runDocumentSave, kwargs={"docIndex": docIndex}
        )
        process.start()
        while process.is_alive():
            gauge.pulse()

        # save file
        failed = False
        if self.currentDocumentXML:
            gauge.setLabel("Saving data...")
            try:
                with open(path, "wb") as f:
                    f.write(self.currentDocumentXML.encode("utf-8"))
            except IOError:
                failed = True
        else:
            failed = True

        # close processing gauge
        gauge.close()

        # the gauge lets other events through as well
        docIndex = self.indexOfDocument(document)
        if docIndex is None:
            return False

        # processing failed
        if failed:
            wx.Bell()

            # show error message, showing which document it is about
            restore = self.showDocumentWhileAsking(docIndex)
            try:
                dlg = mwx.dlgMessage(
                    self,
                    title="Unable to save the document.",
                    message="Please ensure that you have sufficient permissions\nto write into the document folder.",
                )
                dlg.ShowModal()
                dlg.Destroy()
            finally:
                restore()
            return False

        # update document meta
        document.format = "mSD"
        document.path = path
        document.dirty = False

        # update document title
        self.documentsPanel.updateDocumentTitle(docIndex)

        # update app title
        if docIndex == self.currentDocument:
            title = "mMass - %s" % (self.documents[docIndex].title)
            self.SetTitle(title)
            self.updateControls()

        # update recent files
        if recent:
            self.updateRecentFiles(path)

        # document saved
        return True

    # ----

    def indexOfDocument(self, document):
        """Index of an open document, or None once it has been closed."""

        for docIndex, item in enumerate(self.documents):
            if item is document:
                return docIndex
        return None

    # ----

    def showDocumentWhileAsking(self, docIndex):
        """Show and select a document while a dialog asks about it.

        Returns a function that puts back the visibility, selection and solo
        state from before. Save All asks about one document after another;
        leaving each one shown made every following redraw slower.

        Documents opened or closed while the dialog waits (another launch
        hands its files over through the event loop) set their own selection
        and clear the solo state; then only the shown document is hidden again.
        """

        if docIndex == self.currentDocument:
            return lambda: None

        documents = list(self.documents)
        document = documents[docIndex]
        previous = self.currentDocument
        wasVisible = document.visible
        solo = (self.documentsSoloCurrent, dict(self.documentsSoloPrevious))

        if not wasVisible:
            self.onDocumentEnable(docIndex)
        self.documentsPanel.selectDocument(docIndex)

        def unchanged():
            return len(self.documents) == len(documents) and all(
                a is b for a, b in zip(self.documents, documents, strict=True)
            )

        def restore():
            if unchanged():
                self.documentsPanel.selectDocument(previous)

            index = self.indexOfDocument(document)
            if not wasVisible and index is not None and document.visible:
                self.onDocumentEnable(index)

            # asked again: hiding it refreshes panels that let events through
            # (Compare Peak Lists yields), so a document may have opened since
            if unchanged():
                self.documentsSoloCurrent, self.documentsSoloPrevious = solo

        return restore

    # ----

    def onDocumentSaveAll(self, evt=None):
        """Save all documents.

        Cancelling the file dialog for one document cancels the rest too; a
        document that fails to save (the error is shown) doesn't stop the others.
        """

        # save documents (those still open: files handed over by another
        # launch can open or close some while a dialog waits)
        for document in list(self.documents):
            docIndex = self.indexOfDocument(document)
            if docIndex is None or not document.dirty:
                continue
            if self.onDocumentSave(docIndex=docIndex) is None:
                return

    # ----

    def onSessionSave(self, evt=None, path=None):
        """Save current session - the open documents and the current view."""

        # check documents
        if not self.documents:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="There is no session to save.",
                message="A session stores the documents you have open,\nbut no document is currently open.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return False

        # A session references documents by path only, so everything must be on
        # disk before it is written. Saving an unsaved document may ask for a
        # location; cancelling that cancels the whole session save.
        for docIndex, document in enumerate(self.documents):
            if document.dirty and not self.onDocumentSave(
                docIndex=docIndex, recent=False
            ):
                return False

        # collect documents that can be referenced
        entries = []
        currentEntry = None
        unsaved = []
        for docIndex, document in enumerate(self.documents):

            # never saved (e.g. an untouched blank document) - nothing to point at
            if not document.path:
                unsaved.append(document)
                continue

            if docIndex == self.currentDocument:
                currentEntry = len(entries)

            entry = {
                "path": os.path.abspath(document.path),
                "title": document.title,
                "visible": bool(document.visible),
                "flipped": bool(document.flipped),
                "offset": list(document.offset),
                "colour": list(document.colour)[:3],
                "style": int(document.style),
            }

            # remember which scan of a browsable run is shown (a combined
            # spectrum is volatile: the scan it replaced stands in for it)
            if document.islcms() and document.lastScanID() is not None:
                entry["scan"] = str(document.lastScanID())

            # a text file opened as a peak list reopens as one
            if document.format == "XY" and not document.spectrum.hasprofile():
                entry["data"] = "peaklist"

            entries.append(entry)

        # nothing left to store
        if not entries:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="There is no session to save.",
                message="None of the open documents has been saved to a file,\nso the session cannot reference them.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return False

        # warn about documents that will be left out
        if unsaved:
            title = "%d open document%s not been saved to a file." % (
                len(unsaved),
                ("s have", " has")[len(unsaved) == 1],
            )
            buttons = [
                (ID_dlgCancel, "Cancel", 80, False, 15),
                (wx.ID_OK, "Continue", 100, True, 0),
            ]
            dlg = mwx.dlgMessage(
                self,
                title=title,
                message="Such documents cannot be part of a session\nand will not be reopened with it.",
                buttons=buttons,
            )
            ID = dlg.ShowModal()
            dlg.Destroy()
            if ID != wx.ID_OK:
                return False

        # ask for the session file
        if not path:
            # default next to the documents, not to one shared last-used folder
            saveDir = mwx.saveDialogDir(entries[0]["path"], config.main["lastDir"])
            dlg = wx.FileDialog(
                self,
                "Save Session",
                saveDir,
                "session" + session.SESSION_EXTENSION,
                session.SESSION_WILDCARD,
                wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
            )
            if dlg.ShowModal() == wx.ID_OK:
                path = dlg.GetPath()
                dlg.Destroy()
            else:
                dlg.Destroy()
                return False

            # some platforms don't append the extension from the wildcard
            if not path.lower().endswith(session.SESSION_EXTENSION):
                path += session.SESSION_EXTENSION

            config.main["lastSessionDir"] = os.path.split(path)[0]

        # save session
        data = session.makeSession(
            documents=entries,
            currentDocument=currentEntry,
            xRange=self.spectrumPanel.getCurrentRange(),
            yRange=self.spectrumPanel.getCurrentYRange(),
        )

        try:
            session.saveSession(path, data)
        except (IOError, OSError):
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to save the session.",
                message="Please ensure that you have sufficient permissions\nto write into the selected folder.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return False

        # reopen it from Open Recent
        self.updateRecentFiles(path)

        return True

    # ----

    def onSessionOpen(self, evt=None, path=None):
        """Open a saved session - reopen its documents and restore the view."""

        # ask for the session file
        if not path:
            # sessions have their own last-used folder: opening one reads
            # spectra from elsewhere, which moves the documents' folder
            lastDir = ""
            if os.path.exists(config.main["lastSessionDir"]):
                lastDir = config.main["lastSessionDir"]
            elif os.path.exists(config.main["lastDir"]):
                lastDir = config.main["lastDir"]
            wildcard = session.SESSION_WILDCARD + "|All files|*.*"
            dlg = wx.FileDialog(
                self,
                "Open Session",
                lastDir,
                "",
                wildcard=wildcard,
                style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
            )
            if dlg.ShowModal() == wx.ID_OK:
                path = dlg.GetPath()
                dlg.Destroy()
            else:
                dlg.Destroy()
                return False

        # parse session
        try:
            data = session.parseSession(path)
        except (ValueError, IOError, OSError):
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to open the session.",
                message="File structure can't be recognized as an mMass session\nor the file is not readable.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return False

        if not data["documents"]:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="The session is empty.",
                message="This session does not reference any document.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return False

        # tag entries so the stored current document survives missing files
        for x, entry in enumerate(data["documents"]):
            entry["sessionIndex"] = x

        # locate the documents (they may have been moved next to the session)
        found, missing = session.resolveSession(data, os.path.split(path)[0])

        # close current documents, reviewing unsaved changes
        if self.documents and not self.onDocumentCloseAll():
            return False

        config.main["lastSessionDir"] = os.path.split(path)[0]

        # open documents, keeping track of which session entry each one came
        # from; a session usually holds several documents, so they are read as
        # one batch - the spectra are all parsed first and the display work
        # (selection, canvas redraw, tool panels) is done once at the end
        restored = []
        total = len(found)
        batch = total > 1
        if batch:
            self.beginBatchDocumentLoad()

        try:
            for index, entry in enumerate(found):
                before = len(self.documents)
                progress = (index + 1, total) if batch else None
                self.importDocument(
                    path=entry["path"],
                    progress=progress,
                    recent=False,
                    textData=entry.get("data") or "profile",
                )
                for docIndex in range(before, len(self.documents)):
                    restored.append((docIndex, entry))

            # restore how each document is displayed - still within the batch,
            # so its single redraw already shows the stored colours, visibility
            # and offsets instead of drawing the defaults first
            for docIndex, entry in restored:
                self.applySessionDocumentState(docIndex, entry)
        finally:
            if batch:
                self.endBatchDocumentLoad()

        # documents that failed to load are as good as missing to the user
        loaded = set(entry["sessionIndex"] for _, entry in restored)
        missing += [e for e in found if e["sessionIndex"] not in loaded]

        # outside a batch nothing has redrawn the restored display state yet
        if restored and not batch:
            self.spectrumPanel.refresh()

        # restore the shown scan of each browsable run
        for docIndex, entry in restored:
            self.applySessionScan(docIndex, entry)

        # restore the selected document
        current = data["currentDocument"]
        if current is not None:
            for docIndex, entry in restored:
                if entry["sessionIndex"] == current:
                    self.documentsPanel.selectDocument(docIndex)
                    break

        # restore the view
        if restored:
            self.spectrumPanel.setCanvasRange(
                xAxis=data["xRange"], yAxis=data["yRange"]
            )

        self.updateControls()

        # reopen it from Open Recent (only the session: its documents are
        # left out unless opened on their own)
        if restored:
            self.updateRecentFiles(path)

        # report whatever could not be opened, but keep the rest of the session
        if missing:
            wx.Bell()
            dlg = dlgMissingDocuments(self, missing, restored=len(restored))
            dlg.ShowModal()
            dlg.Destroy()

        return bool(restored)

    # ----

    def applySessionDocumentState(self, docIndex, entry):
        """Apply the display state stored in a session to a loaded document."""

        document = self.documents[docIndex]

        document.visible = bool(entry["visible"])
        document.flipped = bool(entry["flipped"])

        offset = entry["offset"]
        if offset and len(offset) == 2:
            document.offset = [float(offset[0]), float(offset[1])]

        if entry["colour"]:
            # the colour picked automatically on open is free again
            if document.colour in self.usedColours:
                del self.usedColours[self.usedColours.index(document.colour)]
            document.colour = list(entry["colour"])
            self.usedColours.append(document.colour)
            self.documentsPanel.updateDocumentColour(docIndex)

        if entry["style"] is not None:
            document.style = entry["style"]

        # update documents and spectrum panels
        self.documentsPanel.enableDocument(docIndex, document.visible)
        self.spectrumPanel.updateSpectrumProperties(docIndex, refresh=False)

    # ----

    def applySessionScan(self, docIndex, entry):
        """Show the scan a session stored for a browsable LC-MS document."""

        document = self.documents[docIndex]
        if not entry["scan"] or not document.islcms():
            return

        # scan IDs are numeric in every supported format, but the scanlist keys
        # come from the parser - match on whatever type it uses
        scanID = None
        for key in document.scanlist:
            if str(key) == entry["scan"]:
                scanID = key
                break
        if scanID is None or scanID == document.currentScanID:
            return

        # switching scans only works on the active document
        self.documentsPanel.selectDocument(docIndex)
        self.selectChromatogramScan(document, scanID)

    # ----

    def onDocumentPrintSpectrum(self, evt):
        """Print spectrum."""

        # get spectrum printout
        printout = self.spectrumPanel.getPrintout(
            config.main["printQuality"], "mMass Spectrum"
        )

        # set printer defaults
        printData = wx.PrintData()
        printData.SetOrientation(wx.LANDSCAPE)
        printData.SetQuality(wx.PRINT_QUALITY_MEDIUM)
        pageSetup = wx.PageSetupDialogData()
        pageSetup.SetPrintData(printData)
        dlgPrintData = wx.PrintDialogData(pageSetup.GetPrintData())
        dlgPrintData.SetMinPage(1)
        dlgPrintData.SetMaxPage(1)
        printer = wx.Printer(dlgPrintData)

        # print
        if printer.Print(self, printout):
            printData = wx.PrintData(printer.GetPrintDialogData().GetPrintData())
            pageSetup.SetPrintData(printData)

        # printing failed
        elif printer.GetLastError() == wx.PRINTER_ERROR:
            dlg = mwx.dlgMessage(
                self,
                title="Unable to print the spectrum.",
                message="Unknown error occured while printing.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return False

    # ----

    def onDocumentReport(self, evt):
        """Print report."""

        # check document
        if self.currentDocument is None:
            wx.Bell()
            return

        # make report
        try:

            # get tmp folder
            tmpDir = tempfile.gettempdir()
            imagePath = os.path.join(tmpDir, "mmass_spectrum.svg")
            reportFd, reportPath = tempfile.mkstemp(
                prefix="mmass_report_", suffix=".html", dir=tmpDir
            )
            os.close(reportFd)

            # Render the report image off-screen at explicit pixel dimensions so
            # desktop UI scaling does not affect the output. The spectrum is
            # exported as scalable vector graphics so it stays crisp at any zoom.
            canvas_width, canvas_height = self.spectrumPanel.spectrumCanvas.GetClientSize()
            canvas_width = max(1, int(round(canvas_width)))
            canvas_height = max(1, int(round(canvas_height)))
            aspect_ratio = float(canvas_height) / float(canvas_width)

            target_width = max(1600, min(3200, canvas_width * 2))
            target_height = max(1, int(round(target_width * aspect_ratio)))

            # reports are always light, whatever the app's theme
            self.getSpectrumSVG(imagePath, target_width, target_height, None, dark=False)

            # make report file
            reportHTML = self.documents[self.currentDocument].report(image=imagePath)
            with open(reportPath, "wb") as f:
                f.write(reportHTML.encode("utf-8"))

            # show report
            path = Path(reportPath).as_uri()
            wx.LaunchDefaultBrowser(path, flags=0)

        except IOError:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to create the report.",
                message="Unknown error occured while creating the report.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return

    # ----

    def onDocumentExport(self, evt=None):
        """Show export panel."""

        # destroy panel
        if self.documentExportPanel and evt:
            self.documentExportPanel.Close()
            return

        # show panel
        if not self.documentExportPanel:
            self.documentExportPanel = panelDocumentExport(self)
            self.documentExportPanel.Centre()
            self.documentExportPanel.Show(True)

        self.documentExportPanel.Raise()

    # ----

    def onDocumentInfo(self, evt=None):
        """Show document information panel."""

        # check document
        if not self.documentInfoPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.documentInfoPanel and evt:
            self.documentInfoPanel.Close()
            return

        # show panel
        if not self.documentInfoPanel:
            self.documentInfoPanel = panelDocumentInfo(self)
            self.documentInfoPanel.Centre()
            self.documentInfoPanel.Show(True)

        # set current document
        if self.currentDocument is not None:
            self.documentInfoPanel.setData(self.documents[self.currentDocument])
            self.documentInfoPanel.Raise()
        else:
            self.documentInfoPanel.setData(None)
            self.documentInfoPanel.Raise()

    # ----

    def onDocumentSelect(self, evt=None, docIndex=None):
        """Select document."""
        self.documentsPanel.selectDocument(docIndex)

    # ----

    def onDocumentEnable(self, docIndex):
        """Enable/disable selected document."""

        # clear visibility history
        self.documentsSoloCurrent = None
        self.documentsSoloPrevious = {}

        # set document visibility
        self.documents[docIndex].visible = not self.documents[docIndex].visible

        # update documents panel
        self.documentsPanel.enableDocument(docIndex, self.documents[docIndex].visible)

        # update spectrum panel
        self.spectrumPanel.updateSpectrumProperties(
            docIndex, refresh=(docIndex != self.currentDocument)
        )

        # unselect current document
        if docIndex == self.currentDocument:
            self.documentsPanel.selectDocument(None)

        # update compare panel
        if self.comparePeaklistsPanel:
            self.comparePeaklistsPanel.setData(self.documents)
        if self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel.setData(self.documents)

        # update mass defect plot panel
        if self.massDefectPlotPanel:
            self.massDefectPlotPanel.updateDocuments()

    # ----

    def onDocumentSolo(self, docIndex):
        """Disable all documents except one."""

        # remeber current visibility
        if self.documentsSoloCurrent is None:
            self.documentsSoloPrevious = {}
            for x, document in enumerate(self.documents):
                self.documentsSoloPrevious[x] = document.visible

        # new solo
        if docIndex != self.documentsSoloCurrent:

            # disable all documents
            for x, document in enumerate(self.documents):
                document.visible = False
                self.documentsPanel.enableDocument(x, False)
                self.spectrumPanel.updateSpectrumProperties(x, refresh=False)

            # enable the one
            self.documentsSoloCurrent = docIndex
            self.documents[docIndex].visible = True
            self.documentsPanel.enableDocument(docIndex, True)
            self.spectrumPanel.updateSpectrumProperties(docIndex, refresh=True)

            # select the one
            self.documentsPanel.selectDocument(docIndex)

        # revert to previous visibility
        else:

            # apply previous visibility
            for x, document in enumerate(self.documents):
                if x in self.documentsSoloPrevious:
                    document.visible = self.documentsSoloPrevious[x]
                    self.documentsPanel.enableDocument(x, document.visible)
                    self.spectrumPanel.updateSpectrumProperties(x, refresh=False)

            # refresh spectrum panel
            self.spectrumPanel.refresh()

            # select current document if visible
            if self.documents[docIndex].visible:
                self.documentsPanel.selectDocument(docIndex)
            else:
                self.documentsPanel.selectDocument(None)

            # clear visibility history
            self.documentsSoloCurrent = None
            self.documentsSoloPrevious = {}

        # update compare panel
        if self.comparePeaklistsPanel:
            self.comparePeaklistsPanel.setData(self.documents)
        if self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel.setData(self.documents)

    # ----

    def onDocumentFlip(self, evt):
        """Flip spectrum vertically."""

        # check document
        if self.currentDocument is None:
            wx.Bell()
            return

        # set document flipping
        self.documents[self.currentDocument].flipped = not self.documents[
            self.currentDocument
        ].flipped

        # update spectrum panel
        self.spectrumPanel.updateSpectrumProperties(self.currentDocument)

    # ----

    def onDocumentOffset(self, evt):
        """Offset spectrum."""

        # set offset for current document
        if evt.GetId() == ID_documentOffset and self.currentDocument is not None:
            if config.spectrum["normalize"]:
                wx.Bell()
                return
            dlg = dlgSpectrumOffset(self, self.documents[self.currentDocument].offset)
            if dlg.ShowModal() == wx.ID_OK:
                offset = dlg.getData()
                dlg.Destroy()
                self.documents[self.currentDocument].offset = offset
                self.spectrumPanel.updateSpectrumProperties(self.currentDocument)
            else:
                dlg.Destroy()

        # clear offset for current document
        elif evt.GetId() == ID_documentClearOffset and self.currentDocument is not None:
            self.documents[self.currentDocument].offset = [0, 0]
            self.spectrumPanel.updateSpectrumProperties(self.currentDocument)

        # clear offset for all documents
        elif evt.GetId() == ID_documentClearOffsets:
            for x, document in enumerate(self.documents):
                document.offset = [0, 0]
                self.spectrumPanel.updateSpectrumProperties(x, refresh=False)
            self.spectrumPanel.refresh()

        # no document
        else:
            wx.Bell()
            return

    # ----

    def onDocumentColour(self, evt):
        """Change document colour."""

        # check document
        if self.currentDocument is None:
            wx.Bell()
            return

        # get current colour
        oldColour = self.documents[self.currentDocument].colour
        currentColour = wx.ColourData()
        currentColour.SetColour(oldColour)

        # show dialog and get colour
        dlg = wx.ColourDialog(self, currentColour)
        dlg.GetColourData().SetChooseFull(True)
        if dlg.ShowModal() == wx.ID_OK:
            data = dlg.GetColourData()
            newColour = list(data.GetColour().Get())
            dlg.Destroy()
        else:
            return

        # update used colours
        if oldColour in self.usedColours:
            del self.usedColours[self.usedColours.index(oldColour)]
        self.usedColours.append(newColour)

        # set colour to document
        self.documents[self.currentDocument].colour = newColour

        # update documents panel
        self.documentsPanel.updateDocumentColour(self.currentDocument)

        # update spectrum panel
        self.spectrumPanel.updateSpectrumProperties(self.currentDocument)

        # update compare panel
        if self.comparePeaklistsPanel:
            self.comparePeaklistsPanel.setData(self.documents)
        if self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel.setData(self.documents)

        # update processing panel
        if self.processingPanel:
            self.processingPanel.updateAvailableDocuments()

        # update mass defect plot panel
        if self.massDefectPlotPanel:
            self.massDefectPlotPanel.updateDocuments()

    # ----

    def onDocumentStyle(self, evt):
        """Change document style."""

        # check document
        if self.currentDocument is None:
            wx.Bell()
            return

        # set document style
        if evt.GetId() == ID_documentStyleDot:
            self.documents[self.currentDocument].style = wx.DOT
        elif evt.GetId() == ID_documentStyleDash:
            self.documents[self.currentDocument].style = wx.SHORT_DASH
        elif evt.GetId() == ID_documentStyleDotDash:
            self.documents[self.currentDocument].style = wx.DOT_DASH
        else:
            self.documents[self.currentDocument].style = wx.SOLID

        # update spectrum panel
        self.spectrumPanel.updateSpectrumProperties(self.currentDocument)

    # ----

    def onDocumentNotationsDelete(self, evt=None):
        """Delete all annotations and sequence matches."""

        # check selection
        if self.currentDocument is None:
            return

        # backup annotations and matches
        self.documents[self.currentDocument].backup(("notations"), label="Delete All Notations")

        # delete annotations
        del self.documents[self.currentDocument].annotations[:]

        # delete sequence matches
        for seqIndex in range(len(self.documents[self.currentDocument].sequences)):
            del self.documents[self.currentDocument].sequences[seqIndex].matches[:]

        # update GUI
        self.onDocumentChanged(items=("notations"))

    # ----

    def onDocumentRulersDelete(self, evt=None):
        """Delete all difference rulers of the current document."""

        # check selection
        if self.currentDocument is None or not self.documents[self.currentDocument].rulers:
            wx.Bell()
            return

        # delete rulers
        self.documents[self.currentDocument].backup(("rulers",), label="Delete Difference Labels")
        del self.documents[self.currentDocument].rulers[:]

        # update GUI
        self.onDocumentChanged(items=("rulers",))

    # ----

    def onDocumentAnnotationsDelete(self, evt=None, annotIndex=None):
        """Delete annotations."""

        # check selection
        if self.currentDocument is None:
            return

        # delete annotations
        self.documents[self.currentDocument].backup(("annotations"), label="Delete Annotations")
        if annotIndex is not None:
            del self.documents[self.currentDocument].annotations[annotIndex]
        else:
            del self.documents[self.currentDocument].annotations[:]

        # update GUI
        self.onDocumentChanged(items=("annotations"))

    # ----

    def onDocumentAnnotationsCalibrateBy(self, evt=None):
        """Use annotations for calibration."""

        # check selection
        if self.currentDocument is None:
            return

        # get annotations
        annotations = []
        for annotation in self.documents[self.currentDocument].annotations:
            if annotation.theoretical is not None:
                annotations.append(
                    [annotation.label, annotation.theoretical, annotation.mz]
                )
        if not annotations:
            wx.Bell()
            return

        # show calibration panel
        self.onToolsCalibration(references=annotations)

    # ----

    # VIEW

    def onView(self, evt):
        """Update view parameters in the spectrum."""

        # get ID
        ID = evt.GetId()

        # set new params
        if ID == ID_viewLegend:
            values = (1, 0)
            config.spectrum["showLegend"] = values[bool(config.spectrum["showLegend"])]
            self.menubar.Check(ID_viewLegend, bool(config.spectrum["showLegend"]))

        elif ID == ID_viewGrid:
            values = (1, 0)
            config.spectrum["showGrid"] = values[bool(config.spectrum["showGrid"])]
            self.menubar.Check(ID_viewGrid, bool(config.spectrum["showGrid"]))

        elif ID == ID_viewMinorTicks:
            values = (1, 0)
            config.spectrum["showMinorTicks"] = values[
                bool(config.spectrum["showMinorTicks"])
            ]
            self.menubar.Check(
                ID_viewMinorTicks, bool(config.spectrum["showMinorTicks"])
            )

        elif ID == ID_viewDataPoints:
            values = (1, 0)
            config.spectrum["showDataPoints"] = values[
                bool(config.spectrum["showDataPoints"])
            ]
            self.menubar.Check(
                ID_viewDataPoints, bool(config.spectrum["showDataPoints"])
            )

        elif ID == ID_viewPosBars:
            values = (1, 0)
            config.spectrum["showPosBars"] = values[
                bool(config.spectrum["showPosBars"])
            ]
            self.menubar.Check(ID_viewPosBars, bool(config.spectrum["showPosBars"]))

        elif ID == ID_viewGel:
            values = (1, 0)
            config.spectrum["showGel"] = values[bool(config.spectrum["showGel"])]
            self.menubar.Check(ID_viewGel, bool(config.spectrum["showGel"]))

        elif ID == ID_viewGelLegend:
            values = (1, 0)
            config.spectrum["showGelLegend"] = values[
                bool(config.spectrum["showGelLegend"])
            ]
            self.menubar.Check(ID_viewGelLegend, bool(config.spectrum["showGelLegend"]))

        elif ID == ID_viewTracker:
            values = (1, 0)
            config.spectrum["showTracker"] = values[
                bool(config.spectrum["showTracker"])
            ]
            self.menubar.Check(ID_viewTracker, bool(config.spectrum["showTracker"]))

        elif ID == ID_viewLabels:
            values = (1, 0)
            title = ("Show Labels", "Hide Labels")
            config.spectrum["showLabels"] = values[bool(config.spectrum["showLabels"])]
            self.menubar.SetLabel(
                ID_viewLabels,
                title[bool(config.spectrum["showLabels"])] + HK_viewLabels,
            )

        elif ID == ID_viewTicks:
            values = (1, 0)
            title = ("Show Ticks", "Hide Ticks")
            config.spectrum["showTicks"] = values[bool(config.spectrum["showTicks"])]
            self.menubar.SetLabel(
                ID_viewTicks, title[bool(config.spectrum["showTicks"])] + HK_viewTicks
            )

        elif ID == ID_viewLabelCharge:
            values = (1, 0)
            config.spectrum["labelCharge"] = values[
                bool(config.spectrum["labelCharge"])
            ]
            self.menubar.Check(ID_viewLabelCharge, bool(config.spectrum["labelCharge"]))

        elif ID == ID_viewLabelGroup:
            values = (1, 0)
            config.spectrum["labelGroup"] = values[bool(config.spectrum["labelGroup"])]
            self.menubar.Check(ID_viewLabelGroup, bool(config.spectrum["labelGroup"]))

        elif ID == ID_viewLabelBgr:
            values = (1, 0)
            config.spectrum["labelBgr"] = values[bool(config.spectrum["labelBgr"])]
            self.menubar.Check(ID_viewLabelBgr, bool(config.spectrum["labelBgr"]))

        elif ID == ID_viewLabelAngle:
            values = (90, 0)
            title = ("Vertical Labels", "Horizontal Labels")
            config.spectrum["labelAngle"] = values[bool(config.spectrum["labelAngle"])]
            self.menubar.SetLabel(
                ID_viewLabelAngle,
                title[bool(config.spectrum["labelAngle"])] + HK_viewLabelAngle,
            )

        elif ID == ID_viewOverlapLabels:
            values = (1, 0)
            config.spectrum["overlapLabels"] = values[
                bool(config.spectrum["overlapLabels"])
            ]
            self.menubar.Check(
                ID_viewOverlapLabels, bool(config.spectrum["overlapLabels"])
            )

        elif ID == ID_viewCheckLimits:
            values = (1, 0)
            config.spectrum["checkLimits"] = values[
                bool(config.spectrum["checkLimits"])
            ]
            self.menubar.Check(ID_viewCheckLimits, bool(config.spectrum["checkLimits"]))

        elif ID == ID_viewAllLabels:
            values = (1, 0)
            config.spectrum["showAllLabels"] = values[
                bool(config.spectrum["showAllLabels"])
            ]
            self.menubar.Check(ID_viewAllLabels, bool(config.spectrum["showAllLabels"]))

        elif ID == ID_viewNotations:
            values = (1, 0)
            title = ("Show Notations", "Hide Notations")
            config.spectrum["showNotations"] = values[
                bool(config.spectrum["showNotations"])
            ]
            self.menubar.SetLabel(
                ID_viewNotations, title[bool(config.spectrum["showNotations"])]
            )

        elif ID == ID_viewDiffLabels:
            config.differenceRuler["show"] = int(not config.differenceRuler["show"])
            self.menubar.Check(ID_viewDiffLabels, bool(config.differenceRuler["show"]))

        elif ID == ID_viewNotationMarks:
            values = (1, 0)
            config.spectrum["notationMarks"] = values[
                bool(config.spectrum["notationMarks"])
            ]
            self.menubar.Check(
                ID_viewNotationMarks, bool(config.spectrum["notationMarks"])
            )

        elif ID == ID_viewNotationLabels:
            values = (1, 0)
            config.spectrum["notationLabels"] = values[
                bool(config.spectrum["notationLabels"])
            ]
            self.menubar.Check(
                ID_viewNotationLabels, bool(config.spectrum["notationLabels"])
            )

        elif ID == ID_viewNotationMz:
            values = (1, 0)
            config.spectrum["notationMZ"] = values[bool(config.spectrum["notationMZ"])]
            self.menubar.Check(ID_viewNotationMz, bool(config.spectrum["notationMZ"]))

        elif ID == ID_viewAutoscale:
            values = (1, 0)
            config.spectrum["autoscale"] = values[bool(config.spectrum["autoscale"])]
            self.menubar.Check(ID_viewAutoscale, bool(config.spectrum["autoscale"]))

        elif ID == ID_viewNormalize:
            values = (1, 0)
            config.spectrum["normalize"] = values[bool(config.spectrum["normalize"])]
            self.menubar.Check(ID_viewNormalize, bool(config.spectrum["normalize"]))

        # update spectrum
        self.spectrumPanel.updateCanvasProperties(ID)

        # update spectrum generator panel
        if self.spectrumGeneratorPanel:
            self.spectrumGeneratorPanel.updateCanvasProperties()

        # update envelope fit panel
        if self.envelopeFitPanel:
            self.envelopeFitPanel.updateCanvasProperties()

    # ----

    def onViewSpectrumRuler(self, evt):
        """Show / hide cursor info values."""

        # get ID
        ID = evt.GetId()

        # set items
        items = {
            ID_viewSpectrumRulerMz: "mz",
            ID_viewSpectrumRulerDist: "dist",
            ID_viewSpectrumRulerPpm: "ppm",
            ID_viewSpectrumRulerZ: "z",
            ID_viewSpectrumRulerCursorMass: "cmass",
            ID_viewSpectrumRulerParentMass: "pmass",
            ID_viewSpectrumRulerArea: "area",
        }

        # change config
        item = items[ID]
        if item in config.main["cursorInfo"]:
            del config.main["cursorInfo"][config.main["cursorInfo"].index(item)]
        else:
            config.main["cursorInfo"].append(item)

        # update menubar
        self.menubar.Check(ID, bool(item in config.main["cursorInfo"]))

    # ----

    def onViewPeaklistColumns(self, evt):
        """Show / hide peaklist columns."""

        # get ID
        ID = evt.GetId()

        # set items
        items = {
            ID_viewPeaklistColumnMz: "mz",
            ID_viewPeaklistColumnAi: "ai",
            ID_viewPeaklistColumnInt: "int",
            ID_viewPeaklistColumnBase: "base",
            ID_viewPeaklistColumnRel: "rel",
            ID_viewPeaklistColumnSn: "sn",
            ID_viewPeaklistColumnZ: "z",
            ID_viewPeaklistColumnMass: "mass",
            ID_viewPeaklistColumnEnvArea: "envarea",
            ID_viewPeaklistColumnEnvErr: "enverr",
            ID_viewPeaklistColumnEnvInt: "envint",
            ID_viewPeaklistColumnFwhm: "fwhm",
            ID_viewPeaklistColumnResol: "resol",
            ID_viewPeaklistColumnGroup: "group",
        }

        # change config, keeping the order the user has dragged the columns
        # into; a column being shown again slots back in at its default place
        # relative to the ones already there
        item = items[ID]
        order = list(items.values())
        columns = config.main["peaklistColumns"][:]

        if item in columns:
            columns.remove(item)
        else:
            position = len(columns)
            for x, column in enumerate(columns):
                if column in order and order.index(column) > order.index(item):
                    position = x
                    break
            columns.insert(position, item)

        # ensure at least one column is left
        if columns:
            config.main["peaklistColumns"] = columns
        else:
            wx.Bell()

        # update menubar
        self.menubar.Check(ID, bool(item in config.main["peaklistColumns"]))

        # update peaklist
        self.peaklistPanel.updatePeaklistColumns()

    # ----

    def onViewCanvasProperties(self, evt):
        """Show spectrum canvas properties dialog."""
        self.spectrumPanel.onCanvasProperties()

    # ----

    def onViewRange(self, evt):
        """Set current ranges for spectrum canvas."""

        # get current range
        if not config.internal["canvasXrange"]:
            massRange = self.spectrumPanel.getCurrentRange()
            minX = "%.0f" % massRange[0]
            maxX = "%.0f" % massRange[1]
            massRange = (minX, maxX)
        else:
            massRange = config.internal["canvasXrange"]

        # show range dialog
        dlg = dlgViewRange(self, massRange)
        if dlg.ShowModal() == wx.ID_OK:
            massRange = dlg.data
            dlg.Destroy()
        else:
            dlg.Destroy()
            return

        # set new range
        self.spectrumPanel.setCanvasRange(xAxis=massRange)
        config.internal["canvasXrange"] = massRange

    # ----

    # MAIN TOOLS

    def onToolsUndo(self, evt):
        """Undo last operation."""

        # Cmd+Z in a text field on macOS undoes the typing
        field = shortcuts.textFieldOf(evt)
        if field is not None:
            shortcuts.editTextField(field, "Undo")
            return

        # check document
        if self.currentDocument is None:
            wx.Bell()
            return

        # undo last operation
        items = self.documents[self.currentDocument].restore()
        if not items:
            wx.Bell()
            return

        # update gui
        self._showRestored(items)

        # bring back the peak selection (and its envelope) the undo restored
        if "spectrum" in items:
            self.peaklistPanel.restoreEnvelopeSelection()

    # ----

    def _showRestored(self, items):
        """Show the parts of the current document an undo or redo changed."""

        if "info" in items:
            # the title is a part of the information
            items = tuple(items) + ("doctitle",)
        if "sequences" in items:
            # the sequences are stored copies now: the editor must not go on
            # editing one that is no longer in the document (as after sorting)
            self.currentSequence = None
            if self.sequencePanel:
                self.sequencePanel.setData(None)
        self.onDocumentChanged(items=items, edited=False)
        if "info" in items and self.documentInfoPanel:
            self.documentInfoPanel.setData(self.documents[self.currentDocument])

    # ----

    def onToolsRedo(self, evt):
        """Redo last undone operation."""

        # Cmd+Y in a text field on macOS redoes the typing
        field = shortcuts.textFieldOf(evt)
        if field is not None:
            shortcuts.editTextField(field, "Redo")
            return

        # check document
        if self.currentDocument is None:
            wx.Bell()
            return

        # redo last operation
        items = self.documents[self.currentDocument].forward()
        if not items:
            wx.Bell()
            return

        # update gui
        self._showRestored(items)

        # bring back the peak selection (and its envelope) the redo restored
        if "spectrum" in items:
            self.peaklistPanel.restoreEnvelopeSelection()

    # ----

    def onToolsSpectrum(self, evt):
        """Toggle spectrum tools."""

        # get ID
        ID = evt.GetId()

        # set tool in menubar
        if ID == ID_toolsRuler:
            self.menubar.Check(ID_toolsRuler, True)
            tool = "ruler"
        elif ID == ID_toolsDiffRuler:
            self.menubar.Check(ID_toolsDiffRuler, True)
            tool = "diffruler"
        elif ID == ID_toolsLabelPeak:
            tool = "labelpeak"
            self.menubar.Check(ID_toolsLabelPeak, True)
        elif ID == ID_toolsLabelPoint:
            tool = "labelpoint"
            self.menubar.Check(ID_toolsLabelPoint, True)
        elif ID == ID_toolsLabelEnvelope:
            self.menubar.Check(ID_toolsLabelEnvelope, True)
            tool = "labelenvelope"
        elif ID == ID_toolsDeleteLabel:
            tool = "deletelabel"
            self.menubar.Check(ID_toolsDeleteLabel, True)
        elif ID == ID_toolsOffset:
            self.menubar.Check(ID_toolsOffset, True)
            tool = "offset"

        # set tool in spectrum
        self.spectrumPanel.setCurrentTool(tool)

    # ----

    def onConvertAllToEnvelopes(self, evt=None):
        """Convert every labelled peak/envelope to envelopes (works from anywhere).

        Run by Shift+Ctrl+A (gui.shortcuts) wherever the focus is, not only
        when the peak list is focused.
        """

        if not self.documents:
            wx.Bell()
            return
        self.peaklistPanel.convertAllPeaksToEnvelopes()

    # ----

    def onConvertAllToEnvelopesInAllDocuments(self, evt=None):
        """"Convert All to Envelopes" in every open document.

        Run by Shift+Alt+Ctrl+A (gui.shortcuts) as well.
        """

        if not self.documents:
            wx.Bell()
            return
        self.peaklistPanel.convertAllPeaksToEnvelopesInAllDocuments()

    # ----

    def onToolsProcessing(self, evt=None):
        """Show processing tools panel."""

        # check document
        if not self.processingPanel and not self.documents:
            wx.Bell()
            return

        # destroy panel
        if self.processingPanel and evt and evt.GetId() == ID_toolsProcessing:
            self.processingPanel.Close()
            return

        # init panel
        if not self.processingPanel:
            self.processingPanel = panelProcessing(self)

        # show selected tool
        tool = "peakpicking"
        if evt and evt.GetId() == ID_processingPeakpicking:
            tool = "peakpicking"
        elif evt and evt.GetId() == ID_processingDeisotoping:
            tool = "deisotoping"
        elif evt and evt.GetId() == ID_processingDeconvolution:
            tool = "deconvolution"
        elif evt and evt.GetId() == ID_processingBaseline:
            tool = "baseline"
        elif evt and evt.GetId() == ID_processingSmoothing:
            tool = "smoothing"
        elif evt and evt.GetId() == ID_processingCrop:
            tool = "crop"
        elif evt and evt.GetId() == ID_processingMath:
            tool = "math"
        elif evt and evt.GetId() == ID_processingBatch:
            tool = "batch"

        self.processingPanel.onToolSelected(tool=tool)
        self.processingPanel.Centre()
        self.processingPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.processingPanel.setData(docData)
        self.processingPanel.Raise()

    # ----

    def onToolsSequence(self, evt=None):
        """Show sequence tools panel."""

        # check document
        if not self.sequencePanel and self.currentDocument is None:
            wx.Bell()
            return

        # select first sequence in document or make new
        if (
            not self.sequencePanel
            and self.currentDocument is not None
            and self.currentSequence is None
            and evt
            and evt.GetId() == ID_toolsSequence
        ):
            if self.documents[self.currentDocument].sequences:
                self.documentsPanel.selectSequence(self.currentDocument, 0)
            else:
                self.onSequenceNew()
                return

        # disable tools if no sequence selected
        if (
            not self.sequencePanel
            and self.currentSequence is None
            and evt
            and evt.GetId() != ID_toolsSequence
        ):
            wx.Bell()
            return

        # destroy panel
        if self.sequencePanel and evt and evt.GetId() == ID_toolsSequence:
            self.sequencePanel.Close()
            return

        # init panel
        if not self.sequencePanel:
            self.sequencePanel = panelSequence(self)

        # show selected tool
        tool = "editor"
        if evt and evt.GetId() == ID_sequenceEditor:
            tool = "editor"
        elif evt and evt.GetId() == ID_sequenceModifications:
            tool = "modifications"
        elif evt and evt.GetId() == ID_sequenceDigest:
            tool = "digest"
        elif evt and evt.GetId() == ID_sequenceFragment:
            tool = "fragment"
        elif evt and evt.GetId() == ID_sequenceSearch:
            tool = "search"

        self.sequencePanel.onToolSelected(tool=tool)
        self.sequencePanel.Centre()
        self.sequencePanel.Show(True)

        # get current document sequence
        seqData = None
        if self.currentDocument is not None and self.currentSequence is not None:
            seqData = self.documents[self.currentDocument].sequences[
                self.currentSequence
            ]

        # set data
        self.sequencePanel.setData(seqData)
        self.sequencePanel.Raise()

    # ----

    def onToolsCalibration(self, evt=None, references=None):
        """Show calibration tools panel."""

        # check document
        if not self.calibrationPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.calibrationPanel and evt:
            self.calibrationPanel.Close()
            return

        # init panel
        if not self.calibrationPanel:
            self.calibrationPanel = panelCalibration(self)
            self.calibrationPanel.Centre()
            self.calibrationPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.calibrationPanel.setData(docData, references)
        self.calibrationPanel.Raise()

    # ----

    def onToolsPeriodicTable(self, evt=None):
        """Show periodic table panel."""

        # destroy panel
        if self.periodicTablePanel and evt:
            self.periodicTablePanel.Close()
            return

        # show periodic table
        if not self.periodicTablePanel:
            self.periodicTablePanel = panelPeriodicTable(self)
            self.periodicTablePanel.Centre()
            self.periodicTablePanel.Show(True)

        # show panel
        self.periodicTablePanel.Raise()

    # ----

    def onToolsMassCalculator(
        self,
        evt=None,
        formula=None,
        charge=None,
        agentFormula="H",
        agentCharge=1,
        fwhm=None,
    ):
        """Show mass calculation tool panel."""

        # destroy panel
        if self.massCalculatorPanel and evt:
            self.massCalculatorPanel.Close()
            return

        # init panel
        if not self.massCalculatorPanel:
            self.massCalculatorPanel = panelMassCalculator(self)
            self.massCalculatorPanel.Centre()
            self.massCalculatorPanel.Show(True)

        # set no formula
        if formula is None:
            self.massCalculatorPanel.setData(None)
            self.massCalculatorPanel.Raise()

        # set current formula
        else:
            fwhm = None
            intensity = None
            baseline = None

            # try to approximate intensity and baseline
            if (
                self.currentDocument is not None
                and charge is not None
                and self.documents[self.currentDocument].spectrum.hasprofile()
            ):
                compound = mspy.compound(formula)
                mz = compound.mz(
                    charge=charge, agentFormula=agentFormula, agentCharge=agentCharge
                )[0]
                peak = mspy.labelpeak(
                    signal=self.documents[self.currentDocument].spectrum.profile,
                    mz=mz,
                    pickingHeight=0.95,
                )
                if peak:
                    intensity = peak.ai
                    baseline = peak.base
                    fwhm = peak.fwhm

            # set data
            self.massCalculatorPanel.setData(
                formula=formula,
                charge=charge,
                agentFormula=agentFormula,
                agentCharge=agentCharge,
                fwhm=fwhm,
                intensity=intensity,
                baseline=baseline,
            )

            # raise panel
            self.massCalculatorPanel.Raise()

    # ----

    def onToolsMassToFormula(
        self,
        evt=None,
        mass=None,
        charge=None,
        tolerance=None,
        units=None,
        agentFormula=None,
    ):
        """Show mass to formula tool panel."""

        # destroy panel
        if self.massToFormulaPanel and evt:
            self.massToFormulaPanel.Close()
            return

        # init panel
        if not self.massToFormulaPanel:
            self.massToFormulaPanel = panelMassToFormula(self)
            self.massToFormulaPanel.Centre()
            self.massToFormulaPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.massToFormulaPanel.setData(
            document=docData,
            mass=mass,
            charge=charge,
            tolerance=tolerance,
            units=units,
            agentFormula=agentFormula,
        )
        self.massToFormulaPanel.Raise()

    # ----

    def onToolsMassDefectPlot(self, evt=None):
        """docstring for onToolsMassDefectPlot"""

        # check document
        if not self.massDefectPlotPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.massDefectPlotPanel and evt:
            self.massDefectPlotPanel.Close()
            return

        # init panel
        if not self.massDefectPlotPanel:
            self.massDefectPlotPanel = panelMassDefectPlot(self)
            self.massDefectPlotPanel.Centre()
            self.massDefectPlotPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.massDefectPlotPanel.setData(docData)
        self.massDefectPlotPanel.Raise()

    # ----

    def onToolsMassFilter(self, evt=None):
        """Show mass filter tool panel."""

        # check document
        if not self.massFilterPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.massFilterPanel and evt:
            self.massFilterPanel.Close()
            return

        # init panel
        if not self.massFilterPanel:
            self.massFilterPanel = panelMassFilter(self)
            self.massFilterPanel.Centre()
            self.massFilterPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.massFilterPanel.setData(docData)
        self.massFilterPanel.Raise()

    # ----

    def onToolsCompoundsSearch(self, evt=None):
        """Show compounds search tool panel."""

        # check document
        if not self.compoundsSearchPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.compoundsSearchPanel and evt:
            self.compoundsSearchPanel.Close()
            return

        # init panel
        if not self.compoundsSearchPanel:
            self.compoundsSearchPanel = panelCompoundsSearch(self)
            self.compoundsSearchPanel.Centre()
            self.compoundsSearchPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.compoundsSearchPanel.setData(docData)
        self.compoundsSearchPanel.Raise()

    # ----

    def onToolsPeakDifferences(self, evt=None):
        """Show differences tool panel."""

        # check document
        if not self.peakDifferencesPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.peakDifferencesPanel and evt:
            self.peakDifferencesPanel.Close()
            return

        # init panel
        if not self.peakDifferencesPanel:
            self.peakDifferencesPanel = panelPeakDifferences(self)
            self.peakDifferencesPanel.Centre()
            self.peakDifferencesPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set current document
        self.peakDifferencesPanel.setData(docData)
        self.peakDifferencesPanel.Raise()

    # ----

    def onToolsComparePeaklists(self, evt=None):
        """Show compare peaklists tool panel."""

        # check documents
        if not self.comparePeaklistsPanel and not self.documents:
            wx.Bell()
            return

        # destroy panel
        if self.comparePeaklistsPanel and evt:
            self.comparePeaklistsPanel.Close()
            return

        # init panel
        if not self.comparePeaklistsPanel:
            self.comparePeaklistsPanel = panelComparePeaklists(self)
            self.comparePeaklistsPanel.Centre()
            self.comparePeaklistsPanel.Show(True)
            try:
                wx.SafeYield()
            except Exception:
                pass

        # set documents
        self.comparePeaklistsPanel.setData(self.documents)
        self.comparePeaklistsPanel.Raise()

    # ----

    def onToolsSpectrumSimilarity(self, evt=None):
        """Show the spectrum similarity tool panel."""

        if not self.spectrumSimilarityPanel and not self.documents:
            wx.Bell()
            return

        if self.spectrumSimilarityPanel and evt:
            self.spectrumSimilarityPanel.Close()
            return

        if not self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel = panelSpectrumSimilarity(self)
            self.spectrumSimilarityPanel.Centre()
            self.spectrumSimilarityPanel.Show(True)

        self.spectrumSimilarityPanel.setData(self.documents)
        self.spectrumSimilarityPanel.Raise()

    # ----

    def showDocumentsOnly(self, documents):
        """Show only the given documents; return the visibility to restore.

        Used by the Spectrum Similarity tool to overlay a pair or a group in
        the spectrum view. The returned {document: visible} is handed back to
        restoreDocumentsVisibility().
        """

        previous = {document: document.visible for document in self.documents}
        shown = [d for d in self.documents if any(d is x for x in documents)]
        self._setDocumentsVisibility(
            {document: any(document is x for x in shown) for document in self.documents}
        )

        if shown and (
            self.currentDocument is None
            or not self.documents[self.currentDocument].visible
        ):
            self.documentsPanel.selectDocument(self.documents.index(shown[0]))

        return previous

    # ----

    def restoreDocumentsVisibility(self, previous):
        """Put back the visibility showDocumentsOnly() returned (documents
        closed meanwhile are skipped)."""

        self._setDocumentsVisibility(
            {d: previous[d] for d in self.documents if d in previous}
        )

    # ----

    def _setDocumentsVisibility(self, visibility):
        """Apply {document: visible} and tell the views and tools."""

        self.documentsSoloCurrent = None
        self.documentsSoloPrevious = {}

        for docIndex, document in enumerate(self.documents):
            if document not in visibility:
                continue
            document.visible = bool(visibility[document])
            self.documentsPanel.enableDocument(docIndex, document.visible)
            self.spectrumPanel.updateSpectrumProperties(docIndex, refresh=False)
        self.spectrumPanel.refresh()

        if self.currentDocument is not None and not self.documents[self.currentDocument].visible:
            self.documentsPanel.selectDocument(None)

        if self.comparePeaklistsPanel:
            self.comparePeaklistsPanel.setData(self.documents)
        if self.spectrumSimilarityPanel:
            self.spectrumSimilarityPanel.setData(self.documents)
        if self.massDefectPlotPanel:
            self.massDefectPlotPanel.updateDocuments()

    # ----

    def onToolsSpectrumGenerator(self, evt=None):
        """Show spectrum generator tool panel."""

        # check document
        if not self.spectrumGeneratorPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.spectrumGeneratorPanel and evt:
            self.spectrumGeneratorPanel.Close()
            return

        # init panel
        if not self.spectrumGeneratorPanel:
            self.spectrumGeneratorPanel = panelSpectrumGenerator(self)
            self.spectrumGeneratorPanel.Centre()
            self.spectrumGeneratorPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.spectrumGeneratorPanel.setData(docData)
        self.spectrumGeneratorPanel.Raise()

    # ----

    def onToolsEnvelopeFit(
        self, evt=None, formula=None, sequence=None, charge=None, scale=None
    ):
        """Show envelope fit panel."""

        # check document
        if not self.envelopeFitPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.envelopeFitPanel and evt:
            self.envelopeFitPanel.Close()
            return

        # init panel
        if not self.envelopeFitPanel:
            self.envelopeFitPanel = panelEnvelopeFit(self)
            self.envelopeFitPanel.Centre()
            self.envelopeFitPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # get data from sequence
        if sequence is not None:
            formula = sequence.formula()
            if (
                scale is None
                and config.envelopeFit["loss"] == "H"
                and config.envelopeFit["gain"] == "H{2}"
            ):
                scale = (0, len(sequence) - sequence.count("P") - 1)

        # set data
        self.envelopeFitPanel.setData(
            document=docData, formula=formula, charge=charge, scale=scale
        )
        self.envelopeFitPanel.Raise()

    # ----

    def onToolsMascot(self, evt=None):
        """Show Mascot search panel."""

        # check document
        if not self.mascotPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.mascotPanel and evt and evt.GetId() == ID_toolsMascot:
            self.mascotPanel.Close()
            return

        # init panel
        if not self.mascotPanel:
            self.mascotPanel = panelMascot(self)

        # show selected tool
        tool = "pmf"
        if evt and evt.GetId() == ID_mascotPMF:
            tool = "pmf"
        elif evt and evt.GetId() == ID_mascotMIS:
            tool = "mis"
        elif evt and evt.GetId() == ID_mascotSQ:
            tool = "sq"
        elif (
            self.currentDocument is not None
            and self.documents[self.currentDocument].spectrum.precursorMZ
        ):
            tool = "mis"

        self.mascotPanel.onToolSelected(tool=tool)
        self.mascotPanel.Centre()
        self.mascotPanel.Show(True)
        try:
            wx.SafeYield()
        except Exception:
            pass
        self.mascotPanel.updateServerParams()

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.mascotPanel.setData(docData)
        self.mascotPanel.Raise()

    # ----

    def onToolsProfound(self, evt=None):
        """Show ProFound search panel."""

        # check document
        if not self.profoundPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.profoundPanel and evt and evt.GetId() == ID_toolsProfound:
            self.profoundPanel.Close()
            return

        # init panel
        if not self.profoundPanel:
            self.profoundPanel = panelProfound(self)
            self.profoundPanel.onToolSelected(tool="pmf")
            self.profoundPanel.Centre()
            self.profoundPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.profoundPanel.setData(docData)
        self.profoundPanel.Raise()

    # ----

    def onToolsProspector(self, evt=None):
        """Show MS-Fit search panel."""

        # check document
        if not self.prospectorPanel and self.currentDocument is None:
            wx.Bell()
            return

        # destroy panel
        if self.prospectorPanel and evt and evt.GetId() == ID_toolsProspector:
            self.prospectorPanel.Close()
            return

        # init panel
        if not self.prospectorPanel:
            self.prospectorPanel = panelProspector(self)

        # show selected tool
        tool = "msfit"
        if evt and evt.GetId() == ID_prospectorMSFit:
            tool = "msfit"
        elif evt and evt.GetId() == ID_prospectorMSTag:
            tool = "mstag"
        elif (
            self.currentDocument is not None
            and self.documents[self.currentDocument].spectrum.precursorMZ
        ):
            tool = "mstag"

        self.prospectorPanel.onToolSelected(tool=tool)
        self.prospectorPanel.Centre()
        self.prospectorPanel.Show(True)

        # get current document
        docData = None
        if self.currentDocument is not None:
            docData = self.documents[self.currentDocument]

        # set data
        self.prospectorPanel.setData(docData)
        self.prospectorPanel.Raise()

    # ----

    # SEQUENCE

    def onSequenceSelected(self, seqIndex):
        """Set current sequence."""

        # get sequence
        if seqIndex is not None:
            seqData = self.documents[self.currentDocument].sequences[seqIndex]
        else:
            seqData = None

        # update panels
        if seqIndex != self.currentSequence:

            # set current sequence
            self.currentSequence = seqIndex

            # update sequence panel
            if self.sequencePanel:
                self.sequencePanel.setData(seqData)

            # update menubar and toolbar
            self.updateControls()

    # ----

    def onSequenceNew(self, evt=None, seqData=None, label="Add Sequence"):
        """Append new sequence to current document.

        label names the undo step; None records none (the caller did).
        """

        # check selection
        if self.currentDocument is None:
            wx.Bell()
            return

        # an undoable step, so that undoing an older sequence step (a sort)
        # cannot take the new sequence away unnoticed
        if label:
            self.documents[self.currentDocument].backup(("sequences",), label=label)

        # create new sequence
        if not seqData:
            seqData = mspy.sequence("", title="Untitled Sequence")
            seqData.matches = []

        # append sequence
        self.documents[self.currentDocument].sequences.append(seqData)

        # update documents panel
        self.documentsPanel.appendLastSequence(self.currentDocument)
        self.documentsPanel.selectSequence(self.currentDocument, -1)

        # set document status
        self.onDocumentChanged()

        # show sequence panel
        self.onToolsSequence()

    # ----

    def onSequenceImport(self, evt=None, path=None):
        """Import sequence from file to current document."""

        # check selection
        if self.currentDocument is None:
            wx.Bell()
            return

        # open dialog if no path specified
        if not path:
            lastDir = ""
            if os.path.exists(config.main["lastSeqDir"]):
                lastDir = config.main["lastSeqDir"]
            elif os.path.exists(config.main["lastDir"]):
                lastDir = config.main["lastDir"]
            wildcard = (
                "All supported formats|*.msd;*.fa;*.fsa;*.faa;*.fasta;|All files|*.*"
            )
            dlg = wx.FileDialog(
                self,
                "Import Sequence",
                lastDir,
                "",
                wildcard=wildcard,
                style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
            )
            if dlg.ShowModal() == wx.ID_OK:
                path = dlg.GetPath()
                dlg.Destroy()
            else:
                dlg.Destroy()
                return

        # check path
        if os.path.exists(path):
            config.main["lastSeqDir"] = os.path.split(path)[0]
        else:
            wx.Bell()
            return

        # get document type
        docType = self.getDocumentType(path)
        if not docType:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to open the document.",
                message="Document type or structure can't be recognized. Selected format\nis probably unsupported.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return

        # select sequences to open
        sequences = self.askForSequences(path, docType)
        if not sequences:
            return

        # append sequences, as one undo step
        self.documents[self.currentDocument].backup(
            ("sequences",),
            label="Import Sequence" if len(sequences) == 1 else "Import Sequences",
        )
        for sequence in sequences:
            sequence.matches = []
            self.onSequenceNew(seqData=sequence, label=None)

    # ----

    def onSequenceDelete(self, evt=None):
        """Delete current sequence."""

        # check selection
        docIndex = self.currentDocument
        seqIndex = self.currentSequence
        if self.currentDocument is None or self.currentSequence is None:
            return

        # update sequence panel
        if self.sequencePanel:
            self.sequencePanel.setData(None)

        # update documents panel
        self.documentsPanel.deleteSequence(self.currentDocument, self.currentSequence)

        # delete sequence from document
        self.documents[docIndex].backup(("sequences"), label="Delete Sequence")
        del self.documents[docIndex].sequences[seqIndex]
        self.currentSequence = None

        # set document status
        self.onDocumentChanged()

    # ----

    def onSequenceMatchesDelete(self, evt=None, matchIndex=None):
        """Delete sequence matches."""

        # check selection
        if self.currentDocument is None or self.currentSequence is None:
            return

        # delete matches
        self.documents[self.currentDocument].backup(("sequences"), label="Delete Sequence Matches")
        if matchIndex is not None:
            del (
                self.documents[self.currentDocument]
                .sequences[self.currentSequence]
                .matches[matchIndex]
            )
        else:
            del (
                self.documents[self.currentDocument]
                .sequences[self.currentSequence]
                .matches[:]
            )

        # update GUI
        self.onDocumentChanged(items=("matches"))

    # ----

    def onSequenceMatchesCalibrateBy(self, evt=None):
        """Use sequence matches for calibration."""

        # check selection
        if self.currentDocument is None or self.currentSequence is None:
            return

        # get matches
        matches = []
        for match in (
            self.documents[self.currentDocument].sequences[self.currentSequence].matches
        ):
            matches.append([match.label, match.theoretical, match.mz])
        if not matches:
            wx.Bell()
            return

        # show calibration panel
        self.onToolsCalibration(references=matches)

    # ----

    def onSequenceSort(self, evt=None):
        """Sort current sequences by title."""

        # check selection
        if self.currentDocument is None:
            return

        # update document
        self.documents[self.currentDocument].backup(("sequences"), label="Sort Sequences")
        self.documents[self.currentDocument].sortSequences()

        # update sequence panel
        if self.sequencePanel:
            self.sequencePanel.setData(None)

        # update documents panel
        self.currentSequence = None

        # set document status
        self.onDocumentChanged(items=("sequences"))

    # ----

    def onSequenceSendToMassCalculator(self, evt):
        """Show isotopic pattern of current sequence."""

        # check selection
        if self.currentDocument is None or self.currentSequence is None:
            wx.Bell()
            return

        # get data
        seqData = self.documents[self.currentDocument].sequences[self.currentSequence]
        formula = seqData.formula()

        # send data to Mass Calculator
        self.onToolsMassCalculator(formula=formula)

    # ----

    def onSequenceSendToEnvelopeFit(self, evt):
        """Send current sequence to envelope fit tool."""

        # check selection
        if self.currentDocument is None or self.currentSequence is None:
            wx.Bell()
            return

        # get data
        seqData = self.documents[self.currentDocument].sequences[self.currentSequence]

        # send data to envelope fit
        self.onToolsEnvelopeFit(sequence=seqData)

    # ----

    # LIBRARIES

    def onLibraryEdit(self, evt):
        """Edit library."""

        # set library to edit
        if evt.GetId() == ID_libraryCompounds:
            library = "compounds"
            dlg = dlgCompoundsEditor(self)

        elif evt.GetId() == ID_libraryModifications:
            library = "modifications"
            dlg = dlgModificationsEditor(self)

        elif evt.GetId() == ID_libraryMonomers:
            library = "monomers"
            dlg = dlgMonomersEditor(self)

        elif evt.GetId() == ID_libraryEnzymes:
            library = "enzymes"
            dlg = dlgEnzymesEditor(self)

        elif evt.GetId() == ID_libraryReferences:
            library = "references"
            dlg = dlgReferencesEditor(self)

        elif evt.GetId() == ID_libraryDifferences:
            library = "differences"
            dlg = dlgDifferencesEditor(self)

        elif evt.GetId() == ID_libraryMascot:
            library = "mascot"
            dlg = dlgMascotEditor(self)

        elif evt.GetId() == ID_libraryPresets:
            library = "presets"
            dlg = dlgPresetsEditor(self)

        # close related panels
        if library == "compounds" and self.compoundsSearchPanel:
            self.compoundsSearchPanel.Close()
        elif library in ("modifications", "monomers", "enzymes") and self.sequencePanel:
            self.sequencePanel.Close()
        elif library == "references":
            if self.calibrationPanel:
                self.calibrationPanel.Close()
            if self.massFilterPanel:
                self.massFilterPanel.Close()
        elif library == "mascot" and self.mascotPanel:
            self.mascotPanel.Close()
        elif library in ("differences", "monomers") and self.peakDifferencesPanel:
            self.peakDifferencesPanel.Close()

        # show editor
        dlg.ShowModal()
        dlg.Destroy()

        # the difference lists are built from the monomers and the differences
        # library; a list the user deleted stops being matched against
        if library in ("differences", "monomers"):
            available = differences.availableLists()
            for settings in (config.differenceRuler, config.peakDifferences):
                settings["lists"] = [
                    name for name in settings["lists"] if name in available
                ]

        # init processing gauge
        gauge = mwx.gaugePanel(self, "Saving library...")
        gauge.show()

        # run process
        process = threading.Thread(
            target=self.runLibrarySave, kwargs={"library": library}
        )
        process.start()
        while process.is_alive():
            gauge.pulse()
        gauge.close()

        # data not saved
        if not self.tmpLibrarySaved:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="Library cannot be saved.",
                message="Please ensure that you have sufficient permissions\nto write into mMass configuration folder.",
            )
            dlg.ShowModal()
            dlg.Destroy()

    # ----

    def onLibraryDifferences(self, evt=None):
        """Edit the mass differences library."""

        self.onLibraryEdit(wx.CommandEvent(wx.wxEVT_MENU, ID_libraryDifferences))

    # ----

    def onLibraryLink(self, evt):
        """Open selected webpage."""

        # set link
        link = config.links[self.linkTargets[evt.GetId()]]

        # open webpage
        try:
            wx.LaunchDefaultBrowser(link)
        except Exception:
            pass

    # ----

    def _isWaylandSession(self):
        """Whether we're running on a native Wayland GTK backend.

        A forced X11/XWayland backend (GDK_BACKEND=x11) behaves like X11.
        """

        if wx.Platform != "__WXGTK__":
            return False
        backend = os.environ.get("GDK_BACKEND", "").lower()
        if "x11" in backend:
            return False
        if "wayland" in backend:
            return True
        return bool(os.environ.get("WAYLAND_DISPLAY"))

    # ----

    def onMenuHighlight(self, evt):
        """Schedule a hover tooltip for link menu items."""

        evt.Skip()

        itemId = evt.GetMenuId()
        linkKey = self.linkTargets.get(itemId)
        url = config.links.get(linkKey) if linkKey else None

        # not a link item (or no URL): cancel any pending/visible tip
        if not url:
            if self._menuTipItemId is not None:
                self._cancelMenuTip()
            return

        # same item still highlighted: nothing to do
        if itemId == self._menuTipItemId:
            return

        # new link item: (re)start the hover delay
        self._cancelMenuTip()
        self._menuTipItemId = itemId
        self._menuTipText = url
        self._menuTipTimer.StartOnce(500)

    # ----

    def onMenuTipTimer(self, evt):
        """Show the hover tooltip once the delay has elapsed."""

        if not self._menuTipText:
            return

        self._destroyMenuTip()
        self._menuTip = mwx.menuTipWindow(self, self._menuTipText)
        pos = wx.GetMousePosition() + wx.Point(16, 18)
        self._menuTip.SetPosition(pos)
        self._menuTip.Show()

    # ----

    def onMenuClosed(self, evt):
        """Drop any tooltip when a menu closes."""

        evt.Skip()
        self._cancelMenuTip()

    # ----

    def _cancelMenuTip(self):
        """Stop the pending timer and hide the tooltip."""

        self._menuTipTimer.Stop()
        self._menuTipItemId = None
        self._menuTipText = None
        self._destroyMenuTip()

    # ----

    def _destroyMenuTip(self):
        """Destroy the tooltip window if shown."""

        if self._menuTip:
            self._menuTip.Destroy()
            self._menuTip = None

    # ----

    # WINDOW

    def onWindowMaximize(self, evt):
        """Maximize app."""
        self.Maximize()

    # ----

    def onWindowIconize(self, evt):
        """Iconize app."""
        self.Iconize()

    # ----

    def onWindowLayout(self, evt=None, layout=None):
        """Apply selected window layout."""

        # the layouts docking the peak list at the bottom squeeze an open peak
        # editor out of sight, unless the pane would be tall enough for it
        if evt is not None:
            layout = LAYOUT_IDS.get(evt.GetId(), "default")
        # the bottom row shown keeps its height; without one the peak list
        # gets the height it had there before
        bottomRow = self._bottomRowHeight()
        if (
            layout in ("layout3", "layout4")
            and self.peaklistPanel.editorShown()
            and (bottomRow or self._restoredPaneLength(config.main["peaklistHeight"], True))
            < self.peaklistPanel.editorHeight()
        ):
            wx.Bell()
            # the menu has already marked the layout chosen: mark the one kept
            self.markLayout(config.main["layout"])
            return

        # a switch made in the running app keeps the sizes the user gave the
        # panes (the first layouts, while the frame is still being built, find
        # them at their construction sizes)
        if self._layoutReady:
            self.rememberPaneSizes()

        # documents bottom
        if layout == "layout2":
            config.main["layout"] = "layout2"
            self.markLayout("layout2")
            self.AUIManager.GetPane("documents").Show().Bottom().Layer(0).Row(
                0
            ).Position(0).MinSize(_scaledPaneSize(100, 195)).BestSize(_scaledPaneSize(100, 195))
            self.AUIManager.GetPane("peaklist").Show().Right().Layer(0).Row(0).Position(
                0
            ).MinSize(_scaledPaneSize(195, 100)).BestSize(_scaledPaneSize(195, 100))

        # peaklist bottom
        elif layout == "layout3":
            config.main["layout"] = "layout3"
            self.markLayout("layout3")
            self.AUIManager.GetPane("documents").Show().Left().Layer(0).Row(0).Position(
                0
            ).MinSize(_scaledPaneSize(195, 100)).BestSize(_scaledPaneSize(195, 100))
            self.AUIManager.GetPane("peaklist").Show().Bottom().Layer(0).Row(
                0
            ).Position(0).MinSize(_scaledPaneSize(100, 195)).BestSize(_scaledPaneSize(100, 195))

        # documents and peaklist bottom
        elif layout == "layout4":
            config.main["layout"] = "layout4"
            self.markLayout("layout4")
            self.AUIManager.GetPane("documents").Show().Bottom().Layer(0).Row(
                0
            ).Position(0).MinSize(_scaledPaneSize(100, 195)).BestSize(_scaledPaneSize(100, 195))
            self.AUIManager.GetPane("peaklist").Show().Bottom().Layer(0).Row(
                0
            ).Position(1).MinSize(_scaledPaneSize(100, 195)).BestSize(_scaledPaneSize(100, 195))

        # default
        else:
            config.main["layout"] = "default"
            self.markLayout("default")
            self.AUIManager.GetPane("documents").Show().Left().Layer(0).Row(0).Position(
                0
            ).MinSize(_scaledPaneSize(195, 100)).BestSize(_scaledPaneSize(195, 100))
            self.AUIManager.GetPane("peaklist").Show().Right().Layer(0).Row(0).Position(
                0
            ).MinSize(_scaledPaneSize(195, 100)).BestSize(_scaledPaneSize(195, 100))

        # Restore the saved pane sizes (physical pixels). AUI ignores BestSize
        # for already-docked panes and clamps to whatever dock size it cached on
        # the first, still small-frame, layout, so we hard-force the docked
        # dimension via MinSize, lay out, then relax MinSize again so the panes
        # stay user-resizable.
        if layout:
            floorMin = _scaledPaneSize(100, 100)[0]
            realMin = _scaledPaneSize(195, 100)[0]

            docs = self.AUIManager.GetPane("documents")
            peak = self.AUIManager.GetPane("peaklist")
            # (pane, saved width, saved height, default, minimum)
            sizes = [
                (docs, config.main["documentsWidth"], config.main["documentsHeight"], realMin, realMin),
                (peak, config.main["peaklistWidth"], config.main["peaklistHeight"], realMin, realMin),
            ]

            # the chromatogram shares the bottom dock, whose height is set here
            # too: AUI would keep the one it had in the last layout, however
            # tall a pane that left it made it
            chrom = self.AUIManager.GetPane("chromatogram")
            if chrom.IsOk() and chrom.IsShown():
                chromBest = _scaledPaneSize(400, 170)
                sizes.append((chrom, chromBest[0], chromBest[1], chromBest[1], 0))

            horizontal = (wx.aui.AUI_DOCK_LEFT, wx.aui.AUI_DOCK_RIGHT)

            # force the saved size on the dimension that the dock controls
            forced = {}
            for pane, width, height, default, _minimum in sizes:
                if pane.dock_direction in horizontal:
                    width = self._restoredPaneLength(width, False, default)
                    pane.MinSize(width, floorMin).BestSize(width, floorMin)
                    forced[pane.name] = (0, width)
                else:
                    height = bottomRow or self._restoredPaneLength(height, True, default)
                    pane.MinSize(floorMin, height).BestSize(floorMin, height)
                    forced[pane.name] = (1, height)
            self.AUIManager.Update()

            # a pane can come out a little larger than forced (AUI adds the
            # room of a neighbour's caption); rememberPaneSizes takes that
            # off, or every switch would make the pane grow
            for name, (axis, length) in forced.items():
                window = self.AUIManager.GetPane(name).window
                extra = window.GetSize()[axis] - length
                self._paneSizeExtra[name] = extra if 0 < extra < length else 0

            # relax the minimums so the panes can still be shrunk by the user
            for pane, _width, _height, _default, minimum in sizes:
                if pane is chrom:
                    pane.MinSize(self.chromatogramMinSize())
                elif pane.dock_direction in horizontal:
                    pane.MinSize(minimum, floorMin)
                else:
                    pane.MinSize(floorMin, minimum)
            self.updatePeaklistMinSize(update=False)

        # apply changes; repaint everything, so no pane is left showing what
        # was drawn where it now is (Wayland does not always ask)
        self.AUIManager.Update()
        self.keepSpectrumRoom()
        self.Refresh()

    # ----

    def chromatogramMinSize(self):
        """Smallest chromatogram pane: never narrower than its controls (the
        Wide Spectrum layout shares the bottom row with two more panes)."""

        width, height = _scaledPaneSize(300, 140)
        return wx.Size(max(width, self.chromatogramPanel.minimumWidth()), height)

    # ----

    def updatePeaklistMinSize(self, update=True):
        """Keep an open peak editor in sight in a bottom-docked peak list.

        In the bottom row the pane's own minimum is what AUI keeps when the
        row is dragged smaller; beside the spectrum it is keepSpectrumRoom's
        job, as AUI does not weigh those panes when the bottom row grows.
        """

        pane = self.AUIManager.GetPane("peaklist")
        if not pane.IsOk() or pane.dock_direction != wx.aui.AUI_DOCK_BOTTOM:
            return

        floorMin, realMin = _scaledPaneSize(100, 195)
        height = realMin
        if self.peaklistPanel.editorShown():
            height = max(height, self.peaklistPanel.editorHeight())
        pane.MinSize(floorMin, height)
        if update:
            self.AUIManager.Update()

    # ----

    def spectrumMinHeight(self):
        """Height the spectrum row keeps: room for the spectrum, and for the
        peak editor when the peak list beside the spectrum shows it."""

        height = _scaledPaneSize(0, SPECTRUM_MIN_HEIGHT)[1]
        pane = self.AUIManager.GetPane("peaklist")
        if (
            pane.IsOk()
            and pane.IsShown()
            and pane.dock_direction in (wx.aui.AUI_DOCK_LEFT, wx.aui.AUI_DOCK_RIGHT)
            and self.peaklistPanel.editorShown()
        ):
            height = max(height, self.peaklistPanel.editorHeight())
        return height

    # ----

    def keepSpectrumRoom(self):
        """Shrink the bottom row back when it leaves the spectrum too little.

        AUI limits a dragged sash only by the panes of the dock it belongs to,
        so the bottom row can be dragged up until the spectrum (and the panes
        beside it) are gone. The row's size is only settable through a
        perspective, which is saved, changed and loaded back.
        """

        if not self._layoutReady or self._keepingSpectrumRoom:
            return

        # never in the middle of a drag: AUI holds the mouse for it, and
        # loading a perspective under it breaks the drag (a sash drag stops
        # at the limit anyway, see _BottomSashLimiter; this is for the rest)
        if wx.GetMouseState().LeftIsDown():
            wx.CallLater(200, self.keepSpectrumRoom)
            return

        missing = self.spectrumMinHeight() - self.spectrumPanel.GetSize().GetHeight()
        if missing <= 1:
            return

        perspective = self.AUIManager.SavePerspective()
        bottom = "dock_size(%d,0,0)=" % wx.aui.AUI_DOCK_BOTTOM
        match = re.search(re.escape(bottom) + r"(\d+)", perspective)
        if match is None:
            return

        # a window too small for both keeps a sliver of each
        size = max(int(match.group(1)) - missing, _scaledPaneSize(0, 60)[1])
        self._keepingSpectrumRoom = True
        try:
            self.AUIManager.LoadPerspective(
                perspective[: match.start(1)] + str(size) + perspective[match.end(1) :]
            )
        finally:
            self._keepingSpectrumRoom = False

    # ----

    def bottomSashOffset(self, y):
        """Where y (frame client) is in the sash above the bottom row, or None
        when it is not on it."""

        if not self._layoutReady:
            return None
        if not any(
            pane.IsShown() and pane.IsDocked() and pane.dock_direction == wx.aui.AUI_DOCK_BOTTOM
            for pane in (self.AUIManager.GetPane(name) for name in ("documents", "peaklist", "chromatogram"))
            if pane.IsOk()
        ):
            return None

        # the sash lies right under the spectrum row
        rect = self.spectrumPanel.GetRect()
        sash = self.AUIManager.GetArtProvider().GetMetric(wx.aui.AUI_DOCKART_SASH_SIZE)
        offset = y - (rect.GetBottom() + 1)
        return offset if 0 <= offset <= sash else None

    # ----

    def onSpectrumPaneSize(self, evt):
        """Check the room left to the spectrum once a resize is done."""

        evt.Skip()
        wx.CallAfter(self.keepSpectrumRoom)

    # ----

    def _initialLayout(self):
        """Lay out the panes once the frame has its real size."""

        self.onWindowLayout(layout=config.main["layout"])
        self._layoutReady = True

    # ----

    def _bottomRowHeight(self):
        """Height of the row of panes docked at the bottom, None if there is none.

        Only in the running app: while the frame is being built the panes are
        at their construction sizes. The spectrum keeps some room whatever.
        """

        if not self._layoutReady:
            return None

        heights = []
        for name in ("documents", "peaklist", "chromatogram"):
            pane = self.AUIManager.GetPane(name)
            if (
                pane.IsOk()
                and pane.IsShown()
                and pane.IsDocked()
                and pane.dock_direction == wx.aui.AUI_DOCK_BOTTOM
            ):
                heights.append(pane.window.GetSize().GetHeight() - self._paneSizeExtra.get(name, 0))
        if not heights:
            return None

        spectrum = _scaledPaneSize(100, 200)[1]
        return max(1, min(max(heights), self.GetClientSize().GetHeight() - spectrum))

    # ----

    def rememberPaneSizes(self):
        """Keep the sizes of the documents and peak list panes for layouts.

        Only the size the dock sets is kept: the other of a side pane is the
        frame's height, which a bottom layout would take for its pane's.
        """

        for name in ("documents", "peaklist"):
            pane = self.AUIManager.GetPane(name)
            if not (pane.IsOk() and pane.IsShown() and pane.IsDocked()):
                continue
            width, height = pane.window.GetSize()
            extra = self._paneSizeExtra.get(name, 0)
            if pane.dock_direction in (wx.aui.AUI_DOCK_LEFT, wx.aui.AUI_DOCK_RIGHT):
                config.main[name + "Width"] = width - extra
            else:
                config.main[name + "Height"] = height - extra

    # ----

    def markLayout(self, layout):
        """Mark a window layout as the one chosen in the Window menu."""

        for layoutID, name in LAYOUT_IDS.items():
            if name == layout:
                self.menubar.Check(layoutID, True)

    # ----

    def _restoredPaneLength(self, saved, vertical, default=None):
        """A saved pane width (height if vertical) as a layout restores it.

        A saved size taking more than 40 % of the window is not one the user
        chose (a side pane's height used to be saved, the whole window's, and
        a bottom layout took it): the default is used then.
        """

        realMin = _scaledPaneSize(195, 100)[0]
        clientWidth, clientHeight = self.GetClientSize()
        limit = max(realMin, int((clientHeight if vertical else clientWidth) * 0.4))
        return saved if saved <= limit else (realMin if default is None else default)

    # ----

    # HELP

    def getUserGuidePath(self):
        """Locate the User's Guide PDF, or None if it is not installed.

        The guide sits next to the sources in a checkout, in the bundle
        directory of a frozen build and in the environment's shared data
        directory of a pip install, so all three are tried.
        """

        name = "User Guide.pdf"
        candidates = []

        # frozen build: PyInstaller unpacks data files under _MEIPASS, but a
        # one-dir build can also be run from beside the executable (and a macOS
        # .app keeps them in Contents/Resources)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, name))
        if getattr(sys, "frozen", False):
            exeDir = os.path.dirname(os.path.realpath(sys.executable))
            candidates.append(os.path.join(exeDir, name))
            candidates.append(
                os.path.join(os.path.dirname(exeDir), "Resources", name)
            )

        # source checkout: gui -> src -> project root (where the PDF lives)
        guiDir = os.path.dirname(os.path.realpath(__file__))
        srcDir = os.path.dirname(guiDir)
        candidates.append(os.path.join(os.path.dirname(srcDir), name))
        candidates.append(os.path.join(srcDir, name))

        # pip install: data files go to <prefix>/share/mMass
        candidates.append(os.path.join(sys.prefix, "share", "mMass", name))

        for path in candidates:
            if os.path.isfile(path):
                return path

        return None

    # ----

    def onHelpUserGuide(self, evt):
        """Open User's Guide PDF."""

        path = self.getUserGuidePath()

        # not installed: point at the project page, which is where it can be
        # downloaded from
        if path is None:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="The User's Guide PDF was not found.",
                message="It is not installed with this copy of mMass.\nYou can download it from the mMass project page.",
                buttons=[
                    (wx.ID_CANCEL, "Close", -1, False, 15),
                    (ID_helpHomepage, "Open Project Page", -1, True, 0),
                ],
            )
            response = dlg.ShowModal()
            dlg.Destroy()
            if response == ID_helpHomepage:
                try:
                    wx.LaunchDefaultBrowser(config.links["mMassHomepage"])
                except Exception:
                    pass
            return

        # try to open pdf
        # The viewer is a separate application and inherits our streams: a Qt
        # one (Okular is the default on KDE and on stock Ubuntu) then prints
        # its own portal/Wayland warnings into mMass's terminal, where they
        # look like our errors. Give it null streams and its own session so it
        # neither talks to our console nor dies with it.
        try:
            if wx.Platform == "__WXMSW__" and hasattr(os, "startfile"):
                os.startfile(path)
            else:
                opener = "open" if wx.Platform == "__WXMAC__" else "xdg-open"
                subprocess.Popen(
                    [opener, path],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        except Exception:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to open User's Guide.",
                message="Please make sure that you have any application associated\nwith a PDF format.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return

    # ----

    def onHelpAbout(self, evt):
        """Show About mMass panel."""

        about = panelAbout(self)
        about.Centre()
        about.Show()
        about.SetFocus()

    # ----

    # DOCUMENT IMPORT

    def importDocumentQueue(self):
        """Open dropped documents."""

        # queue is already running
        if self.processingDocumentQueue:
            return

        # opening several files at once is batched: the spectra are all read
        # first and the display is updated once at the end, so the last file
        # opens as fast as the first
        self.processingDocumentQueue = True
        total = len(self.tmpDocumentQueue)
        batch = total > 1
        if batch:
            self.beginBatchDocumentLoad()

        # process all files in queue
        try:
            index = 0
            while self.tmpDocumentQueue:
                index += 1
                progress = (index, total) if batch else None
                self.importDocument(path=self.tmpDocumentQueue[0], progress=progress)
        finally:
            # show the loaded documents and release processing flag
            if batch:
                self.endBatchDocumentLoad()
            self.processingDocumentQueue = False
            self.tmpTextData = False

    # ----

    def importDocument(self, path, progress=None, recent=True, textData=None):
        """Open document.

        progress is an optional (index, total) pair used to show which file of
        a multi-file batch is being read. recent=False keeps the document out
        of Open Recent (one of a session's documents: the session goes there).
        textData is "profile" or "peaklist" for a text file; the user is asked
        when it is None.
        """

        # remove path from queue
        if path in self.tmpDocumentQueue:
            i = self.tmpDocumentQueue.index(path)
            del self.tmpDocumentQueue[i]

        # check path
        if os.path.exists(path):
            # remember where results for this document belong, which is not
            # simply the path's parent: Bruker data is opened as a folder, and
            # picking one deep inside a dataset (the folder browser cannot
            # select the fid itself) would otherwise leave the last-used
            # directory pointing into the acquisition tree
            config.main["lastDir"] = mwx.saveDialogDir(path, config.main["lastDir"])
        else:
            wx.Bell()
            self.closeBatchGauge()
            dlg = mwx.dlgMessage(
                self,
                title="Document doesn't exist.",
                message="Specified document path cannot be found or is temporarily\nunavailable.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return

        # get document type
        docType = self.getDocumentType(path)
        if not docType:
            wx.Bell()
            self.closeBatchGauge()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to open the document.",
                message="Document type or structure can't be recognized. Selected format\nis probably unsupported.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return

        # import sequences from FASTA (its own dialogs, no gauge)
        if docType == "FASTA":
            self.onSequenceImport(path=path)
            return

        # text says nothing of being a profile or a peak list
        if docType == "XY" and textData is None:
            textData = self.askTextData(path)
            if textData is None:
                return

        # select scans from multiscan documents
        scans = [None]
        if docType in ("mzXML", "mzData", "mzML"):
            # gather the scan index for this run
            if not self.ensureScanlist(path, docType):
                return

            # open a real multiscan run as a single browsable
            # chromatogram document (LC-MS is first-class)
            if self.tmpScanlist and len(self.tmpScanlist) > 1:
                if self.openChromatogramDocument(
                    path, docType, self.tmpScanlist, progress=progress
                ):
                    if recent:
                        self.updateRecentFiles(path)
                return

            # single-scan file: fall through to the normal open path
        elif docType in ("MGF", "bruker"):
            # a flex dataset holds one acquisition per sample spot; let the
            # user pick which ones to open, exactly as for MGF
            scans = self.askForScans(path, docType)
            if not scans:
                return

        # picking several scans from one file is a batch as well
        batch = len(scans) > 1
        if batch:
            self.beginBatchDocumentLoad()

        # init processing gauge (shared by all scans and, in a batch, by all
        # the files being opened)
        gauge = self.showReadingGauge(self.makeReadingLabel(progress))

        # open document
        status = True
        self.tmpParserError = None
        try:
            for i, scan in enumerate(scans):
                before = len(self.documents)

                # count files in a multi-file batch, scans otherwise
                if batch:
                    gauge.setLabel(
                        self.makeReadingLabel(progress, scan=(i + 1, len(scans)))
                    )

                # load document
                process = threading.Thread(
                    target=self.runDocumentParser,
                    kwargs={
                        "path": path,
                        "docType": docType,
                        "scan": scan,
                        "dataType": textData,
                    },
                )
                process.start()
                self.waitForParser(process, gauge)
                if before < len(self.documents):
                    self.onDocumentLoaded(select=True)
                    status *= True
                else:
                    status *= False
        finally:
            # close processing gauge and show the loaded scans
            self.hideReadingGauge(gauge)
            if batch:
                self.endBatchDocumentLoad()

        # update recent files
        if status and recent:
            self.updateRecentFiles(path)

        # processing failed
        if not status:
            wx.Bell()
            self.closeBatchGauge()
            message = "There were some errors while reading selected document\nor it contains no data."
            if self.tmpParserError:
                message += "\n\n" + self.tmpParserError
            dlg = mwx.dlgMessage(
                self,
                title="Unable to open the document.",
                message=message,
            )
            dlg.ShowModal()
            dlg.Destroy()

    # ----

    def runDocumentParser(self, path, docType, scan=None, dataType=None):
        """Load spectrum document."""

        # a worker thread: keep why it failed for the message the GUI shows
        try:
            document = doc.readDocument(path, docType, scan, dataType)
        except Exception as exc:
            traceback.print_exc()
            self.tmpParserError = doc.readErrorMessage(exc)
            return

        # finalize and append document
        if document:
            document.colour = self.getFreeColour()
            document.sortAnnotations()
            document.sortSequenceMatches()
            self.documents.append(document)

            # precalculate baseline
            spectrum_data = getattr(document, "spectrum", None)
            if spectrum_data and spectrum_data.hasprofile():
                spectrum_data.baseline(
                    window=processingSteps.baselineWindow(config.processing),
                    offset=processingSteps.MEASUREMENT_BASELINE_OFFSET,
                )

    # ----

    def runDocumentSave(self, docIndex):
        """Save current document."""

        document = self.documents[docIndex]

        # an LC-MS run is saved with all of its scans, so load the ones never
        # shown (and keep the shown one's edits)
        if document.islcms():
            self.getRunScans(document)

        # get XML data for selected document
        self.currentDocumentXML = document.msd()

    # ----

    def runLibrarySave(self, library):
        """Save selected library."""

        self.tmpLibrarySaved = False

        # set process
        if library == "compounds":
            self.tmpLibrarySaved = libs.saveCompounds()
        elif library == "modifications":
            self.tmpLibrarySaved = mspy.saveModifications(
                config.getLibraryPath("modifications")
            )
        elif library == "monomers":
            self.tmpLibrarySaved = mspy.saveMonomers(
                config.getLibraryPath("monomers")
            )
        elif library == "enzymes":
            self.tmpLibrarySaved = mspy.saveEnzymes(
                config.getLibraryPath("enzymes")
            )
        elif library == "references":
            self.tmpLibrarySaved = libs.saveReferences()
        elif library == "differences":
            self.tmpLibrarySaved = libs.saveDifferences()
        elif library == "mascot":
            self.tmpLibrarySaved = libs.saveMascot()
        elif library == "presets":
            self.tmpLibrarySaved = libs.savePresets()

    # ----

    def getDocumentType(self, path):
        """Get document type."""
        return doc.documentType(path)

    # ----

    def getDocumentScanList(self, path, docType):
        """Get scans from document."""

        modified = os.path.getmtime(path)

        # try to load from buffer
        if (
            path in self.bufferedScanlists
            and modified == self.bufferedScanlists[path][0]
        ):
            self.tmpScanlist = self.bufferedScanlists[path][1]
            return

        # set parser
        parser = doc.makeScanParser(path, docType)
        if parser is None:
            return

        # load scans
        self.tmpScanlist = parser.scanlist()

        # remember scan list
        if self.tmpScanlist:
            self.bufferedScanlists[path] = (modified, self.tmpScanlist)

    # ----

    def getDocumentSequences(self, path, docType):
        """Get sequences from document."""

        # get sequences
        if docType == "mSD":
            parser = doc.parseMSD(path)
            self.tmpSequenceList = parser.getSequences()
        elif docType == "FASTA":
            parser = mspy.parseFASTA(path)
            self.tmpSequenceList = parser.sequences()
        else:
            return

    # ----

    def ensureScanlist(self, path, docType):
        """Load the scan index for a document into self.tmpScanlist.

        Returns True on success, False (with an error dialog) otherwise.
        """

        self.tmpScanlist = None

        # get scan list
        gauge = self.showReadingGauge("Gathering scan list...")
        try:
            process = threading.Thread(
                target=self.getDocumentScanList,
                kwargs={"path": path, "docType": docType},
            )
            process.start()
            self.waitForParser(process, gauge)
        finally:
            self.hideReadingGauge(gauge)

        # unable to load scan list
        if not self.tmpScanlist:
            wx.Bell()
            self.closeBatchGauge()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to open the document.",
                message="Selected document is damaged or contains no data.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return False

        return True

    # ----

    def askTextData(self, path):
        """Ask whether a text file is a profile or a peak list.

        Returns "profile", "peaklist" or None (not to be opened). An answer
        given for the other text files in the queue is used without asking;
        Cancel skips them all.
        """

        if self.tmpTextData is not False:
            return self.tmpTextData

        others = sum(
            1
            for queued in self.tmpDocumentQueue
            if queued != path and self.getDocumentType(queued) == "XY"
        )

        # the batch gauge is modal and stays on top, so it must go first
        self.closeBatchGauge()
        dlg = dlgTextData(self, path, mspy.guessDataType(path), others)
        dlg.ShowModal()
        choice = dlg.choice
        if dlg.forOthers:
            self.tmpTextData = choice
        dlg.Destroy()
        return choice

    # ----

    def askForScans(self, path, docType, scanlist=None):
        """Select scans to import using the classic scan picker.

        If scanlist is given (e.g. an already-open chromatogram document),
        the picker is shown for it directly instead of re-parsing the file.
        """

        if scanlist is not None:
            self.tmpScanlist = scanlist
        elif not self.ensureScanlist(path, docType):
            return False

        # select scans to open
        if len(self.tmpScanlist) > 1:
            # the batch gauge is modal and stays on top, so it must go first
            self.closeBatchGauge()
            dlg = dlgSelectScans(self, self.tmpScanlist)
            if dlg.ShowModal() == wx.ID_OK:
                selected = dlg.selected
                dlg.Destroy()
                return selected
            else:
                dlg.Destroy()
                return None
        else:
            return [None]

    # ----

    # LC-MS / CHROMATOGRAM SUPPORT

    def makeScanParser(self, path, docType):
        """Make an mspy parser for lazily loading scans from a run."""
        return doc.makeScanParser(path, docType)

    # ----

    def runChromatogramParser(self, path, docType, scanlist):
        """Build a browsable chromatogram document from a multiscan run."""

        document = doc.readRun(path, docType, scanlist)
        if document is None:
            return

        # finalize document
        document.colour = self.getFreeColour()
        document.sortAnnotations()
        document.sortSequenceMatches()
        self.documents.append(document)

        # precalculate baseline for the initial scan
        if document.spectrum.hasprofile():
            document.spectrum.baseline(
                window=processingSteps.baselineWindow(config.processing),
                offset=processingSteps.MEASUREMENT_BASELINE_OFFSET,
            )

    # ----

    def openChromatogramDocument(self, path, docType, scanlist, progress=None):
        """Open a multiscan run as a single browsable chromatogram document."""

        before = len(self.documents)

        # init processing gauge (shared within a batch)
        gauge = self.showReadingGauge(self.makeReadingLabel(progress))

        # load document in a thread
        try:
            process = threading.Thread(
                target=self.runChromatogramParser,
                kwargs={"path": path, "docType": docType, "scanlist": scanlist},
            )
            process.start()
            self.waitForParser(process, gauge)
        finally:
            self.hideReadingGauge(gauge)

        # check result
        if before < len(self.documents):
            self.onDocumentLoaded(select=True)
            return True

        wx.Bell()
        self.closeBatchGauge()
        dlg = mwx.dlgMessage(
            self,
            title="Unable to open the document.",
            message="There were some errors while reading selected document\nor it contains no data.",
        )
        dlg.ShowModal()
        dlg.Destroy()
        return False

    # ----

    def loadScanRaw(self, document, scanID):
        """Load and cache a scan without touching the GUI.

        Safe to call from worker threads (e.g. batch peak picking across an
        entire LC-MS run). Returns the cached scan or None.
        """

        # already loaded
        if scanID in document.scanCache:
            return document.scanCache[scanID]

        # parse the scan from the file the run was read from
        parser = self.makeScanParser(*self.getScanSource(document))
        if parser is None:
            return None
        scan = parser.scan(scanID)
        if scan is None or scan is False:
            return None

        self.cacheLoadedScan(document, scanID, scan)

        return scan

    # ----

    def loadScansRaw(self, document, scanIDs):
        """Load and cache several scans of a run without touching the GUI.

        Returns {scanID: scan or None}. Loading a scan on its own re-reads the
        file up to that scan, so when more than one scan is missing the whole run
        is read once instead. Safe to call from worker threads.
        """

        missing = [scanID for scanID in scanIDs if scanID not in document.scanCache]
        if len(missing) > 1:
            parser = self.makeScanParser(*self.getScanSource(document))
            if parser is not None:
                parser.load()
                for scanID in missing:
                    mspy.CHECK_FORCE_QUIT()
                    scan = parser.scan(scanID)
                    if scan is not None and scan is not False:
                        self.cacheLoadedScan(document, scanID, scan)

        return {scanID: self.loadScanRaw(document, scanID) for scanID in scanIDs}

    # ----

    def getRunScans(self, document):
        """Every scan of an LC-MS run in file order, loaded and with its edits.

        The shown scan is synced into the cache first, so its peaks and any
        processing are what gets written. Scans that cannot be read are left out.
        Safe to call from worker threads.
        """

        if document.currentScanID is not None:
            document.scanCache[document.currentScanID] = document.spectrum

        loaded = self.loadScansRaw(document, list(document.scanlist))
        return [scan for scan in loaded.values() if scan is not None]

    # ----

    def getScanSource(self, document):
        """(path, format) of the raw file a run's scans are loaded from.

        Kept apart from the document path, which becomes the .msd file once the
        run is saved -- scans not yet loaded still have to come from the raw file.
        """

        if document.scanSource:
            return document.scanSource
        return (document.path, document.format)

    # ----

    def cacheLoadedScan(self, document, scanID, scan):
        """Cache a freshly parsed scan, precalculating its baseline once."""

        if scan.hasprofile():
            scan.baseline(
                window=processingSteps.baselineWindow(config.processing),
                offset=processingSteps.MEASUREMENT_BASELINE_OFFSET,
            )
        document.scanCache[scanID] = scan

    # ----

    def loadScan(self, document, scanID):
        """Load a scan for a chromatogram document, using the cache.

        Shows a progress gauge; for interactive (main-thread) use.
        """

        # already loaded
        if scanID in document.scanCache:
            return document.scanCache[scanID]

        # parse the scan from file in a worker thread
        self._loadedScan = None

        def worker():
            self._loadedScan = self.loadScanRaw(document, scanID)

        gauge = mwx.gaugePanel(self, "Reading scan...")
        gauge.show()
        process = threading.Thread(target=worker)
        process.start()
        while process.is_alive():
            gauge.pulse()
        gauge.close()

        scan = self._loadedScan
        self._loadedScan = None

        return scan

    # ----

    def selectChromatogramScan(self, document, scanID):
        """Show the given scan of a chromatogram document in the viewer.

        The previously shown scan stays cached (with any peaks picked on it)
        so navigating back restores it; a combined spectrum shown until now is
        dropped. Navigation alone does not mark the document dirty.
        """

        # this only applies to the active document
        if (
            self.currentDocument is None
            or self.documents[self.currentDocument] is not document
        ):
            return

        # load the requested scan
        scan = self.loadScan(document, scanID)
        if scan is None or scan is False:
            wx.Bell()
            return

        # switch the shown scan - browsing scans is not an edit
        wasDirty = document.dirty
        document.showScan(scanID, scan)
        self.refreshShownSpectrum(document)
        document.dirty = wasDirty
        self.updateControls()

    # ----

    def combineChromatogramScans(self, document, scanIDs, rtRange, key):
        """Show scans of a chromatogram range combined into one spectrum.

        scanIDs are scans of one acquisition (key, see mspy.acquisitionkey)
        and rtRange the selected retention time range in seconds. The scans are
        averaged or summed (config.main["chromatogramCombine"]) with their
        relative m/z offsets removed. The combined spectrum takes the shown
        scan's place until another scan is shown; it can be processed like any
        spectrum and kept as its own document (onExtractCombinedSpectrum).
        """

        if (
            self.currentDocument is None
            or self.documents[self.currentDocument] is not document
        ):
            return

        # a scan edited while shown is combined with its edits, as it is saved
        if document.currentScanID is not None:
            document.scanCache[document.currentScanID] = document.spectrum

        average = config.main["chromatogramCombine"] != "sum"
        self._combinedScan = None

        def worker():
            mspy.start()
            try:
                loaded = self.loadScansRaw(document, scanIDs)
                found = [scanID for scanID in scanIDs if loaded.get(scanID) is not None]
                combined, used = mspy.combinescans(
                    [loaded[scanID] for scanID in found], average=average
                )
                if combined is not None and combined.hasprofile():
                    combined.baseline(
                        window=processingSteps.baselineWindow(config.processing),
                        offset=processingSteps.MEASUREMENT_BASELINE_OFFSET,
                    )
                if combined is not None:
                    self._combinedScan = (combined, [found[i] for i in used])
            except mspy.ForceQuit:
                return

        gauge = mwx.gaugePanel(self, "Combining %s..." % doc.scansText(len(scanIDs)))
        gauge.show()
        process = threading.Thread(target=worker)
        process.start()
        while process.is_alive():
            gauge.pulse()
        gauge.close()

        result = self._combinedScan
        self._combinedScan = None
        if result is None:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to combine the scans.",
                message="The scans hold neither profile data nor peaks.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return

        combined, used = result
        combination = {
            "mode": "average" if average else "sum",
            "scans": used,
            "rtRange": (float(rtRange[0]), float(rtRange[1])),
            "acquisition": key[2] if key else "",
            "source": document.title,
            "aligned": len(used) > 1 and combined.hasprofile(),
        }
        if combined.msLevel and combined.msLevel > 1 and combined.precursorMZ is not None:
            combination["precursorMZ"] = combined.precursorMZ

        # showing another spectrum of the run is not an edit
        wasDirty = document.dirty
        document.showCombined(combined, combination, key=key)
        self.refreshShownSpectrum(document)
        document.dirty = wasDirty
        self.updateControls()

    # ----

    def onExtractCombinedSpectrum(self, document):
        """Keep the combined spectrum of a run as its own document.

        The new document holds the combined spectrum as it is now (with any
        processing and peaks) and records what it was made of, in its notes and
        in the saved .msd file.
        """

        if not document.combined:
            wx.Bell()
            return

        combination = document.spectrum.attributes.get("combination", {})
        what = "averaged" if combination.get("mode") != "sum" else "summed"
        scans = combination.get("scans") or []

        extracted = doc.document()
        extracted.format = "mSD"
        extracted.path = ""
        extracted.dirty = True
        extracted.title = "%s [%s %s]" % (document.title, doc.scansText(len(scans)), what)
        extracted.date = document.date
        extracted.operator = document.operator
        extracted.contact = document.contact
        extracted.institution = document.institution
        extracted.instrument = document.instrument
        extracted.notes = doc.combinationText(combination, document.title)
        if document.notes:
            extracted.notes += "\n" + document.notes
        extracted.spectrum = document.spectrum.duplicate()

        # difference rulers drawn on the combined spectrum go with it
        for item in document.rulers:
            if item.scanID == doc.COMBINED_SCAN_ID:
                item = copy.deepcopy(item)
                item.scanID = None
                extracted.rulers.append(item)

        self.onDocumentNew(document=extracted, select=True)

    # ----

    def refreshShownSpectrum(self, document):
        """Update the panels after a run switched the spectrum it shows."""

        docIndex = self.currentDocument

        # refresh spectrum and dependent panels
        self.spectrumPanel.updateSpectrum(docIndex)
        self.peaklistPanel.updatePeakList()

        if self.documentInfoPanel:
            self.documentInfoPanel.setData(document)
        if self.processingPanel:
            self.processingPanel.setData(document)
        if self.calibrationPanel:
            self.calibrationPanel.setData(document)
        if self.massToFormulaPanel:
            self.massToFormulaPanel.setData(document)
        if self.massDefectPlotPanel:
            self.massDefectPlotPanel.setData(document)
        if self.massFilterPanel:
            self.massFilterPanel.setData(document)
        if self.compoundsSearchPanel:
            self.compoundsSearchPanel.setData(document)
        if self.peakDifferencesPanel:
            self.peakDifferencesPanel.setData(document)
        if self.spectrumGeneratorPanel:
            self.spectrumGeneratorPanel.setData(document)
        if self.envelopeFitPanel:
            self.envelopeFitPanel.setData(document)

        # update the chromatogram marker / label
        self.chromatogramPanel.refreshSelection()

    # ----

    def ensurePeaklistEditorLayout(self):
        """Switch to a layout where the peak editor fits before showing it.

        The peak editor is a tall, fixed-height panel. When the peak list is
        docked at the bottom the pane is too short for it, clipping its
        controls (GTK 'Negative content' warnings on Linux, clipped buttons on
        Windows). Unless the user made it tall enough, fall back to the default
        layout, where the peak list is docked on the (tall) right-hand side
        and the editor fits."""

        pane = self.AUIManager.GetPane("peaklist")
        if (
            pane.IsOk()
            and pane.IsDocked()
            and pane.dock_direction == wx.aui.AUI_DOCK_BOTTOM
            and self.peaklistPanel.GetSize().GetHeight() < self.peaklistPanel.editorHeight()
        ):
            self.onWindowLayout(layout="default")

    # ----

    def updateChromatogramPane(self, docData):
        """Show or hide the chromatogram pane for the active document."""

        pane = self.AUIManager.GetPane("chromatogram")
        if not pane.IsOk():
            return

        if docData is not None and docData.islcms():
            self.chromatogramPanel.setData(docData)
            pane.MinSize(self.chromatogramMinSize())
            pane.Show()
        else:
            self.chromatogramPanel.setData(None)
            pane.Hide()

        self.AUIManager.Update()

    # ----

    def onExtractScansFromChromatogram(self, document):
        """Open the classic scan picker to extract scans as new documents."""

        selected = self.askForScans(
            document.path, document.format, scanlist=document.scanlist
        )
        if not selected:
            return

        # open each selected scan as its own single-spectrum document, showing
        # them all at once when they are read (see beginBatchDocumentLoad)
        status = True
        batch = len(selected) > 1
        if batch:
            self.beginBatchDocumentLoad()

        gauge = self.showReadingGauge(self.makeReadingLabel())
        try:
            for i, scan in enumerate(selected):
                before = len(self.documents)

                if batch:
                    gauge.setLabel(self.makeReadingLabel(scan=(i + 1, len(selected))))
                process = threading.Thread(
                    target=self.runExtractedScanParser,
                    kwargs={"document": document, "scanID": scan},
                )
                process.start()
                self.waitForParser(process, gauge)
                if before < len(self.documents):
                    self.onDocumentLoaded(select=True)
                else:
                    status = False
        finally:
            self.hideReadingGauge(gauge)
            if batch:
                self.endBatchDocumentLoad()

        if not status:
            wx.Bell()

    # ----

    def runExtractedScanParser(self, document, scanID):
        """Open one scan of an LC-MS run as its own single-spectrum document.

        The scan is read from the run's raw file when there is one; a run
        reopened from .msd holds its scans itself, so a copy of the held scan is
        used instead.
        """

        if document.scanSource:
            path, docType = document.scanSource
            self.runDocumentParser(path=path, docType=docType, scan=scanID)
            return

        scan = document.scanCache.get(scanID)
        if scan is None:
            return

        extracted = doc.document()
        extracted.format = "mSD"
        extracted.path = ""
        extracted.dirty = True
        extracted.title = "%s [%s]" % (document.title, scanID)
        extracted.date = document.date
        extracted.operator = document.operator
        extracted.contact = document.contact
        extracted.institution = document.institution
        extracted.instrument = document.instrument
        extracted.spectrum = scan.duplicate()
        extracted.colour = self.getFreeColour()
        self.documents.append(extracted)

    # ----

    def askForSequences(self, path, docType):
        """Select sequences to import."""

        self.tmpSequenceList = None

        # get scan list
        gauge = mwx.gaugePanel(self, "Gathering sequences...")
        gauge.show()
        process = threading.Thread(
            target=self.getDocumentSequences, kwargs={"path": path, "docType": docType}
        )
        process.start()
        while process.is_alive():
            gauge.pulse()
        gauge.close()

        # no sequences found
        if self.tmpSequenceList == []:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="No sequence found.",
                message="Selected document doesn't contain any valid sequence.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return None

        # unable to load sequences
        elif not self.tmpSequenceList:
            wx.Bell()
            dlg = mwx.dlgMessage(
                self,
                title="Unable to open the document.",
                message="Document type or structure can't be recognized. Selected format\nis probably unsupported.",
            )
            dlg.ShowModal()
            dlg.Destroy()
            return False

        # select sequences to open
        if len(self.tmpSequenceList) > 1:
            dlg = dlgSelectSequences(self, self.tmpSequenceList)
            if dlg.ShowModal() == wx.ID_OK:
                selected = dlg.selected
                dlg.Destroy()
                return selected
            else:
                dlg.Destroy()
                return None
        else:
            return self.tmpSequenceList

    # ----

    # UTILITIES

    def updateTmpSpectrum(
        self,
        points,
        flipped=False,
        refresh=True,
        fillUnder=False,
        fillUnderAlpha=70,
        showOutline=True,
        fillBase=None,
    ):
        """Update tmp spectrum in canvas (see panelSpectrum.updateTmpSpectrum)."""
        self.spectrumPanel.updateTmpSpectrum(
            points,
            flipped=flipped,
            refresh=refresh,
            fillUnder=fillUnder,
            fillUnderAlpha=fillUnderAlpha,
            showOutline=showOutline,
            fillBase=fillBase,
        )

    # ----

    def updateNotationMarks(self, refresh=True):
        """Highlight annotations and sequence matches in canvas."""

        # get current selection
        selected = self.documentsPanel.getSelectedItemType()

        # hide annotation marks
        if not selected or self.currentDocument is None:
            self.spectrumPanel.updateNotationMarks(None, refresh=refresh)
            return

        points = []

        # get all
        if selected == "document":
            document = self.documents[self.currentDocument]
            points += [[a.mz, a.ai, a.label] for a in document.annotations]
            for sequence in document.sequences:
                points += [[m.mz, m.ai, m.label] for m in sequence.matches]

        # get annotations
        elif selected in ("annotations", "annotation"):
            document = self.documents[self.currentDocument]
            points += [[a.mz, a.ai, a.label] for a in document.annotations]

        # get sequence matches
        elif selected in ("sequence", "match") and self.currentSequence is not None:
            sequence = self.documents[self.currentDocument].sequences[
                self.currentSequence
            ]
            points += [[m.mz, m.ai, m.label] for m in sequence.matches]

        # sort points
        points.sort()

        # update spectrum panel
        self.spectrumPanel.updateNotationMarks(points, refresh=refresh)

    # ----

    def updateMassPoints(self, points, anchor=None):
        """Highlight specified points in the spectrum."""
        self.spectrumPanel.highlightPoints(points, anchor=anchor)

    # ----

    def _setMenuLabel(self, itemID, label):
        """Rename a menu item, only when its label changes.

        On GTK a new label also takes the item's accelerator off and puts it
        back, and the menu is measured again; updateControls runs often.
        """

        if self.menubar.GetLabel(itemID) != label:
            self.menubar.SetLabel(itemID, label)

    # ----

    def updateCloseItem(self):
        """Enable Close for the current document or the tool window in front.

        On macOS the main window's menu bar also serves the tool windows, and
        Cmd+W there closes the tool window (onDocumentClose).
        """

        self.menubar.Enable(
            ID_documentClose,
            self.currentDocument is not None
            or shortcuts.toolWindowInFront(self) is not None,
        )

    # ----
    def updateControls(self):
        """Update menubar and toolbar items state."""

        # NOTE: this used to bail out entirely on Mac ("doesn't work correctly"),
        # which left the document-dependent toolbar tools never greying out.
        # Modern wxPython (Cocoa) honours EnableTool/menubar.Enable correctly, so
        # it now runs on Mac too; the few tools absent from the Mac toolbar are
        # still guarded individually below.

        # document
        if self.currentDocument is None:
            enable = False
            document = None
        else:
            enable = True
            document = self.documents[self.currentDocument]

        # update menubar
        self.updateCloseItem()
        self.menubar.Enable(ID_documentCloseAll, bool(self.documents))
        self.menubar.Enable(ID_documentSave, enable)
        self.menubar.Enable(ID_documentSaveAs, enable)
        self.menubar.Enable(ID_documentSaveAll, bool(self.documents))
        self.menubar.Enable(ID_sessionSave, bool(self.documents))
        self.menubar.Enable(ID_documentExport, bool(self.documents))
        self.menubar.Enable(ID_documentReport, enable)
        self.menubar.Enable(ID_documentInfo, enable)
        self.menubar.Enable(ID_documentFlip, enable)
        self.menubar.Enable(
            ID_documentOffset, bool(enable and not config.spectrum["normalize"])
        )
        self.menubar.Enable(ID_documentMoveUp, bool(enable and self.currentDocument))
        self.menubar.Enable(
            ID_documentMoveDown,
            bool(enable and self.currentDocument < len(self.documents) - 1),
        )
        undoLabel = document.undoLabel() if document else None
        redoLabel = document.redoLabel() if document else None
        self._setMenuLabel(
            ID_processingUndo,
            ("Undo %s" % undoLabel if undoLabel else "Undo") + HK_processingUndo,
        )
        self._setMenuLabel(
            ID_processingRedo,
            ("Redo %s" % redoLabel if redoLabel else "Redo") + HK_processingRedo,
        )
        self.menubar.Enable(ID_processingUndo, bool(undoLabel))
        self.menubar.Enable(ID_processingRedo, bool(redoLabel))
        self.menubar.Enable(ID_processingPeakpicking, enable)
        self.menubar.Enable(ID_processingDeisotoping, enable)
        self.menubar.Enable(ID_processingDeconvolution, enable)
        self.menubar.Enable(ID_processingBaseline, enable)
        self.menubar.Enable(ID_processingSmoothing, enable)
        self.menubar.Enable(ID_processingCrop, enable)
        self.menubar.Enable(ID_processingMath, enable)
        self.menubar.Enable(ID_processingBatch, bool(self.documents))
        self.menubar.Enable(ID_sequenceNew, enable)
        self.menubar.Enable(ID_sequenceImport, enable)
        self.menubar.Enable(ID_sequenceSort, enable)
        self.menubar.Enable(ID_toolsCalibration, enable)
        self.menubar.Enable(ID_processingDeconvolution, enable)
        self.menubar.Enable(ID_toolsMassFilter, enable)
        self.menubar.Enable(ID_toolsCompoundsSearch, enable)
        self.menubar.Enable(ID_toolsPeakDifferences, enable)
        self.menubar.Enable(ID_toolsComparePeaklists, bool(self.documents))
        self.menubar.Enable(ID_toolsSpectrumSimilarity, bool(self.documents))
        self.menubar.Enable(ID_toolsSpectrumGenerator, enable)
        self.menubar.Enable(ID_toolsEnvelopeFit, enable)
        self.menubar.Enable(ID_toolsMassDefectPlot, enable)
        # Defunct external search services: kept permanently disabled (see menu build).
        self.menubar.Enable(ID_mascotPMF, False)
        self.menubar.Enable(ID_mascotSQ, False)
        self.menubar.Enable(ID_mascotMIS, False)
        self.menubar.Enable(ID_toolsProfound, False)
        self.menubar.Enable(ID_prospectorMSFit, False)
        self.menubar.Enable(ID_prospectorMSTag, False)

        # update toolbar
        if wx.Platform != "__WXMAC__":
            self.toolbar.EnableTool(ID_documentSave, bool(document and document.dirty))
        self.toolbar.EnableTool(ID_toolsProcessing, bool(self.documents))
        self.toolbar.EnableTool(ID_toolsCalibration, enable)
        self.toolbar.EnableTool(ID_toolsMassFilter, enable)
        self.toolbar.EnableTool(ID_toolsSequence, enable)
        self.toolbar.EnableTool(ID_toolsCompoundsSearch, enable)
        self.toolbar.EnableTool(ID_toolsPeakDifferences, enable)
        self.toolbar.EnableTool(ID_toolsComparePeaklists, bool(self.documents))
        self.toolbar.EnableTool(ID_toolsSpectrumSimilarity, bool(self.documents))
        self.toolbar.EnableTool(ID_toolsSpectrumGenerator, enable)
        self.toolbar.EnableTool(ID_toolsEnvelopeFit, enable)
        self.toolbar.EnableTool(ID_toolsMassDefectPlot, enable)
        self.toolbar.EnableTool(ID_toolsMascot, False)
        self.toolbar.EnableTool(ID_toolsProfound, False)
        self.toolbar.EnableTool(ID_toolsDocumentExport, bool(self.documents))
        self.toolbar.EnableTool(ID_toolsDocumentInfo, enable)
        self.toolbar.EnableTool(ID_toolsDocumentReport, enable)

        # sequence
        if self.currentDocument is None or self.currentSequence is None:
            enable = False
            sequence = None
        else:
            enable = True
            sequence = self.documents[self.currentDocument].sequences[
                self.currentSequence
            ]

        # update menubar
        self.menubar.Enable(ID_sequenceEditor, enable)
        self.menubar.Enable(ID_sequenceModifications, enable)
        self.menubar.Enable(ID_sequenceDigest, enable)
        self.menubar.Enable(ID_sequenceFragment, enable)
        self.menubar.Enable(ID_sequenceSearch, enable)
        self.menubar.Enable(ID_sequenceSendToMassCalculator, enable)
        self.menubar.Enable(ID_sequenceSendToEnvelopeFit, enable)
        self.menubar.Enable(
            ID_sequenceMatchesCalibrateBy, bool(sequence and sequence.matches)
        )
        self.menubar.Enable(
            ID_sequenceMatchesDelete, bool(sequence and sequence.matches)
        )
        self.menubar.Enable(ID_sequenceDelete, enable)

    # ----

    def updateRecentFiles(self, path=None):
        """Update recent files."""

        # update config
        if path:
            if path in config.recent:
                del config.recent[config.recent.index(path)]
            config.recent.insert(0, path)
            while len(config.recent) > 10:
                del config.recent[-1]

        # delete old items from menu
        for item in self.menuRecent.GetMenuItems():
            self.menuRecent.Delete(item.GetId())

        # add new items to menu
        for i, path in enumerate(config.recent):
            ID = eval("ID_documentRecent" + str(i))
            self.menuRecent.Insert(i, ID, path, "Open Document")
            self.Bind(wx.EVT_MENU, self.onDocumentRecent, id=ID)
            # Skip os.path.exists for UNC/network paths: on Windows the SMB
            # timeout can hang the main thread for 30+ seconds if the share is
            # unreachable, preventing the app from starting.
            if not path.startswith("\\\\") and not os.path.exists(path):
                self.menuRecent.Enable(ID, False)

        # append clear
        if config.recent:
            self.menuRecent.AppendSeparator()
        self.menuRecent.Append(
            ID_documentRecentClear, "Clear Menu", "Clear recent items"
        )
        self.Bind(wx.EVT_MENU, self.onDocumentClearRecent, id=ID_documentRecentClear)

    # ----

    def getFreeColour(self):
        """Get free colour from config or generate random."""

        # a fresh list per entry: the returned colour is stored on a document
        # and flipped in place when the theme changes, so it must not alias the
        # config palette
        palette = [mwx.themedPlotColour(list(colour)) for colour in config.colours]

        # get colour from config
        for colour in palette:
            if colour not in self.usedColours:
                self.usedColours.append(colour)
                return colour

        # generate random colour
        i = 0
        while True:
            i += 1
            colour = [
                random.randrange(0, 255),
                random.randrange(0, 255),
                random.randrange(0, 255),
            ]
            if colour not in self.usedColours or i == 10000:
                self.usedColours.append(colour)
                return colour

    # ----

    def onThemeChanged(self):
        """Flip the document colours to match a live light/dark switch.

        The palette is picked for a white canvas and inverted for dark mode
        (see getFreeColour), so every colour already handed out has to be
        inverted again -- including the ones the user chose by hand and the
        ones restored from a file, which is why they are flipped rather than
        re-drawn from the palette.

        Only this frame's own views are refreshed here.  The documents tree and
        the comparison tools read the colours straight off the documents and
        re-theme themselves, and mwx.refreshTheme() walks this frame first so
        they see the new values.
        """

        self.usedColours = [mwx.invertColour(colour) for colour in self.usedColours]

        for document in self.documents:
            document.colour = mwx.invertColour(document.colour)

        # push the new colours into the plot objects, then redraw once
        for docIndex in range(len(self.documents)):
            self.spectrumPanel.updateSpectrumProperties(docIndex, refresh=False)
        self.spectrumPanel.refresh()

        if self.processingPanel:
            self.processingPanel.updateAvailableDocuments()

        if self.massDefectPlotPanel:
            self.massDefectPlotPanel.updateDocuments()

    # ----

    def getCurrentDocument(self):
        """Get current document object."""

        if self.currentDocument is None:
            return None

        return self.documents[self.currentDocument]

    # ----

    def getCurrentSpectrumPoints(self, currentView=False):
        """Get spectrum profile from current document."""

        # check document
        if self.currentDocument is None:
            return None

        # get spectrum
        points = self.documents[self.currentDocument].spectrum.profile

        # get current view selection
        if currentView:
            minX, maxX = self.spectrumPanel.getCurrentRange()
            points = mspy.crop(points, minX, maxX)

        return points

    # ----

    def getCurrentPeaklist(self, filters=""):
        """Get peaklist from current document."""

        # check document
        if self.currentDocument is None:
            return None

        peaklist = []
        blacklist = []
        whitelist = self.documents[self.currentDocument].spectrum.peaklist

        # get selection
        if "S" in filters:
            whitelist = self.peaklistPanel.getSelectedPeaks()

        # get annotations
        if "A" in filters:
            for annotation in self.documents[self.currentDocument].annotations:
                blacklist.append(round(annotation.mz, 6))

        # get matches
        if "M" in filters:
            for sequence in self.documents[self.currentDocument].sequences:
                for match in sequence.matches:
                    blacklist.append(round(match.mz, 6))

        # get peaklist
        for peak in whitelist:
            if "X" in filters and peak.charge is None:
                continue
            elif "I" in filters and peak.isotope not in (0, None):
                continue
            elif ("A" in filters or "M" in filters) and round(peak.mz, 6) in blacklist:
                continue
            else:
                peaklist.append(peak)

        # finalize peaklist
        peaklist = mspy.peaklist(peaklist)

        return peaklist

    # ----

    def getSpectrumBitmap(self, width, height, printerScale, dark=None):
        """Get bitmap from current spectrum canvas, in dark or light colours
        (None: as shown)."""
        return self.spectrumPanel.getBitmap(width, height, printerScale, dark)

    # ----

    def getSpectrumSVG(self, path, width, height, printerScale, dpi=72, dark=None):
        """Export current spectrum canvas to an SVG file, in dark or light
        colours (None: as shown)."""
        return self.spectrumPanel.getSVG(path, width, height, printerScale, dpi, dark)

    # ----

    def getUsedMonomers(self):
        """Search all sequences for used monomers."""

        # get monomers
        monomers = []
        for document in self.documents:
            for sequence in document.sequences:
                for monomer in sequence:
                    monomers.append(monomer)

        return monomers

    # ----

    def getUsedModifications(self):
        """Search all sequences for used modifications."""

        # get modifications
        modifications = []
        for document in self.documents:
            for sequence in document.sequences:
                for mod in sequence.modifications:
                    modifications.append(mod[0])

        return modifications

    # ----

    def parseVersionString(self, versionString):
        """Parse a version or release name into a comparable sort key.

        Handles the tag form ("v7.0.0-beta20") and the PEP 440 form that
        installed metadata reports ("7.0.0b20") as equivalent, plus an
        optional trailing "-hotfix". Returns a tuple that orders correctly
        -- dev < alpha < beta < rc < final, and higher pre-release numbers
        rank above lower ones -- or None if no X.Y.Z core can be found.
        """

        if not versionString:
            return None

        text = str(versionString).strip().lower()
        m = re.search(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})", text)
        if not m:
            return None

        major, minor, patch = (int(g) for g in m.groups())

        # everything after the X.Y.Z core describes a pre-release
        suffix = text[m.end():]
        hotfix = 1 if "hotfix" in suffix else 0

        # match the pre-release label at the start of the suffix, accepting
        # both spelled-out ("beta20") and PEP 440 normalised ("b20") forms;
        # longer labels are listed first so e.g. "beta" wins over "b"
        token = suffix.lstrip(" .-_")
        stage = re.match(r"(alpha|beta|preview|pre|rc|dev|a|b|c)(\d+)?", token)
        if stage:
            ranks = {
                "dev": -1,
                "a": 0, "alpha": 0,
                "b": 1, "beta": 1, "pre": 1, "preview": 1,
                "c": 2, "rc": 2,
            }
            number = int(stage.group(2)) if stage.group(2) else 0
            return (major, minor, patch, ranks[stage.group(1)], number, hotfix)

        # no recognised pre-release label -> treat as a final release, which
        # ranks above every pre-release of the same X.Y.Z core
        return (major, minor, patch, 3, 0, hotfix)

    # ----

    def isNewerVersion(self, candidate, current):
        """Whether `candidate` is a strictly newer version than `current`.

        Compares parsed sort keys rather than raw strings so that equivalent
        spellings (e.g. the release tag "7.0.0-beta20" and the installed
        "7.0.0b20") are not mistaken for an available update.
        """

        candidate_key = self.parseVersionString(candidate)
        current_key = self.parseVersionString(current)
        if candidate_key is None or current_key is None:
            return False
        return candidate_key > current_key

    # ----

    def displayVersionString(self, versionString):
        """Human-readable version label (strip 'v'/'Version ' prefixes)."""

        text = (versionString or "").strip()
        text = re.sub(r"(?i)^version\s+", "", text)
        text = re.sub(r"(?i)^v(?=\d)", "", text)
        return text

    # ----

    def getAvailableUpdates(self):
        """Check GitHub for the newest available release.

        Stores the newest available version in config.main and returns True
        on a successful check, or False if the release information could not
        be retrieved or parsed. mMass is currently distributed as GitHub
        pre-releases, so the releases *list* is queried (the "latest"
        endpoint ignores pre-releases) and the newest non-draft entry wins.
        """

        try:
            r = requests.get(config.main["latestVersionUrl"], timeout=5)
            r.raise_for_status()
            data = r.json()

            # accept either a single release object or a list of them
            releases = data if isinstance(data, list) else [data]

            # find the newest non-draft release
            newest_key = None
            newest_name = ""
            for release in releases:
                if not isinstance(release, dict) or release.get("draft"):
                    continue
                name = release.get("tag_name") or release.get("name") or ""
                key = self.parseVersionString(name)
                if key is None:
                    continue
                if newest_key is None or key > newest_key:
                    newest_key = key
                    newest_name = name

            current_key = self.parseVersionString(config.version)
            if newest_key is None or current_key is None:
                return False

            # the newest version if it is actually newer than what we are
            # running, otherwise our own version (== no update)
            if newest_key > current_key:
                available = self.displayVersionString(newest_name)
            else:
                available = config.version

            # this runs in a worker thread and every config write rewrites
            # config.xml, so hand the result to the main thread instead of
            # racing the GUI (and a shutdown) for the file
            wx.CallAfter(self.storeAvailableUpdate, available)
            return True

        except Exception:
            # print(e)
            return False

    # ----

    def storeAvailableUpdate(self, available):
        """Remember the result of an update check (main thread only)."""

        config.main["updatesAvailable"] = available
        config.main["updatesChecked"] = time.strftime("%Y%m%d", time.localtime())

    # ----

    def isUpdateWorthAnnouncing(self, candidate):
        """Whether an available version should trigger the startup notice.

        It has to be newer than the running version and newer than whatever
        the user last chose to skip -- so "Skip This Version" silences that
        release for good while a later one still gets announced.
        """

        if not candidate or not self.isNewerVersion(candidate, config.version):
            return False

        skipped = config.main["updatesSkipped"]
        if skipped and not self.isNewerVersion(candidate, skipped):
            return False

        return True

    # ----

    def checkVersions(self):
        """Check mMass version and available updates."""

        # skip testing versions
        if config.nightbuild:
            return

        # first run of this version: forget what the previous one knew (the
        # skip applied to an older release and would be wrong to keep)
        if config.main["updatesCurrent"] != config.version:
            config.main["updatesCurrent"] = config.version
            config.main["updatesAvailable"] = ""
            config.main["updatesChecked"] = ""
            config.main["updatesSkipped"] = ""

        # an earlier run found an update: announce it unless the user opted out
        elif config.main["updatesEnabled"] and self.isUpdateWorthAnnouncing(
            config.main["updatesAvailable"]
        ):
            # Show(True) has only just been called, so the window manager has
            # not mapped or placed the frame yet: a dialog created now gets no
            # usable parent geometry and can end up centred on another display
            # (and behind the main window). A short delay lets the frame settle
            # first, which also makes the notice less jarring at launch.
            wx.CallLater(
                self._UPDATE_NOTICE_DELAY,
                self.promptUpdateAvailable,
                config.main["updatesAvailable"],
                True,
            )

        # check for updates (daemon so a hung request cannot delay quitting)
        if config.main["updatesEnabled"] and config.main[
            "updatesChecked"
        ] != time.strftime("%Y%m%d", time.localtime()):
            process = threading.Thread(target=self.getAvailableUpdates, daemon=True)
            process.start()

    # ----

    def promptUpdateAvailable(self, latest, startup=False):
        """Offer the available update to the user.

        The automatic check adds a "Skip This Version" opt-out; a manual check
        is the user asking right now, so muting the version there would only be
        confusing.
        """

        # the window may have been closed before the deferred call ran
        if not self:
            return

        title = "A newer version of mMass is available from github.com"
        message = (
            "Version %s is now available for download.\nYou are currently using version %s."
            % (latest, config.version)
        )

        # "Upgrade Now" opens the releases page, which is also where the
        # release notes live, so a separate "What's New" button would only
        # duplicate it
        buttons = []
        if startup:
            buttons.append((ID_helpSkipVersion, "Skip This Version", -1, False, 15))
            buttons.append((wx.ID_CANCEL, "Remind Me Later", -1, False, 15))
        else:
            buttons.append((wx.ID_CANCEL, "Close", -1, False, 15))
        buttons.append((ID_helpDownload, "Upgrade Now", -1, True, 0))

        # keep the notice with its parent rather than behind it
        self.Raise()

        dlg = mwx.dlgMessage(self, title, message, buttons)
        response = dlg.ShowModal()
        dlg.Destroy()

        if response == ID_helpDownload:
            self.openUpdateLink("mMassDownload")
        elif response == ID_helpSkipVersion:
            config.main["updatesSkipped"] = latest

    # ----

    def openUpdateLink(self, linkID):
        """Open one of the update-related links in the default browser."""

        try:
            wx.LaunchDefaultBrowser(config.links[linkID], flags=0)
        except Exception:
            pass

    # ----

    def onHelpUpdatesEnabled(self, evt=None):
        """Switch the automatic (once a day) update check on or off."""

        enabled = bool(self.updatesEnabledItem.IsChecked())
        config.main["updatesEnabled"] = int(enabled)

        # re-enabling should take effect today rather than tomorrow
        if enabled:
            config.main["updatesChecked"] = ""

    # ----

    def onHelpCheckUpdates(self, evt=None):
        """Manually check GitHub for a newer release."""

        # avoid overlapping checks (the request runs in a worker thread)
        if getattr(self, "_checkingUpdates", False):
            return
        self._checkingUpdates = True

        # let the user know something is happening; the network request has a
        # short timeout, so this window is brief
        self._updatesBusy = wx.BusyInfo("Checking for updates...", self)
        wx.Yield()

        def worker():
            ok = self.getAvailableUpdates()
            wx.CallAfter(self._showUpdateCheckResult, ok)

        threading.Thread(target=worker, daemon=True).start()

    # ----

    def _showUpdateCheckResult(self, ok):
        """Report the outcome of a manual update check (main thread only)."""

        # clear the busy indicator and the re-entry guard
        self._updatesBusy = None
        self._checkingUpdates = False

        # the request or version parsing failed
        if not ok:
            title = "Unable to check for updates"
            message = (
                "mMass could not retrieve release information from github.com.\n"
                "Please check your internet connection and try again later."
            )
            dlg = mwx.dlgMessage(self, title, message)
            dlg.ShowModal()
            dlg.Destroy()
            return

        latest = config.main["updatesAvailable"]

        # a newer version is available
        if latest and self.isNewerVersion(latest, config.version):
            self.promptUpdateAvailable(latest)
            return

        # already up to date
        title = "mMass is up to date"
        message = "You are using the latest available version of mMass (%s)." % config.version
        dlg = mwx.dlgMessage(self, title, message)
        dlg.ShowModal()
        dlg.Destroy()

    # ----
