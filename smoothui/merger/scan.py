"""Scan the installed mods: for each file the installed Smooth UI build patches, which mod's copy the game
loads (see load_order.py), and what keeps a mod or file from being patched. For the files only the merger
builds (game copy "merger-only", see manifests.GameCopy), the game's own copy is the one to patch where no
mod changes the file; a file a mod adds to a group's folder is the group's too (see Scan.group_of). Files that
only mods use (game copy "unused") are left out where no mod has them. At a frame rate other than the
installed build's (see Scan.target_fps), every file but those is built like the merger-only ones: Smooth UI's
own copies are for its own rate. So is a file whose game copy isn't the one the installed build was made from
(a game update since its release). A mod another tool builds at game start isn't a source, nor in the load
order (see GameStartTool).

Read-only, and reads only bundles' tables of contents (except to compare two copies of a file within one
mod). It must work through MO2's virtual file system, where exists() and is_dir() often say no for files
that are there: folders are listed with os.scandir, and files are opened rather than checked.
"""

from __future__ import annotations

import logging
import os
import posixpath
import re
import subprocess
import sys
from dataclasses import dataclass, field
from enum import Enum
from functools import cmp_to_key
from pathlib import Path
from typing import NamedTuple

from .. import mod_reviews
from ..common import IN_WSL, SmoothUIError, fail, profile_key, to_native, to_windows
from ..manifests import FileRecord, GameCopy
from ..mod_reviews import ModReviews
from ..requires import OPTIONAL_FIXES
from ..witcher3.bundle import read_toc
from ..witcher3.game_files import game_files
from ..witcher3.mod_bundles import read_bundle_tocs
from ..witcher3.mods_settings import ModSettings, read_mods_settings
from ..witcher3.source_file import SourceFile
from .installed import Installed, installed_build, is_smoothui_folder
from .load_order import Mod, compare, load_order, make_mods, undetermined_for
from .screens import file_name, screen_name
from .status import FromGame

log = logging.getLogger(__name__)

# The merger's own package (the name isn't final)
PACKAGE_FOLDER = "mod0000_SmoothUI_MergedPatches"
# Script Merger's mod: scripts and text files only, so it may load before the package
SCRIPT_MERGER_FOLDER = "mod0000_MergedFiles"
# Compat patches built by build-compat.py (see compat.py's mod_folder_name); the short name is accepted too
COMPAT_PATCH = re.compile(r"mod000_SmoothUI(Remastered)?_.+_Compat", re.IGNORECASE | re.DOTALL)
# The longest path of a mod's file (its metadata.store or a bundle) known to load properly. Seen in game: a
# mod whose metadata.store path was 259 characters loaded; one whose bundle path was 260 had its screen
# show blank, and a 255-character folder name made the game ignore the mod.
MAX_PATH_LENGTH = 259
# The game's mod.io mods: <%PUBLIC%>\mod.io\8254\mods\ (8254 is the game's id on mod.io)
MODIO_MODS = Path("mod.io", "8254", "mods")

@dataclass(frozen=True, slots=True)
class GameStartTool:
    """A tool that builds a mod at each game start, after the launcher ran, from the copies the game would load
    without that mod (the package's, where it holds them). For example: UIXL.
    So the mod must load before the package, and it is never a source: its copies are made from ours, and hold
    the tool's changes."""
    name: str                       # for messages
    folder: str                     # its mod's folder in Mods\ (matched in any case)
    scratch: tuple[str, ...] = ()   # the other folders in Mods\ it uses while it writes the mod: ignored too


GAME_START_TOOLS = (
    # UIXL, a script extender plugin: the screens its mods hook. It writes the mod in a .tmp folder, and
    # keeps the last one in a .old folder while it swaps them.
    GameStartTool("UIXL", "mod00000_UIXL", ("mod00000_UIXL.tmp", "mod00000_UIXL.old")),
)


class ProblemKind(Enum):
    MOD_ISSUE = "mod issue"             # a mod that can't be used, and is left out (the message says why: its
                                        # bundles can't be read, its paths are too long for the game, or it
                                        # has bundles but no metadata.store)
    UNDETERMINED = "undetermined"       # the load order doesn't decide a file's winner
    ORPHANED_COMPAT = "orphaned compat patch"   # the game loads a compat patch's copy that no other mod ships
    MODIO = "mod.io"                    # a mod.io mod ships a file we patch, or mod.io couldn't be checked
    GAME_FILES = "game files"           # the game's own copy of a file only the merger builds can't be read


