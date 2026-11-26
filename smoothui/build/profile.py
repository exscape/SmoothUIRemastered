"""Profiles (which .redswf files to patch, and how) and compat override files.
The format is described at the top of config/profile_default.txt. Profiles don't set frame rates:
the build does (build-main.py --fps), and every file is patched to it.

Override files (build-compat.py --overrides) add settings for one other mod, on top of the ones the
Smooth UI release recorded in its manifest. They use the same format, but a file line refers to a
file both mods contain, rather than adding one. Speed rules are tried before the recorded ones, and
include/exclude/fix lines are added to them. Recorded settings can't be removed.

Override files may also mark patcher warnings that the other mod introduces as checked by hand, with
"reviewed: <kind> <Class.method> @<hash>" lines under "*", as the build prints them (see
smoothui/patcher/reviewed_warnings.py). They can't have groups."""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..common import fail, profile_key
from ..manifests import GameCopy
from ..patcher.fixes import check_fix_name
from ..patcher.patcher_core import PatchSettings
from ..patcher.reviewed_warnings import check_review
from ..patcher.swf_patcher import (
    SpeedRule,
    SpriteRef,
    parse_speed,
    parse_sprite_pattern,
)
from .shared import DEFAULT_PROFILE

log = logging.getLogger(__name__)

# ("shipped:" only to say what replaced it)
SETTING = re.compile(r"(include|exclude|fix|reviewed|source fps|game copy|retime|shipped|speed (\S+)):\s*(.*)")
# Where a setting is: under a file, under "*", or directly under a group (for every file of the group)
FILE, STAR, GROUP = "file", "*", "group"


@dataclass
class Entry:
    """The settings given for one file, for "*" (every file), or for every file of a group"""
    rules: list = field(default_factory=list)
    include: list = field(default_factory=list)
    exclude: list = field(default_factory=list)
    fixes: list = field(default_factory=list)       # names (see patcher/fixes/); only under a file
    reviewed: list = field(default_factory=list)    # reviews; override files only, under *
    source_fps: float | None = None                 # not under *
    game_copy: GameCopy | None = None               # "game copy:" (see Group.game_copy); only for a file
                                                    # outside groups
    group: str | None = None                        # a file's group (see Group)
    retime: bool = True                             # False: "retime: false"; only for a file outside groups

    def descriptions(self) -> list[str]:
        """Each speed/include/exclude/fix, as written in the profile"""
        return ([rule.description for rule in self.rules]
                + [f"include: {token}" for token in self.include]
                + [f"exclude: {token}" for token in self.exclude]
                + [f"fix: {name}" for name in self.fixes])


@dataclass
class Group:
    """A group block: files that only work together, so they are patched all or none (the merger leaves
    out the whole group if one can't be), with settings for every one of them"""
    name: str
    settings: Entry = field(default_factory=Entry)
    # "game copy:", what happens to the game's own copies of the files (mods' copies are patched in every
    # case): "shipped" (the release ships them patched), "merger-only" (the release records them but doesn't
    # ship them: only the merger builds them, from the game's files) or "unused" (the game never shows them:
    # nothing is built unless a mod has one). Also allowed under a file outside groups.
    game_copy: GameCopy = GameCopy.SHIPPED
    # Set by load_profile: what a file of the group gets without settings of its own. The release records it,
    # and the merger patches the files that mods add to the group's folder with it (e.g. a mod's own module)
    file_settings: PatchSettings | None = None


