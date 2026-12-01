#!/usr/bin/env python3
"""Tiny entry point so PyInstaller can build a standalone streamlink.exe
sidecar for the Clip Watcher bundle.

Why a sidecar: the Live worker shells out to a `streamlink` binary on
PATH (clip_watcher.py resolves it with shutil.which). A pip console
script cannot just be copied — it needs its package — so the bundle
builds streamlink as a second PyInstaller exe from the same venv.
The frozen GUI prepends the bundle folder to PATH, so this sidecar
is found first.

Windows smoke test (must pass on the first real build):
    dist\\ClipWatcher\\streamlink.exe --version
must print a version and exit 0.
"""
import sys


def _main():
    try:
        from streamlink_cli.main import main
    except ImportError:  # older streamlink layout
        from streamlink.cli.main import main
    return main()


if __name__ == "__main__":
    sys.exit(_main())
