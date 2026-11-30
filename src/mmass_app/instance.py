"""One mMass window per user: later launches hand their files to it.

Windows and Linux open a double-clicked file by starting mMass again with
the file's path. Before the GUI is imported (which takes seconds), a launch
tries to hand its files to an mMass already running and exits; the running
one opens them and comes to the front. A launch without files just brings
the running window forward. Only when no mMass answers does the launch start
the GUI, listening for later launches itself. `mmass --new-instance` starts
a separate mMass.

The instances talk over a local socket, a Unix domain socket in a directory
only the user can enter, or a named pipe on Windows (which other users
cannot write to). A request is one JSON message,
{"documents": [...], "session": ...}, answered by b"ok"; nothing is
unpickled. Separate config folders (MMASS_CONFIG_DIR) are separate
instances.

This module imports neither wx nor the GUI.
"""

import errno
import getpass
import hashlib
import importlib.util
import json
import os
import stat
import sys
import tempfile
import threading
import time
from multiprocessing.connection import Client, Listener

# how long a launch waits for the running mMass to take its files; it may be
# busy (reading a large run) and only answers between events
ACK_TIMEOUT = 20.0

# a request is a few paths
MAX_REQUEST = 1 << 20

ACK = b"ok"


def _user():
    try:
        return getpass.getuser()
    except Exception:
        return str(os.getuid()) if hasattr(os, "getuid") else "user"


def _defaultConfigFolder():
    """The config folder gui.config uses without MMASS_CONFIG_DIR.

    gui.config itself is not imported here: importing it starts reading (and
    may rewrite) the settings of the mMass that is running.
    """

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        return os.path.join(appdata, "mMass") if appdata else _legacyWindowsFolder()
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/mMass")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if not xdg or not os.path.isabs(xdg):
        xdg = os.path.expanduser("~/.config")
    return os.path.join(xdg, "mmass")


def _legacyWindowsFolder():
    """gui.config.get_legacy_windows_config_dir, without importing gui.config."""

    spec = importlib.util.find_spec("gui")  # finds the package, runs nothing
    if spec is None or not spec.submodule_search_locations:
        return os.path.expanduser("~/mMass")
    package = os.path.realpath(list(spec.submodule_search_locations)[0])

    confdir = os.path.sep
    for folder in package.split(os.path.sep)[:-1]:
        path = os.path.join(confdir, folder)
        if os.path.isdir(path):
            confdir = path
        if os.path.isfile(path):
            break
    return os.path.join(confdir, "configs")


def _configFolder():
    """The config folder in effect, spelled the same however it was given."""

    override = os.environ.get("MMASS_CONFIG_DIR")
    folder = os.path.expanduser(override) if override else _defaultConfigFolder()
    return os.path.normcase(os.path.realpath(folder))


def address():
    """(address, family) the running mMass of this user listens at."""

    # one instance per config folder, whether it is named by MMASS_CONFIG_DIR
    # or is the default one, and wherever mMass is started from
    key = "%s\0%s" % (_user(), _configFolder())
    tag = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]

    if sys.platform == "win32":
        return r"\\.\pipe\mmass-%s" % tag, "AF_PIPE"

    # XDG_RUNTIME_DIR is private to the user already; elsewhere make a folder
    # only the user can enter (a Unix socket path holds about 100 bytes)
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not base or not os.path.isdir(base):
        base = tempfile.gettempdir()
    folder = os.path.join(base, "mmass-%s" % (os.getuid() if hasattr(os, "getuid") else _user()))
    return os.path.join(folder, "%s.sock" % tag), "AF_UNIX"


def _checkPrivate(folder):
    """Refuse a socket folder another user made or could enter."""

    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode):  # a link is refused too (lstat)
        raise OSError("%s is not a folder" % folder)
    if hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise OSError("%s is not private" % folder)


def _privateFolder(path):
    """Make the socket's folder, refusing one another user could enter."""

    folder = os.path.dirname(path)
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    _checkPrivate(folder)


def _request(options):
    return json.dumps(
        {"documents": list(options.documents), "session": options.session}
    ).encode("utf-8")


def forward(options):
    """Hand the launch's files to a running mMass. Whether one took them."""

    path, family = address()

    # never send paths to a socket someone else could have put there
    if family == "AF_UNIX":
        try:
            _checkPrivate(os.path.dirname(path))
        except OSError:
            return False

    try:
        connection = Client(path, family=family)
    except (OSError, EOFError):
        return False

    try:
        # Windows lets a process take the foreground only when allowed to
        if sys.platform == "win32":
            try:
                import ctypes

                ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
            except Exception:
                pass
        connection.send_bytes(_request(options))
        if not connection.poll(ACK_TIMEOUT):
            return False
        return connection.recv_bytes(16) == ACK
    except (OSError, EOFError):
        return False
    finally:
        connection.close()


