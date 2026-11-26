"""Where the code finds its files.

Run from the repo (the command-line tools), everything is relative to the repo root. Frozen (built by
build-tools.py), the tool is one folder: the exes, with the files we ship next to them (manifests\\,
licenses\\), the user's data in data\\, and the files the exes need. Files that belong to a module (e.g. a
fix's .abc) are found relative to that module instead, which works either way.
"""

import sys
from pathlib import Path

# Nuitka defines __compiled__ in every module it compiles
FROZEN = "__compiled__" in globals()

# The folder holding the exes when frozen, else the repo root. Never the current directory: mod managers
# and Steam start the tool from anywhere.
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parents[1]

# For files only the command-line tools use (config/, assets/, their output). A frozen tool
# has no repo, so these don't exist there.
REPO_ROOT = APP_DIR

# The reviews of patcher warnings in the game's code (see patcher/reviewed_warnings.py)
REVIEWED_WARNINGS = REPO_ROOT / "config" / "reviewed_warnings.txt"

# Release manifests: shipped with the tool; written by build-main.py --make-release
MANIFEST_DIR = APP_DIR / "manifests"

# The user's data: settings, logs, build cache. Release zips never contain it, so unpacking a new version
# over the old one keeps it.
DATA_DIR = APP_DIR / "data"

# Where release manifests are read from. A frozen tool also reads those downloaded since it was released.
MANIFEST_DIRS = (MANIFEST_DIR, DATA_DIR / "manifests") if FROZEN else (MANIFEST_DIR,)


def shown_path(path: Path) -> Path:
    """path relative to REPO_ROOT if it is inside it, for messages and manifests"""
    return path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
