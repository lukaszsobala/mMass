"""Main-window shortcuts work wherever the keyboard focus is (gui.shortcuts).

A small frame with a menu bar stands in for the main window; key events are
handed to the router as wxEVT_CHAR_HOOK reaches it from the focused window.
Needs a display for the wx.App and skips without.
"""

import os

import pytest

shortcuts = pytest.importorskip("gui.shortcuts", reason="GUI stack (wx) not available")
import wx  # noqa: E402

ID_OPEN = wx.NewIdRef()
ID_CLOSE = wx.NewIdRef()
ID_MOVE_UP = wx.NewIdRef()
ID_LAYOUT = wx.NewIdRef()
ID_LABELS = wx.NewIdRef()
ID_AUTOSCALE = wx.NewIdRef()
ID_RULER = wx.NewIdRef()
ID_DISABLED = wx.NewIdRef()
ID_CONVERT = wx.NewIdRef()
ID_UNDO = wx.NewIdRef()
ID_REDO = wx.NewIdRef()

# the tool window each command came from (shortcuts.toolWindowOf), in order
SOURCES = []

# the tool window in front each time the router said the front changed
FRONTS = []


@pytest.fixture
def wx_app():
    # only GTK needs a display server; Windows and macOS always have a desktop
    no_display = not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if wx.Platform == "__WXGTK__" and no_display:
        pytest.skip("no display for a wx.App")
    return wx.App.Get() or wx.App(False)


@pytest.fixture
def main(wx_app):
    """(frame, its canvas, router, commands run) for a stand-in main window."""

    frame = wx.Frame(None, title="main")
    document = wx.Menu()
    document.Append(ID_OPEN, "Open...\tCtrl+O")
    document.Append(ID_CLOSE, "Close\tCtrl+W")
    document.Append(ID_MOVE_UP, "Move Spectrum Up\tCtrl+PgUp")
    document.Append(ID_DISABLED, "Not Now\tCtrl+N")
    document.Append(ID_UNDO, "Undo\tCtrl+Z")
    document.Append(ID_REDO, "Redo\tCtrl+Y")
    view = wx.Menu()
    view.Append(ID_LABELS, "Labels\tAlt+Ctrl+L", "", wx.ITEM_CHECK)
    view.Append(ID_AUTOSCALE, "Autoscale Intensity\tAlt+Ctrl+A")
    tools = wx.Menu()
    tools.Append(ID_RULER, "Spectrum Ruler\tShift+Ctrl+H")
    view.AppendSubMenu(tools, "Tools")
    window = wx.Menu()
    window.Append(ID_LAYOUT, "Default\tF5", "", wx.ITEM_RADIO)
    menubar = wx.MenuBar()
    menubar.Append(document, "File")
    menubar.Append(view, "View")
    menubar.Append(window, "Window")
    frame.SetMenuBar(menubar)
    menubar.Enable(ID_DISABLED, False)
    menubar.Enable(ID_REDO, False)  # nothing to redo

    run = []
    SOURCES.clear()
    FRONTS.clear()

    def record(evt):
        run.append((evt.GetId(), evt.GetInt()))
        SOURCES.append(shortcuts.toolWindowOf(frame, evt))

    frame.Bind(wx.EVT_MENU, record)
    router = shortcuts.ShortcutRouter(
        frame,
        extra={(wx.MOD_CONTROL | wx.MOD_SHIFT, ord("A")): ID_CONVERT},
        toolCommands=[ID_CLOSE],
        textCommands={ID_UNDO: "Undo", ID_REDO: "Redo"},
        onFront=lambda: FRONTS.append(shortcuts.toolWindowInFront(frame)),
    )
    canvas = wx.Panel(frame)
    yield frame, canvas, router, run
    for window in wx.GetTopLevelWindows():  # pyright: ignore[reportCallIssue]
        window.Destroy()


def _key(window, key, ctrl=False, shift=False, alt=False, meta=False):
    evt = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    evt.SetKeyCode(key)
    evt.SetControlDown(ctrl)
    evt.SetShiftDown(shift)
    evt.SetAltDown(alt)
    evt.SetMetaDown(meta)
    evt.SetEventObject(window)
    return evt


def _press(router, window, key, **modifiers):
    evt = _key(window, key, **modifiers)
    router.onCharHook(evt)
    return evt