@dataclass(frozen=True, slots=True)
class Problem:
    kind: ProblemKind
    message: str
    mod: str | None = None      # the mod's folder in Mods\
    file: str | None = None     # the file (profile key)


@dataclass(slots=True)
class FileResult:
    """One file the installed Smooth UI build patches (or a file a mod adds to one of its groups)"""
    path: str                                   # profile key
    shippers: list[Mod] = field(default_factory=list)   # the enabled mods shipping it, ours included, in load
                                                # order: the first one's copy is the one the game loads now
    winner: SourceFile | None = None            # the copy to patch: that of the first shipper that isn't ours
                                                # (see is_own_folder; a compat patch is already patched), or for a
                                                # file only the merger builds, the game's own copy if no other mod
                                                # ships it. None if no other mod ships a shipped file (Smooth UI's
                                                # own copy covers it) or an unused one, if undetermined, or if the
                                                # game's copy can't be read
    undetermined: list[Mod] = field(default_factory=list)   # see load_order.undetermined_for

    @property
    def loaded(self) -> Mod | None:
        """The mod whose copy the game loads now"""
        return self.shippers[0] if self.shippers else None

    @property
    def loaded_without_package(self) -> Mod | None:
        """The mod whose copy the game loads where the package doesn't hold the file"""
        return next((mod for mod in self.shippers if not is_package_folder(mod.folder)), None)

    @property
    def smoothui_first(self) -> bool:
        """Whether a mod ships it, but without the package, the game loads Smooth UI's copy. Then the package
        holds the mod's copy as it is, if it isn't merged (see builder.as_is_copies)."""
        shown = self.loaded_without_package
        return (shown is not None and is_smoothui_folder(shown.folder)
                and any(not is_own_folder(mod.folder) for mod in self.shippers))

    @property
    def hides_mod(self) -> bool:
        """Whether the game loads Smooth UI's copy now where a mod ships the file, so that mod's changes don't show"""
        return self.smoothui_first and self.loaded is not None and is_smoothui_folder(self.loaded.folder)


@dataclass(frozen=True, slots=True)
class BuiltAtStart:
    """The mod of a GameStartTool (like UIXL), found in Mods\\: not in the load order the scan works with"""
    tool: GameStartTool
    mod: Mod                    # its folder as spelled there, and its mods.settings section (enabled or not)
    files: frozenset[str]       # the files (profile keys) of those the scan looks at that it holds now
    # Those of them whose copy the game loads from another mod, as it loads before this one, now or after a
    # merge: {profile key: that mod's folder}. Then the tool's changes don't show there. Empty if the mod
    # is disabled in mods.settings.
    lost: dict[str, str] = field(default_factory=dict)


class ScreenOff(NamedTuple):
    """The user's choice not to merge a mod's copy of a screen (see game.Settings.screens_off), and what it
    was made with, to tell when merging it may work now (see state.changed_since_off; None if not known). Or
    a rule of ours doing the same (a dont-merge line, see mod_reviews.py): then it has a reason, and no copy."""
    path: str       # profile key
    mod: str        # the mod's folder
    since: str      # the date it was chosen (ISO)
    size: int | None = None         # the mod's copy: its size and CRC32 (as the package records copies)
    crc32: int | None = None
    reviews: str | None = None      # the reviews of mods' code then (mod_reviews.sha256)
    tools: str | None = None        # the version of Smooth UI Tools then
    reason: str | None = None       # None: the user's choice; else our rule's reason (mod_reviews.ALREADY_SMOOTH, ...)


