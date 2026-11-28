"""Read <Documents>\\The Witcher 3\\mods.settings: which mods are enabled, and their priorities.

An INI file, one section per mod, named after its folder in Mods\\ (matched case-insensitively). The game
reads two keys, spelled exactly Enabled and Priority (any other spelling, e.g. priority, is ignored, as are
other keys such as Vortex's VK). Leading spaces and control characters in a value are skipped, then:
- Enabled: a value starting with "true" (any case) enables the mod, one starting with "fals" (any case)
  disables it; else a number (as for Priority) disables it if it is 0. No key, an empty value or no number:
  enabled.
- Priority: an optional sign and the digits after it (e.g. 5abc is 5); none, a negative number, or one past
  2147483647 counts as no priority.
- A missing file is the same as an empty one.

A section may appear more than once: the first value of each key counts, over all the sections spelled the
same, in file order (the game merges them). Of sections whose names differ only in case, the one whose name
sorts first (capitals before lowercase letters) counts; if a later one sets a key it doesn't, it isn't known
which one counts, so that is an error. (Game 5.02, when a mod's scripts fail to compile, adds a section
named after the mod's folder in lowercase, with Enabled=false. Beside the mod's own section with capitals,
it doesn't count, or, if that one has no Enabled, it isn't known whether it does: see
ModSettings.disabled_by_game.)

The file's syntax, read line by line: a line starting with [ is a section's header, named by the text up to
the first ] (or the end of the line); the rest of the line is ignored. Any other line with an = sets a key
(the text before the first =, spaces included: "Enabled =0" isn't Enabled) in the section above it. Every
other line is ignored, wherever it is: there is no comment syntax, so a comment is just such a line.

Game 5.02's parser stops reading the file, silently, at the first header without ], or whose name is empty or
has a space, a control character or a non-ASCII character; at a line starting with =; or at any line but a
blank one before the first header (a comment there makes it ignore the whole file). The sections below that
line are still read here (as a later patch may read them), but noted: see ModSettings.past_stop.

A file that can't be decoded (UTF-8, or UTF-16 with a BOM) is an error, never a guess.

set_entry writes a mod's entry as a text edit, so that everything else in the file stays as it was: other
sections, keys (e.g. Vortex's VK), comments, spelling, order and line endings. write_entry writes the file
as UTF-8 without a BOM, as at least some mod managers do, whatever it was read as.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

from ..common import SmoothUIError, fail
from ..files import read_file, write_file

# A section's header (after any characters up to a space): [, its name, then ] (the rest is ignored)
HEADER = re.compile(r"[\x00-\x20]*\[([^]]*)(]?)")
# The section names game 5.02 reads
NAME_5_02 = re.compile(r"[!-\x7f]+")
# The keys the game reads, spelled as it reads them; others are ignored
ENABLED, PRIORITY = "Enabled", "Priority"
KEYS = (ENABLED, PRIORITY)
# How the game reads a number: a sign and up to 64 digits, after skipping characters up to a space
NUMBER = re.compile(r"[+-]?[0-9]{1,64}")
SKIPPED = "".join(map(chr, range(0x21)))
PRIORITY_MAX = 2**31 - 1


class ModSettings(NamedTuple):
    """A mod's section in mods.settings"""
    enabled: bool
    priority: int | None    # None if it has no valid Priority
    # The name of the section that counts, if another one, spelled in lowercase, would disable the mod but
    # doesn't count (or may not, if the one that counts has no Enabled): what game 5.02 writes when a mod's
    # scripts fail to compile, beside a mod manager's section
    disabled_by_game: str | None = None
    # The line where game 5.02 stops reading the file ("line 12 ([])"), if the section that counts starts there
    # or below it: game 5.02 then ignores the section, which the other fields still describe
    past_stop: str | None = None


def read_mods_settings(path: Path) -> dict[str, ModSettings]:
    """{section name, lowercased: ModSettings} for each section of the mods.settings file at path"""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as e:
        fail(f"can't read mods.settings: {e}")
    return parse_mods_settings(data)


