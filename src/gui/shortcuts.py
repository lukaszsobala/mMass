"""Main-window shortcuts that work wherever the keyboard focus is.

On GTK the focused control gets a key before the menu bar does: the spectrum
canvas takes Ctrl+PgUp as "next page", the document tree Ctrl+F as "search",
the peak list Ctrl+Shift+C as "copy", an input method Ctrl+Shift+U. And a tool
window (Peak Picking, Mass Calculator, ...) is a window of its own, so no
shortcut of the main window works in it: Ctrl+Shift+A right after Ctrl+F did
nothing until the main window was clicked.

The router sees every key first (wxEVT_CHAR_HOOK reaches the application from
any window) and runs the main window's command for it, from the main window
and from the tool windows it owns, as wxMSW and macOS menu bars do.

Windows reports AltGr as Ctrl+Alt, and translates a menu shortcut before the
focused control sees the key: AltGr+L, a Polish ł, typed into a text field ran
Ctrl+Alt+L (Hide Labels). The router sees such a key before that translation
and takes the menu bar's shortcuts away for just that key press.

Undo and Redo (Ctrl+Z, Ctrl+Y) in a text field undo the typing, not the
document's processing: the router has the field do it. On macOS the menu bar
takes Cmd keys before the router, so the menu commands ask textFieldOf.
"""

import wx

# the modifiers a shortcut is made of (Cmd and Ctrl are separate on macOS)
MODIFIERS = wx.MOD_ALT | wx.MOD_CONTROL | wx.MOD_SHIFT | wx.MOD_RAW_CONTROL

FUNCTION_KEYS = range(wx.WXK_F1, wx.WXK_F24 + 1)

# Windows reports AltGr as Ctrl+Alt (GTK and macOS have a key of its own)
ALTGR_IS_CTRL_ALT = wx.Platform == "__WXMSW__"


def _shortcutItems(menubar):
    """(menu item, its accelerator entry) of every item with a shortcut."""

    menus = [menu for menu, _ in menubar.GetMenus()]
    while menus:
        for item in menus.pop().GetMenuItems():
            if item.GetSubMenu():
                menus.append(item.GetSubMenu())
                continue
            accel = item.GetAccel()
            if accel is not None and accel.GetKeyCode():
                yield item, accel


def menuShortcuts(menubar):
    """{(modifiers, key code): menu item} of every item with a shortcut."""

    return {
        (accel.GetFlags() & MODIFIERS, accel.GetKeyCode()): item
        for item, accel in _shortcutItems(menubar)
    }


def menuAccelerators(menubar):
    """The accelerator table Windows keeps for the menu bar's shortcuts."""

    return wx.AcceleratorTable(
        [
            wx.AcceleratorEntry(accel.GetFlags(), accel.GetKeyCode(), item.GetId())
            for item, accel in _shortcutItems(menubar)
        ]
    )


def keyOf(evt):
    """(modifiers, key code) of a key event, or None for a key no shortcut uses."""

    # no shortcut uses Meta (the Windows key), so Ctrl+Meta+O is not Ctrl+O;
    # GTK reports Meta with Alt where the Alt key also carries Meta (X11)
    modifiers = evt.GetModifiers()
    if modifiers & wx.MOD_META and not modifiers & wx.MOD_ALT:
        return None

    modifiers &= MODIFIERS
    key = evt.GetKeyCode()
    if (
        not modifiers & (wx.MOD_CONTROL | wx.MOD_ALT | wx.MOD_RAW_CONTROL)
        and key not in FUNCTION_KEYS
    ):
        return None
    return (modifiers, key)


def toolWindowOf(frame, evt):
    """The tool window of frame a command came from, or None.

    The router gives its commands the window the key was pressed in. A menu
    command comes from the window in front: on macOS the one menu bar serves
    every window, and handles Cmd keys before the router sees them. A call
    without an event (mMass itself) comes from no tool window.
    """

    if evt is None:
        return None
    source = evt.GetEventObject()
    if isinstance(source, wx.Window):
        return _toolWindow(frame, wx.GetTopLevelParent(source))
    return toolWindowInFront(frame)


def toolWindowInFront(frame):
    """The tool window of frame in front of the others, or None."""

    # GTK gives the focused control, not its window
    window = wx.GetActiveWindow()
    if window is not None:
        window = wx.GetTopLevelParent(window)
    return _toolWindow(frame, window)


def _toolWindow(frame, window):
    """window if it is a tool window of frame (not a dialog), else None."""

    if (
        window is None
        or window is frame
        or isinstance(window, wx.Dialog)
        or window.GetParent() is not frame
    ):
        return None
    return window


def textFieldOf(evt):
    """The focused text field a menu command is meant for on macOS, or None.

    The one menu bar handles Cmd+Z itself there, also while the user types in
    a field; elsewhere the router gives the field its keys, and a menu chosen
    with the mouse acts on the document.
    """

    if wx.Platform != "__WXMAC__" or evt is None:
        return None
    if isinstance(evt.GetEventObject(), wx.Window):
        return None
    window = wx.Window.FindFocus()
    return window if window is not None and _isTextField(window) else None


def editTextField(field, action):
    """Have a text field undo or redo ("Undo", "Redo") if it can."""

    can = getattr(field, "Can" + action, None)
    do = getattr(field, action, None)
    if can is not None and do is not None and can():
        do()
    else:
        wx.Bell()


def _isTextField(window):
    """Whether window is a field the user types text into."""

    if isinstance(window, (wx.SpinCtrl, wx.SpinCtrlDouble)):
        return True
    return isinstance(window, wx.TextEntry) and window.IsEditable()