def test_every_menu_shortcut_is_found_also_in_submenus(main):
    frame, canvas, _, _ = main

    found = {
        key: item.GetId()
        for key, item in shortcuts.menuShortcuts(frame.GetMenuBar()).items()
    }

    assert found[(wx.MOD_CONTROL, ord("O"))] == ID_OPEN
    assert found[(wx.MOD_CONTROL, wx.WXK_PAGEUP)] == ID_MOVE_UP
    assert found[(wx.MOD_CONTROL | wx.MOD_SHIFT, ord("H"))] == ID_RULER
    assert found[(0, wx.WXK_F5)] == ID_LAYOUT


def test_typing_is_never_a_shortcut(main):
    frame, canvas, _, _ = main

    assert shortcuts.keyOf(_key(canvas, ord("A"))) is None
    assert shortcuts.keyOf(_key(canvas, ord("A"), shift=True)) is None
    assert shortcuts.keyOf(_key(canvas, wx.WXK_PAGEUP)) is None


def test_a_key_with_meta_is_not_its_shortcut_without(main):
    # Ctrl+Windows+O is not Ctrl+O
    frame, canvas, router, run = main

    evt = _press(router, canvas, ord("O"), ctrl=True, meta=True)

    assert run == [] and evt.GetSkipped()


def test_meta_reported_with_alt_still_matches(main):
    # GTK on X11 reports Meta along with Alt where the Alt key carries both
    frame, canvas, router, run = main

    _press(router, canvas, ord("A"), ctrl=True, alt=True, meta=True)

    assert run == [(ID_AUTOSCALE, 0)]


def test_a_shortcut_runs_its_command_before_the_focused_control(main):
    # the canvas would take Ctrl+PgUp as "next page"
    frame, canvas, router, run = main

    evt = _press(router, canvas, wx.WXK_PAGEUP, ctrl=True)

    assert run == [(ID_MOVE_UP, 0)]
    assert not evt.GetSkipped()


def test_other_keys_go_on_to_the_control(main):
    frame, canvas, router, run = main

    evt = _press(router, canvas, ord("C"), ctrl=True)

    assert run == []
    assert evt.GetSkipped()


def test_a_command_without_a_menu_item(main):
    frame, canvas, router, run = main

    _press(router, canvas, ord("A"), ctrl=True, shift=True)

    assert run == [(ID_CONVERT, 0)]


def test_shortcuts_work_in_a_tool_window(main):
    # Ctrl+Shift+A right after Ctrl+F, with the Peak Picking window in front
    frame, canvas, router, run = main
    tool = wx.Frame(frame, title="Peak Picking")
    button = wx.Button(tool, label="Apply")

    _press(router, button, ord("A"), ctrl=True, shift=True)
    _press(router, button, ord("H"), ctrl=True, shift=True)

    assert run == [(ID_CONVERT, 0), (ID_RULER, 0)]


def test_a_command_knows_the_tool_window_its_key_came_from(main):
    # Ctrl+W there closes that window, not the document behind it
    frame, canvas, router, run = main
    tool = wx.Frame(frame, title="Mass Calculator")
    button = wx.Button(tool, label="Calculate")

    _press(router, button, ord("W"), ctrl=True)
    _press(router, canvas, ord("W"), ctrl=True)

    assert run == [(ID_CLOSE, 0), (ID_CLOSE, 0)]
    assert SOURCES == [tool, None]


def test_close_reaches_a_tool_window_without_a_document(main):
    # Close is disabled while no document is selected; in a tool window
    # Ctrl+W closes that window, so it still runs there
    frame, canvas, router, run = main
    frame.GetMenuBar().Enable(ID_CLOSE, False)
    tool = wx.Frame(frame, title="Mass Calculator")
    button = wx.Button(tool, label="Calculate")

    _press(router, button, ord("W"), ctrl=True)
    evt = _press(router, canvas, ord("W"), ctrl=True)
    _press(router, button, ord("N"), ctrl=True)

    assert run == [(ID_CLOSE, 0)]
    assert SOURCES == [tool]
    assert evt.GetSkipped()


@pytest.mark.parametrize("front", ["tool", "tool control", "main", "dialog"])
def test_the_main_window_hears_which_window_came_to_the_front(main, monkeypatch, front):
    # so its menu bar can enable Close for a tool window (macOS: Cmd+W)
    frame, canvas, router, run = main
    tool = wx.Frame(frame, title="Mass Calculator")
    windows = {
        "tool": tool,
        # GTK gives the focused control as the active window
        "tool control": wx.Button(tool, label="Calculate"),
        "main": frame,
        "dialog": wx.Dialog(frame, title="Preferences"),
    }
    monkeypatch.setattr(wx, "GetActiveWindow", lambda: windows[front])
    evt = wx.ActivateEvent(wx.wxEVT_ACTIVATE, True)
    evt.SetEventObject(windows[front])

    router.onActivate(evt)
    assert FRONTS == [] and evt.GetSkipped()
    wx.GetApp().ProcessPendingEvents()

    assert FRONTS == [tool if front.startswith("tool") else None]


