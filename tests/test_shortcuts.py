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


@pytest.fixture
def native(monkeypatch):
    """Text fields that undo by themselves, as on Windows and macOS."""
    monkeypatch.setattr(shortcuts, "KEEP_TYPING_HISTORY", False)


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


def test_a_text_field_undoes_its_own_typing(main, native):
    frame, canvas, router, run = main
    field = _Field(frame)

    evt = _press(router, field, ord("Z"), ctrl=True)

    assert field.done == ["Undo"] and run == []
    # the key goes no further: a GTK 3 field would leave it to the menu bar
    assert not evt.GetSkipped()


def test_a_text_field_redoes_also_while_the_document_cannot(main, native):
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


def test_a_text_field_of_a_tool_window_undoes_its_own_typing(main, native):
    frame, canvas, router, run = main
    tool = wx.Frame(frame, title="Mass Calculator")
    field = _Field(tool)

    _press(router, field, ord("Z"), ctrl=True)

    assert field.done == ["Undo"] and run == []


def test_other_shortcuts_still_run_from_a_text_field(main, native):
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


def test_redo_is_also_ctrl_shift_z(main, native):
    frame, canvas, router, run = main
    field = _Field(frame)

    _press(router, field, ord("Z"), ctrl=True, shift=True)

    assert field.done == ["Redo"] and run == []


def test_a_dialog_field_undoes_its_own_typing(main, native):
    frame, canvas, router, run = main
    dialog = wx.Dialog(frame)
    field = _Field(dialog)

    evt = _press(router, field, ord("Z"), ctrl=True)

    assert field.done == ["Undo"] and not evt.GetSkipped()


# TYPING HISTORY (GTK)
# --------------------


def _type(history, field, text):
    """Type text into field as the router shows it each key."""
    for char in text:
        history.beforeKey(_key(field, ord(char)))
        field.WriteText(char)
        history.afterKey(field)


def _backspace(history, field):
    history.beforeKey(_key(field, wx.WXK_BACK))
    point = field.GetInsertionPoint()
    field.Remove(point - 1, point)
    history.afterKey(field)


def test_keys_typed_before_idle_time_join_their_step(main):
    # the next key comes before the idle time that records the last one
    history = shortcuts.TypingHistory()
    field = wx.TextCtrl(main[0])
    _type(history, field, "1000.5")
    for _ in range(2):
        history.beforeKey(_key(field, wx.WXK_BACK))
        point = field.GetInsertionPoint()
        field.Remove(point - 1, point)
    wx.GetApp().ProcessPendingEvents()

    assert field.GetValue() == "1000"
    assert history.undo(field) and field.GetValue() == "1000.5"


@pytest.fixture
def typing(main):
    frame = main[0]
    return shortcuts.TypingHistory(), wx.TextCtrl(frame)


def test_typing_undoes_word_by_word(typing):
    history, field = typing
    _type(history, field, "C6H12 O6")

    assert history.undo(field) and field.GetValue() == "C6H12"
    assert history.undo(field) and field.GetValue() == ""
    assert not history.undo(field)

    assert history.redo(field) and field.GetValue() == "C6H12"
    assert history.redo(field) and field.GetValue() == "C6H12 O6"
    assert field.GetInsertionPoint() == len("C6H12 O6")
    assert not history.redo(field)


def test_deleting_is_a_step_of_its_own(typing):
    history, field = typing
    _type(history, field, "1000.5")
    _backspace(history, field)
    _backspace(history, field)

    assert field.GetValue() == "1000"
    assert history.undo(field) and field.GetValue() == "1000.5"
    assert history.undo(field) and field.GetValue() == ""


def test_a_pause_starts_a_new_step(typing, monkeypatch):
    history, field = typing
    clock = [100.0]
    monkeypatch.setattr(shortcuts.time, "monotonic", lambda: clock[0])
    _type(history, field, "12")
    clock[0] += history.PAUSE + 1
    _type(history, field, "34")

    assert history.undo(field) and field.GetValue() == "12"


def test_a_value_mmass_sets_starts_the_history_afresh(typing):
    # another document shown in the panel: undo must not write the text of
    # the last one into it
    history, field = typing
    _type(history, field, "sample A")
    field.ChangeValue("sample B")

    assert not history.undo(field)
    assert field.GetValue() == "sample B"

    _type(history, field, "2")
    assert history.undo(field) and field.GetValue() == "sample B"
    assert not history.undo(field)


def test_another_document_restarts_the_history_also_with_the_same_text(typing):
    history, field = typing
    field.ChangeValue("sample")
    _type(history, field, " A")
    field.ChangeValue("sample A")  # the next document, titled alike

    history.restart(field)

    assert not history.undo(field)
    assert field.GetValue() == "sample A"