@dataclass(slots=True)
class Scan:
    mods_dir: Path | None                       # the game's Mods\ folder, None if it has none
    installed: Installed
    order: list[Mod]                            # the enabled mods, in load order, ours included
    files: dict[str, FileResult]                # by profile key; empty unless installed is usable
    problems: list[Problem]
    # For an enabled Smooth UI the merger can't use: the other enabled mods that ship a .redswf file in its
    # bundles (their screens may be wrong until the merger can patch for it)
    conflicts: list[str] = field(default_factory=list)
    # {profile key: group} for the files of the build's groups (see build/profile.py's Group), and the .redswf
    # files that mods add to a group's folder (e.g. a mod's own HUD module): those play at the group's frame
    # rate too, so they are the group's files, patched with its settings (see release.with_unlisted_files)
    group_of: dict[str, str] = field(default_factory=dict)
    # The groups the user turned off (see game.groups_off): their files have no winner, so a build leaves
    # them out, and the game shows its own copies (or the mods')
    groups_off: frozenset[str] = frozenset()
    # The files the user chose not to merge, while the copy they chose that for is the one that would be
    # patched, and those that a dont-merge line of ours (see mod_reviews.py) leaves out for the mod whose copy
    # that is: {profile key: the choice or rule}. They have no winner either. One of a group's files turns off the
    # whole group (it is merged whole or not at all), so those get its choice too.
    screens_off: dict[str, ScreenOff] = field(default_factory=dict)
    # For each of those: the copy that would be patched, were it not off
    off_copies: dict[str, SourceFile] = field(default_factory=dict)
    # The reviews of mods' code (see mod_reviews.py) that the scan read: a build patches with these, and its
    # package records them
    reviews: ModReviews = field(default_factory=ModReviews)
    # The frame rates to patch for: the menus' (every file but the HUD's) and the HUD's (its group's files,
    # mods' copies too); None if the installed Smooth UI can't be used
    target_fps: int | None = None
    hud_fps: int | None = None
    # The optional fixes to apply (see requires.OPTIONAL_FIXES)
    optional_fixes: frozenset[str] = frozenset()
    # The files whose winner is the game's own copy, and why
    from_game: dict[str, FromGame] = field(default_factory=dict)
    # The mods of GAME_START_TOOLS in Mods\ (empty if the installed Smooth UI can't be used)
    built_at_start: list[BuiltAtStart] = field(default_factory=list)

    def fps_of(self, key: str) -> int:
        """The frame rate to patch a file (profile key) for (of a scan that found a usable Smooth UI)"""
        fps = self.hud_fps if self.group_of.get(key) == "hud" else self.target_fps
        assert fps is not None
        return fps

    @property
    def compat_patches(self) -> list[str]:
        """The installed compat patches (enabled ones, in load order): not needed for the files the package
        holds (see builder.compat_notes)"""
        return [mod.folder for mod in self.order if COMPAT_PATCH.fullmatch(mod.folder)]

    def removable_compat(self, held: set[str]) -> list[str]:
        """The installed compat patches whose every file the merged patches hold (profile keys): they can be
        removed. One the game still uses for a file they don't hold (a screen the merger left out) isn't."""
        return [folder for folder in self.compat_patches
                if all(key in held for key, file in self.files.items()
                       if any(mod.folder == folder for mod in file.shippers))]


def is_own_folder(name: str) -> bool:
    """Whether a mod folder is ours: Smooth UI itself, the package, or a compat patch"""
    return is_smoothui_folder(name) or is_package_folder(name) or COMPAT_PATCH.fullmatch(name) is not None


def is_package_folder(name: str) -> bool:
    return name.lower() == PACKAGE_FOLDER.lower()


def entry_needed(order: list[Mod], ours: ModSettings | None) -> bool:
    """Whether the package, with its current mods.settings section (ours; None if it has none), needs the
    entry a build writes: some enabled mod in order loads before it. Script Merger's mod may (it holds no
    .redswf files, so it never conflicts), and the package may have any valid priority, as long as it loads
    first, and its section comes before the line where game 5.02 stops reading mods.settings."""
    if ours is not None and (not ours.enabled or ours.priority is None or ours.past_stop is not None):
        return True
    package = Mod(PACKAGE_FOLDER, ours)
    return any(compare(mod, package) < 0 for mod in order
               if not is_package_folder(mod.folder) and mod.folder.lower() != SCRIPT_MERGER_FOLDER.lower())