def parse_mods_settings(data: bytes) -> dict[str, ModSettings]:
    """read_mods_settings for the file's content"""
    merged: dict[str, dict[str, str]] = {}     # name: {key: its first value over the sections by that name}
    starts: dict[str, int] = {}     # name: the line index of its first header
    lines = _decode(data).splitlines()
    stop = _stop(lines)
    for name, start, values in _sections(lines):
        starts.setdefault(name, start)
        section = merged.setdefault(name, {})
        for key, value in values:
            section.setdefault(key, value)
    counted: dict[str, str] = {}    # name, lowercased: the name that counts, the one sorting first
    for name in sorted(merged):
        first = counted.setdefault(name.lower(), name)
        extra = set(merged[name]) - set(merged[first])
        # (But game 5.02's lowercase section, beside one without Enabled: see ModSettings.disabled_by_game)
        if extra and not (extra == {ENABLED} and name == name.lower()):
            fail(f"can't read mods.settings: [{first}] and [{name}] are sections for the same mod, and "
                 f"[{name}] sets {', '.join(sorted(extra))}, which [{first}] doesn't; keep only one of them")
    settings = {}
    for key, name in counted.items():
        enabled = _means_enabled(merged[name].get(ENABLED))
        disabled_by_game = (enabled and name != key and key in merged and ENABLED in merged[key]
                            and not _means_enabled(merged[key][ENABLED]))
        past_stop = f"line {stop + 1} ({lines[stop].strip()})" if stop is not None and starts[name] >= stop else None
        settings[key] = ModSettings(enabled, _priority(merged[name].get(PRIORITY)), name if disabled_by_game else None,
                                    past_stop)
    return settings


def _number(value: str) -> int | None:
    """The number value starts with, as the game reads it (after skipping spaces), or None"""
    number = NUMBER.match(value.lstrip(SKIPPED))
    return int(number[0]) if number else None


def _means_enabled(value: str | None) -> bool:
    """Whether an Enabled value (None: no key) enables the mod"""
    value = (value or "").lstrip(SKIPPED)
    start = value[:4].lower() if value[:4].isascii() else ""
    if start in ("true", "fals"):
        return start == "true"
    return _number(value) != 0


def _priority(value: str | None) -> int | None:
    """A Priority value's priority (None: no key), or None if it has no valid one"""
    number = _number(value or "")
    return number if number is not None and 0 <= number <= PRIORITY_MAX else None


def _sections(lines):
    """(name, line index, [(key, value)]) for each section in lines (a mods.settings file's), in order: the keys
    the game reads, with their values (see the module's docstring)"""
    sections = []
    for i, line in enumerate(lines):
        if (name := _header_name(line)) is not None:
            sections.append((name, i, []))
        elif sections:
            key, equals, value = line.lstrip(SKIPPED).partition("=")
            if equals and key in KEYS:
                sections[-1][2].append((key, value))
    return sections


def _stop(lines) -> int | None:
    """The index of the line in lines (a mods.settings file's) where game 5.02 stops reading it, or None (see
    the module's docstring)"""
    before_first = True
    for i, line in enumerate(lines):
        if header := HEADER.match(line):
            if not header[2] or not NAME_5_02.fullmatch(header[1]):
                return i
            before_first = False
        elif (text := line.lstrip(SKIPPED)).startswith("=") or (text and before_first):
            return i
    return None


def _decode(data: bytes) -> str:
    """mods.settings' text: UTF-16 with a BOM, or UTF-8 with or without one"""
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            return data.decode("utf-16")
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        fail("can't read mods.settings: it is neither UTF-8 text nor UTF-16 text with a byte order mark")


# ---- Writing an entry ----

# The line ending of a new file, as the game and the mod managers write it
NEW_FILE_NEWLINE = "\r\n"