@pytest.mark.parametrize("front", ["tool", "main", "dialog", "none"])
def test_a_menu_command_comes_from_the_window_in_front(main, monkeypatch, front):
    # the macOS menu bar serves every window and handles Cmd+W itself
    frame, canvas, router, run = main
    windows = {
        "tool": wx.Frame(frame, title="Mass Calculator"),
        "main": frame,
        "dialog": wx.Dialog(frame, title="Preferences"),
        "none": None,
    }
    monkeypatch.setattr(wx, "GetActiveWindow", lambda: windows[front])
    evt = wx.CommandEvent(wx.wxEVT_MENU, ID_CLOSE)
    evt.SetEventObject(frame.GetMenuBar().GetMenu(0))

    expected = windows["tool"] if front == "tool" else None
    assert shortcuts.toolWindowOf(frame, evt) is expected
    assert shortcuts.toolWindowOf(frame, None) is None


def test_dialogs_and_other_windows_keep_their_keys(main):
    frame, canvas, router, run = main
    dialog = wx.Dialog(frame, title="Preferences")
    stranger = wx.Frame(None, title="not ours")

    _press(router, dialog, ord("O"), ctrl=True)
    _press(router, stranger, ord("O"), ctrl=True)

    assert run == []


def test_nothing_runs_while_a_modal_window_disables_the_main_one(main):
    frame, canvas, router, run = main
    tool = wx.Frame(frame, title="Calibration")
    frame.Disable()

    _press(router, tool, ord("O"), ctrl=True)

    assert run == []


def test_a_disabled_command_does_not_run(main):
    frame, canvas, router, run = main

    evt = _press(router, canvas, ord("N"), ctrl=True)

    assert run == []
    assert evt.GetSkipped()


def test_altgr_letters_can_be_typed_into_fields_on_windows(main, monkeypatch):
    # Windows reports AltGr+A (Polish ą) as Ctrl+Alt+A
    monkeypatch.setattr(shortcuts, "ALTGR_IS_CTRL_ALT", True)
    frame, canvas, router, run = main
    field = wx.TextCtrl(frame)

    evt = _press(router, field, ord("A"), ctrl=True, alt=True)
    assert run == [] and evt.GetSkipped()

    _press(router, canvas, ord("A"), ctrl=True, alt=True)
    _press(router, field, ord("A"), ctrl=True, shift=True)
    assert run == [(ID_AUTOSCALE, 0), (ID_CONVERT, 0)]


def test_altgr_typing_takes_the_menu_shortcuts_away_for_that_key(main, monkeypatch):
    # Windows would translate AltGr+L (ł) into Ctrl+Alt+L before the field
    # sees it; the router empties the menu bar's table for that key press
    monkeypatch.setattr(shortcuts, "ALTGR_IS_CTRL_ALT", True)
    frame, canvas, router, run = main
    field = wx.TextCtrl(frame)
    menubar = frame.GetMenuBar()

    evt = _press(router, field, ord("L"), ctrl=True, alt=True)

    assert run == [] and evt.GetSkipped()
    assert not menubar.GetAcceleratorTable().IsOk()

    wx.GetApp().ProcessPendingEvents()
    assert menubar.GetAcceleratorTable().IsOk()


def test_the_menu_shortcuts_stay_for_keys_outside_text_fields(main, monkeypatch):
    monkeypatch.setattr(shortcuts, "ALTGR_IS_CTRL_ALT", True)
    frame, canvas, router, run = main
    menubar = frame.GetMenuBar()
    menubar.SetAcceleratorTable(shortcuts.menuAccelerators(menubar))

    _press(router, canvas, ord("L"), ctrl=True, alt=True)

    assert run == [(ID_LABELS, 1)]
    assert menubar.GetAcceleratorTable().IsOk()


def test_ctrl_alt_shortcuts_work_in_fields_where_altgr_is_its_own_key(
    main, monkeypatch
):
    monkeypatch.setattr(shortcuts, "ALTGR_IS_CTRL_ALT", False)
    frame, canvas, router, run = main
    field = wx.TextCtrl(frame)

    _press(router, field, ord("A"), ctrl=True, alt=True)

    assert run == [(ID_AUTOSCALE, 0)]


