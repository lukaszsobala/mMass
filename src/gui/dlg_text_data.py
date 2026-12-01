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
import os.path

import wx

# load modules
from . import images
from . import mwx

# TEXT DATA DIALOG
# ----------------

ID_PROFILE = wx.NewIdRef()
ID_PEAKLIST = wx.NewIdRef()


class dlgTextData(wx.Dialog):
    """Ask whether a text file holds a profile or a peak list.

    Text columns of m/z and intensity say nothing about which they are. The
    suggested answer is the default button. others is how many more text
    files wait to be opened with this one: a check box then gives them the
    same answer.

    After ShowModal, choice is "profile", "peaklist" or None (cancelled), and
    forOthers whether the answer is for the other files too. Cancel always
    is: like Cancel in Save All, it stops the rest, whatever the check box.
    """

    def __init__(self, parent, path, suggested="profile", others=0):
        wx.Dialog.__init__(self, parent, -1, "", style=wx.DEFAULT_DIALOG_STYLE)

        self.path = path
        self.suggested = suggested
        self.others = others
        self.choice = None
        self.forOthers = False

        # make GUI
        sizer = self.makeGUI()

        # fit layout
        self.Layout()
        sizer.Fit(self)
        self.SetSizer(sizer)
        self.SetMinSize(self.GetSize())

        # apply dark mode
        mwx.applyDarkMode(self)

        if parent is not None and parent.IsShownOnScreen():
            self.CentreOnParent()
        else:
            self.Centre()

    # ----

    def makeGUI(self):
        """Make GUI elements."""

        icon = wx.StaticBitmap(self, -1, images.lib["iconDlg"])

        title_label = wx.StaticText(self, -1, "Open as a profile or as a peak list?")
        title_label.SetFont(
            wx.Font(
                mwx.NORMAL_FONT_SIZE,
                wx.FONTFAMILY_SWISS,
                wx.FONTSTYLE_NORMAL,
                wx.FONTWEIGHT_BOLD,
            )
        )

        message = (
            "%s holds m/z and intensity columns.\n"
            "A profile is a whole spectrum; a peak list holds picked peaks."
            % os.path.basename(self.path)
        )
        message_label = wx.StaticText(self, -1, message)
        message_label.SetFont(wx.SMALL_FONT)

        # the same answer for the other text files being opened
        self.others_check = None
        if self.others:
            self.others_check = wx.CheckBox(
                self,
                -1,
                "Same for the other %d text file%s"
                % (self.others, ("", "s")[self.others != 1]),
            )
            self.others_check.SetFont(wx.SMALL_FONT)
            self.others_check.SetValue(True)

        # make buttons
        cancel_butt = mwx.makeButton(self, wx.ID_CANCEL, "Cancel", 80)
        peaklist_butt = mwx.makeButton(self, ID_PEAKLIST, "Peak List", 80)
        profile_butt = mwx.makeButton(self, ID_PROFILE, "Profile", 80)
        for button in (cancel_butt, peaklist_butt, profile_butt):
            button.Bind(wx.EVT_BUTTON, self.onButton)

        default = peaklist_butt if self.suggested == "peaklist" else profile_butt
        default.SetDefault()
        default.SetFocus()

        buttons = wx.BoxSizer(wx.HORIZONTAL)
        buttons.Add(cancel_butt, 0, wx.RIGHT, 15)
        buttons.Add(peaklist_butt, 0, wx.RIGHT, 5)
        buttons.Add(profile_butt, 0)

        # pack elements
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(title_label, 0, wx.ALIGN_LEFT)
        sizer.Add(message_label, 0, wx.ALIGN_LEFT | wx.TOP, 10)
        if self.others_check is not None:
            sizer.Add(self.others_check, 0, wx.ALIGN_LEFT | wx.TOP, 10)
        sizer.Add(buttons, 0, wx.ALIGN_RIGHT | wx.TOP, mwx.PANEL_SPACE_MAIN)

        mainSizer = wx.BoxSizer(wx.HORIZONTAL)
        mainSizer.Add(icon, 0, wx.TOP | wx.LEFT | wx.BOTTOM, mwx.PANEL_SPACE_MAIN)
        mainSizer.Add(sizer, 0, wx.ALIGN_BOTTOM | wx.ALIGN_LEFT | wx.ALL, mwx.PANEL_SPACE_MAIN)

        return mainSizer

    # ----

    def onButton(self, evt):
        """Keep the answer and close."""

        button = evt.GetId()
        if button == ID_PROFILE:
            self.choice = "profile"
        elif button == ID_PEAKLIST:
            self.choice = "peaklist"
        else:
            self.choice = None
        self.forOthers = self.choice is None or bool(
            self.others_check and self.others_check.GetValue()
        )
        self.EndModal(button)
