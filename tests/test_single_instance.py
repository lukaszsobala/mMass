"""One mMass per user: later launches hand their files to the running one.

These run without wx: mmass_app.instance is the part of the launcher that
decides, before the GUI is imported, whether to start it. Each test has its
own config folder, and with it its own address.
"""

import os
import socket
import stat
import sys
import threading
import types

import pytest

from mmass_app import app, cli, instance


@pytest.fixture
def own_address(tmp_path, monkeypatch):
    monkeypatch.setenv("MMASS_CONFIG_DIR", str(tmp_path / "config"))
    if sys.platform != "win32":
        # a short private folder: the system's temporary folder may be long
        runtime = tmp_path / "run"
        runtime.mkdir(mode=0o700)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    servers = []
    yield servers
    for server in servers:
        server.close()


def _claim(options, servers):
    result = instance.claim(options)
    if isinstance(result, instance.Server):
        servers.append(result)
    return result


def _serve(servers):
    server = _claim(_options(), servers)
    assert isinstance(server, instance.Server)
    return server


def _options(*documents, session=None):
    return cli.StartupOptions(documents=list(documents), session=session)


def test_the_first_launch_listens(own_address):
    assert isinstance(_claim(_options(), own_address), instance.Server)


def test_a_later_launch_hands_over_its_files(own_address):
    server = _serve(own_address)
    received = []
    done = threading.Event()
    server.attach(lambda documents, session: (received.append((documents, session)), done.set()))

    assert _claim(_options("/data/a.mzML", "/data/b.msd", session="/data/s.mses"), own_address) == instance.FORWARDED

    assert done.wait(5)
    assert received == [(["/data/a.mzML", "/data/b.msd"], "/data/s.mses")]


def test_a_launch_without_files_still_raises_the_window(own_address):
    server = _serve(own_address)
    received = []
    done = threading.Event()
    server.attach(lambda documents, session: (received.append((documents, session)), done.set()))

    assert _claim(_options(), own_address) == instance.FORWARDED

    assert done.wait(5)
    assert received == [([], None)]


def test_requests_before_the_window_is_up_are_kept(own_address):
    server = _serve(own_address)

    # several launches at once, while the first one is still starting
    for name in ("a", "b", "c"):
        assert instance.forward(_options("/data/%s.mzML" % name))

    received = []
    server.attach(lambda documents, session: received.append(documents))
    assert received == [["/data/a.mzML"], ["/data/b.mzML"], ["/data/c.mzML"]]