class _Field(wx.TextCtrl):
    """A text field that records what it was asked to undo or redo."""

    def __init__(self, parent):
        wx.TextCtrl.__init__(self, parent)
        self.done = []

    def CanUndo(self):
        return True

    def CanRedo(self):
        return True

    def Undo(self):
        self.done.append("Undo")

    def Redo(self):
        self.done.append("Redo")


def test_a_text_field_undoes_its_own_typing(main):
    frame, canvas, router, run = main
    field = _Field(frame)

    evt = _press(router, field, ord("Z"), ctrl=True)

    assert field.done == ["Undo"] and run == []
    # the key goes no further: a GTK 3 field would leave it to the menu bar
    assert not evt.GetSkipped()


def test_a_text_field_redoes_also_while_the_document_cannot(main):
    frame, canvas, router, run = main
    field = _Field(frame)

    evt = _press(router, field, ord("Y"), ctrl=True)

    assert field.done == ["Redo"] and run == []
    assert not evt.GetSkipped()


def test_undo_outside_a_text_field_undoes_the_document(main):
    frame, canvas, router, run = main
    readOnly = wx.TextCtrl(frame, style=wx.TE_READONLY)

    _press(router, canvas, ord("Z"), ctrl=True)
    _press(router, readOnly, ord("Z"), ctrl=True)

    assert run == [(ID_UNDO, 0), (ID_UNDO, 0)]


def test_a_text_field_of_a_tool_window_undoes_its_own_typing(main):
    frame, canvas, router, run = main
    tool = wx.Frame(frame, title="Mass Calculator")
    field = _Field(tool)

    _press(router, field, ord("Z"), ctrl=True)

    assert field.done == ["Undo"] and run == []


def test_other_shortcuts_still_run_from_a_text_field(main):
    frame, canvas, router, run = main
    field = _Field(frame)

    _press(router, field, ord("O"), ctrl=True)

    assert run == [(ID_OPEN, 0)] and field.done == []


def test_the_macos_menu_undo_is_for_the_focused_text_field(main, monkeypatch):
    frame, canvas, router, run = main
    field = _Field(frame)
    monkeypatch.setattr(wx, "Platform", "__WXMAC__")
    monkeypatch.setattr(wx.Window, "FindFocus", staticmethod(lambda: field))
    menu = wx.CommandEvent(wx.wxEVT_MENU, ID_UNDO)
    menu.SetEventObject(frame.GetMenuBar().GetMenu(0))  # a menu command

    assert shortcuts.textFieldOf(menu) is field

    # a command from a window (the router) or from mMass itself is not
    routed = wx.CommandEvent(wx.wxEVT_MENU, ID_UNDO)
    routed.SetEventObject(canvas)
    assert shortcuts.textFieldOf(routed) is None
    assert shortcuts.textFieldOf(None) is None

    # nor with the focus elsewhere
    monkeypatch.setattr(wx.Window, "FindFocus", staticmethod(lambda: canvas))
    assert shortcuts.textFieldOf(menu) is None


def test_the_menu_undo_acts_on_the_document_elsewhere(main, monkeypatch):
    frame, canvas, router, run = main
    field = _Field(frame)
    monkeypatch.setattr(wx, "Platform", "__WXGTK__")
    monkeypatch.setattr(wx.Window, "FindFocus", staticmethod(lambda: field))
    menu = wx.CommandEvent(wx.wxEVT_MENU, ID_UNDO)
    menu.SetEventObject(frame.GetMenuBar().GetMenu(0))  # a menu command

    assert shortcuts.textFieldOf(menu) is None


def test_a_check_item_toggles_as_from_the_menu(main):
    frame, canvas, router, run = main
    menubar = frame.GetMenuBar()

    _press(router, canvas, ord("L"), ctrl=True, alt=True)
    assert menubar.IsChecked(ID_LABELS)
    _press(router, canvas, ord("L"), ctrl=True, alt=True)
    assert not menubar.IsChecked(ID_LABELS)

    assert run == [(ID_LABELS, 1), (ID_LABELS, 0)]


def test_a_closed_main_window_takes_no_keys(main):
    frame, canvas, router, run = main
    tool = wx.Frame(None, title="left over")
    frame.Destroy()
    wx.GetApp().ProcessPendingEvents()

    evt = _press(router, tool, ord("O"), ctrl=True)

    assert run == [] and evt.GetSkipped()