class Server:
    """Listens for later launches of mMass and keeps what they asked for.

    Requests that arrive before the window is up are kept and handed over by
    attach(); later ones go to the handler as they come, from the server's
    thread (the handler must pass them to the GUI thread itself).
    """

    def __init__(self, listener, lockPath=None):
        self._listener = listener
        self._lockPath = lockPath
        self._lock = threading.Lock()
        self._pending = []
        self._handler = None
        self._closed = False
        self._thread = threading.Thread(target=self._serve, name="mmass-instance", daemon=True)
        self._thread.start()

    def attach(self, handler):
        """Pass requests, as (documents, session), to handler from now on."""

        with self._lock:
            self._handler = handler
            pending, self._pending = self._pending, []
        for request in pending:
            handler(*request)

    def close(self):
        self._closed = True
        # closing a Unix listener removes its path after closing the socket;
        # under the lock, no launch can take the dying socket for a dead one
        # and have its replacement removed
        try:
            with _Locked(self._lockPath):
                self._listener.close()
        except OSError:
            pass

    def _serve(self):
        while not self._closed:
            try:
                connection = self._listener.accept()
            except (OSError, EOFError):
                if self._closed:
                    return
                continue
            try:
                self._receive(connection)
            except Exception:
                pass  # one bad request must not stop the listener
            finally:
                connection.close()

    def _receive(self, connection):
        if not connection.poll(5.0):
            return
        data = json.loads(connection.recv_bytes(MAX_REQUEST).decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("documents", []), list):
            return
        documents = [path for path in data.get("documents", []) if isinstance(path, str)]
        session = data.get("session")
        session = session if isinstance(session, str) else None

        with self._lock:
            handler = self._handler
            if handler is None:
                self._pending.append((documents, session))
        if handler is not None:
            handler(documents, session)
        connection.send_bytes(ACK)


def _inUse(exc):
    """Whether creating a listener failed because one is there already."""

    if sys.platform == "win32":
        # ERROR_ACCESS_DENIED for a first pipe instance that exists, or
        # ERROR_PIPE_BUSY
        return getattr(exc, "winerror", None) in (5, 231)
    return exc.errno == errno.EADDRINUSE


def _lockPath():
    """The lock file serialising the Unix socket's bind and removal."""

    path, family = address()
    return path + ".lock" if family == "AF_UNIX" else None


class _Locked:
    """Hold the exclusive lock on a lock file (no-op without one)."""

    def __init__(self, path):
        self._path = path
        self._file = None

    def __enter__(self):
        if self._path is not None:
            import fcntl

            self._file = open(self._path, "a")
            fcntl.flock(self._file, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc_info):
        if self._file is not None:
            self._file.close()  # releases the lock
        return False


def _listen():
    """A Listener at this user's address, or None if one is there already.

    On Unix the whole of it runs under a lock in the private folder: a socket
    is bound before it listens, and one left by a crash is replaced by
    removing it, so two launches at once could otherwise each take the other
    for a dead socket and both listen.
    """

    path, family = address()
    if family == "AF_UNIX":
        _privateFolder(path)
    with _Locked(_lockPath()):
        try:
            return Listener(path, family=family)
        except OSError as exc:
            # anything but "taken" means no instance can listen here
            if not _inUse(exc):
                raise
        if family != "AF_UNIX":
            return None

        # taken: by a live mMass (the caller hands the files over), or by a
        # socket an mMass that crashed left behind, which answers nobody
        try:
            Client(path, family=family).close()
        except ConnectionRefusedError:
            try:
                os.unlink(path)
                return Listener(path, family=family)
            except OSError:
                return None
        except OSError:
            return None
        return None


# claim(): a running mMass took the launch's files
FORWARDED = "forwarded"


def claim(options):
    """Become the mMass that later launches talk to, or hand them over.

    Returns a Server for the GUI to attach to; FORWARDED when a running
    mMass took the launch's files, and the launch should exit; or None when
    there is no way to talk to other instances, and the GUI starts on its
    own.
    """

    # several launches at once (Explorer opens one process per selected
    # file): one wins the address, the others hand their files to it
    for _attempt in range(50):
        if forward(options):
            return FORWARDED
        try:
            listener = _listen()
        except OSError:
            return None
        if listener is not None:
            return Server(listener, _lockPath())
        time.sleep(0.1)
    return None