def set_entry(text: str, name: str, enabled: bool = True, priority: int = 0) -> str:
    """text (a mods.settings file's content) with name's section set to enabled and priority.

    The section that counts is edited (of several, the first by the name sorting first); others are left
    as they are. In it, Enabled and Priority keep their place, and only get a new value if theirs could mean
    something else (e.g. Enabled=true is left alone, Priority=0abc is not); a key spelled in another case
    (enabled) is respelled, as the game reads only Enabled and Priority. A missing key is added on a new
    line right after the section's header, rather than at its end, where blank lines and comments usually
    belong to the next section. Without a section for name, one is appended, after a blank line. New lines use the
    file's line ending (its first one; CRLF if it has none).

    The section must come before the line where game 5.02 stops reading (see the module's docstring): a new one
    is put right before that line, and the one that counts, if it is below it, is moved there (up to the next
    header, with its other keys). If that line is inside another section, before that section's header
    instead, so that the keys below the line stay that section's."""
    lines = text.splitlines(keepends=True)
    newline = next((_ending(line) for line in lines if _ending(line)), NEW_FILE_NEWLINE)
    values = {ENABLED: "1" if enabled else "0", PRIORITY: str(priority)}

    def means_wanted(key, value):
        if key == ENABLED:
            return _means_enabled(value) == enabled
        return value.strip().isascii() and value.strip().isdigit() and int(value) == priority

    stop = _stop(lines)
    if stop is not None:    # (where ours goes: the header of the section the stop line is in, if any)
        stop = max((i for i in range(stop + 1) if _header_name(lines[i]) is not None), default=stop)
    headers = [(found, i) for i, line in enumerate(lines)
               if (found := _header_name(line)) is not None and found.lower() == name.lower()]
    if not headers:
        new = [f"{line}{newline}" for line in (f"[{name}]", *(f"{key}={value}" for key, value in values.items()))]
        if stop is not None:
            return "".join(lines[:stop] + new + [newline] + lines[stop:])
        if not text:
            before = ""
        elif not _ending(text):
            before = newline * 2    # end the last line, then a blank line
        else:
            before = newline if lines[-1].strip() else ""
        return text + before + "".join(new)

    found, start = min(headers)
    end = next((i for i in range(start + 1, len(lines)) if _header_name(lines[i]) is not None), len(lines))
    if "]" not in lines[start]:     # game 5.02 stops reading there
        lines[start] = f"[{found}]{_ending(lines[start])}"
    if stop is not None and start > stop:
        section = lines[start:end]
        section[-1] += "" if _ending(section[-1]) else newline
        del lines[start:end]
        lines[stop:stop] = section
        start, end = stop, stop + len(section)
    missing = dict(values)
    for i in range(start + 1, end):
        before, equals, value = lines[i].partition("=")
        key = next((key for key in values if key.lower() == before.lstrip(SKIPPED).lower()), None)
        if not equals or key is None:
            continue
        missing.pop(key, None)
        ending = _ending(value)
        body = value[:len(value) - len(ending)]
        if not means_wanted(key, body):
            body = body[:len(body) - len(body.lstrip())] + values[key]
        lines[i] = f"{before[:len(before) - len(key)]}{key}={body}{ending}"
    if missing:
        if not _ending(lines[start]):
            lines[start] += newline
        lines[start + 1:start + 1] = [f"{key}={value}{newline}" for key, value in missing.items()]
    return "".join(lines)


def _ending(line):
    """The line ending at the end of line, or "" """
    return line[len(line.rstrip("\r\n")):]


def _header_name(line):
    """The section name a line starts, or None"""
    header = HEADER.match(line)
    return None if header is None else header[1] if header[2] else header[1].rstrip(SKIPPED)


def write_entry(path: Path, name: str, *, backup: Path | None = None) -> bool:
    """Give name an enabled section with Priority 0 in the mods.settings file at path (see set_entry),
    creating the file if there is none. Returns whether the file changed. If it did, and there was a
    file, its old content is written to backup first (replacing any file there). Written as UTF-8 without
    a BOM, as files.py writes files. Fails (SmoothUIError) if the file can't be read for certain or
    written (naming the backup, if one was written: the file may be broken then)."""
    data = read_file(path)
    if data is not None:
        parse_mods_settings(data)   # fails if it can't be read for certain
    old = _decode(data) if data is not None else ""
    text = set_entry(old, name)
    if text == old:
        return False
    backed_up = False
    if data is not None and backup is not None:
        write_file(backup, data)
        backed_up = True
    try:
        write_file(path, text.encode("utf-8"))
        if parse_mods_settings(read_file(path) or b"").get(name.lower()) != ModSettings(True, 0):
            fail(f"mods.settings doesn't read back as written: [{name}] should have Enabled=1 and Priority=0")
    except SmoothUIError as e:
        if backed_up:
            fail(f"{e}. A copy of mods.settings from before is in {backup}")
        raise
    return True