def scan(game_path: Path, mods_settings: Path, *, groups_off=frozenset(), screens_off=(),
         target_fps: int | None = None, hud_fps: int | None = None, optional_fixes=frozenset(),
         modio_root: Path | None = None, manifests=None, reviews: ModReviews | None = None) -> Scan:
    """Scan the game's Mods\\ folder, with the load order from mods_settings (the path of mods.settings).
    groups_off: see Scan.groups_off; screens_off: the user's ScreenOffs (see Scan.screens_off); target_fps
    and hud_fps: see Scan.target_fps (None: the installed build's rate); optional_fixes: see
    Scan.optional_fixes; reviews: the reviews of mods' code, for the dont-merge lines in them (None:
    mod_reviews.load()'s), kept in Scan.reviews.

    modio_root is the folder holding mod.io's mods (default: found from %PUBLIC%); manifests ({version:
    manifest}) replace the release manifests the merger has, for tests. Fails (SmoothUIError) only if
    mods.settings can't be read; a mod that can't be read is a problem, and is left out."""
    mods_dir = _mods_dir(game_path)
    names = _list_names(mods_dir) if mods_dir else []
    ignored = {name.lower() for tool in GAME_START_TOOLS for name in (tool.folder, *tool.scratch)}
    folders = [name for name in names if name.lower() not in ignored]
    settings = read_mods_settings(mods_settings)
    if (ours := settings.get(PACKAGE_FOLDER.lower())) and ours.past_stop:
        del settings[PACKAGE_FOLDER.lower()]    # game 5.02 doesn't read it, until a build moves it
    mods = make_mods(folders, settings)
    order = load_order(mods)
    installed = installed_build(mods_dir, folders, mods, manifests)
    if reviews is None:
        reviews = mod_reviews.load()
    if not installed.usable:
        return Scan(mods_dir, installed, order, {}, [], _conflicts(mods_dir, order), groups_off=frozenset(groups_off),
                    reviews=reviews)

    assert mods_dir is not None and installed.manifest is not None     # usable: its folder in Mods\ is known
    records = {profile_key(key): record for key, record in installed.manifest.files.items()}
    keys = set(records)
    unused = {key for key, record in records.items() if record.game_copy is GameCopy.UNUSED}
    target_fps = target_fps or installed.fps
    hud_fps = hud_fps or installed.fps
    # The files built from the game's copy where no other mod ships them: {key: why} (see Scan.from_game)
    merger_only = {key: FromGame.MERGER_ONLY for key, record in records.items() if record.game_copy is GameCopy.MERGER_ONLY}
    if target_fps != installed.fps:
        merger_only = {key: FromGame.FPS for key in keys - unused} | merger_only
    off = {key for key, record in records.items() if record.group in groups_off}
    # The folders of the groups' files, but those turned off: {folder: group}
    group_dirs = {posixpath.dirname(key): record.group for key, record in records.items()
                  if record.group is not None and key not in off}
    # The build's files, and any others in its groups' folders (files that mods add to a group)
    wanted = lambda key: key in keys or posixpath.dirname(key) in group_dirs
    problems = _past_stop(mods)
    shipped = {}    # Mod: {profile key: (bundle, TocEntry)}
    mods_dir_length = windows_path_length(mods_dir)
    for mod in order:
        # The package's own problems aren't the scan's: package_state tells them, and a build replaces it
        shipped[mod] = _mod_files(mods_dir / mod.folder, mod, wanted, [] if is_package_folder(mod.folder) else problems,
                                  mods_dir_length)
    group_of = {key: record.group for key, record in records.items() if record.group is not None}
    group_of |= {key: group_dirs[posixpath.dirname(key)] for mod, found in shipped.items() if not is_own_folder(mod.folder)
                 for key in found if key not in keys}
    # The game's copies of the shipped files too (only their TOC entries), to tell a game update
    optional = {key for fix in optional_fixes for key in OPTIONAL_FIXES[fix]} & (keys - unused)
    game = _game_copies(game_path, keys - unused - off, (merger_only.keys() | optional) - off, problems)
    merger_only |= {key: FromGame.GAME for key, copy in game.items() if key not in merger_only and _game_updated(records[key], copy)}
    merger_only |= {key: FromGame.OPTIONAL for key in optional if key not in merger_only}

    files = {}
    for key in sorted(group_of.keys() | keys):
        shippers = [mod for mod in order if key in shipped[mod]]
        if key in unused and not shippers:
            continue    # nothing to patch, and nothing to say
        result = files[key] = FileResult(key, shippers)
        others = [mod for mod in result.shippers if not is_own_folder(mod.folder)]
        result.undetermined = undetermined_for(others) if key not in off else []
        # The game may or may not drop the mod that would win (see _disabled_by_game)
        disabled = others[0] if others and key not in off and others[0].settings and others[0].settings.disabled_by_game else None
        loaded = result.loaded
        if loaded and COMPAT_PATCH.fullmatch(loaded.folder) and not others:
            # The merger replaces these compat patches, so one that the game still uses should go
            problems.append(Problem(ProblemKind.ORPHANED_COMPAT,
                                    f"{loaded.folder} is an old Smooth UI compat patch, which the merger "
                                    "replaces: remove it", loaded.folder, key))
        if result.undetermined:
            names = ", ".join(mod.folder for mod in result.undetermined)
            problems.append(Problem(ProblemKind.UNDETERMINED, f"the load order doesn't decide whose {screen_name(key)} the "
                                    f"game uses: {names} change it, and at least one of them has a mods.settings entry "
                                    "without a Priority. Give it one", file=key))
        elif disabled is not None:
            result.undetermined = [disabled]
            if not any(problem.kind is ProblemKind.UNDETERMINED and problem.mod == disabled.folder for problem in problems):
                problems.append(_disabled_by_game(disabled))
        elif key in off:
            pass
        elif others:
            winner = others[0]
            result.winner = SourceFile.in_bundle(key, winner.folder, *shipped[winner][key])
        elif key in merger_only:
            result.winner = game.get(key)
    problems += modio_problems(keys, modio_root)
    off_now = _screens_off(files, group_of, screens_off, reviews)
    off_copies = {key: files[key].winner for key in off_now if files[key].winner is not None}
    for key in off_now:
        files[key].winner = None
    from_game = {key: merger_only[key] for key, file in files.items() if file.winner is not None and file.winner is game.get(key)}
    built_at_start = _built_at_start(mods_dir, names, settings, wanted, mods_dir_length, files, off_copies)
    return Scan(mods_dir, installed, order, files, problems, group_of=group_of, groups_off=frozenset(groups_off),
                screens_off=off_now, off_copies=off_copies, reviews=reviews, target_fps=target_fps, hud_fps=hud_fps,
                optional_fixes=frozenset(optional_fixes), from_game=from_game,
                built_at_start=built_at_start)