def _add_setting(entry: Entry, text: str, where: str, is_override: bool):
    match = SETTING.fullmatch(text)
    if not match:
        raise ValueError(f"unknown setting '{text}'")
    key, speed, value = match.groups()
    if not value:
        raise ValueError(f"'{key}' needs a value")
    if key == "reviewed":
        if not (is_override and where == STAR):
            raise ValueError("reviewed: only belongs under * in compat override files "
                             "(main builds use config/reviewed_warnings.txt)")
        entry.reviewed.append(check_review(value))
        return
    if key == "shipped":
        raise ValueError("shipped: is no longer a setting: 'shipped: no' is now 'game copy: merger-only'")
    if key == "game copy":
        if where != FILE or entry.group is not None or is_override:
            raise ValueError("game copy: only belongs under a group or a file outside groups in a profile (a "
                             "group's files share their group's)")
        if entry.game_copy is not None:
            raise ValueError("game copy: is given twice")
        entry.game_copy = _game_copy(value)
        return
    if key == "retime":
        if where != FILE or entry.group is not None or is_override:
            raise ValueError("retime: only belongs under a file outside groups in a profile")
        if value != "false":
            raise ValueError(f"retime: {value!r} isn't false (files are retimed unless they say retime: false)")
        if not entry.retime:
            raise ValueError("retime: is given twice")
        entry.retime = False
        return
    if key == "fix":
        if where != FILE:
            raise ValueError("fix: only belongs under a file, as each fix is for a specific file")
        check_fix_name(value)
        entry.fixes.append(value)
        return
    if key == "source fps":
        if where == STAR or is_override:
            raise ValueError("source fps: only belongs under a file or a group in a profile")
        if entry.source_fps is not None:
            raise ValueError("source fps: is given twice")
        try:
            entry.source_fps = float(value)
        except ValueError:
            raise ValueError(f"source fps: {value!r} is not a number") from None
        if not 1 <= entry.source_fps <= 255:
            raise ValueError(f"source fps: {value} is outside 1-255")
        return

    pattern = parse_sprite_pattern(value)
    if speed is not None:
        if not isinstance(pattern, str):
            raise ValueError("speed only takes class name regexes, not sprite ids or instance names")
        entry.rules.append(SpeedRule(re.compile(pattern), parse_speed(speed)))
        return
    if where != FILE and isinstance(pattern, SpriteRef):
        raise ValueError(f"sprite ids can't be used under {'*' if where == STAR else 'a group'}, as they differ "
                         "between files")
    getattr(entry, key).append(pattern)


def _game_copy(value: str) -> GameCopy:
    try:
        return GameCopy(value)
    except ValueError:
        raise ValueError(f"game copy: {value!r} isn't one of {', '.join(GameCopy)}") from None


def _add_group_setting(group: Group, text: str, game_copy_given: bool):
    if text.startswith("game copy:"):
        if game_copy_given:
            raise ValueError("game copy: is given twice")
        group.game_copy = _game_copy(text.split(":", 1)[1].strip())
        return
    _add_setting(group.settings, text, GROUP, False)


def parse_profile(path: Path, *, is_override: bool = False) -> tuple[dict[str, Entry], Entry, dict[str, Group]]:
    """Parse a profile, or a compat override file (whose file lines refer to files of the release).
    Returns ({profile key: Entry}, the "*" Entry, {name: Group}).

    Under a "group: NAME" line, the lines indented one level are the group's settings (for every file of
    the group) and its files, told apart by whether they parse as a setting; a file's own settings are
    indented deeper."""
    if not path.is_file():
        fail(f"file not found: {path}")
    files, star, groups = {}, None, {}
    entry = None        # what indented lines apply to (outside groups); the file whose settings follow (in one)
    group = None        # the group block the line is in
    group_indent = None     # the indentation of its settings and files
    game_copy_given = False     # whether the group block has a "game copy:" line

    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = re.split(r"(?:^|\s)#", line, maxsplit=1)[0].rstrip()
        if not line:
            continue
        indent, text = len(line) - len(line.lstrip()), line.strip()
        try:
            if indent and group is not None:
                group_indent = group_indent or indent
                if indent == group_indent and SETTING.fullmatch(text):
                    _add_group_setting(group, text, game_copy_given)
                    game_copy_given = game_copy_given or text.startswith("game copy:")
                    entry = None
                elif indent == group_indent:
                    entry = _add_file(files, text, group.name)
                elif indent > group_indent:
                    if entry is None:
                        raise ValueError("setting indented deeper, without a file of the group above it")
                    _add_setting(entry, text, FILE, is_override)
                else:
                    raise ValueError("indented less than the group's other lines")
            elif indent:
                if entry is None:
                    raise ValueError("indented setting without a file (or *) above it")
                _add_setting(entry, text, STAR if entry is star else FILE, is_override)
            elif text == "*":
                if star is not None:
                    raise ValueError("* is given twice")
                entry, group = (star := Entry()), None
            elif text.startswith("group:"):
                if is_override:
                    raise ValueError("groups belong in profiles, not in compat override files")
                name = text.split(":", 1)[1].strip()
                if not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
                    raise ValueError(f"group: {name!r} isn't a valid name (lowercase letters, digits, - and _)")
                if name in groups:
                    raise ValueError(f"group {name} is given twice")
                entry, group, group_indent, game_copy_given = None, Group(name), None, False
                groups[name] = group
            else:
                entry, group = _add_file(files, text, None), None
        except ValueError as e:
            fail(f"{path}:{number}: {e}")
    for name in groups:
        if not any(entry.group == name for entry in files.values()):
            fail(f"{path}: group {name} has no files")
    for key, entry in files.items():
        if not entry.retime and (entry.rules or entry.include or entry.exclude or entry.source_fps is not None):
            fail(f"{path}: {key} has retime: false, so speed, include, exclude and source fps don't apply to it")
    return files, star or Entry(), groups