class ShortcutRouter:
    """Run the main window's shortcuts from wherever the focus is.

    extra maps (modifiers, key code) to the ids of commands that have no menu
    item. A command knows the window its key came from (toolWindowOf).

    toolCommands are the ids of menu commands that act on the tool window
    they come from (Close): from there they run even while the main window
    has them disabled. textCommands maps the ids of commands that a focused
    text field does itself (Undo, Redo) to what it does ("Undo", "Redo"). onFront is called whenever another window comes to
    the front, so the main window can enable them in its menu bar, which on
    macOS also serves the tool windows and handles Cmd keys itself.
    """

    def __init__(self, frame, extra=None, toolCommands=(), textCommands=None, onFront=None):
        self.frame = frame
        self.extra = dict(extra or {})
        self.toolCommands = set(toolCommands)
        self.textCommands = dict(textCommands or {})
        self.onFront = onFront
        self.app = wx.GetApp()
        self.app.Bind(wx.EVT_CHAR_HOOK, self.onCharHook)
        self.app.Bind(wx.EVT_ACTIVATE, self.onActivate)
        self._acceleratorsOff = False
        frame.Bind(wx.EVT_WINDOW_DESTROY, self.onFrameDestroy)

    # ----

    def onFrameDestroy(self, evt):
        """Stop routing keys to a closed main window."""

        evt.Skip()
        if evt.GetEventObject() is self.frame:
            self.app.Unbind(wx.EVT_CHAR_HOOK, handler=self.onCharHook)
            self.app.Unbind(wx.EVT_ACTIVATE, handler=self.onActivate)

    # ----

    def onActivate(self, evt):
        """Tell the main window, once it is settled, which window is in front."""

        evt.Skip()
        if self.onFront is not None:
            wx.CallAfter(self._front)

    def _front(self):
        if self.frame and self.onFront is not None:
            self.onFront()

    # ----

    def onCharHook(self, evt):
        """Run the command of a shortcut, or let the key go on."""

        if self.isAltGrTyping(evt):
            self.suspendMenuAccelerators()
            evt.Skip()
            return

        command = self.commandFor(evt)
        if command is None:
            evt.Skip()
            return

        # a text field undoes its own typing; the key goes no further, as a
        # GTK 3 field would leave it to the menu bar
        window = evt.GetEventObject()
        action = self.textCommands.get(command[0])
        if action is not None and _isTextField(window):
            editTextField(window, action)
            return

        self.run(*command, source=window)

    # ----

    def commandFor(self, evt):
        """(id, menu item or None) the key runs, or None to leave it alone."""

        frame = self.frame
        key = keyOf(evt)
        window = evt.GetEventObject()
        if key is None or not frame or not isinstance(window, wx.Window):
            return None

        # the main window and the tool windows it owns; not dialogs, and
        # nothing while a modal window has the main window disabled
        owner = wx.GetTopLevelParent(window)
        if owner is not frame and (
            isinstance(owner, wx.Dialog) or owner.GetParent() is not frame
        ):
            return None
        if not frame.IsEnabled():
            return None

        # AltGr is Ctrl+Alt on Windows: it types letters such as Polish ą
        if self.isAltGrTyping(evt):
            return None

        if key in self.extra:
            command, item = self.extra[key], None
        else:
            item = menuShortcuts(frame.GetMenuBar()).get(key)
            if item is None:
                return None
            command = item.GetId()

            # a text field undoes its own typing, Undo enabled or not
            if command in self.textCommands and _isTextField(window):
                return command, item

            fromTool = owner is not frame and command in self.toolCommands
            if not item.IsEnabled() and not fromTool:
                return None

        return command, item

    # ----

    def isAltGrTyping(self, evt):
        """Whether the key may be AltGr typing a letter into a text field."""

        if not ALTGR_IS_CTRL_ALT:
            return False
        key = keyOf(evt)
        window = evt.GetEventObject()
        return bool(
            key is not None
            and key[0] & wx.MOD_ALT
            and key[0] & wx.MOD_CONTROL
            and isinstance(window, wx.Window)
            and _isTextField(window)
        )

    # ----

    def suspendMenuAccelerators(self):
        """Take the menu bar's shortcuts away until this key press is done.

        Windows translates the key with the menu bar's accelerator table after
        this hook and before the text field gets it; an empty table lets the
        field have it. They come back once the queued messages are handled,
        the character the key types among them.
        """

        menubar = self.frame.GetMenuBar() if self.frame else None
        if menubar is None or self._acceleratorsOff:
            return
        self._acceleratorsOff = True
        menubar.SetAcceleratorTable(wx.NullAcceleratorTable)
        wx.CallAfter(self.restoreMenuAccelerators)

    # ----

    def restoreMenuAccelerators(self):
        """Give the menu bar its shortcuts back."""

        self._acceleratorsOff = False
        menubar = self.frame.GetMenuBar() if self.frame else None
        if menubar is not None:
            menubar.SetAcceleratorTable(menuAccelerators(menubar))

    # ----

    def run(self, command, item=None, source=None):
        """Send the command as the menu would, from the window source."""

        event = wx.CommandEvent(wx.wxEVT_MENU, command)
        event.SetEventObject(source if source is not None else self.frame)
        if item is not None and item.IsCheckable():
            item.Check(item.GetKind() == wx.ITEM_RADIO or not item.IsChecked())
            event.SetInt(int(item.IsChecked()))
        self.frame.GetEventHandler().ProcessEvent(event)