def _built_at_start(mods_dir, names, settings, wanted, mods_dir_length, files, off_copies) -> list[BuiltAtStart]:
    """Scan.built_at_start (names: those in Mods\\; the tools report their own mods' problems; files and
    off_copies: the scan's).

    Handles mods like UIXL that run *after* the merger, and perform a similar action: creating a new mod,
    that must have priority over all others to work."""
    found = []
    for tool in GAME_START_TOOLS:
        for folder in (name for name in names if name.lower() == tool.folder.lower()):
            mod = Mod(folder, settings.get(folder.lower()))
            held = frozenset(_mod_files(mods_dir / folder, mod, wanted, [], mods_dir_length))
            lost = _lost(mod, held, files, off_copies) if mod.enabled else {}
            found.append(BuiltAtStart(tool, mod, held, lost))
    return found


def _lost(built: Mod, held, files: dict[str, FileResult], off_copies) -> dict[str, str]:
    """BuiltAtStart.lost, for the mod built and the files it holds (held)"""
    # The package as a build leaves it: its entry at Priority 0, holding every file with a winner, and the
    # mods' copies it holds as they are (see builder.as_is_copies)
    merged = Mod(PACKAGE_FOLDER, ModSettings(True, 0))
    lost = {}
    for key in sorted(held & files.keys()):
        file = files[key]
        rivals = [*file.shippers, *([merged] if file.winner or (key in off_copies and file.smoothui_first) else [])]
        if first := next((mod for mod in sorted(rivals, key=cmp_to_key(compare)) if compare(mod, built) < 0), None):
            lost[key] = first.folder
    return lost


def _past_stop(mods: list[Mod]) -> list[Problem]:
    """The problem for the mods whose mods.settings sections game 5.02 doesn't read, as they are below a line
    where it stops reading (see ModSettings.past_stop). The scan still reads them, as a later patch may."""
    past = {mod.folder: mod.settings.past_stop for mod in mods if mod.settings and mod.settings.past_stop}
    if not past:
        return []
    return [Problem(ProblemKind.UNDETERMINED, f"game 5.02 stops reading mods.settings at {next(iter(past.values()))}, "
                    f"so it ignores the settings of {', '.join(sorted(past, key=str.lower))} below it: delete or fix "
                    "that line")]