def test_a_key_not_yet_recorded_is_dropped_with_the_document(typing):
    history, field = typing
    history.beforeKey(_key(field, ord("x")))
    field.WriteText("x")
    field.ChangeValue("other document")
    history.restart(field)
    wx.GetApp().ProcessPendingEvents()  # the recording queued for the key

    assert not history.undo(field)
    _type(history, field, "!")
    assert history.undo(field) and field.GetValue() == "other document"


def test_restarting_fields_without_a_history_does_nothing(main, monkeypatch):
    history = shortcuts.TypingHistory()
    monkeypatch.setattr(shortcuts, "typingHistory", history)
    monkeypatch.setattr(shortcuts, "KEEP_TYPING_HISTORY", True)

    shortcuts.restartTyping(wx.TextCtrl(main[0]))

    assert not history.fields


def test_moving_the_caret_ends_the_word(typing):
    history, field = typing
    _type(history, field, "abc")
    field.SetInsertionPoint(0)  # a click before "a"
    _type(history, field, "x")

    assert field.GetValue() == "xabc"
    assert history.undo(field) and field.GetValue() == "abc"


def test_cancel_skips_the_other_text_files_too(main):
    from gui import dlg_text_data, images

    if "iconDlg" not in images.lib:
        images.loadImages()
    frame = main[0]
    for button, ticked, choice, forOthers in (
        (wx.ID_CANCEL, True, None, True),
        (wx.ID_CANCEL, False, None, True),  # like Cancel in Save All
        (dlg_text_data.ID_PEAKLIST, True, "peaklist", True),
        (dlg_text_data.ID_PEAKLIST, False, "peaklist", False),
    ):
        dlg = dlg_text_data.dlgTextData(frame, "/data/peaks.csv", "peaklist", others=3)
        assert dlg.others_check is not None
        dlg.others_check.SetValue(ticked)
        dlg.EndModal = lambda retCode: None
        dlg.onButton(wx.CommandEvent(wx.wxEVT_BUTTON, button))
        assert (dlg.choice, dlg.forOthers) == (choice, forOthers)
        dlg.Destroy()


def test_after_cancel_the_queued_text_files_are_not_asked(main, monkeypatch):
    from types import SimpleNamespace
    from typing import Any, cast

    from gui import main_frame

    shown = []

    class Cancelled:
        def __init__(self, parent, path, suggested, others):
            shown.append(path)
            self.choice, self.forOthers = None, True

        def ShowModal(self):
            pass

        def Destroy(self):
            pass

    monkeypatch.setattr(main_frame, "dlgTextData", Cancelled)
    monkeypatch.setattr(main_frame.mspy, "guessDataType", lambda path: "peaklist")
    # askTextData is called unbound with a stand-in for the frame
    frame = cast(Any, SimpleNamespace(
        tmpTextData=False,
        tmpDocumentQueue=["a.csv", "b.csv", "c.csv"],
        getDocumentType=lambda path: "XY",
        closeBatchGauge=lambda: None,
    ))

    answers = [main_frame.mainFrame.askTextData(frame, path) for path in frame.tmpDocumentQueue]

    assert answers == [None, None, None]
    assert shown == ["a.csv"]


def test_typing_after_undo_drops_the_redo(typing):
    history, field = typing
    _type(history, field, "one two")
    history.undo(field)
    _type(history, field, "!")

    assert not history.redo(field)
    assert field.GetValue() == "one!"


def test_undo_tells_the_panel_as_typing_does(typing):
    history, field = typing
    heard = []
    field.Bind(wx.EVT_TEXT, lambda evt: heard.append(evt.GetString()))
    _type(history, field, "ab")
    heard.clear()

    history.undo(field)

    assert heard == [""]


def test_fields_that_opt_out_or_cannot_be_edited_are_left_alone(main):
    frame = main[0]
    history = shortcuts.TypingHistory()

    class SequenceField(wx.TextCtrl):  # opts out as the sequence editor does
        typingHistory = False

    sequence = SequenceField(frame)
    readOnly = wx.TextCtrl(frame, style=wx.TE_READONLY)

    assert history.keeps(wx.TextCtrl(frame))
    assert not history.keeps(sequence)
    assert not history.keeps(readOnly)
    assert not history.keeps(frame)


def test_a_closed_field_is_forgotten(typing):
    history, field = typing
    _type(history, field, "x")
    assert field in history.fields

    field.Destroy()

    assert not history.fields


def test_the_router_undoes_with_the_typing_history_on_gtk(main, monkeypatch):
    frame, canvas, router, run = main
    monkeypatch.setattr(shortcuts, "KEEP_TYPING_HISTORY", True)
    history = shortcuts.TypingHistory()
    monkeypatch.setattr(shortcuts, "typingHistory", history)
    field = wx.TextCtrl(frame)

    for char in "abc":
        evt = _press(router, field, ord(char))
        assert evt.GetSkipped()  # the field types it
        field.WriteText(char)
        wx.GetApp().ProcessPendingEvents()  # the key is handled
    _press(router, field, ord("Z"), ctrl=True)

    assert field.GetValue() == "" and run == []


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
