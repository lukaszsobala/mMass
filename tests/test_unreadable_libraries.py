"""A library file mMass cannot read is left as it is, never overwritten.

gui.libs loads (and used to rewrite) every library when it is imported, so each
case starts mMass's library loading in a process of its own, on a config folder
of its own. Unreadable used to mean "replace with the defaults": a references
file that a half-synced Windows partition showed as zeros, or one damaged by
hand, was gone on the next start.
"""

import json
import os
import subprocess
import sys

import pytest

pytest.importorskip(
    "gui.config", reason="gui.config not importable in this environment"
)

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

LIBRARIES = (
    "monomers",
    "modifications",
    "enzymes",
    "presets",
    "references",
    "compounds",
    "mascot",
    "differences",
)

BROKEN = b"{ not json"
ZEROS = b"\0" * 4096


def _start(configDir, code="", before=""):
    """Load the libraries as mMass does on start, then run code; give its output.

    before runs ahead of loading the libraries.
    """

    script = (
        "import json, sys\n"
        "sys.path.insert(0, %r)\n"
        "out = sys.stdout\n"
        "%s\n"
        "import mspy\n"
        "from gui import config, libs\n"
        "%s\n"
        "print(json.dumps(sorted(libs.unreadable.values())), file=out)\n"
        % (SRC, before, code)
    )
    env = dict(os.environ, MMASS_CONFIG_DIR=str(configDir))
    done = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1]), done.stderr


@pytest.mark.parametrize("name", LIBRARIES)
def test_an_unreadable_library_is_left_as_it_is(tmp_path, name):
    path = tmp_path / (name + ".json")
    path.write_bytes(BROKEN)

    unreadable, stderr = _start(tmp_path)

    assert path.read_bytes() == BROKEN
    assert unreadable == [name]
    assert "could not read the %s library" % name in stderr


def test_a_file_that_reads_as_zeros_is_left_as_it_is(tmp_path):
    # what Linux showed of a references file restored on a hibernated Windows
    path = tmp_path / "references.json"
    path.write_bytes(ZEROS)

    unreadable, _ = _start(tmp_path, "assert libs.references, 'no defaults in use'")

    assert path.read_bytes() == ZEROS
    assert unreadable == ["references"]


def test_readable_libraries_raise_no_warning(tmp_path):
    _start(tmp_path)  # first start: the defaults are written

    unreadable, stderr = _start(tmp_path)

    assert unreadable == []
    assert "could not read" not in stderr


def test_unreadable_compounds_fall_back_to_the_bundled_ones(tmp_path):
    (tmp_path / "compounds.json").write_bytes(BROKEN)

    _start(tmp_path, "assert libs.compounds, 'no compounds in use'")


@pytest.mark.parametrize(
    "name, save",
    [
        ("references", "libs.saveReferences()"),
        ("monomers", "mspy.saveMonomers(config.getLibraryPath('monomers'))"),
    ],
)
def test_saving_keeps_a_copy_of_the_unreadable_file(tmp_path, name, save):
    path = tmp_path / (name + ".json")
    path.write_bytes(BROKEN)

    unreadable, stderr = _start(tmp_path, "assert %s" % save)

    kept = list(tmp_path.glob(name + ".json.unreadable-*"))
    assert len(kept) == 1 and kept[0].read_bytes() == BROKEN
    json.loads(path.read_text(encoding="utf-8"))
    assert unreadable == []
    assert "was kept as" in stderr


def test_only_the_first_save_keeps_a_copy(tmp_path):
    (tmp_path / "references.json").write_bytes(BROKEN)

    _start(tmp_path, "libs.saveReferences(); libs.saveReferences()")

    assert len(list(tmp_path.glob("references.json.unreadable-*"))) == 1


def test_an_earlier_copy_is_never_replaced(tmp_path):
    # another mMass sharing the file kept a copy in the same second
    (tmp_path / "references.json").write_bytes(BROKEN)
    stamp = "references.json.unreadable-20261130-120000"
    (tmp_path / stamp).write_bytes(b"earlier copy")
    (tmp_path / (stamp + "-1")).write_bytes(b"another earlier copy")

    _start(
        tmp_path,
        "libs.time.strftime = lambda form: '.unreadable-20261130-120000'\n"
        "assert libs.saveReferences()",
    )

    assert (tmp_path / stamp).read_bytes() == b"earlier copy"
    assert (tmp_path / (stamp + "-1")).read_bytes() == b"another earlier copy"
    assert (tmp_path / (stamp + "-2")).read_bytes() == BROKEN


def test_a_copy_that_fails_on_closing_is_removed(tmp_path):
    # the disk fills up during the last flush
    (tmp_path / "references.json").write_bytes(BROKEN)
    earlier = tmp_path / "references.json.unreadable-20261130-120000"
    earlier.write_bytes(b"earlier copy")

    _start(
        tmp_path,
        "import io\n"
        "class Full(io.FileIO):\n"
        "    def close(self):\n"
        "        super().close()\n"
        "        raise OSError(28, 'No space left on device')\n"
        "def fake(path, mode='r', *args, **kwargs):\n"
        "    return Full(path, mode.replace('b', '')) if 'x' in mode "
        "else open(path, mode, *args, **kwargs)\n"
        "libs.open = fake\n"
        "libs.time.strftime = lambda form: '.unreadable-20261130-120000'\n"
        "assert not libs.saveReferences()",
    )

    assert sorted(p.name for p in tmp_path.glob("references.json.unreadable-*")) == [
        earlier.name
    ]
    assert earlier.read_bytes() == b"earlier copy"
    assert (tmp_path / "references.json").read_bytes() == BROKEN


def test_no_stderr_does_not_stop_the_start(tmp_path):
    # a windowed Windows build runs with sys.stderr set to None
    (tmp_path / "references.json").write_bytes(BROKEN)

    unreadable, _ = _start(
        tmp_path,
        "assert libs.saveReferences()",
        before="sys.stderr = None",
    )

    assert unreadable == []
    assert len(list(tmp_path.glob("references.json.unreadable-*"))) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_a_linked_library_and_its_target_are_kept(tmp_path):
    # the user's references.json links to a shared folder
    shared = tmp_path / "shared"
    shared.mkdir()
    target = shared / "references.json"
    target.write_bytes(BROKEN)
    config = tmp_path / "config"
    config.mkdir()
    (config / "references.json").symlink_to(target)

    unreadable, _ = _start(config)
    assert unreadable == ["references"]
    assert target.read_bytes() == BROKEN

    _start(config, "assert libs.saveReferences()")
    assert (config / "references.json").is_symlink()
    kept = list(shared.glob("references.json.unreadable-*"))
    assert len(kept) == 1 and kept[0].read_bytes() == BROKEN


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="Unix permissions as a normal user",
)
def test_nothing_is_written_when_no_copy_can_be_kept(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    target = shared / "references.json"
    target.write_bytes(BROKEN)
    config = tmp_path / "config"
    config.mkdir()
    (config / "references.json").symlink_to(target)
    target.chmod(0o666)
    shared.chmod(0o555)  # no new files beside it
    try:
        _start(config, "assert not libs.saveReferences()")
    finally:
        shared.chmod(0o755)

    assert target.read_bytes() == BROKEN