def _disabled_by_game(mod: Mod) -> Problem:
    """The problem for a mod that would win a file, whose own section keeps it enabled (or may: one without
    Enabled) although the game disabled it in a lowercase one (see ModSettings.disabled_by_game). If its scripts
    still fail, the game drops it at each start; if they were fixed, it loads. So which copy the game uses is
    unknown."""
    lower = mod.folder.lower()
    return Problem(ProblemKind.UNDETERMINED,
                   f"{mod.folder}'s scripts failed to compile, so game 5.02 disabled it in an extra [{lower}] section, and "
                   f"whether the game loads it is unclear: fix or update {mod.folder}, then delete that section from "
                   "mods.settings", mod=mod.folder)


def _screens_off(files, group_of, screens_off, reviews) -> dict[str, ScreenOff]:
    """See Scan.screens_off"""
    chosen = {(profile_key(choice.path), choice.mod.lower()): choice for choice in screens_off}
    off = {}
    for key, result in files.items():
        if result.winner is None:
            continue
        mod = result.winner.origin
        if (key, mod.lower()) in chosen:    # the user's choice comes first: its text and date are the ones shown
            off[key] = chosen[key, mod.lower()]
        elif reviews and (reason := reviews.dont_merge(mod, file_name(key), group_of.get(key))):
            off[key] = ScreenOff(key, mod, "", reason=reason)
    groups = {}
    for key, choice in sorted(off.items(), key=lambda item: (item[1].reason is not None, item[0])):
        if key in group_of:
            groups.setdefault(group_of[key], choice)
    return off | {key: groups[group] for key, group in group_of.items() if group in groups and key not in off}


def _game_copies(game_path, keys, needed, problems) -> dict[str, SourceFile]:
    """{profile key: SourceFile} for the game's own copies of keys; what's missing of those needed (a subset of
    keys) goes into problems"""
    if not keys:
        return {}
    try:
        found = game_files(game_path, keys)
    except SmoothUIError as e:
        if needed:
            problems.append(Problem(ProblemKind.GAME_FILES, f"the game's own files can't be read: {e}"))
        return {}
    for key in sorted(needed - found.keys()):
        problems.append(Problem(ProblemKind.GAME_FILES, f"the game has no {screen_name(key)} ({key}): is the game "
                                "installed fully, and of the version this Smooth UI is for?", file=key))
    return found


def _game_updated(record: FileRecord, copy) -> bool:
    """Whether the game's copy (a SourceFile) of a file isn't the one its manifest record says the release was
    built from: a game update. A record without source_crc32 tells nothing."""
    return record.source_crc32 is not None and (copy.size, copy.toc_entry.crc) != (record.source_size, record.source_crc32)


def _conflicts(mods_dir, order) -> list[str]:
    """Scan.conflicts (Smooth UI's files are those in its own bundles: the merger has no manifest for it)"""
    keys = set()
    for mod in order:
        if is_smoothui_folder(mod.folder):
            try:
                keys |= {key for key in read_bundle_tocs(mods_dir / mod.folder / "content") if key.endswith(".redswf")}
            except SmoothUIError:
                pass    # installed says why it can't be used
    return [mod.folder for mod in order if keys and not is_own_folder(mod.folder)
            and _mod_files(mods_dir / mod.folder, mod, keys, [], windows_path_length(mods_dir))]


def _mods_dir(game_path):
    """The game's Mods\\ folder (spelled as on disk), or None if there is none"""
    try:
        return next((Path(game_path) / name for name in _list_names(game_path) if name.lower() == "mods"), None)
    except OSError as e:
        fail(f"can't read the game folder {game_path}: {e}")


def windows_path_length(path) -> int:
    """The length of path as Windows spells it, which the game's limits apply to"""
    return len(to_windows(path)) if IN_WSL else len(str(path))


def _list_names(folder):
    with os.scandir(folder) as entries:
        return [entry.name for entry in entries]