def _add_file(files: dict[str, Entry], text: str, group: str | None) -> Entry:
    key = profile_key(text)
    if key in files:
        raise ValueError(f"{key} is listed twice")
    files[key] = Entry(group=group)
    return files[key]


def _unique(items) -> tuple:
    return tuple(dict.fromkeys(items))


def load_profile(path, fps: int) -> tuple[dict[str, PatchSettings], list[str], dict[str, Group], dict[str, GameCopy]]:
    """Read a profile (None: the default one), for a build at fps. Returns ({profile key:
    PatchSettings}, the settings shared by several files as written (under "*" and the groups), for
    patcher_core.find_rule_issues, {profile key: its Group} for the files in one, {profile key: its game
    copy} for every file (see Group.game_copy))"""
    path = Path(path) if path else DEFAULT_PROFILE
    files, star, groups = parse_profile(path)

    def settings(entry, shared):    # a file's settings (entry), with its group's (shared) and those under "*"
        if not entry.retime:
            return PatchSettings(fps, fixes=_unique(entry.fixes), retime=False)
        return PatchSettings(fps, _unique(entry.rules + shared.rules + star.rules),
                             _unique(entry.include + shared.include + star.include),
                             _unique(entry.exclude + shared.exclude + star.exclude),
                             _unique(entry.fixes), entry.source_fps if entry.source_fps is not None else shared.source_fps)

    profile, group_of, game_copy_of = {}, {}, {}
    for key, entry in files.items():
        group = groups.get(entry.group) if entry.group is not None else None
        if group:
            group_of[key] = group
        profile[key] = settings(entry, group.settings if group else Entry())
        game_copy_of[key] = group.game_copy if group else entry.game_copy or GameCopy.SHIPPED
    for group in groups.values():
        group.file_settings = settings(Entry(), group.settings)
    counts = Counter(entry.group for entry in files.values())
    others = Counter(entry.game_copy for entry in files.values() if entry.group is None and entry.game_copy not in (None, GameCopy.SHIPPED))
    log.info(f"Loaded {len(profile)} entries from {path}"
             + "".join(f"; group {name}: {counts[name]} files"
                       + ("" if group.game_copy is GameCopy.SHIPPED else f", game copy {group.game_copy}") for name, group in groups.items())
             + "".join(f"; game copy {value}: {count} files" for value, count in sorted(others.items())))
    shared = _unique([*star.descriptions(), *(text for group in groups.values() for text in group.settings.descriptions())])
    return profile, list(shared), group_of, game_copy_of


def apply_overrides(profile: dict[str, PatchSettings], path) -> tuple[dict[str, PatchSettings], list[str], set[str]]:
    """Add the settings in a compat override file to profile (which holds only the files both mods
    contain). Returns (the new profile, the override file's "*" settings as written, the reviews it
    gives)."""
    path = Path(path)
    files, star, _ = parse_profile(path, is_override=True)
    for key in files:
        if key not in profile:
            fail(f"{path}: {key} is not a file that both Smooth UI Remastered and the other mod contain")

    merged = {}
    for key, settings in profile.items():
        entry = files.get(key, Entry())
        merged[key] = PatchSettings(
            settings.target_fps,
            _unique(entry.rules + star.rules + list(settings.rules)),     # tried first
            _unique([*settings.include, *entry.include, *star.include]),
            _unique([*settings.exclude, *entry.exclude, *star.exclude]),
            _unique([*settings.fixes, *entry.fixes]),
            settings.source_fps, settings.retime)
    log.info(f"Applied overrides from {path} ({len(files)} files, {len(star.descriptions())} settings under *)")
    return merged, star.descriptions(), set(star.reviewed)
