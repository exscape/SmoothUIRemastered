"""Whether the installed package is up to date: for each file the installed Smooth UI build patches, what the
package holds, compared with what a build would put in it now (package_state), and from that, whether the
merger should open before the game starts (check: the launcher, merge.py --scan and the merger's window
all decide by it).

Read-only, from a scan, the package's manifest and its bundle's table of contents; nothing is patched. So
it tells whether the package was built from the copies the game would use now, not whether a build
would patch them cleanly. Light: the launcher imports it, so it must not import the patcher.

A package that would hold no files is removed, and its manifest kept in a record in the merger's data
folder instead (see package.py), which counts while there is no package.

A group of files (e.g. the HUD; see policy.py) only works whole: while the package holds a group, anything
that would leave the game with a mix of patched and unpatched copies of its files is as bad as a wrong copy
(Severity.HIGH). A group the user
turned off (scan.Scan.groups_off) is fine while the package doesn't hold it; one turned on or off since the
last build needs a build (Severity.MEDIUM: either way, the game shows the whole group one way). The same goes
for a screen the user chose not to merge (scan.Scan.screens_off).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from enum import Enum, IntEnum
from pathlib import Path

from .. import mod_reviews
from ..common import SmoothUIError
from ..paths import DATA_DIR
from ..requires import OPTIONAL_FIXES
from ..witcher3.mod_bundles import list_bundles, read_bundle_tocs
from ..witcher3.mods_settings import ModSettings
from ..witcher3.source_file import GAME_FILES, SourceFile
from . import tools_version
from .installed import is_smoothui_folder
from .package import PACKAGE_MANIFEST, NotHeldRecord, PackageManifest, record_path
from .scan import (
    COMPAT_PATCH,
    PACKAGE_FOLDER,
    BuiltAtStart,
    FileResult,
    Scan,
    entry_needed,
    is_package_folder,
    scan,
)
from .screens import group_name, screen_name
from .status import Cause, FileStatus, FromGame, Reason


class State(Enum):
    NOTHING_TO_DO = "nothing to do"     # no other mod ships it, and the package doesn't hold it
    UNDETERMINED = "undetermined"       # the load order doesn't decide which copy wins (see the scan's problems)
    UP_TO_DATE = "up to date"           # the package holds the winning copy, patched, and the game loads it
    NOT_HELD = "not held"               # the last build didn't put it in the package (its status says why), and
                                        # the winning copy is still the one it decided on
    NOT_BUILT = "not built"             # another mod ships it, and the package has no record of it
    CHANGED = "changed"                 # the package was built from another copy (the mod changed, or another
                                        # mod wins now), for another Smooth UI build or frame rate, or by
                                        # another version of the merger
    NO_LONGER_NEEDED = "no longer needed"   # the package holds it, but no other mod ships it now
    DAMAGED = "damaged"                 # the package's copy isn't the one built, or the package is incomplete
    OVERRIDDEN = "overridden"           # the package holds it, but the game loads another mod's copy, which
                                        # comes before the package in the load order

    @property
    def needs_build(self) -> bool:
        """Whether building the package again always changes it. (OVERRIDDEN is about the load order, which a
        build only fixes if the package's own mods.settings entry is the cause: see FileState.needs_build.)"""
        return self in (State.NOT_BUILT, State.CHANGED, State.NO_LONGER_NEEDED, State.DAMAGED)


class Severity(IntEnum):
    """What playing without building the package again costs"""
    LOW = 1         # nothing: only the merger's version changed since the build
    MEDIUM = 2      # a mod's copy that the game loads isn't patched: it runs at its original frame rate; or the
                    # game loads Smooth UI's copy instead of a mod's, until a merge (see FileResult.hides_mod); or
                    # an optional change the user made doesn't show yet
    HIGH = 3        # the package overrides a file with a copy that doesn't fit what is installed now (a mod
                    # updated or removed, another mod's copy wins, another Smooth UI build, a damaged
                    # package): that screen may look wrong, or that mod may not work at all


@dataclass(frozen=True, slots=True)
class FileState:
    path: str                   # profile key
    state: State
    message: str                # for the user
    winner: str | None = None   # the mod whose copy a build would patch (see scan.FileResult.winner); for a
                                # screen the user chose not to merge, the mod whose copy that is about
    severity: Severity | None = None    # set for the files that open the merger at launch (see Check)
    needs_build: bool = False   # whether building the package again would change it (see State.needs_build)
    cause: Cause | FileStatus | None = None
                                # why, in a word, for the window to group files by (see Cause): for CHANGED,
                                # SMOOTHUI, MERGER, FPS, UPDATED, LOAD_ORDER, SMOOTHUI_FIRST, SETTING (its group was
                                # turned off since the build) or OPTIONAL; for NOT_BUILT, FPS, SETTING (its group
                                # was turned on since), GAME or OPTIONAL; for NOT_HELD, the status the manifest
                                # records (see WHY), or TURNED_OFF (its group is). BY_CHOICE: the user chose not to
                                # merge it, or a file of its group (NOT_HELD; CHANGED and NOT_BUILT once that
                                # changed since the build); BY_RULE: the same for our dont-merge line (see
                                # mod_reviews.py: then reason is its reason). For UP_TO_DATE: FORCED if the user
                                # chose to patch it anyway, FIXES if it lacks some fixes
    previous: str | None = None     # CHANGED (but for "smoothui", "merger") and NO_LONGER_NEEDED: the mod whose
                                    # copy the last merge used
    fixes: tuple[str, ...] = ()     # UP_TO_DATE: the fixes the merged copy lacks (a fix that can't apply)
    group: str | None = None        # the group it is in, if any (see build/profile.py's Group)
    fps: float | None = None        # NOT_HELD UNCHANGED: the frame rate its copy runs at
    speed: float | None = None      # NOT_HELD UNCHANGED and UP_TO_DATE: the speed it plays at, if its copy keeps
                                    # a frame rate above the target, so its animations play slowly
    reason: Reason | str | None = None  # NOT_HELD LEFT_OUT, and UP_TO_DATE FORCED: why its rescale has problems
                                        # (see WHY), if the build recorded it; BY_RULE: the rule's (a word from
                                        # mod_reviews.py)


@dataclass(frozen=True, slots=True)
class Check:
    """What check found"""
    scan: Scan
    states: list[FileState]         # see package_state
    package_without_smoothui: bool  # a package is installed, but the installed Smooth UI can't be used
                                    # (scan.installed.message says why): the package overrides files with
                                    # copies patched for another Smooth UI build, or for none

    @property
    def stale(self) -> bool:
        """Whether the launcher opens the merger before the game starts. The scan's problems never do by
        themselves: a build can't fix them (the merger lists them when it opens anyway); scan.conflicts do,
        and so does a tool's mod that loads too late (see loads_late)."""
        return self.severity is not None

    @property
    def severity(self) -> Severity | None:
        if self.package_without_smoothui or self.scan.conflicts:
            return Severity.HIGH
        # (A tool's changes that don't show cost as much as a mod's copy that isn't merged)
        return max(filter(None, (self.merge_severity, Severity.MEDIUM if self.loads_late else None)), default=None)

    @property
    def merge_severity(self) -> Severity | None:
        """What playing without building the package again costs (None: nothing)"""
        return max((state.severity for state in self.states if state.severity is not None), default=None)

    @property
    def loads_late(self) -> list[BuiltAtStart]:
        """The mods built at game start (see scan.GameStartTool) that the game loads after another copy of a
        file they hold, now or after a merge, so the tool's changes don't show there. Only a change to the
        load order fixes that, never a build."""
        return [built for built in self.scan.built_at_start if built.lost]

    @property
    def needs_build(self) -> list[FileState]:
        """The files that building the package again would change"""
        return [state for state in self.states if state.needs_build]


def check(game_path: Path, mods_settings: Path, *, data_dir: Path | None = DATA_DIR, **scan_options) -> Check:
    """Scan (scan_options go to scan.scan, for tests), and compare with the package (see package_state;
    data_dir as there). Fails (SmoothUIError) only if the scan does."""
    result = scan(game_path, mods_settings, **scan_options)
    package_without_smoothui = not result.installed.usable and _has_package(result)
    return Check(result, package_state(result, data_dir), package_without_smoothui)


def _has_package(result: Scan) -> bool:
    """Whether the game loads a package (an enabled package folder with a bundle)"""
    folder = next((mod.folder for mod in result.order if is_package_folder(mod.folder)), None)
    if folder is None or result.mods_dir is None:
        return False
    try:
        return bool(list_bundles(result.mods_dir / folder / "content"))
    except OSError:
        return False    # no content folder: nothing for the game to load


# Why a copy isn't merged, for the user, after the copy (e.g. "modA's copy uses code ..."): by the reason for its
# rescale's problems (policy.PackageFile.reason; records of older mergers have none), else by the status a build
# gives it (WHY_STATUS). Here, as policy.py isn't imported: the launch check doesn't need the patcher. The
# technical details are for the log only.
WHY = {
    Reason.CODE: "uses code Smooth UI hasn't been checked with yet",
    Reason.CHANGES: "changes the screen in a way Smooth UI doesn't expect",
    Reason.KNOWN_BROKEN: "is known not to work with Smooth UI",
}
WHY_STATUS = {
    FileStatus.LEFT_OUT: "isn't fully supported by Smooth UI",
    FileStatus.KNOWN_BROKEN: WHY[Reason.KNOWN_BROKEN],
    FileStatus.FAILED: "makes the merger fail",
}


# A file's frame rate changed in the settings since the last build
FPS_CHANGED = "the frame rate changed"
OPTIONAL_CHANGED = "an optional change was turned on or off"
GAME_UPDATED = "the game was updated since this Smooth UI's release"


def not_merged(status: FileStatus, origin: str, shown: str | None, *, reason: Reason | None = None,
               group: str | None = None, kept_out_by: str | None = None, fps: float | None = None,
               release_fps: float | None = None, held: bool = False) -> str:
    """Why a copy (origin: whose) isn't merged, for the user, by its status (as for WHY, or GROUP_LEFT_OUT) and
    reason, and what the game shows instead (see _shows). A group's file left out with it is said of the whole
    group, the same for each of its files: kept_out_by, why the group is (e.g. "hud_buffs can't be merged")."""
    text = _why_not_merged(status, copy_name(origin), reason, group, kept_out_by)
    shows = _shows(shown, origin, group if status is FileStatus.GROUP_LEFT_OUT else None, fps, release_fps, held)
    if shows == _CHANGES_DONT_SHOW.format(mod=origin) and text.endswith(_NOT_MERGED):
        return f"{text[:-1]}, and its changes don't show."
    return f"{text} {shows}".rstrip()


def _why_not_merged(status, copy, reason, group, kept_out_by) -> str:
    if status is FileStatus.GROUP_LEFT_OUT:
        assert group is not None    # a group's file
        return (f"not merged, as the {group_name(group)} is merged whole or not at all"
                + (f", and {kept_out_by}." if kept_out_by else "."))
    return f"{copy} {WHY[reason] if reason else WHY_STATUS.get(status, status)}, {_NOT_MERGED}"


def left_out_by_rule(choice, group: str | None = None, held: bool = False) -> str:
    """Why a copy of a screen that our own rule leaves out (a dont-merge line; choice: its ScreenOff) isn't
    merged, for the user: by the rule's reason. A group's file: said of the group, the same for each of its
    files (not naming the file, so that they are told as one). held: the merged patches still hold it."""
    copy = copy_name(choice.mod)
    if choice.reason == mod_reviews.ALREADY_SMOOTH:
        clause = "already at a high frame rate"
    elif choice.reason == mod_reviews.KNOWN_BROKEN:
        clause = "known not to work with Smooth UI"
    else:   # a reason from newer tools
        clause = None
    name = group_name(group) if group else None
    if held:
        why = f" ({choice.mod}'s {name} is {clause})" if group and clause else f" ({clause})" if clause else ""
        return (f"Smooth UI now leaves {f'the {name}' if group else copy} out{why}, but the merged patches still "
                "hold it: merge again.")
    if group:
        return f"{choice.mod}'s {name} is {clause or 'left out by Smooth UI for this mod'}, so the {name} isn't merged."
    if choice.reason == mod_reviews.ALREADY_SMOOTH:
        return f"{copy} is already at a high frame rate, so Smooth UI leaves it as it is."
    return f"{copy} is {clause or 'left out by Smooth UI for this mod'}, so it isn't merged."


def used_as_is(origin: str, fps: float | None) -> str:
    """A copy (origin: whose) that runs at a high frame rate already (fps, if known), so it isn't patched"""
    return f"{copy_name(origin)} runs at {f'{fps:g} fps' if fps else 'a high frame rate'}: used as it is"


def played_slowly(target_fps: float, speed: float) -> str:
    """What a copy kept at a frame rate above the target (see policy.PackageFile.speed) means, for the user"""
    return f"At {target_fps:g} fps, this screen plays at {speed:.0%} speed."


def merged_anyway(copy: str, reason: Reason | None, since: str = "") -> str:
    """What a copy (e.g. "modA's copy") merged anyway, as the user chose (since: e.g. " on <date>"), means,
    by its reason (see WHY): code that isn't checked often works, so that is said gently"""
    if reason is Reason.CODE:
        return (f"merged anyway, as you chose{since}: {copy} {WHY[Reason.CODE]}. If something runs too fast or looks "
                "wrong, use the mod's own copy")
    why = WHY[reason] if reason else WHY_STATUS[FileStatus.LEFT_OUT]
    return f"merged anyway, as you chose{since}: {copy} {why}, so it may look or behave wrong in places"


def original_frame_rate(group: str | None = None) -> str:
    """What the game shows for a file that isn't merged, when that is its own copy (the game's or its mod's):
    said of the whole group for a group's file, so that its files say the same"""
    return f"{f'The {group_name(group)}' if group else 'It'} runs at its original frame rate."


def package_state(result: Scan, data_dir: Path | None = DATA_DIR) -> list[FileState]:
    """A FileState for each file in the scan, by path (none if the installed Smooth UI can't be used).
    data_dir: the merger's data folder, with the records of packages that hold no files (None: none)."""
    if not result.files:
        return []
    package = _read_package(result, data_dir)
    states = [_file_state(_File(package, key, file, result.group_of.get(key),
                                package.built.not_held.get(key, _NO_RECORD), file.winner or result.off_copies.get(key)))
              for key, file in sorted(result.files.items())]
    return _mixed_groups(result, states)


@dataclass(frozen=True, slots=True)
class _Package:
    """The installed package, as package_state compares each file with it"""
    result: Scan
    manifest: PackageManifest | None    # its manifest, or the record of a package that holds no files; None: none
    manifest_problem: str | None        # why the manifest can't be read
    toc: dict                           # see _read_toc
    toc_problem: str | None
    rebuilt: Cause | None               # SMOOTHUI or MERGER, if it was updated since the build
    rebuilt_text: str | None
    own_entry: bool                     # the package's own mods.settings entry is as a build writes it
    reviews_changed: bool               # new reviews of mods' code (downloaded since the build) may let a screen
                                        # that was left out be merged

    @property
    def built(self) -> PackageManifest:
        """The manifest; an empty one if there is none (nothing recorded)"""
        return self.manifest or _NO_MANIFEST

    def fps_changed(self, key) -> bool:
        """Whether the package was built for another frame rate for this file (a Smooth UI update tells first)"""
        smoothui = self.built.smoothui
        built = smoothui.hud_fps if self.result.group_of.get(key) == "hud" else smoothui.target_fps
        return self.manifest is not None and self.rebuilt is not Cause.SMOOTHUI and built != self.result.fps_of(key)

    def optional_changed(self, key) -> bool:
        """Whether an optional fix for this file was chosen or dropped since the package was built"""
        return any(key in OPTIONAL_FIXES[fix] for fix in set(self.built.optional_fixes) ^ self.result.optional_fixes
                   if fix in OPTIONAL_FIXES)

    def still_broken(self, record) -> bool:
        """Whether the reviews say a copy known not to work still is (see policy.FileStatus.KNOWN_BROKEN)"""
        return any(self.result.reviews.leaves_out(record.mod or "", review) for review in record.known_broken)


def _read_package(result: Scan, data_dir: Path | None) -> _Package:
    assert result.mods_dir is not None  # files: Smooth UI is usable
    folder = next((mod.folder for mod in result.order if is_package_folder(mod.folder)), PACKAGE_FOLDER)
    package_dir = result.mods_dir / folder
    manifest, manifest_problem = PackageManifest.read(package_dir / PACKAGE_MANIFEST)
    toc, toc_problem = _read_toc(package_dir, set(result.files))
    if manifest is None and manifest_problem is None and not toc and toc_problem is None and data_dir is not None:
        manifest, manifest_problem = PackageManifest.read(record_path(data_dir, result.mods_dir))
    installed = result.installed
    assert installed.manifest is not None   # usable
    built = manifest or _NO_MANIFEST
    # Only the merger's version changed: nothing the game shows is wrong (severity LOW)
    if built.smoothui.version != installed.version or built.smoothui.release_created_at != installed.manifest.created_at:
        rebuilt, rebuilt_text = Cause.SMOOTHUI, "Smooth UI was updated"
    elif built.tools_version != tools_version():
        rebuilt, rebuilt_text = Cause.MERGER, "the merger was updated"
    else:
        rebuilt = rebuilt_text = None
    # (Priority 0, or any entry that a build wouldn't change because the package loads first anyway; see
    # mods_settings.write_entry)
    own_entry = any(is_package_folder(mod.folder) and mod.settings is not None
                    and (mod.settings == ModSettings(True, 0) or not entry_needed(result.order, mod.settings))
                    for mod in result.order)
    return _Package(result, manifest, manifest_problem, toc, toc_problem, rebuilt, rebuilt_text, own_entry,
                    built.mod_reviews_sha256 != result.reviews.sha256)


@dataclass(frozen=True, slots=True)
class _File:
    """One file of the scan, as package_state decides its FileState"""
    package: _Package
    key: str                    # profile key
    file: FileResult
    group: str | None
    record_off: NotHeldRecord   # its record in the manifest's not_held (_NO_RECORD: none)
    copy: SourceFile | None     # the winning copy, or the copy of a screen the user chose not to merge

    @property
    def winner(self) -> SourceFile | None:
        return self.file.winner

    @property
    def origin(self) -> str | None:
        return self.file.winner.origin if self.file.winner else None

    @property
    def shown(self) -> str | None:
        """The folder the game loads it from without the package, if any"""
        loaded = self.file.loaded_without_package
        return loaded.folder if loaded else None

    @property
    def as_is(self) -> bool:
        """Whether the package holds the mod's copy unpatched"""
        return self.record_off.as_is

    @property
    def in_toc(self) -> bool:
        """Whether the package holds a patched copy of it"""
        return self.key in self.package.toc and not self.as_is

    def state(self, kind: State, message: str, severity: Severity | None = None, needs_build: bool | None = None,
              cause: Cause | FileStatus | None = None, previous: str | None = None, fixes: tuple[str, ...] = (),
              origin: str | None = None, reason: Reason | str | None = None, fps: float | None = None,
              speed: float | None = None) -> FileState:
        """origin: the mod whose copy it is about (default: the winner's)"""
        return FileState(self.key, kind, message, self.origin if origin is None else origin, severity,
                         kind.needs_build if needs_build is None else needs_build, cause, previous, fixes, self.group,
                         fps, speed, reason)


def _file_state(f: _File) -> FileState:
    """The FileState of one file. The order of the checks matters: the first that applies decides."""
    package, result, key, file = f.package, f.package.result, f.key, f.file
    if file.undetermined:
        # A copy the package holds overrides what the load order leaves open (e.g. a mod game 5.02 drops for
        # its scripts): a build, with no winner, removes it
        if key in package.toc:
            return f.state(State.UNDETERMINED, "the load order can't be determined for this screen (see Notes "
                           "below), so merging removes it from the merged patches. The game then uses a mod's own "
                           "copy, at its original frame rate", Severity.HIGH, needs_build=True)
        return f.state(State.UNDETERMINED, "the load order doesn't decide which mod's copy the game uses (see Notes below)")
    if package.toc_problem and (key in package.built.files or f.as_is or (package.manifest is None and f.winner is not None)):
        return f.state(State.DAMAGED, f"the merged patches can't be used ({package.toc_problem}): merge again", Severity.HIGH)
    if f.group in result.groups_off:
        assert f.group is not None
        name = group_name(f.group)
        shows = _shows(f.shown, f.origin, f.group)
        if key in package.toc:
            return f.state(State.CHANGED, f"merging the {name} is turned off in the settings, but the merged patches "
                           f"hold it: merge again. {shows}", Severity.MEDIUM, needs_build=True, cause=Cause.SETTING)
        return f.state(State.NOT_HELD, f"merging the {name} is turned off in the settings. {shows}", cause=Cause.TURNED_OFF)
    if f.as_is and (state := _held_as_is(f)):
        return state
    copy, record_off = f.copy, f.record_off
    if (file.smoothui_first and copy is not None and copy.toc_entry is not None and key not in package.built.files
            and not f.as_is and f.group is None and (key in result.screens_off or key in package.built.not_held)
            and not (record_off.cant_hold and record_off.same_copy(copy))):
        return f.state(State.CHANGED, f"the game uses Smooth UI's copy, not {copy.origin}'s: merge again",
                       Severity.MEDIUM, cause=Cause.SMOOTHUI_FIRST, origin=copy.origin)
    if key in result.screens_off:
        return _screen_off(f)
    if f.in_toc:
        return _held(f)
    if key in package.built.files:
        return f.state(State.DAMAGED, "the merged patches are damaged (their manifest lists it, their bundle doesn't): "
                       "merge again", Severity.HIGH)
    if f.winner is None:
        return f.state(State.NOTHING_TO_DO, f"no other mod changes it: the game uses {copy_name(file.loaded.folder)}"
                       if file.loaded else "no mod has it")
    if key in package.built.not_held and record_off.status not in (FileStatus.BY_CHOICE, FileStatus.BY_RULE):
        return _not_held(f)
    return _not_built(f)


def _held_as_is(f: _File) -> FileState | None:
    """For a file whose copy the package holds as it is (unpatched): its FileState if that copy is wrong now;
    None if it is still the right one"""
    file, record, copy, toc = f.file, f.record_off, f.copy, f.package.toc
    if f.key not in toc or (toc[f.key][1].size, toc[f.key][1].crc) != (record.output_size, record.output_crc32):
        return f.state(State.DAMAGED, "the merged patches are damaged: merge again", Severity.HIGH)
    if copy is None:
        return _no_longer_needed(f, record.mod)
    if not record.same_copy(copy):
        cause, text = _changed(record, copy)
        return f.state(State.CHANGED, f"{text}: merge again", Severity.HIGH, cause=cause, previous=record.mod,
                       origin=copy.origin)
    if not (file.loaded and is_package_folder(file.loaded.folder)):
        return _overridden(f)
    return None


def _no_longer_needed(f: _File, mod: str | None) -> FileState:
    """The package holds a copy of mod's (patched or as it is), but no mod changes the file now"""
    return f.state(State.NO_LONGER_NEEDED, f"{mod} no longer changes it: merge again (the game then uses "
                   f"{copy_name(f.shown) if f.shown else 'no copy'})", Severity.HIGH, previous=mod)


def _overridden(f: _File) -> FileState:
    """The package holds it (patched or as it is), but the game loads another mod's copy"""
    assert f.copy is not None     # held
    loaded = f.file.loaded.folder if f.file.loaded else "another mod"
    if f.package.own_entry:
        return f.state(State.OVERRIDDEN, f"the game uses {loaded}'s copy: it has Priority 0 too, and its name sorts "
                       "first. Give it a priority above 0 (in mods.settings or your mod manager), then scan again",
                       Severity.MEDIUM, origin=f.copy.origin)
    return f.state(State.OVERRIDDEN, f"the game uses {loaded}'s copy, as the merged patches' mods.settings entry "
                   "is missing or changed: merge again", Severity.MEDIUM, needs_build=True, origin=f.copy.origin)


def _screen_off(f: _File) -> FileState:
    """A screen the user chose not to merge (or a file of its group), or that our own rule leaves out"""
    key, group, held = f.key, f.group, f.key in f.package.toc
    choice = f.package.result.screens_off[key]
    shows = _shows(f.shown, choice.mod, group, held=held)
    if choice.reason is not None:
        text = left_out_by_rule(choice, group, held=f.in_toc)
        if f.in_toc:
            return f.state(State.CHANGED, f"{text} {shows}", Severity.MEDIUM, needs_build=True,
                           cause=FileStatus.BY_RULE, reason=choice.reason, origin=choice.mod)
        return f.state(State.NOT_HELD, f"{text} {shows}", cause=FileStatus.BY_RULE, reason=choice.reason,
                       origin=choice.mod)
    # The same for each of a group's files (the chosen one too), so that they are told as one
    what = (f"merging the {group_name(group)} is turned off: you chose not to merge {choice.mod}'s "
            f"copy of {screen_name(choice.path)}{f' (on {choice.since})' if choice.since else ''}"
            if group else
            f"merging {choice.mod}'s copy is turned off{f' (since {choice.since})' if choice.since else ''}")
    if f.in_toc:
        return f.state(State.CHANGED, f"{what}, but the merged patches hold it: merge again. {shows}",
                       Severity.MEDIUM, needs_build=True, cause=FileStatus.BY_CHOICE, origin=choice.mod)
    return f.state(State.NOT_HELD, f"{what}. {shows}", cause=FileStatus.BY_CHOICE, origin=choice.mod)


def _held(f: _File) -> FileState:
    """A file the package holds a patched copy of"""
    package, result, key, file, winner = f.package, f.package.result, f.key, f.file, f.winner
    record = package.built.files.get(key)
    entry = package.toc[key][1]
    if record is None:
        why = package.manifest_problem or "its manifest doesn't list this screen"
        return f.state(State.DAMAGED, f"the merged patches are damaged ({why}): merge again", Severity.HIGH)
    if package.fps_changed(key):
        return f.state(State.CHANGED, f"{FPS_CHANGED}: merge again", Severity.HIGH, needs_build=True, cause=Cause.FPS)
    if winner is None and package.optional_changed(key):      # It was only held for the fix
        return f.state(State.CHANGED, f"{OPTIONAL_CHANGED}: merge again", Severity.MEDIUM, cause=Cause.OPTIONAL)
    if winner is None:
        return _no_longer_needed(f, record.mod)
    if (entry.size, entry.crc) != (record.output_size, record.output_crc32):
        return f.state(State.DAMAGED, "the merged patches are damaged: merge again", Severity.HIGH)
    if package.rebuilt is Cause.SMOOTHUI:
        return f.state(State.CHANGED, f"{package.rebuilt_text}: merge again", Severity.HIGH, cause=package.rebuilt)
    if not record.same_copy(winner):
        cause, text = _changed(record, winner)
        return f.state(State.CHANGED, f"{text}: merge again", Severity.HIGH, cause=cause, previous=record.mod)
    if not (file.loaded and is_package_folder(file.loaded.folder)):
        return _overridden(f)
    if package.optional_changed(key):
        return f.state(State.CHANGED, f"{OPTIONAL_CHANGED}: merge again", Severity.MEDIUM, cause=Cause.OPTIONAL)
    # Last: it only matters if nothing else does (LOW)
    if package.rebuilt is Cause.MERGER:
        return f.state(State.CHANGED, f"{package.rebuilt_text}: merge again", Severity.LOW, cause=package.rebuilt)
    fixes = record.fixes_not_applied
    if record.forced:
        since = f" on {record.forced_since}" if record.forced_since else ""
        # (The window adds a colon, then the fixes)
        text = merged_anyway(copy_name(f.origin), record.reason, since) + (
            ". It is merged without some fixes" if fixes else ".")
        return f.state(State.UP_TO_DATE, text, cause=FileStatus.FORCED, fixes=fixes, reason=record.reason)
    newer = ", which is newer than this Smooth UI: untested" if result.from_game.get(key) is FromGame.GAME else ""
    speed = record.speed
    slowly = f". {played_slowly(result.fps_of(key), speed)}" if speed and not fixes else ""
    return f.state(State.UP_TO_DATE, f"merged ({copy_name(f.origin)}{newer})" + (", without some fixes" if fixes else "")
                   + slowly, cause=Cause.FIXES if fixes else None, fixes=fixes, speed=speed)


def _not_held(f: _File) -> FileState:
    """A file the last build recorded as not held (for its status, not the user's choice or our rule): the
    game shows the winning copy, unpatched (whether the package holds it as it is or not)"""
    package, result, key, record, winner = f.package, f.package.result, f.key, f.record_off, f.winner
    assert winner is not None   # see _file_state
    status = record.status
    if package.fps_changed(key):
        return f.state(State.CHANGED, f"{FPS_CHANGED}: merge again", Severity.MEDIUM, cause=Cause.FPS)
    if package.rebuilt is Cause.SMOOTHUI:
        return f.state(State.CHANGED, f"{package.rebuilt_text}: merge again", Severity.MEDIUM, cause=package.rebuilt)
    if not record.same_copy(winner):
        cause, text = _changed(record, winner)
        return f.state(State.CHANGED, f"{text}: merge again", Severity.MEDIUM, cause=cause, previous=record.mod)
    if package.reviews_changed and (status is FileStatus.LEFT_OUT
                                    or (status is FileStatus.KNOWN_BROKEN and not package.still_broken(record))):
        return f.state(State.CHANGED, "the merger was updated since this screen was left out: merge again, as it may "
                       "merge it now", Severity.MEDIUM, cause=Cause.MERGER)
    if status is FileStatus.UNCHANGED and package.optional_changed(key):     # The fix may change this copy
        return f.state(State.CHANGED, f"{OPTIONAL_CHANGED}: merge again", Severity.MEDIUM, cause=Cause.OPTIONAL)
    # Last: it only matters if nothing else does (LOW)
    if package.rebuilt is Cause.MERGER:
        return f.state(State.CHANGED, f"{package.rebuilt_text}: merge again", Severity.LOW, cause=package.rebuilt)
    if status is FileStatus.UNCHANGED:
        fps, speed = record.fps, record.speed
        slowly = f". {played_slowly(result.fps_of(key), speed)}" if speed else ""
        return f.state(State.NOT_HELD, f"{used_as_is(winner.origin, fps)}{slowly}", cause=status, fps=fps, speed=speed)
    # Short, for the user: the technical reasons are in the merge's log
    kept_out_by = "; ".join(record.reasons) if status is FileStatus.GROUP_LEFT_OUT else None
    text = not_merged(status, winner.origin, f.shown, reason=record.reason, group=f.group, kept_out_by=kept_out_by,
                    fps=result.fps_of(key), release_fps=result.installed.fps, held=f.as_is)
    return f.state(State.NOT_HELD, text, cause=status, reason=record.reason)


def _not_built(f: _File) -> FileState:
    """A file another mod ships, which the last build has no record of"""
    package, result, key, group = f.package, f.package.result, f.key, f.group
    built = package.built
    if package.manifest is None and package.manifest_problem is None:
        return f.state(State.NOT_BUILT, f"{copy_name(f.origin)} isn't merged yet", Severity.MEDIUM)
    if package.fps_changed(key):
        return f.state(State.NOT_BUILT, f"{FPS_CHANGED}: merge again", Severity.MEDIUM, cause=Cause.FPS)
    what = f"the {group_name(group)}" if group else copy_name(f.origin)
    if key in built.screens_off_by_rule:
        return f.state(State.NOT_BUILT, f"Smooth UI no longer leaves {what} out: merge again", Severity.MEDIUM,
                       cause=FileStatus.BY_RULE)
    if key in built.screens_off:
        return f.state(State.NOT_BUILT, f"merging {what} is no longer turned off since the last merge: merge again",
                       Severity.MEDIUM, cause=FileStatus.BY_CHOICE)
    if group in built.groups_off:
        return f.state(State.NOT_BUILT, f"merging {what} was turned on in the settings since the last merge: "
                       "merge again", Severity.MEDIUM, cause=Cause.SETTING)
    if result.from_game.get(key) is FromGame.GAME:
        return f.state(State.NOT_BUILT, f"{GAME_UPDATED}: merge again", Severity.MEDIUM, cause=Cause.GAME)
    if result.from_game.get(key) is FromGame.OPTIONAL:
        return f.state(State.NOT_BUILT, f"{OPTIONAL_CHANGED}: merge again", Severity.MEDIUM, cause=Cause.OPTIONAL)
    return f.state(State.NOT_BUILT, f"{copy_name(f.origin)} is new since the last merge: merge again", Severity.MEDIUM)


def _mixed_groups(result: Scan, states: list[FileState]) -> list[FileState]:
    """states, for a package holding a group (see the module's doc): while the game loads some of the group's
    files from the package, the others (each not patched, e.g. a file a mod added to the group since) leave
    it mixed, which is as bad as a wrong copy. (If the game loads none of them from the package, e.g. its
    mods.settings entry is disabled, the whole group is unpatched: not mixed.)"""
    groups = result.group_of
    loaded_groups = {groups[key] for key, file in result.files.items()
                     if key in groups and file.loaded and is_package_folder(file.loaded.folder)}
    result_states = []
    for file in states:
        group = file.group
        # (Turned off or on, by the setting or the user's choice, is the whole group: not mixed)
        if group in loaded_groups and file.severity == Severity.MEDIUM and file.cause not in (
                Cause.SETTING, FileStatus.BY_CHOICE, FileStatus.BY_RULE, Cause.OPTIONAL):
            file = replace(file, severity=Severity.HIGH,
                           message=f"{file.message} (until then, the {group_name(group)} is part patched, part not: "
                           "its animations play at the wrong speeds)")
        result_states.append(file)
    return result_states


def changed_since_off(result: Scan) -> dict[str, list[str]]:
    """The files the user chose not to merge (see Scan.screens_off) for which something changed since that
    may let them merge now: {profile key: what changed, e.g. ["modA", "Smooth UI Tools"]}. Only the chosen
    files, not the rest of their groups, and only choices that recorded what they were made with."""
    found = {}
    for key, choice in sorted(result.screens_off.items()):
        copy = result.off_copies.get(key)
        if choice.path != key or copy is None or choice.size is None:
            continue
        changed = []
        assert copy.toc_entry is not None   # a mod's copy, in its bundle
        if (copy.size, copy.toc_entry.crc) != (choice.size, choice.crc32):
            changed.append(choice.mod)
        if choice.reviews != result.reviews.sha256 or choice.tools != tools_version():
            changed.append("Smooth UI Tools")
        if changed:
            found[key] = changed
    return found


def carried_force(result: Scan) -> tuple[list[str], list[str]]:
    """The files the package holds because the last build forced them (see policy.decide), to force again
    in the next build: those whose copy is still the one it forced. And a note for each other one, which
    isn't forced, so that the user decides again. Not one that is off now (see Scan.screens_off), which is decided."""
    folder = next((mod.folder for mod in result.order if is_package_folder(mod.folder)), PACKAGE_FOLDER)
    assert result.mods_dir is not None  # a usable scan
    manifest, _ = PackageManifest.read(result.mods_dir / folder / PACKAGE_MANIFEST)
    force, notes = [], []
    for key, record in sorted((manifest or _NO_MANIFEST).files.items()):
        if not record.forced or key in result.screens_off:
            continue
        file = result.files.get(key)
        if file is not None and file.winner is not None and record.same_copy(file.winner):
            force.append(key)
        else:
            notes.append(f"{screen_name(key)}: you chose to merge it anyway, but its copy changed since, so that "
                         "choice no longer applies")
    return force, notes


def _read_toc(package_dir, keys):
    """({profile key: (bundle, TocEntry)} for keys in the package's bundles; why they can't be read, or None)"""
    content = package_dir / "content"
    try:
        bundles = list_bundles(content)
        names = {entry.name.lower() for entry in os.scandir(content)}
    except (FileNotFoundError, NotADirectoryError):
        return {}, None
    except OSError as e:
        return {}, str(e)
    if bundles and "metadata.store" not in names:
        return {}, "it has no metadata.store, so the game doesn't load it"
    try:
        return read_bundle_tocs(content, keys), None
    except SmoothUIError as e:
        return {}, str(e)


def _changed(record, winner) -> tuple[Cause, str]:
    """(FileState.cause, the message) for a record about another copy than the winner's"""
    if (record.mod or "").lower() != winner.origin.lower():
        return Cause.LOAD_ORDER, f"{copy_name(winner.origin)} is used now, not {copy_name(record.mod)}"
    return Cause.UPDATED, "the game was updated" if winner.origin == GAME_FILES else f"{winner.origin} was updated"


def copy_name(origin):
    """A copy, by where it came from (a mod's folder, Smooth UI's own or a compat patch's, or GAME_FILES), for
    messages"""
    if origin == GAME_FILES:
        return "the game's own copy"
    if origin and is_smoothui_folder(origin):
        return "Smooth UI's own copy"
    if origin and COMPAT_PATCH.fullmatch(origin):
        return f"the copy of {origin} (a Smooth UI compat patch)"
    return f"{origin}'s copy"


# For a file the manifest has no record of in not_held
_NO_RECORD = NotHeldRecord()
_NO_MANIFEST = PackageManifest()
_CHANGES_DONT_SHOW = "{mod}'s changes don't show."
_NOT_MERGED = "so it isn't merged."


def _shows(shown, origin, group=None, fps=None, release_fps=None, held=False):
    """What the game shows for a file while the package doesn't hold it, as a sentence: its own copy (the
    game's or its mod's; origin: that mod, if known), said of group if given (see original_frame_rate), or
    another copy that comes first (shown: the folder the game loads it from without the package, if any: Smooth
    UI's own, then without the mod's changes, or a compat patch's). fps: the rate it is merged for, if not
    release_fps, the installed Smooth UI's (Smooth UI's own copy then plays slowly, or less smoothly); held: the
    package holds the mod's copy as it is, or will once merged again"""
    if held:
        return original_frame_rate(group)
    if shown and is_smoothui_folder(shown) and origin not in (None, GAME_FILES):
        return _CHANGES_DONT_SHOW.format(mod=origin)
    if shown and shown != origin and (is_smoothui_folder(shown) or COMPAT_PATCH.fullmatch(shown)):
        if fps and fps != release_fps and is_smoothui_folder(shown):
            effect = (f": it plays at {fps / release_fps:.0%} speed" if fps < release_fps
                      else ", so it looks less smooth")
            return f"The game uses {copy_name(shown)} instead, made for {release_fps} fps{effect}."
        return f"The game uses {copy_name(shown)} instead."
    return original_frame_rate(group)