def _mod_files(mod_dir, mod, keys, problems, mods_dir_length):
    """{profile key: (bundle, TocEntry)} for the files in keys that a mod ships in bundles the game loads;
    what keeps others from counting goes into problems. mods_dir_length: see windows_path_length."""
    content = mod_dir / "content"
    content_length = mods_dir_length + len(f"\\{mod.folder}\\content\\")
    try:
        names = {name.lower() for name in _list_names(content)}
    except (FileNotFoundError, NotADirectoryError):
        return {}   # not a mod folder, or one without files the game loads
    except OSError as e:
        if content_length + len("metadata.store") > MAX_PATH_LENGTH:
            problems.append(_long_path(mod, "metadata.store", content_length + len("metadata.store")))
        else:
            problems.append(Problem(ProblemKind.MOD_ISSUE, f"{mod.folder} can't be read, and is left out: {e}", mod=mod.folder))
        return {}

    longest = max((name for name in names if name.endswith(".bundle") or name == "metadata.store"), key=len, default="")
    if longest and content_length + len(longest) > MAX_PATH_LENGTH:
        problems.append(_long_path(mod, longest, content_length + len(longest)))
        return {}
    if not any(name.endswith(".bundle") for name in names):
        return {}
    if "metadata.store" not in names:
        problems.append(Problem(ProblemKind.MOD_ISSUE, f"{mod.folder} has bundles but no metadata.store, so the game doesn't "
                                "load them; left out", mod=mod.folder))
        return {}
    try:
        return read_bundle_tocs(content, keys, ".redswf")
    except SmoothUIError as e:
        log.warning(f"{mod.folder} is left out: {e}")     # (the full text, with the path, is for the log)
        reason = (f"its bundle files can't be read{' (not a Witcher 3 bundle)' if 'POTATO70' in str(e) else ''}"
                  if str(e).startswith("can't read the bundles") else e)
        problems.append(Problem(ProblemKind.MOD_ISSUE, f"{mod.folder} is left out: {reason}", mod=mod.folder))
        return {}


def _long_path(mod, file, length):
    return Problem(ProblemKind.MOD_ISSUE, f"{mod.folder} is left out: its folder name is too long. The path of its {file} is "
                   f"{length} characters, and with paths over {MAX_PATH_LENGTH} the game ignores a mod or shows "
                   "its screens blank. Give the folder a shorter name", mod=mod.folder)


def modio_problems(keys, modio_root=None) -> list[Problem]:
    """A warning for each file in keys that a mod.io mod ships. mod.io mods always load before anything in
    Mods\\, so no package can patch them. Their files aren't parsed (they can't be tested here): every
    .bundle under modio_root (default: the game's mod.io mods folder) counts. Never fails."""
    try:
        root = modio_root if modio_root is not None else _modio_root()
        if root is None:
            return []
        problems = []
        for bundle in _modio_bundles(root):
            for entry in read_toc(bundle, ".redswf"):
                key = profile_key(entry.path)
                if key in keys:
                    problems.append(Problem(ProblemKind.MODIO, f"a mod.io mod changes {screen_name(key)} ({bundle}): mod.io "
                                            "mods always load first, so it can't be patched. Install it from Nexus Mods "
                                            "instead (it may be disabled in game)", file=key))
        return problems
    except Exception as e:  # noqa: BLE001 (a check we can't test against real mod.io files: never fail the scan)
        return [Problem(ProblemKind.MODIO, f"couldn't check mod.io mods: {e}")]


def _modio_root():
    """<%PUBLIC%>\\mod.io\\8254\\mods; None where there is no Windows to ask"""
    if sys.platform == "win32":
        return Path(os.environ["PUBLIC"]) / MODIO_MODS
    if IN_WSL:
        public = subprocess.run(["cmd.exe", "/d", "/c", "echo %PUBLIC%"], capture_output=True, text=True,
                                check=True, cwd="/mnt/c").stdout.strip()
        return to_native(public) / MODIO_MODS
    return None


def _modio_bundles(root):
    """Every .bundle under root (none if root doesn't exist)"""
    def raise_error(e):
        if not (isinstance(e, FileNotFoundError) and Path(e.filename) == Path(root)):
            raise e
    return sorted(Path(folder, name) for folder, _, names in os.walk(root, onerror=raise_error)
                  for name in names if name.lower().endswith(".bundle"))
