# load main config and libs
from gui import config  # reads the settings before wx starts

# Opt into per-monitor DPI awareness before wx initialises, otherwise Windows
# bitmap-stretches the whole UI on HiDPI displays (blurry text and icons).
from gui import display_scale

display_scale.enable_high_dpi_awareness()

# load libs
import os
import sys
import threading
import faulthandler
import wx

# load modules
from gui import mwx
from gui.main_frame import mainFrame
from mmass_app import cli


_FAULT_LOG_HANDLE = None


def _filter_benign_gtk_warnings():
    """Silence a benign but noisy GTK-on-Wayland warning.

    GTK 3.24 emits

        Gdk-CRITICAL **: gdk_wayland_window_set_dbus_properties_libgtk_only:
        assertion 'GDK_IS_WAYLAND_WINDOW (window)' failed

    every time a window, dialog, popup menu or tooltip is shown on Wayland. It
    is a known upstream GTK bug with no functional impact -- the property-setting
    simply no-ops after the assertion -- but during normal use it floods stderr.

    GTK writes it from C straight to file descriptor 2, so a Python-level
    sys.stderr wrapper cannot catch it. We splice a pipe in front of fd 2 and
    drop only that exact line in a background thread, passing every other byte
    (real errors, tracebacks, faulthandler output) through unchanged.

    Set MMASS_KEEP_GTK_WARNINGS=1 to disable the filter (e.g. when debugging).
    """

    if not sys.platform.startswith("linux"):
        return
    if not os.environ.get("WAYLAND_DISPLAY"):
        return
    if os.environ.get("MMASS_KEEP_GTK_WARNINGS", "0") == "1":
        return

    try:
        saved_fd = os.dup(2)
        read_fd, write_fd = os.pipe()
        os.dup2(write_fd, 2)
        os.close(write_fd)
    except OSError:
        return

    needle = b"gdk_wayland_window_set_dbus_properties_libgtk_only"

    def _pump():
        with os.fdopen(read_fd, "rb", buffering=0) as reader:
            buf = b""
            while True:
                chunk = reader.read(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if needle in line:
                        continue
                    os.write(saved_fd, line + b"\n")
            if buf:
                os.write(saved_fd, buf)

    threading.Thread(
        target=_pump, name="mmass-stderr-filter", daemon=True
    ).start()


def _setup_faulthandler():
    """Enable faulthandler for temporary crash diagnostics.

    Set MMASS_FAULTHANDLER=1 to enable.
    """

    if os.environ.get("MMASS_FAULTHANDLER", "0") != "1":
        return

    global _FAULT_LOG_HANDLE
    try:
        log_path = os.path.abspath("mmass-faulthandler.log")
        _FAULT_LOG_HANDLE = open(log_path, "a", buffering=1)
        _FAULT_LOG_HANDLE.write("\n=== mMass faulthandler enabled ===\n")
        _FAULT_LOG_HANDLE.write(f"pid={os.getpid()}\n")
        _FAULT_LOG_HANDLE.flush()
        faulthandler.enable(file=_FAULT_LOG_HANDLE, all_threads=True)
    except Exception:
        # Fall back to stderr if file setup fails.
        try:
            faulthandler.enable(all_threads=True)
        except Exception:
            pass


def _show_dpi_debug(frame):
    """Show a HiDPI diagnostics dialog (enabled via MMASS_DPI_DEBUG=1)."""

    from gui import display_scale, images

    lines = ["mMass HiDPI diagnostics", ""]
    for key, value in display_scale.debug_report().items():
        lines.append(f"{key}: {value}")

    lines.append("")
    for label, getter in (
        ("frame.GetDPIScaleFactor", frame.GetDPIScaleFactor),
        ("frame.GetContentScaleFactor", frame.GetContentScaleFactor),
    ):
        try:
            lines.append(f"{label}: {getter()}")
        except Exception as exc:
            lines.append(f"{label}: err: {exc}")

    try:
        bmp = images.lib["toolsOpen"]
        lines.append(f"lib['toolsOpen'] size: {bmp.GetWidth()}x{bmp.GetHeight()}")
    except Exception as exc:
        lines.append(f"lib['toolsOpen'] size: err: {exc}")

    try:
        lines.append(f"wx.SMALL_FONT pt: {wx.SMALL_FONT.GetPointSize()}")
    except Exception:
        pass

    wx.MessageBox("\n".join(lines), "mMass DPI debug", wx.OK | wx.ICON_INFORMATION)


class mMass(wx.App):
    """Run mMass run..."""

    def __init__(self, options=None):
        # documents given on the command line, opened once the frame is up
        self.startupOptions = options or cli.StartupOptions()
        self.startupPaths = set(self.startupOptions.documents)
        if self.startupOptions.session:
            self.startupPaths.add(self.startupOptions.session)
        super().__init__(False)

    # ----

    def OnInit(self):
        """Init application."""

        # set some special wx params
        mwx.appInit()

        # save changed settings together, on the GUI thread
        config.deferSaving(lambda delay, function: wx.CallAfter(wx.CallLater, delay, function))

        # init frame
        self.frame = mainFrame(None, -1, "mMass")

        # optional HiDPI diagnostics
        if os.environ.get("MMASS_DPI_DEBUG", "0") == "1":
            _show_dpi_debug(self.frame)

        # show frame
        self.SetTopWindow(self.frame)

        # library files left alone because they could not be read
        wx.CallAfter(self.frame.warnUnreadableLibraries)
        try:
            wx.GetApp().Yield()
        except Exception:
            pass

        # open documents from the command line
        options = self.startupOptions
        if options.session or options.documents:
            paths = [options.session] if options.session else []
            self.frame.onDocumentDropped(paths=paths + options.documents)

        return True

    # ----

    def OnExit(self):
        """Exit application."""

        return super().OnExit()

    # ----

    def MacOpenFile(self, fileName):
        """ "Enable drag/drop under Mac."""

        if fileName == "mmass.py":
            return

        # Cocoa also delivers command-line arguments here, which OnInit has
        # already queued (before or after this event, so compare against a
        # copy of them rather than the queued options)
        path = os.path.abspath(fileName)
        if path in self.startupPaths:
            self.startupPaths.discard(path)
            return

        self.frame.onDocumentDropped(paths=[path])

    # ----

    def openFromOtherLaunch(self, documents, session):
        """Open what a later launch of mMass asked for, and come forward.

        Called from the instance server's thread.
        """

        wx.CallAfter(self._openFromOtherLaunch, documents, session)

    def _openFromOtherLaunch(self, documents, session):
        frame = self.frame
        if not frame:
            return
        if frame.IsIconized():
            frame.Iconize(False)
        frame.Raise()
        # Wayland and Windows may refuse the focus; then at least flash
        frame.RequestUserAttention()

        paths = ([session] if session else []) + list(documents)
        if paths:
            frame.onDocumentDropped(paths=paths)

    # ----

    def MacReopenApp(self):
        """Called when the doc icon is clicked."""

        try:
            self.GetTopWindow().Raise()
        except Exception:
            pass

    # ----


def run(options, server=None):
    """Start the GUI and open the documents given as cli.StartupOptions.

    server is the instance.Server later launches of mMass hand their files
    to (see mmass_app.instance), or None.
    """

    _filter_benign_gtk_warnings()
    _setup_faulthandler()

    app = mMass(options)
    if server is not None:
        server.attach(app.openFromOtherLaunch)
    try:
        app.MainLoop()
    finally:
        if server is not None:
            server.close()