def test_simultaneous_launches_make_one_listener(own_address):
    results = []

    def launch(name):
        results.append(_claim(_options("/data/%s.mzML" % name), own_address))

    threads = [threading.Thread(target=launch, args=(str(n),)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    servers = [r for r in results if isinstance(r, instance.Server)]
    assert len(servers) == 1
    assert results.count(instance.FORWARDED) == 5


def test_no_running_mmass_takes_nothing(own_address):
    assert instance.forward(_options("/data/a.mzML")) is False


def test_separate_config_folders_are_separate_instances(tmp_path, monkeypatch):
    monkeypatch.setenv("MMASS_CONFIG_DIR", str(tmp_path / "one"))
    first = instance.address()
    monkeypatch.setenv("MMASS_CONFIG_DIR", str(tmp_path / "two"))

    assert instance.address() != first


def test_the_address_does_not_depend_on_where_mmass_starts(tmp_path, monkeypatch):
    monkeypatch.delenv("MMASS_CONFIG_DIR", raising=False)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    monkeypatch.chdir(tmp_path / "a")
    first = instance.address()
    monkeypatch.chdir(tmp_path / "b")

    assert instance.address() == first


def _defaultFolder(tmp_path, monkeypatch):
    """Point the user's default config folder into tmp_path; return it."""

    if sys.platform == "win32":
        monkeypatch.setenv("APPDATA", str(tmp_path))
        return tmp_path / "mMass"
    if sys.platform == "darwin":
        monkeypatch.setenv("HOME", str(tmp_path))
        return tmp_path / "Library" / "Application Support" / "mMass"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path / "mmass"


def test_the_default_folder_named_explicitly_is_the_same_instance(tmp_path, monkeypatch):
    default = _defaultFolder(tmp_path, monkeypatch)
    default.mkdir(parents=True)
    monkeypatch.delenv("MMASS_CONFIG_DIR", raising=False)
    unset = instance.address()

    monkeypatch.setenv("MMASS_CONFIG_DIR", str(default))

    assert instance.address() == unset


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_a_linked_config_folder_is_the_same_instance(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "config")
    monkeypatch.setenv("MMASS_CONFIG_DIR", str(tmp_path / "config"))
    real = instance.address()

    monkeypatch.setenv("MMASS_CONFIG_DIR", str(tmp_path / "link"))

    assert instance.address() == real


@pytest.mark.parametrize(
    "request_bytes",
    [b"not json", b"[]", b'{"documents": 1}', b'"text"', b"\xff\xfe"],
)
def test_a_malformed_request_is_ignored(own_address, request_bytes):
    server = _serve(own_address)
    received = []
    server.attach(lambda documents, session: received.append(documents))
    path, family = instance.address()

    from multiprocessing.connection import Client

    connection = Client(path, family=family)
    connection.send_bytes(request_bytes)
    connection.close()

    assert instance.forward(_options("/data/a.mzML"))
    assert received == [["/data/a.mzML"]]


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")
def test_a_socket_left_by_a_crash_is_replaced(own_address):
    path, _ = instance.address()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(path)
    stale.close()  # the file stays, nobody listens

    assert isinstance(_claim(_options(), own_address), instance.Server)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")
def test_simultaneous_launches_after_a_crash_make_one_listener(own_address):
    path, _ = instance.address()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(path)
    stale.close()
    results = []

    def launch(name):
        results.append(_claim(_options("/data/%s.mzML" % name), own_address))

    threads = [threading.Thread(target=launch, args=(str(n),)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert len([r for r in results if isinstance(r, instance.Server)]) == 1
    assert results.count(instance.FORWARDED) == 5


@pytest.mark.skipif(sys.platform == "win32", reason="Unix permissions")
def test_a_folder_others_can_enter_is_not_used(own_address):
    path, _ = instance.address()
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    os.chmod(folder, 0o755)

    assert _claim(_options(), own_address) is None
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o755


# ---------------------------------------------------------------------------
# The launcher
# ---------------------------------------------------------------------------


def test_new_instance_option():
    assert cli.parse_args(["--new-instance"]).newInstance is True
    assert cli.parse_args([]).newInstance is False


def _fake_gui(monkeypatch):
    started = []
    fake = types.ModuleType("mmass_app.gui_app")
    fake.run = lambda options, server=None: started.append((options, server)) or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mmass_app.gui_app", fake)
    return started


def test_a_forwarded_launch_never_starts_the_gui(monkeypatch):
    started = _fake_gui(monkeypatch)
    monkeypatch.setattr(instance, "claim", lambda options: instance.FORWARDED)

    assert app.main([]) == 0
    assert started == []


def test_the_first_launch_starts_the_gui_with_its_server(monkeypatch):
    started = _fake_gui(monkeypatch)
    server = object()
    monkeypatch.setattr(instance, "claim", lambda options: server)

    app.main([])

    assert started and started[0][1] is server


def test_a_new_instance_does_not_listen(monkeypatch):
    started = _fake_gui(monkeypatch)
    monkeypatch.setattr(instance, "claim", lambda options: pytest.fail("claimed"))

    app.main(["--new-instance"])

    assert started and started[0][1] is None


@pytest.mark.skipif(sys.platform == "win32", reason="Unix permissions")
def test_paths_are_never_sent_through_a_folder_others_can_enter(own_address):
    # another user made the folder and listens at the address
    path, family = instance.address()
    folder = os.path.dirname(path)
    os.makedirs(folder)
    os.chmod(folder, 0o755)

    from multiprocessing.connection import Listener

    listener = Listener(path, family=family)
    try:
        received = []
        thread = threading.Thread(target=lambda: received.append(listener.accept()), daemon=True)
        thread.start()

        assert instance.forward(_options("/secret/a.mzML")) is False
        thread.join(0.5)
        assert received == []
    finally:
        listener.close()


def test_the_legacy_windows_folder_is_the_one_gui_config_uses():
    config = pytest.importorskip("gui.config", reason="gui.config not importable in this environment")

    assert instance._legacyWindowsFolder() == config.get_legacy_windows_config_dir()


def test_a_closed_listener_makes_way_for_the_next_launch(own_address):
    first = _serve(own_address)
    first.close()

    assert isinstance(_claim(_options(), own_address), instance.Server)
