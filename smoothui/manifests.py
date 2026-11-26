"""Smooth UI's build versions (e.g. v0.3.2-120fps) and its release manifests (manifests/<version>.json),
as the build tools write them and the merger reads them. Light: the merger's launch check imports it.

A manifest is read through ReleaseManifest, FileRecord and Report: views of the JSON as loaded, which
convert nothing on loading and never rewrite it, with properties for what the code reads and the defaults
for older manifests. Their data is the dict as written, for anything else (e.g. the per-sprite records).
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .common import normalize_version
from .paths import FROZEN, MANIFEST_DIR, MANIFEST_DIRS, REPO_ROOT
from .requires import fix_requirement

# A build's version: the base version (created_mod_version in config.toml), then the frame rate
BUILD_VERSION = re.compile(r"(v.+?)-(\d+)fps")
# A base version: numbers, then an optional suffix, e.g. v0.3, v0.3.1, v0.3.2dev, v0.3beta
VERSION = re.compile(r"v(\d+(?:\.\d+)*)([a-z][a-z0-9]*)?")
# Versions with the same numbers, from least to most recent; other suffixes come before these
SUFFIXES = ("beta", "dev", "")
# The frame rate of manifests from before the 60 and 120 fps builds
OLD_MANIFEST_FPS = 120
# The frame rates of a release's builds, in the order they are built and reported
RELEASE_FPS = (120, 60)


def build_version(base_version, fps):
    """The version of a build at fps, e.g. v0.3-60fps"""
    return f"{normalize_version(base_version)}-{fps}fps"

def split_build_version(version):
    """(base version, fps) for a build's version (see build_version); fps is None for versions
    without a frame rate (manifests from before the 60 and 120 fps builds)"""
    version = normalize_version(version)
    match = BUILD_VERSION.fullmatch(version)
    return (match[1], int(match[2])) if match else (version, None)

def version_key(version):
    """Sort key for versions like v0.3.1, v0.3beta or v0.3-60fps (the frame rate is ignored; see
    build_fps), and other mods' versions like v1.55; None if it isn't one. The numbers compare as
    integers (v0.3.10 comes after v0.3.9), then the suffix (see SUFFIXES)."""
    match = VERSION.fullmatch(split_build_version(version)[0])
    if not match:
        return None
    suffix = match[2] or ""
    return tuple(int(number) for number in match[1].split(".")), SUFFIXES.index(suffix) if suffix in SUFFIXES else -1

def known_version_key(version):
    """version_key of a version known to be one (ValueError if it isn't)"""
    key = version_key(version)
    if key is None:
        raise ValueError(f"not a version: {version}")
    return key

def is_dev_version(version):
    key = version_key(version)
    return key is not None and key[1] == SUFFIXES.index("dev")

def build_fps(version):
    """The frame rate of the build a version names"""
    return split_build_version(version)[1] or OLD_MANIFEST_FPS

def release_manifest_paths():
    """{version: path} of every release manifest (<version>.json) in MANIFEST_DIRS. A version found in
    several of them (a downloaded copy of one the tool also ships) uses the copy built last."""
    def created_at(path):
        manifest = load_manifest(path)
        return (manifest.created_at if manifest else None) or ""
    found = {}
    for directory in MANIFEST_DIRS:
        for path in directory.glob("*.json"):
            if path.stem not in found or created_at(path) > created_at(found[path.stem]):
                found[path.stem] = path
    return found

def release_manifests(fps):
    """(version, path) of each release manifest of a build at fps, oldest first"""
    found = [(version, path) for version, path in release_manifest_paths().items()
             if version_key(version) is not None and build_fps(version) == fps]
    return sorted(found, key=lambda item: known_version_key(item[0]))

def latest_manifests():
    """{fps: path} of the most recent release manifest at each release frame rate, dev builds included"""
    return {fps: manifests[-1][1] for fps in RELEASE_FPS if (manifests := release_manifests(fps))}

def manifest_path(version):
    """Where build-main.py writes a mod release's manifest: manifests/<version>.json"""
    return MANIFEST_DIR / f"{normalize_version(version)}.json"

def load_manifest(version_or_path) -> ReleaseManifest | None:
    """A release manifest, given a release's version (see release_manifest_paths) or a path to it; None if
    it doesn't exist"""
    if str(version_or_path).endswith(".json"):
        path = Path(version_or_path)
    else:
        path = release_manifest_paths().get(normalize_version(version_or_path))
    if path is None or not path.is_file():
        return None
    return ReleaseManifest(read_manifest(path))

def read_manifest(path):
    """The JSON of the manifest at path, which must exist (for a release manifest: ReleaseManifest.read)"""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class GameCopy(StrEnum):
    """What a release does with the game's own copy of a file (a record's "game_copy"; see the "game copy:"
    setting in build/profile.py). Mods' copies are patched whatever it is."""
    SHIPPED = "shipped"
    MERGER_ONLY = "merger-only"     # only the merger builds it (a group such as the HUD)
    UNUSED = "unused"               # the release doesn't ship it: only mods' copies are patched


class FixOutcome(StrEnum):
    """A fix's "result" in its report record"""
    APPLIED = "applied"
    NOT_NEEDED = "not needed"       # the file has no bug to fix (fixed in this version of it)
    CANT_APPLY = "can't apply"      # the file isn't as the fix expects


@dataclass(frozen=True, slots=True)
class FixRecord:
    """What one fix did to a file (see patcher/fixes/); to_json gives its record in the file's rescale report"""
    name: str
    outcome: FixOutcome
    matched: list[int]      # ids of the sprites it changed
    detail: str             # what it did, or why not

    @classmethod
    def from_json(cls, data: dict) -> FixRecord:
        return cls(data["name"], FixOutcome(data["result"]), data["matched"], data["detail"])

    def to_json(self) -> dict:
        return {"name": self.name, "result": self.outcome, "matched": self.matched, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class Report:
    """A file's rescale report (its layout: patcher/swf_patcher/report.py), as a patch result or a release
    manifest holds it"""
    data: dict

    @property
    def old_fps(self) -> float:
        return self.data["old_fps"]

    @property
    def new_fps(self) -> float | None:
        """None if the frame rate was left unchanged"""
        return self.data["new_fps"]

    @property
    def target_fps(self) -> float:
        return self.data["target_fps"]

    @property
    def animated(self) -> bool:
        """For a file left unchanged: whether it has clips a rescale would stretch (False in reports from
        before it was recorded)"""
        return self.data.get("animated", False)

    @property
    def retime(self) -> bool:
        """False if its settings said not to retime it (see PatchSettings.retime)"""
        return self.data.get("retime", True)

    @property
    def source_fps(self) -> float | None:
        """The frame rate it was rescaled from, if its settings gave one (see PatchSettings.source_fps)"""
        return self.data.get("source_fps")

    @property
    def rules(self) -> list[dict]:
        return self.data["rules"]

    @property
    def include(self) -> list[dict]:
        return self.data["include"]

    @property
    def exclude(self) -> list[dict]:
        return self.data["exclude"]

    @property
    def unmet_rules(self) -> list[dict]:
        return self.data["unmet_rules"]

    @property
    def warnings(self) -> list[dict]:
        return self.data["warnings"]

    @property
    def sprites(self) -> list[dict]:
        return self.data.get("sprites", [])

    @property
    def fixes(self) -> list[FixRecord]:
        """Empty in reports from before fixes were recorded"""
        return [FixRecord.from_json(fix) for fix in self.data.get("fixes", ())]

    @property
    def fix_names(self) -> list[str]:
        """The names of its fixes (see fixes), reading nothing else of their records"""
        return [fix["name"] for fix in self.data.get("fixes", ())]


@dataclass(frozen=True, slots=True)
class FileRecord:
    """A release manifest's record of one file (see build/shared.py's write_manifest)"""
    data: dict

    @property
    def fps(self) -> float:
        """The frame rate it was patched to"""
        return self.data["fps"]

    @property
    def group(self) -> str | None:
        """The group of files it is in (see build/profile.py's Group), if any"""
        return self.data.get("group")

    @property
    def game_copy(self) -> GameCopy:
        """Format 1 manifests have no "game_copy", and none of them has unused files: "shipped": false there
        means merger-only."""
        if value := self.data.get("game_copy"):
            return GameCopy(value)
        return GameCopy.SHIPPED if self.data.get("shipped", True) else GameCopy.MERGER_ONLY

    @property
    def report(self) -> Report:
        """Its rescale report (empty in manifests from before the 60 and 120 fps builds that lack one)"""
        return Report(self.data.get("report", {}))

    @property
    def source_size(self) -> int | None:
        return self.data.get("source_size")

    @property
    def source_crc32(self) -> int | None:
        """None in manifests from before it was recorded"""
        return self.data.get("source_crc32")

    @property
    def source_sha256(self) -> str:
        return self.data["source_sha256"]

    @property
    def output_size(self) -> int:
        return self.data["output_size"]

    @property
    def output_crc32(self) -> int | None:
        """None in manifests from before it was recorded"""
        return self.data.get("output_crc32")

    @property
    def output_swf_sha256(self) -> str:
        return self.data["output_swf_sha256"]


@dataclass(frozen=True, slots=True)
class ReleaseManifest:
    """A release manifest (see build/shared.py's write_manifest)"""
    data: dict

    @classmethod
    def read(cls, path) -> ReleaseManifest:
        """The manifest at path, which must exist"""
        return cls(read_manifest(path))

    @property
    def version(self) -> str:
        """The build's version, e.g. v0.3.2-120fps"""
        return self.data["created_mod_version"]

    @property
    def fps(self) -> int | None:
        """The build's frame rate; None for manifests from before the 60 and 120 fps builds"""
        return self.data.get("fps")

    @property
    def format(self) -> int:
        """Its manifest_format (see MANIFEST_FORMAT)"""
        return self.data.get("manifest_format", 1)

    @property
    def created_at(self) -> str | None:
        return self.data.get("created_at")

    @property
    def requires(self) -> set[str]:
        """What the release requires of the merger (see requires.py). Manifests from before "requires" only
        need the fixes their reports name."""
        if "requires" in self.data:
            return set(self.data["requires"])
        return {fix_requirement(name) for record in self.files.values() for name in record.report.fix_names}

    @property
    def groups(self) -> dict[str, dict]:
        """{group: the settings of its files} (see patcher/release_patch.py's group_record)"""
        return self.data.get("groups", {})

    @property
    def files(self) -> dict[str, FileRecord]:
        """{path as recorded: its record}"""
        return {path: FileRecord(record) for path, record in self.data["files"].items()}

    @property
    def shipped_files(self) -> dict[str, FileRecord]:
        """The records of the files the release ships. Its manifest also records files it doesn't ship (see
        FileRecord.game_copy): those only the merger builds, and those only mods use."""
        return {path: record for path, record in self.files.items() if record.game_copy is GameCopy.SHIPPED}

    @property
    def compat_files(self) -> dict[str, FileRecord]:
        """The records of the files that compat patches patch mods' copies of: all but the merger-only ones
        (a group such as the HUD, which only the merger builds, as it must be patched whole)"""
        return {path: record for path, record in self.files.items() if record.game_copy is not GameCopy.MERGER_ONLY}

# The format of the release manifests this code writes and can read (their "manifest_format"; one without
# it is format 1). A merger that gets a manifest of a newer format (shipped with a newer Smooth UI, or
# downloaded) must be updated before it can patch for that release. New fixes and settings don't need
# it: a manifest's "requires" lists them, and a merger refuses one it doesn't know the same way (see
# requires.py). Increase it for changes "requires" can't tell: a patcher change that patches files
# differently, new syntax in an existing setting, or a manifest laid out differently.
# Format 2: each file's "game_copy" replaces "shipped" (older mergers would patch the game's copies of unused
# files), and the patcher finds fewer warnings in the game's code, so older mergers would show the ones
# the manifest no longer records.
MANIFEST_FORMAT = 2

# Which build a Smooth UI mod folder holds (its version and frame rate), next to content\ (the game only
# reads content\). The merger identifies the installed build by it, checked against that build's manifest.
BUILD_RECORD = "smoothui_build.json"

def patcher_commit():
    """(commit, uncommitted) for the code doing the build: the git commit hash of this checkout, and
    whether tracked files have uncommitted changes, other than the manifests (a build writes them: the 60 fps
    build would see the 120 fps one's). (None, None) if git can't tell (e.g. no checkout)."""
    if FROZEN:
        return None, None   # no checkout, and the tool's folder may be inside someone else's
    def git(*args):
        # --no-optional-locks: don't let `git status` refresh the index, so nothing is written
        return subprocess.run(["git", "--no-optional-locks", *args], cwd=REPO_ROOT,
                              capture_output=True, text=True, check=True).stdout.strip()
    try:
        return git("rev-parse", "HEAD"), bool(git("status", "--porcelain", "--untracked-files=no", "--", ".",
                                                  ":(exclude)manifests"))
    except (OSError, subprocess.CalledProcessError):
        return None, None
