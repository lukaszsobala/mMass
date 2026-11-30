"""Entry point of the mmass command.

Only the arguments are parsed here. The GUI (gui_app) and the converter are
imported once it is known which one is wanted, so --help answers at once and a
conversion or batch processing never starts the GUI.
"""

import multiprocessing
import os
import sys

from mmass_app import cli


def restore_library_path(environ=os.environ):
    """Give programs mMass starts the user's LD_LIBRARY_PATH back.

    The PyInstaller bootloader of the Linux packages puts the bundle first on
    LD_LIBRARY_PATH (saving any earlier value as LD_LIBRARY_PATH_ORIG), and
    child processes inherit it: the browser or PDF viewer mMass opens would
    then load the bundle's libgomp, libpython, wx, ... instead of their own.
    The dynamic loader reads the variable only at startup, so restoring it
    does not change how mMass itself finds the bundled libraries.

    PYINSTALLER_RESET_ENVIRONMENT tells a started program that is itself
    frozen with PyInstaller to ignore the _PYI_* variables it inherits.
    """

    if not (getattr(sys, "frozen", False) and sys.platform.startswith("linux")):
        return
    original = environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is None:
        environ.pop("LD_LIBRARY_PATH", None)
    else:
        environ["LD_LIBRARY_PATH"] = original
    environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"


def main(argv=None):
    # A frozen build starts multiprocessing's helper processes (the resource
    # tracker, the forkserver) by running its own executable again. Without
    # this call that copy parses the helper's command line as mMass arguments
    # and opens a second, empty window. PyInstaller's runtime hook makes it
    # run the helper and exit; in a normal run it does nothing.
    multiprocessing.freeze_support()
    restore_library_path()
    if argv is None:
        argv = sys.argv[1:]

    if argv[:1] in ([cli.CONVERT_COMMAND], [cli.PROCESS_COMMAND]):
        options = cli.parse_convert_args(argv[1:], command=argv[0])

        from mmass_app import convert

        return convert.run(options)

    if argv[:1] == [cli.CLUSTER_COMMAND]:
        options = cli.parse_cluster_args(argv[1:])

        from mmass_app import cluster

        return cluster.run(options)

    options = cli.parse_args(argv)

    # hand the files to an mMass already running, before importing the GUI
    server = None
    if not options.newInstance:
        from mmass_app import instance

        server = instance.claim(options)
        if server == instance.FORWARDED:
            return 0

    from mmass_app import gui_app

    return gui_app.run(options, server)


if __name__ == "__main__":
    sys.exit(main())
