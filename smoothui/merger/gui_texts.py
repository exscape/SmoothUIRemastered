"""The merger window's own texts, and what its status card shows (status_card), together so that they can
be reviewed in one place. The library's messages stay with the library (state.py, policy.py, ...), the
screens' names in screens.py.

No Qt, and nothing that patches (the merger's window imports this at once): tests run without a window.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from .. import mod_reviews
from ..witcher3.source_file import GAME_FILES
from .game import FPS_RANGES, HUD_LOWEST, hud_rate
from .installed import Status
from .scan import PACKAGE_FOLDER, FileResult, is_own_folder
from .screens import file_name, group_name, join_names, screen_label, screen_name
from .state import Check, FileState, Severity, State
from .status import Cause, FileStatus, Level, Reason

if TYPE_CHECKING:
    from .builder import BuildResult


class Tone(StrEnum):
    """A text's tone: its color (theme.json) and the card's glyph"""
    NEUTRAL = "neutral"
    OK = "ok"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    UPDATE = "update"       # the button for a newer version
    CRITICAL = "critical"   # the button for a critical one
    MUTED = "muted"         # a label's secondary text


# Glyphs by tone, from Segoe UI Symbol (in Windows 10 and later)
GLYPHS = {Tone.NEUTRAL: "", Tone.OK: "✓", Tone.INFO: "ⓘ", Tone.WARNING: "⚠", Tone.ERROR: "✕"}

# ---- The window ----

TITLE = "Smooth UI Merger"
SCREENS_HEADING = "Screens other mods change"
SCREENS_NOTE = "Merged: the mod's copy of the screen now runs at Smooth UI's frame rate, with Smooth UI's fixes."
NOTES_HEADING = "Notes"
SHOW_LOG, HIDE_LOG = "Show log", "Hide log"
# Notices, above the card
NEWER_RELEASE = "A newer Smooth UI Remastered version is available ({version})"
DOWNLOAD_PAGE = "Download page"
UPDATE_AVAILABLE = "Smooth UI Tools v{version} is available: what's new"
CRITICAL_UPDATE = "Critical update: Smooth UI Tools v{version} fixes a serious bug"
UPDATE_NOW, LATER = "Update now", "Later"
# A message box, by stale mode (the game starts once it closes)
_MO2 = ("Smooth UI Tools can't run from inside the game folder when Mod Organizer 2 starts them: MO2 would move "
        "their own files (settings, logs, updates) into its overwrite folder.\n\nMove the folder {folder} out of the "
        "game folder, then point MO2's executables to the new place.")
MO2_INSIDE_GAME = {False: _MO2, True: _MO2 + "\n\nThe game starts now, without the merger."}
# The What's new dialog: the release notes of each newer version, newest first
WHATS_NEW_TITLE = "What's new in Smooth UI Tools v{version}"
RELEASE_HEADING = "Smooth UI Tools v{version}"
NO_NOTES = "No release notes."
UPDATE_NOTE = "Updating takes a few seconds: the merger closes, and opens again in the new version."
UPDATED = "Updated to Smooth UI Tools v{version}."
# While updating: the status card (the download), and a message box if it fails (nothing has changed then)
DOWNLOADING_UPDATE = "Downloading Smooth UI Tools v{version}..."
UPDATE_FAILED_TITLE = "Update failed"
UPDATE_FAILED = ("Smooth UI Tools v{version} couldn't be installed: {error}\n\nNothing has changed. Try again "
                 "later, or download the new version from {url}")
# Message boxes of the helper that swaps the files, after the merger has closed
UPDATE_NOT_INSTALLED = ("Smooth UI Tools couldn't be updated: {error}\n\nThe old version is still installed. Close "
                        "SmoothUILauncher.exe, the merger and the game, then start the merger again.")
UPDATE_START_FAILED = ("Smooth UI Tools were updated, but the new version didn't start: {error}\n\nStart "
                       "SmoothUIMerger.exe in {folder} yourself.")
# Notes, below the screens
COMPAT_REMOVABLE = "{folder} is no longer needed: the merged patches replace it. You can remove it."
UNKNOWN_FILES = "The merged patches' folder holds files the merger didn't write, so they stay: {names}"

REMOVE_TITLE = "Remove the merged patches?"
REMOVE_QUESTION = "Remove the merged patches from your Mods folder? Their mods.settings entry stays."
REMOVE_FAILED = "The merged patches can't be removed: {error}"
STOP_MERGE_TITLE = "Stop merging?"
STOP_MERGE = ("Merging isn't done yet. Closing now stops it halfway, so the merged patches are deleted (half-written "
              "ones could break the game).\n\nOnly do this if the merger seems stuck.\n\nClose anyway?")
# The list
ALSO_CHANGED = "Also changed by {mods}; the game uses {mod}'s copy, which comes first in the load order."
PATCH_ANYWAY = "Use the smooth version anyway"
PATCH_ANYWAY_NOTE = "It may then look or behave wrong in places."
# The card's button for every screen left out (anyway_button), and its question
PATCH_ALL_ANYWAY = "Use the smooth versions anyway"
PATCH_ANYWAY_TITLE = "Use the smooth version anyway?"
PATCH_ANYWAY_QUESTION = ("Smooth UI can't fully merge these screens:\n\n{screens}\n\nUse the smooth versions anyway? They "
                         "may then look or behave wrong in places. You can go back to the mods' own copies later, in "
                         "each one's details in the list.")
# The same, for screens left out only for code Smooth UI hasn't been checked with (see anyway_texts)
PATCH_ANYWAY_CODE_NOTE = "This often works. If something then runs too fast or looks wrong, you can go back to the mod's own copy here."
PATCH_ANYWAY_CODE_QUESTION = ("These screens use code Smooth UI hasn't been checked with yet:\n\n{screens}\n\nUse the "
                              "smooth versions anyway? This often works. If something then runs too fast or looks wrong, "
                              "you can go back to the mods' own copies in each one's details in the list.")
# The same, for a screen known not to work (in its details only, never on the card)
KNOWN_BROKEN_ANYWAY_NOTE = "It is known not to work with Smooth UI, so it will most likely look or behave wrong."
# {copies}: e.g. "modA's copy of Inventory is" (see known_broken_question)
KNOWN_BROKEN_QUESTION = ("{copies} known not to work with Smooth UI.\n\n"
                         "Use the smooth version anyway? It will most likely look or behave wrong. You can go back "
                         "to the mod's own copy later, in its details in the list.")
# On a card that is otherwise fine
KNOWN_BROKEN = "Left as they are, as they don't work with Smooth UI: {screens}."
# The user's choice not to merge a mod's copy (in the details of a screen merged or left out), and its reverse
DONT_MERGE = "Use the mod's own copy"
DONT_MERGE_NOTE = "The game then uses {mod}'s own copy, at its own frame rate. You can change this here."
DONT_MERGE_MOD = "Use the mod's own copies"
DONT_MERGE_MODS = "Use the mods' own copies"
# For a group's row (see dont_merge_texts)
DONT_MERGE_GROUP_NOTE = "The game then uses {mods} {group} files, at their own frame rate. You can change this here."
TURN_ON = "Use the smooth version"
TURN_ON_NOTE = "Keeps {mods} changes, at the higher frame rate."
TURNED_OFF = "These use the mod's own copy: {screens}."
# Screens that Smooth UI itself leaves out for a mod (a dont-merge line, see mod_reviews.py), by its reason; the
# last, for a reason from newer tools. {screens}: how many (ALREADY_SMOOTH), or the first few, then how many more
ALREADY_SMOOTH = "{screens} from {mod} already {verb} at a high frame rate: not merged."
# Mods' copies kept at their own frame rate, above Smooth UI's (see policy.PackageFile.speed)
SLOW = "{screens} from {mod} {verb} slowly, as {pronoun} made for a higher frame rate."
LEFT_OUT_FOR = "Not merged, as Smooth UI leaves them out for {mod}: {screens}."
MAX_RULE_SCREENS = 3
# The same, for those that a trial found would merge now (see turn_on_note)
MERGES_NOW = "These aren't merged, but would merge now: {screens}. You can use the smooth version in their details."
MERGES_NOW_NOTE = "It would merge now: {what} {was} updated since."
# A row's change, until the next merge applies it (see MergerWindow.changes)
TO_SMOOTH = "→ Smooth version"
TO_OWN_COPY = "→ Mod's own copy"
UNDO = "Undo"
# A row names its mods (see row_mods) while they fit in this many characters, else counts or cuts them
MAX_ROW_MODS = 30
# A group's row: after the files that keep it out, instead of each file left out with them
GROUP_LEFT_OUT = "The rest of the {group} is left out too, as it is merged whole or not at all."
# A group's row names this many files; the others are in the log (see group_log_lines)
MAX_GROUP_FILES = 2
MORE_GROUP_FILES = "And {count} others: see the log."

DELETE_FAILED = "The merged patches can't be deleted: {error}\n\nDelete the folder {folder} yourself before you play."
FAILED = "Smooth UI Merger failed:\n\n{error}\n\nDetails are in data\\{log}."
GAME_NOT_STARTED = "The game can't be started:\n\n{error}\n\nCommand: {command}"
GAME_RUNNING_MERGE = "The game is running: close it, then merge again."
GAME_RUNNING_REMOVE = "The game is running: close it, then remove the merged patches."

# ---- The welcome page (first run) and the settings page ----

WELCOME_HEADING = "Welcome to Smooth UI Merger"
WELCOME = ("Many UI mods change the same screens as Smooth UI Remastered. The game then shows their copies, "
           "without Smooth UI's improved frame rate. The merger adds Smooth UI's changes to those copies, in a mod "
           "of its own ({folder}) that the game loads first. Your mods themselves are never changed.")
CONTINUE = "Continue"
SETTINGS = "Settings"
SAVE, CANCEL = "Save", "Cancel"
# The game folder
GAME_HEADING = "Your game"
LOOKING_FOR_GAME = "Looking for the game..."
GAME_NOT_FOUND = "The game wasn't found: choose its folder."
CHOOSE_FOLDER = "Choose another folder..."
CHOOSE_FOLDER_TITLE = "Choose the game's folder (the one that holds bin, content and Mods)"
SETTINGS_NOT_SAVED = "The settings can't be saved: {error}"
# The frame rates and the Smooth HUD setting (game.Settings), on the welcome and settings pages
FPS_HEADING = "Frame rate"
MENU_FPS = "Menus:"
FPS_SUFFIX = " fps"
# Below the menus' rate: {display} (DISPLAY_RATE) only if Windows tells the display's refresh rate
MENU_FPS_NOTE = ("Inventory, map, Gwent and every other screen but the HUD: enter your frame rate cap, or your "
                 "display's refresh rate{display} if you don't cap it.")
DISPLAY_RATE = " ({hz} Hz)"
# Instead, in red, while the menus' rate is outside FPS_RANGES
MENU_FPS_RANGE = "Enter {lowest}-{highest} fps for the menus."
SMOOTH_HUD = "Smooth HUD: minimap, picked-up items, damage numbers and more (recommended)"
HUD_FPS = "Frame rate in gameplay:"
FRAME_GENERATION = "Frame generation:"
FG_OFF = "Off"
HUD_FPS_NOTE = "Enter a typical low on an FPS counter, not the peak: at 70-90 fps, enter about 70."
FPS_UNSURE = "If unsure, enter less: too low only looks less smooth, too high plays slowly."
FPS_LINK = "How to choose ↗"
# The optional fixes (see requires.OPTIONAL_FIXES), on the settings page below the frame rates
OPTIONAL_HEADING = "Optional changes"
OPTIONAL_FIXES_TEXTS = {"health-bar-glow-fix": "Remove the brighter glow/outline from the health bar",
                        "menu-slide-fix": "Remove the slide when a menu opens or closes"}
# What the HUD is built for, by game.hud_rate's level ({rendered}: the rate the game renders in gameplay;
# {generated}: how frame generation makes it, if on)
HUD_ADVICE = {
    "ok": "HUD: built for {rate} fps{generated}.",
    "slowed": "HUD: built for {rate} fps, its minimum. At {rendered} fps{generated}, it plays at {speed:.0%} speed.",
    "too-low": ("HUD: {rendered} fps{generated} isn't supported: it needs at least {lowest} fps. Turn Smooth HUD "
                "off."),
    "too-high": "HUD: {rendered} fps{generated} is above its {highest} fps maximum: enter less.",
}
# In yellow, from the game's own settings (see rate_warnings)
MENUS_CAPPED = ("The game's frame rate limit is {cap} fps, so menus will play at {speed:.0%} speed. Raise the limit "
                "in the game's settings, or lower this rate.")
HUD_CAPPED = ("The game's frame rate limit is {cap} fps, so the HUD will play at about {speed:.0%} speed. Raise the "
              "limit in the game's settings, or lower \"Frame rate in gameplay\" above.")
FG_MISMATCH = "{type} Frame Generation seems to be on in the game. If so, set Frame generation here to match."
# Below this speed, a frame rate limit is worth a warning
SLOW_SPEED = 0.75
# The launcher
LAUNCHER_HEADING = "Starting the game"
LAUNCHER = "Start the game with SmoothUILauncher.exe: it checks your mods first, and opens the merger if they changed."
SETUP_LINK = "How to set it up with your mod manager ↗"
CREATE_SHORTCUT = "Create launcher shortcut"
SHORTCUT_NAME = "The Witcher 3 (Smooth UI)"
SHORTCUT_DESCRIPTION = "Starts The Witcher 3 through SmoothUILauncher.exe, which checks your mods first"
SHORTCUT_MADE = "Made on your desktop: {name}"
NO_LAUNCHER = "SmoothUILauncher.exe isn't next to the merger: unpack all of Smooth UI Tools into one folder"
# The update check
CHECK_UPDATES = "Check for updates when the merger starts (contacts GitHub)"
# The data folder
DATA_HEADING = "Data folder"
DATA = "The merger's settings, logs and records of the merged patches:\n{folder}"
OPEN_DATA = "Open the data folder"

# ---- The help page, the log folder and the bug report ----

HELP = "Help"
BACK = "Back"
VERSIONS_HEADING = "Versions"
MERGER_VERSION = "Smooth UI Tools v{version}"
SMOOTHUI_NOT_CHECKED = "Smooth UI Remastered: not checked yet"
GUIDE_HEADING = "Setting up"
GUIDE_LINK = "How to set up and use Smooth UI's tools ↗"
BUG_HEADING = "Reporting a bug"
BUG = ("A bug report lists your versions, what this window shows, the mods that change Smooth UI's screens, and "
       "the last warnings in the log. You can read and edit all of it before you copy it. Nothing is sent from here.")
REPORT_LINK = "Report a bug ↗"
WRITE_BUG_REPORT = "Write a bug report..."
BUG_DIALOG = ("This is everything the report says. Change it as you like (for example, to leave out a mod's name), "
              "then copy it into your bug report.\nPlease also mention what went wrong in your post. If the report ends "
              "with mods to fill in, please add their versions.")
CLOSE = "Close"
COPY_REPORT = "Copy to clipboard"
REPORT_COPIED = "Copied: paste it into your bug report."
ZIP_NOTE = ("If you're asked for more, save the full report: a zip with the merger's logs and settings, and your "
            "mods.settings (so it lists your mods). Your Windows user name is removed.")
SAVE_ZIP = "Save the full report (zip)"
BUG_REPORT_TITLE = "Bug report"
BUG_REPORT_FAILED = "The bug report can't be saved: {error}"
LICENSES_HEADING = "Licenses"
LICENSES = "Smooth UI's tools are free software (MIT license). The licenses of what they include are in their licenses folder."
OPEN_LICENSES = "Open the licenses folder"
OPEN_LOG_FOLDER = "Open log folder"


@dataclass(frozen=True, slots=True)
class Card:
    """What the status card shows. A button is (label, action); the first one is the default. Actions:
    merge, merge_and_play, merge_anyway, merge_anyway_and_play, play, abort, remove, remove_and_play, rescan,
    undo_changes, bug_report, smoothui_page, update.
    (The notices also use files_page.)"""
    tone: Tone
    headline: str
    sentences: tuple[str, ...] = ()
    buttons: tuple[tuple[str, str], ...] = ()
    default: bool = True                # whether the first button is the default (Enter presses it)
    busy: bool = False                  # something runs: show a progress bar
    progress: float | None = None       # busy: how far (0 to 1); None: unknown


# Buttons used on several cards
RESCAN = ("Re-scan", "rescan")
PLAY = ("Play", "play")
PLAY_ANYWAY = ("Play anyway", "play")
DONT_START = ("Don't start the game", "abort")

# A merge is needed: by what playing without it costs (state.Severity)
HEADLINES = {
    Severity.HIGH: "Your merged patches are out of date",
    Severity.MEDIUM: "Some screens aren't merged",
    Severity.LOW: "Merging again is recommended",
}
# What playing without merging costs, where the headline doesn't say it
COST = {
    Severity.HIGH: "Until you merge, those screens may look wrong or not work.",
    Severity.LOW: "Your game works as it is.",
}
PLAY_WITHOUT_MERGING = {
    Severity.HIGH: "Play without merging (may break mods)",
    Severity.MEDIUM: "Play without merging (screens not merged)",
    Severity.LOW: "Play without merging",
}
# The same where only an optional change is waiting: every screen is merged, but the change doesn't show yet
OPTIONAL_HEADLINE = "Merge to apply your change"
OPTIONAL_COST = "Until you merge, the game keeps the previous look."
OPTIONAL_PLAY = "Play without merging (change not applied)"
TONES = {Severity.HIGH: Tone.ERROR, Severity.MEDIUM: Tone.WARNING, Severity.LOW: Tone.INFO}
_ALARM = (Tone.OK, Tone.INFO, Tone.WARNING, Tone.ERROR)  # a card's tones, mildest first
# A mod that a tool like UIXL builds at game start loads after a copy of a screen it changes (see
# Check.loads_late): its card, when nothing else is wrong, and the sentence on the other cards (one per tool)
LOADS_LATE_HEADLINE = "{tools}'s load order is wrong"
LOADS_LATE = "Changes from {tool} mods won't show in the game."
LOADS_LATE_FIX = ("In your mod manager, give {folder} Priority 0. Or, in mods.settings, set Priority=0 in the [{folder}] "
                  "section (add it, with Enabled=1, if it's missing). Other mods should have a higher Priority number.")
LOADS_LATE_NOTE = ("{tool}'s load order is wrong, so changes from {tool} mods won't show: give {folder} Priority 0, in "
                   "your mod manager or mods.settings, and make sure all other mods have higher Priority numbers.")

# Causes are keyed by FileState.cause, or its state (see _cause), and by a merge's FileStatus, with Cause.FIXES
# for a copy merged without some fixes. The card names no screens: the list below it does. Those about
# mods' copies name the mods: one sentence per kind (MOD_CAUSES), from MODS (for one mod, for more).
MOD_CAUSES = {Cause.UPDATED: "changed", Cause.LOAD_ORDER: "changed", State.NO_LONGER_NEEDED: "changed",
              State.NOT_BUILT: "not merged", FileStatus.LEFT_OUT: "left out", FileStatus.FAILED: "left out",
              Cause.FIXES: "fixes"}
MODS = {
    "changed": ("{count} changed since the last merge: {mods}.", "{count} changed since the last merge: {mods}."),
    "not merged": ("{count} contains screens that aren't merged: {mods}.",
                 "{count} contain screens that aren't merged: {mods}."),
    "left out": ("{count} has screens that can't be fully merged; see the list below.",
                 "{count} have screens that can't be fully merged; see the list below."),
    "fixes": ("{count} has screens merged without some fixes: {mods}.",
              "{count} have screens merged without some fixes: {mods}."),
}
# The same kinds, for the game's own copies: the HUD's (GAME_FILES), and Smooth UI's other screens, built from
# the game's copies at a frame rate other than the download's (GAME_SCREENS)
GAME_SCREENS = "game screens"
GAME_SCREEN_COPIES = {
    "changed": "The game was updated.",
    "not merged": "Smooth UI's screens aren't built for your frame rate yet.",
    "left out": "Some of Smooth UI's screens can't be built for your frame rate; see the list below.",
    "fixes": "Some of Smooth UI's screens are built without some fixes.",
}
GAME_COPIES = {
    "changed": "The game was updated.",
    "not merged": "The HUD isn't merged yet.",
    "left out": "The HUD can't be fully merged.",
    "fixes": "The HUD is merged without some fixes.",
}
# Below the sentences about mods' copies (left out, or merged without some fixes)
REPORT_MODS = f"Please report this ({WRITE_BUG_REPORT}), with each mod's version."
NUMBERS = ("No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten")
# The other causes, one sentence each: one with {mod} once per mod, one without it once. _ENTRY: an OVERRIDDEN
# file that a merge fixes, as the package's own mods.settings entry is the cause. _HELD_UNCLEAR: an UNDETERMINED
# file that the package holds (a merge removes it)
_ENTRY = "entry"
_HELD_UNCLEAR = "held unclear"
CAUSES = {
    Cause.SMOOTHUI: "Smooth UI was updated.",
    Cause.MERGER: "The merger was updated.",
    Cause.FPS: "The frame rate changed since the last merge.",
    Cause.GAME: "The game was updated since this Smooth UI's release: merge to rebuild its changed screens (untested).",
    State.DAMAGED: "The merged patches are damaged.",
    _ENTRY: "The merged patches' mods.settings entry is missing or changed.",
    State.OVERRIDDEN: "{mod} has priority 0 too, and its name sorts first.",
    State.UNDETERMINED: "The load order doesn't decide which mod's copy the game uses for some screens.",
    _HELD_UNCLEAR: "The load order can't be determined for some screens. Merging removes them from the merged "
                   "patches, so the game then uses a mod's own copy, at its original frame rate.",
    FileStatus.GROUP_LEFT_OUT: "The HUD only works if all of it is merged, so it is left out.",
    Cause.SETTING: "The \"Smooth HUD\" setting changed since the last merge.",
    Cause.OPTIONAL: "An optional change was turned on or off since the last merge.",
    FileStatus.BY_CHOICE: "Your choice of screens not to merge changed since the last merge.",
    FileStatus.BY_RULE: "Smooth UI's list of screens not to merge changed since the last merge.",
    Cause.SMOOTHUI_FIRST: "The game uses Smooth UI's copy of some screens, without your mods' changes.",
}
# What a Smooth UI that can't be used costs, beyond the mods' screens (by installed.Status)
RISKS = {
    Status.TWO_FOLDERS: "Until then, the game's menus may look wrong or break.",
    Status.UNKNOWN: "Until then, Smooth UI itself may not work as intended.",
}
MORE_CAUSES = "And {count} more: see the list below."
MAX_CAUSES = 2          # sentences about causes on a card, the last one perhaps MORE_CAUSES

# In stale mode, an unknown Smooth UI build makes the merger look for an update at once (update_search)
LOOKING, NOTHING_FOUND = "looking", "nothing found"
UPDATE_TOOLS = ("Update Smooth UI Tools", "update")
LOOKING_FOR_UPDATE = "Looking for a newer Smooth UI Tools..."
UPDATE_FOUND = "Smooth UI Tools v{version} is available."
CRITICAL_UPDATE_FOUND = "Smooth UI Tools v{version} is available, a critical update."
NO_UPDATE = "No newer Smooth UI Tools is out yet."


def hud_speed(game_fps: int, fg: int, cap: int | None) -> float:
    """The speed the HUD built for this rate in gameplay and multiplier plays at, under the game's frame rate
    limit (cap, None: none; it limits the frames shown, so frame generation divides it too)"""
    return min(round(min(game_fps, cap or game_fps) / fg) / hud_rate(game_fps, fg)[0], 1.0)


def hud_advice(game_fps: int, fg: int, cap: int | None = None) -> tuple[Tone, str]:
    """The tone and text below the HUD's inputs (see game.hud_rate; cap: see hud_speed). The limit changes the
    speed it plays at, not what it's built for or how well that works."""
    rate, _, level = hud_rate(game_fps, fg)
    tone = {"ok": Tone.NEUTRAL, "slowed": Tone.WARNING, "too-high": Tone.ERROR, "too-low": Tone.ERROR}[level]
    limited = level == "slowed" and cap and cap < game_fps
    shown = f"the game's {cap} fps limit" if limited else game_fps
    rendered = round(min(game_fps, cap) / fg) if limited and cap else round(game_fps / fg)
    generated = f" ({shown} ÷ {fg}x frame generation)" if fg > 1 else f" ({shown})" if limited else ""
    return tone, HUD_ADVICE[level].format(rate=rate, rendered=rendered, speed=hud_speed(game_fps, fg, cap),
                                          generated=generated,
                                          lowest=HUD_LOWEST, highest=FPS_RANGES["hud_fps"][1])


def rate_warnings(frames, menus: int, smooth_hud: bool, game_fps: int, fg: int) -> tuple[str, str]:
    """The warnings for the menus and for the HUD ("": none) about the rates shown, given the game's settings
    (frames: a user_files.FrameSettings; None: unknown)."""
    if frames is None:
        return "", ""
    menus_text, hud_texts = "", []
    if frames.cap:
        if frames.cap / menus < SLOW_SPEED:
            menus_text = MENUS_CAPPED.format(cap=frames.cap, speed=frames.cap / menus)
        speed = hud_speed(game_fps, fg, frames.cap)
        # (A HUD at its minimum rate: hud_advice's line already says all this)
        if smooth_hud and frames.cap < game_fps and speed < SLOW_SPEED and hud_rate(game_fps, fg)[2] != "slowed":
            hud_texts.append(HUD_CAPPED.format(cap=frames.cap, speed=speed))
    if smooth_hud and frames.fg_type and fg == 1:
        hud_texts.append(FG_MISMATCH.format(type=frames.fg_type))
    return menus_text, "\n".join(hud_texts)


def rates_text(target_fps, hud_fps) -> str:
    """The rates screens are built for, e.g. "144 fps (HUD: 90 fps)" (hud_fps None, or the same: not named)"""
    return f"{target_fps} fps" + (f" (HUD: {hud_fps} fps)" if hud_fps and hud_fps != target_fps else "")


def smoothui_build(installed, target_fps=None, hud_fps=None) -> str | None:
    """The installed Smooth UI build and the rates it is merged for (None: its own; hud_fps None: the HUD isn't
    merged), e.g. "Smooth UI Remastered v0.3.4, 144 fps (HUD: 90 fps)"; None if it can't be used"""
    if not (installed and installed.usable):
        return None
    return f"Smooth UI Remastered {installed.version.split('-')[0]}, {rates_text(target_fps or installed.fps, hud_fps)}"


def status_card(found: Check | None, *, stale: bool, busy: str | None = None, scan_error: str | None = None,
                merged: BuildResult | None = None, merge_error: str | None = None,
                progress: tuple[int, int] | None = None, update: str | None = None, critical: bool = False,
                update_search: str | None = None, merges_now=(), changes: int = 0) -> Card:
    """What the status card shows, from the window's state. found: the last check (None until one ends);
    stale: whether the launcher opened the window; busy: what runs in a thread ("scan", "build", "remove" or
    "update"); scan_error: why the last check failed; merged and merge_error: the result of the window's
    last merge, or why it failed; progress: the merge's or the update's download (done, total), once known;
    update: a newer Smooth UI Tools version, if one was found (critical: a critical one); update_search: in
    stale mode, LOOKING or NOTHING_FOUND while or after looking for one (None: not looked for, or the check
    failed); merges_now: the files the user chose not to merge that would merge now (see
    builder.merges_now); changes: how many changes the rows' buttons marked, for the next merge.

    Outside stale mode, only the cards that are fine to play from have Play, first: up to date, or with
    screens that use their mods' own copies (left out, or merged without some fixes).
    In stale mode, every card has a button that plays, except while merging or removing. There, an unknown
    Smooth UI build (which a newer version of the tools may know) says what the update check found, and
    leads with the update if there is one."""
    if busy == "update":
        fraction = progress[0] / progress[1] if progress and progress[1] else None
        return Card(Tone.NEUTRAL, DOWNLOADING_UPDATE.format(version=update), busy=True, progress=fraction)
    card = _card(found, stale, busy, scan_error, merged, merge_error, progress, merges_now, changes)
    if stale and not busy and found is not None and found.scan.installed.status == Status.UNKNOWN:
        if update:
            found_text = CRITICAL_UPDATE_FOUND if critical else UPDATE_FOUND
            return replace(card, sentences=(*card.sentences, found_text.format(version=update)),
                           buttons=(UPDATE_TOOLS, *card.buttons))
        if update_search == LOOKING:
            return replace(card, sentences=(*card.sentences, LOOKING_FOR_UPDATE), busy=True)
        if update_search == NOTHING_FOUND:
            return replace(card, sentences=(*card.sentences, NO_UPDATE))
    return card


def _card(found, stale, busy, scan_error, merged, merge_error, progress, merges_now=(), changes=0) -> Card:
    if busy == "build":
        return _merging(stale, progress)
    if busy == "remove":
        return Card(Tone.NEUTRAL, "Removing the merged patches...", busy=True)
    if busy == "scan" or (found is None and scan_error is None):
        buttons = (("Play without waiting", "play"), DONT_START) if stale else ()
        return Card(Tone.NEUTRAL, "Checking your mods...", buttons=buttons, default=False, busy=True)
    if scan_error is not None:
        return Card(Tone.ERROR, "Can't read your mods", (_sentence(scan_error),), (PLAY_ANYWAY, DONT_START) if stale else (RESCAN,))
    assert found is not None    # (the scan is done)
    # Smooth UI can't be used now (by the scan after the merge): merging again would fail, so it isn't offered.
    # (Downloaded manifests or reviews that may change that make the window scan again, without the merge's result.)
    cant_merge = not found.scan.installed.usable
    if merge_error is not None:     # (Before the changes, which a failed merge keeps: its Merge again applies them)
        sentences = (_sentence(merge_error),)
        if cant_merge:
            installed = _sentence(found.scan.installed.message)
            sentences += (installed,) if installed.rstrip(".").lower() not in merge_error.lower() else ()
            buttons = (PLAY_ANYWAY, DONT_START) if stale else (RESCAN, (WRITE_BUG_REPORT, "bug_report"))
        elif stale:
            buttons = (("Merge again and play", "merge_and_play"), (_play_without_merging(found), "play"), DONT_START)
        else:
            buttons = (("Merge again", "merge"), (WRITE_BUG_REPORT, "bug_report"))
        return Card(Tone.ERROR, "Merging failed", sentences, buttons)
    if changes:
        headline = f"{_count(changes, 'change')} not applied yet"
        return Card(Tone.INFO, headline, (), (("Merge and play", "merge_and_play") if stale else ("Merge", "merge"),
                                         ("Undo changes", "undo_changes"), *((DONT_START,) if stale else ())))
    if merged is not None:
        card = _merged(merged, stale, cant_merge)
        card = replace(card, sentences=(*card.sentences, *_loads_late(found)))
    else:
        card = _checked(found, stale, merges_now)
    # A card may tell a problem besides its subject (such as _loads_late's): its tone shows the worst one
    if found.severity is not None and _ALARM.index(card.tone) < _ALARM.index(TONES[found.severity]):
        card = replace(card, tone=TONES[found.severity])
    return card


def _loads_late(found: Check) -> tuple[str, ...]:
    """The sentences for the tools' mods that load too late (see Check.loads_late), for a card about something else"""
    return tuple(LOADS_LATE_NOTE.format(tool=built.tool.name, folder=built.mod.folder) for built in found.loads_late)


def _play_without_merging(found: Check | None) -> str:
    """The button that plays without merging, by what that costs. Where a merge would replace Smooth UI's copy with a
    mod's, that mod's changes are missing, which can break it: the card stays as it is, but the button says so."""
    if not (found and found.merge_severity):
        return "Play without merging"
    hides_mod = any(file.severity is not None and found.scan.files[file.path].hides_mod for file in found.states)
    if not hides_mod and _only_optional(found):
        return OPTIONAL_PLAY
    return PLAY_WITHOUT_MERGING[Severity.HIGH if hides_mod else found.merge_severity]


def _only_optional(found: Check) -> bool:
    """Whether a merge is only asked for to apply an optional change"""
    return all(file.cause is Cause.OPTIONAL for file in found.states if file.severity is not None)


def _merging(stale, progress):
    if progress is None:
        headline, fraction = "Merging...", None
    elif progress[0] < progress[1]:
        headline, fraction = f"Merging: {progress[0]} of {_count(progress[1], 'screen')}", progress[0] / progress[1]
    else:
        headline, fraction = "Writing the merged patches...", 1.0
    return Card(Tone.NEUTRAL, headline, ("The game starts when it's done.",) if stale else (), busy=True, progress=fraction)


def _merged(result: BuildResult, stale, cant_merge):
    """After a merge in the window (cant_merge: see _card)"""
    scan = result.scan
    rules = [(key, scan.group_of.get(key), choice.mod, choice.reason) for key, choice in scan.screens_off.items()
             if choice.reason is not None]
    known = _screens(KNOWN_BROKEN, [*((file.path, file.group, file.mod) for file in result.files
                                      if file.status is FileStatus.KNOWN_BROKEN),
                                    *((path, group, mod) for path, group, mod, reason in rules
                                      if reason == mod_reviews.KNOWN_BROKEN)])
    known += _by_rule([rule for rule in rules if rule[3] != mod_reviews.KNOWN_BROKEN])
    slow = _slow((file.path, file.group, file.mod) for file in result.files if file.speed is not None)
    known += slow
    known += _screens(TURNED_OFF, ((key, scan.group_of.get(key), choice.mod)
                                   for key, choice in scan.screens_off.items() if choice.reason is None))
    if result.clean:
        included = [(file.mod, file.path, file.group) for file in result.files if file.status.included]
        text = _patched(included)
        headline = (f"Merged: {text}" if text else "Merged" if included
                    else "Merged: your mods' copies already run at a high frame rate"
                    if any(file.status is FileStatus.UNCHANGED for file in result.files)
                    else "Nothing to merge")
        return Card(Tone.INFO if slow else Tone.OK, headline, known,
                    (PLAY, DONT_START) if stale else (PLAY, RESCAN))
    causes = []
    for file in result.files:
        if file.status in (FileStatus.LEFT_OUT, FileStatus.FAILED, FileStatus.GROUP_LEFT_OUT):
            causes.append((file.status, _who(file.mod, file)))
        elif file.fixes_not_applied:
            causes.append((Cause.FIXES, _who(file.mod, file)))
    notes = []
    if result.check_problems:
        notes.append("Some merged screens don't load as they should: see the notes below.")
    if result.problems or result.installation.written.unknown_files:
        notes.append("See the notes below.")
    headline = ("Merged, but some screens couldn't be merged" if any(file.severity is Level.ERROR for file in result.files)
                else "Merged, with problems")
    report = _report(causes)
    anyway = () if cant_merge else anyway_button(len(left_out(None, result)), stale)
    # Only screens left out or merged without some fixes: the game then uses those mods' own copies (a
    # re-scan's card offers Play too), so the user can play from here; not with what the notes tell of
    play = (PLAY,) if not notes and not cant_merge else ()
    buttons = ((PLAY_ANYWAY, *anyway, DONT_START) if stale
               else (*play, RESCAN, *anyway, *([(WRITE_BUG_REPORT, "bug_report")] if causes else [])))
    # (Not what is known not to work, or turned off: that is fine, and the problems come first)
    return Card(Tone.WARNING, headline, _sentences(causes, [*report, *notes]), buttons)


def left_out(found: Check | None, merged: BuildResult | None = None) -> list[str]:
    """The screens left out for problems with their rescale (never for a failure), which can be merged
    anyway: by the window's last merge if there is one (merged), else by the last check (found)"""
    if merged is not None:
        return [file.path for file in merged.files if file.status is FileStatus.LEFT_OUT]
    return ([state.path for state in found.states if state.state is State.NOT_HELD and state.cause is FileStatus.LEFT_OUT]
            if found else [])


def anyway_button(count: int, stale: bool) -> tuple[tuple[str, str], ...]:
    """The card's button that merges the left-out screens anyway (none if there are none)"""
    if not count:
        return ()
    label = PATCH_ANYWAY if count == 1 else PATCH_ALL_ANYWAY
    return ((f"{label} and play", "merge_anyway_and_play") if stale else (label, "merge_anyway"),)


def anyway_texts(reasons) -> tuple[str, str]:
    """(the note by a row's Merge anyway, the card's question) for screens left out, by their reasons (see
    state.WHY): gentle if each one only uses code Smooth UI hasn't been checked with, which often works"""
    if reasons and all(reason is Reason.CODE for reason in reasons):
        return PATCH_ANYWAY_CODE_NOTE, PATCH_ANYWAY_CODE_QUESTION
    return PATCH_ANYWAY_NOTE, PATCH_ANYWAY_QUESTION


def _checked(found: Check, stale, merges_now=()):
    """From the last check (merges_now: see status_card)"""
    installed = found.scan.installed
    if found.package_without_smoothui:
        if installed.status in (Status.NOT_INSTALLED, Status.DISABLED):
            disabled = installed.status == Status.DISABLED
            sentences = ("Without Smooth UI, they may break your mods' screens.",
                         f"Remove them, or {'enable' if disabled else 'install'} Smooth UI again.")
            buttons = ((("Remove them and play", "remove_and_play"), PLAY_ANYWAY, DONT_START) if stale
                       else (("Remove the merged patches", "remove"), RESCAN))
            return Card(Tone.ERROR, f"Smooth UI is {'disabled' if disabled else 'not installed'}, but its merged patches "
                        "are still installed", sentences, buttons)
        return Card(Tone.ERROR, "The merged patches don't fit the installed Smooth UI", (_sentence(installed.message),),
                    (PLAY_ANYWAY, DONT_START) if stale else (RESCAN,))
    if not installed.usable:
        if found.scan.conflicts and installed.status in RISKS:
            card = _unusable(installed, stale)
            mods = f"These mods' screens may look wrong too: {join_names(found.scan.conflicts)}."
            return replace(card, tone=Tone.ERROR, sentences=(*card.sentences, *((mods,) if installed.status == Status.UNKNOWN else ())))
        if found.scan.conflicts:
            sentences = (_sentence(installed.message),
                         f"Until then, these mods' screens may look wrong: {join_names(found.scan.conflicts)}.")
            return Card(Tone.ERROR, "Smooth UI can't be used with your mods right now", sentences,
                        (PLAY_ANYWAY, DONT_START) if stale else (RESCAN,))
        return _unusable(installed, stale)

    if found.stale:
        severity = found.merge_severity
        if severity is None:
            # Only a tool's mod that loads too late: only the user can change that
            late = found.loads_late
            sentences = [sentence.format(tool=built.tool.name, folder=built.mod.folder)
                         for built in late for sentence in (LOADS_LATE, LOADS_LATE_FIX)]
            return Card(Tone.WARNING, LOADS_LATE_HEADLINE.format(tools=join_names([built.tool.name for built in late])),
                        tuple(sentences), (PLAY_ANYWAY, DONT_START) if stale else (RESCAN,))
        files = sorted((file for file in found.states if file.severity is not None), key=lambda file: -(file.severity or 0))
        causes = [(_cause(file), _who(_changed_mod(file, found), file)) for file in files]
        late = _loads_late(found)
        if not found.needs_build:
            # Only another mod at Priority 0 that sorts first: a merge changes nothing
            fix = "Give it a priority above 0 (in your mod manager or mods.settings), then re-scan."
            return Card(Tone.WARNING, "Another mod loads before the merged patches", _sentences(causes, [fix, *late]),
                        (PLAY_ANYWAY, DONT_START) if stale else (RESCAN,))
        buttons = ((("Merge and play", "merge_and_play"), (_play_without_merging(found), "play"), DONT_START) if stale
                   else (("Merge", "merge"), RESCAN))
        if _only_optional(found):
            return Card(TONES[severity], OPTIONAL_HEADLINE, _sentences(causes, [OPTIONAL_COST, *late]), buttons)
        cost = [COST[severity]] if severity in COST else []
        return Card(TONES[severity], HEADLINES[severity], _sentences(causes, [*cost, *late]), buttons)

    # Up to date: what the merged patches hold, and what they can't
    causes = [(_cause(file), _who(file.winner, file)) for file in found.states
              if file.state == State.UNDETERMINED
              or (file.state == State.NOT_HELD
                  and file.cause not in (FileStatus.UNCHANGED, Cause.TURNED_OFF, FileStatus.KNOWN_BROKEN,
                                         FileStatus.BY_CHOICE, FileStatus.BY_RULE))
              or file.cause is Cause.FIXES]
    patched = [(file.winner, file.path, file.group) for file in found.states if file.state == State.UP_TO_DATE]
    known = _screens(KNOWN_BROKEN, ((file.path, file.group, file.winner) for file in found.states
                                    if file.state is State.NOT_HELD and (file.cause is FileStatus.KNOWN_BROKEN or (
                                        file.cause is FileStatus.BY_RULE and file.reason == mod_reviews.KNOWN_BROKEN))))
    known += _by_rule([(file.path, file.group, file.winner, file.reason) for file in found.states
                       if file.state is State.NOT_HELD and file.cause is FileStatus.BY_RULE
                       and file.reason != mod_reviews.KNOWN_BROKEN])
    slow = _slow((file.path, file.group, file.winner) for file in found.states if file.speed)
    known += slow
    off = [file for file in found.states if file.state is State.NOT_HELD and file.cause is FileStatus.BY_CHOICE]
    now_groups = {file.group for file in off if file.path in merges_now and file.group}
    now = [file for file in off if file.path in merges_now or file.group in now_groups]
    known += _screens(TURNED_OFF, ((file.path, file.group, file.winner) for file in off if file not in now))
    known += _screens(MERGES_NOW, ((file.path, file.group, file.winner) for file in now))
    if causes:
        headline = ("Some screens are merged without all fixes" if all(cause is Cause.FIXES for cause, _ in causes)
                    else "Some screens can't be merged")
        anyway = anyway_button(len(left_out(found)), stale)
        buttons = (PLAY, *anyway, DONT_START) if stale else (PLAY, RESCAN, ("Merge again", "merge"), *anyway)
        # (Not for missing fixes alone: that card shows whenever the window opens, and a merge asks once)
        # (Not what is known not to work, or turned off: that is fine, and the problems come first)
        return Card(Tone.WARNING, headline, _sentences(causes, _report(causes, fixes=False)), buttons)
    if patched:
        held = _patched(patched)
        return Card(Tone.INFO if slow else Tone.OK, "Your merged patches are up to date",
                    (*([f"They hold {held}."] if held else []), *known),
                    (PLAY, DONT_START) if stale else (PLAY, RESCAN, ("Merge again", "merge")))
    if any(file.state is State.NOT_HELD and file.cause is FileStatus.UNCHANGED for file in found.states):
        return Card(Tone.OK, "Nothing to merge", ("Your mods' copies already run at a high frame rate.", *known),
                    (PLAY, DONT_START) if stale else (PLAY, RESCAN))
    if known:
        return Card(Tone.OK, "Nothing to merge", known, (PLAY, DONT_START) if stale else (PLAY, RESCAN))
    return Card(Tone.OK, "Nothing to merge", ("No other mod changes Smooth UI's screens.",),
                (PLAY, DONT_START) if stale else (PLAY, RESCAN))


def _report(causes, fixes=True) -> list[str]:
    """The card's request for a bug report, for causes ((key, mod), see _sentences): for screens left out, or
    (fixes) merged without some fixes; not for a group left out alone (another cause keeps it out)"""
    keys = {key for key, _ in causes}
    return [REPORT_MODS] if keys & {FileStatus.LEFT_OUT, FileStatus.FAILED} or (fixes and Cause.FIXES in keys) else []


def _unusable(installed, stale):
    """Smooth UI can't be used, and nothing installed depends on it (in stale mode, the launcher doesn't
    open the window then; a re-scan may find it)"""
    if installed.status == Status.NOT_INSTALLED:
        card = Card(Tone.WARNING, "Smooth UI Remastered isn't installed",
                    ("Install it, then re-scan.", "Using Mod Organizer 2? Start the merger from it."),
                    (("Get Smooth UI Remastered", "smoothui_page"), RESCAN))
    elif installed.status == Status.DISABLED:
        card = Card(Tone.INFO, "Smooth UI Remastered is disabled",
                    ("Enable it (in your mod manager, for example), then re-scan.",), (RESCAN,))
    else:
        headline = {Status.TOO_OLD: "Smooth UI Remastered is too old",
                    Status.TWO_FOLDERS: "Two Smooth UI folders are installed"}.get(installed.status,
                                                                                    "Unknown Smooth UI build")
        card = Card(Tone.WARNING, headline, (_sentence(installed.message), *([RISKS[installed.status]] if installed.status in RISKS else [])),
                    (RESCAN,))
    return replace(card, buttons=(PLAY_ANYWAY, DONT_START)) if stale else card


def row_status(file: FileState) -> tuple[Tone, str]:
    """A screen's tone (its glyph and color) and short status in the list"""
    state, cause = file.state, file.cause
    if state is State.UP_TO_DATE:
        if cause is Cause.FIXES:
            return Tone.WARNING, "Merged, fixes missing"
        if file.speed:
            return Tone.WARNING, "Merged, plays slowly"
        return (Tone.INFO, "Merged with warnings") if cause is FileStatus.FORCED else (Tone.OK, "Merged")
    if state is State.NOT_HELD and cause is FileStatus.UNCHANGED:
        if file.speed:
            return Tone.WARNING, "Plays slowly"
        return Tone.OK, f"Runs at {file.fps:g} fps" if file.fps else "High frame rate"
    if state is State.NOT_HELD:
        return {FileStatus.KNOWN_BROKEN: (Tone.INFO, "Known not to work"),
                FileStatus.BY_CHOICE: (Tone.INFO, "Mod's own copy"),
                FileStatus.BY_RULE: (Tone.INFO, "High frame rate" if file.reason == mod_reviews.ALREADY_SMOOTH else
                                     "Known not to work" if file.reason == mod_reviews.KNOWN_BROKEN else "Left out"),
                FileStatus.FAILED: (Tone.ERROR, "Can't merge"),
                FileStatus.GROUP_LEFT_OUT: (Tone.WARNING, "Left out with its group"),
                Cause.TURNED_OFF: (Tone.OK, "Turned off")}.get(cause, (Tone.ERROR, "Left out"))
    if state is State.CHANGED:
        return {Cause.MERGER: (Tone.INFO, "Merger updated"), Cause.SMOOTHUI: (Tone.WARNING, "Smooth UI updated"),
                Cause.LOAD_ORDER: (Tone.WARNING, "Load order changed"),
                Cause.SMOOTHUI_FIRST: (Tone.WARNING, "Uses Smooth UI's copy"),
                Cause.FPS: (Tone.WARNING, "Frame rate changed"),
                Cause.SETTING: (Tone.WARNING, "Setting changed"), Cause.OPTIONAL: (Tone.WARNING, "Setting changed"),
                FileStatus.BY_CHOICE: (Tone.WARNING, "Setting changed"),
                FileStatus.BY_RULE: (Tone.WARNING, "Rules changed")}.get(cause, (Tone.WARNING, "Mod updated"))
    if state is State.NOT_BUILT and cause in (Cause.SETTING, FileStatus.BY_CHOICE, FileStatus.BY_RULE, Cause.FPS):
        return Tone.WARNING, {FileStatus.BY_RULE: "Rules changed", Cause.FPS: "Frame rate changed"}.get(cause, "Setting changed")
    return {State.NOTHING_TO_DO: (Tone.OK, "Smooth UI's own copy"), State.NOT_BUILT: (Tone.WARNING, "Not merged yet"),
            State.NO_LONGER_NEEDED: (Tone.WARNING, "Mod removed"), State.DAMAGED: (Tone.ERROR, "Damaged"),
            State.OVERRIDDEN: (Tone.WARNING, "Another mod loads first"),
            State.UNDETERMINED: (Tone.WARNING, "Load order unclear")}[state]


def row_rank(file: FileState) -> int:
    """For sorting rows: errors first, then warnings, then the rest"""
    return {Tone.ERROR: 0, Tone.WARNING: 1, Tone.INFO: 2, Tone.OK: 3}[row_status(file)[0]]


def row_order(file: FileState):
    """The rows' order: by status (see row_rank), then by mod (a screen no other mod changes now, e.g. its mod
    was removed, first), then by screen"""
    return row_rank(file), (file.winner or "").lower(), row_name(file).lower()


def screen_rows(states: list[FileState]) -> list[tuple[FileState, tuple[FileState, ...]]]:
    """The list's rows, as (what the row shows, the files it stands for): a file alone, or a group's files
    (e.g. the HUD's) as one row, as they are merged whole or not at all. A group's row is its worst file's
    state, but with the group's first path (so that it keeps its place, and its details stay open), the
    mods whose copies it uses (none for the game's own copies), and a message for all of them."""
    rows, groups = [], {}
    for state in states:
        if state.group:
            groups.setdefault(state.group, []).append(state)
        else:
            rows.append((state, (state,)))
    for members in groups.values():
        worst = min(members, key=row_rank)
        mods = sorted({file.winner for file in members if file.winner and file.winner != GAME_FILES}, key=str.lower)
        row = replace(worst, path=min(file.path for file in members), message=_group_message(members),
                      winner=", ".join(mods) or None, previous=None)
        rows.append((row, tuple(members)))
    return rows


def _group_message(members: list[FileState]) -> str:
    """One message for a group's files: the one most of them have, and each other one by file. But while
    some keep it out, only theirs: the others are left out as the group is, which is what matters."""
    keep_out = [file for file in members if file.cause is not FileStatus.GROUP_LEFT_OUT]
    if keep_out and len(keep_out) < len(members):
        group = members[0].group
        assert group is not None    # a group's files
        return "\n\n".join([*_file_lines(keep_out), f"•  {GROUP_LEFT_OUT.format(group=group_name(group))}"])
    common = Counter(file.message for file in members).most_common(1)[0][0]
    others = [file for file in members if file.message != common]
    if not others:
        return common
    rest = len(members) - len(others)
    return "\n\n".join([*_file_lines(others), f"•  {'The other file' if rest == 1 else f'The other {rest} files'}: {common}"])


def _file_lines(files: list[FileState]) -> list[str]:
    """A line per file, the worst first: MAX_GROUP_FILES of them, then a line for how many more there are.

    If there is exactly one more, show it instead of the "1 more" line: this means MAX_GROUP_FILES+1 can be shown
    in some cases, but only when it doesn't cost any extra space."""
    files = sorted(files, key=lambda file: (row_rank(file), file.path))
    shown_count = MAX_GROUP_FILES if len(files) > MAX_GROUP_FILES + 1 else MAX_GROUP_FILES + 1
    lines = [f"•  {file_name(file.path)}: {file.message}" for file in files[:shown_count]]
    more = len(files) - shown_count
    if more > 0:
        assert more > 1
        lines.append(f"•  {MORE_GROUP_FILES.format(count=more)}")
    return lines


def group_log_lines(states: list[FileState]) -> list[tuple[str, str]]:
    """What every file of a group says, as (its row's tone, a line for the log), as the group's row names only
    some of them. Files that say the same are one line, by name unless they are the whole group."""
    groups = {}
    for state in states:
        if state.group:
            groups.setdefault(state.group, {}).setdefault(state.message, []).append(state)
    lines = []
    for group, messages in groups.items():
        for message, files in messages.items():
            names = _count(len(files), "file") if len(messages) == 1 else ", ".join(file_name(file.path) for file in files)
            lines.append((row_status(min(files, key=row_rank))[0], f"{group_name(group)} ({names}): {message}"))
    return lines


def row_name(file: FileState) -> str:
    """A row's name in the list, e.g. Inventory, or HUD for a group's row"""
    return group_name(file.group) if file.group else screen_name(file.path)


def row_label(file: FileState, members) -> str:
    """A row's name and its files, atop its details, e.g. Inventory (panel_inventory), or HUD (26 files); for
    a group's row whose mods the list only counts (see row_mods), its mods too"""
    if not file.group:
        return screen_label(file.path)
    text = f"{group_name(file.group)} ({_count(len(members), 'file')})"
    return f"{text} · {file.winner}" if row_mods(file) != (file.winner or "") else text


def row_mods(file: FileState) -> str:
    """The mod a row names in the list (whose copy it uses, or used); for a group's row, its mods (see
    screen_rows), or if they are too long for the list's column, their count (e.g. 3 HUD mods); a longer name is cut (the details show it whole)"""
    text = file.winner or file.previous or ""
    if len(text) <= MAX_ROW_MODS:
        return text
    return f"{len(text.split(', '))} {group_name(file.group)} mods" if file.group else f"{text[:MAX_ROW_MODS - 1]}…"


def merging_status(failed: bool | None) -> tuple[Tone, str]:
    """A screen's tone and short status in the list while merging: failed is None until its file is
    patched, then whether patching it failed. What goes in is only decided once every file is patched (a
    patched screen may still be left out), so until then it is only "Done"."""
    if failed is None:
        return Tone.NEUTRAL, "Waiting"
    return (Tone.ERROR, "Can't merge") if failed else (Tone.NEUTRAL, "Done")


def also_changed(file: FileResult, winner: str | None) -> str | None:
    """Which other mods change the screen, whose copies the game doesn't use (None if no other)"""
    others = [mod.folder for mod in file.shippers if not is_own_folder(mod.folder) and mod.folder != winner]
    return ALSO_CHANGED.format(mods=join_names(others), mod=winner) if others and winner else None


def release_notes(notes) -> str:
    """The What's new dialog's text (Markdown, as GitHub's release notes are): the notes ((version, text)) of
    each newer release, newest first, each under a heading"""
    return "\n\n".join(f"# {RELEASE_HEADING.format(version=version)}\n\n{text.strip() or NO_NOTES}"
                       for version, text in notes)


def unchanged_screens(count) -> str:
    """The line below the list's screens, for those no other mod changes"""
    if count == 1:
        return "1 more screen uses Smooth UI's own version, as no other mod changes it"
    return f"{count} more screens use Smooth UI's own version, as no other mod changes them"


def collapses(state: FileState) -> bool:
    """Whether a screen goes in the list's one line (see game_screens) instead of a row of its own: the game's
    copy of a screen outside any group (not the HUD), merged without an issue or only waiting for a merge"""
    if state.winner != GAME_FILES or state.group:
        return False
    return state.state in (State.NOT_BUILT, State.CHANGED) or (state.state == State.UP_TO_DATE and state.cause is None)


def game_screens(states: list[FileState], target_fps: int, others: bool) -> str:
    """The line below the list's screens, for the screens built from the game's copies that have no row (see
    collapses; states; others: below rows for other screens)"""
    count = f"The other {_count(len(states), 'screen')}" if others else f"Smooth UI's {_count(len(states), 'screen')}"
    if all(state.state == State.UP_TO_DATE for state in states):
        return f"{count}: built for {target_fps} fps from the game's files."
    return f"{count}: built for {target_fps} fps from the game's files when you merge."


def turn_on_note(changed: list[str] | None, mods: list[str]) -> str:
    """The note by Use the smooth version, for the copies of mods; changed: what was updated since it was
    turned off, if a trial found it would merge now (see state.changed_since_off)."""
    if not changed:
        return TURN_ON_NOTE.format(mods=f"{mods[0]}'s" if len(mods) == 1 else "the mods'")
    return MERGES_NOW_NOTE.format(what=join_names(changed), was="was" if len(changed) == 1 else "were")


def known_broken_question(mods: list[str], screen: str) -> str:
    """The question before merging a screen known not to work anyway, for the copies of mods (a group's row
    may have several)"""
    copies = (f"{mods[0]}'s copy of {screen} is" if len(mods) == 1
              else f"The copies of {screen} from {join_names(mods)} are")
    return KNOWN_BROKEN_QUESTION.format(copies=copies)


def dont_merge_texts(off: list[tuple[str, str]], group: str | None) -> tuple[str, str]:
    """(the button, its note) for a row's Don't merge, which turns off off (see dont_merge); group: the row's"""
    mods = sorted({mod for _, mod in off}, key=str.lower)
    if group:
        return (DONT_MERGE_MOD if len(mods) == 1 else DONT_MERGE_MODS,
                DONT_MERGE_GROUP_NOTE.format(mods=f"{mods[0]}'s" if len(mods) == 1 else "the mods'",
                                             group=group_name(group)))
    return DONT_MERGE, DONT_MERGE_NOTE.format(mod=mods[0])


def dont_merge(members: list[FileState]) -> list[tuple[str, str]]:
    """What a row's "Don't merge" turns off, as (path, mod): its files that are merged, or left out and keeping
    it out (for its rescale's problems, or a failure; not known not to work, which doesn't warn), in mods' copies
    (not the game's). In a group's row (members: the row's files), the files that keep the group out, or all its
    mods' copies if it's merged. None: the row has no such button."""
    return sorted({(file.path, file.winner) for file in members if file.winner not in (None, GAME_FILES) and (
                   file.state == State.UP_TO_DATE
                   or (file.state is State.NOT_HELD and file.cause in (FileStatus.LEFT_OUT, FileStatus.FAILED)))})


def _screens(sentence, files) -> tuple[str, ...]:
    """A sentence naming screens (KNOWN_BROKEN, TURNED_OFF), none if there are none, for files ((path, group,
    mod)); a group is named once"""
    names = sorted({f"{group_name(group) if group else screen_name(path)} ({mod})" for path, group, mod in files})
    return (sentence.format(screens=join_names(names)),) if names else ()


def _cut(names) -> str:
    """The screen names, the first few and then how many more; a single one more is named instead"""
    names = sorted(names)
    shown = names if len(names) == MAX_RULE_SCREENS + 1 else names[:MAX_RULE_SCREENS]
    more = len(names) - len(shown)
    return join_names(shown) if not more else f"{', '.join(shown)} and {more} more"


def _slow(files) -> tuple[str, ...]:
    """SLOW, one sentence per mod, for files ((path, group, mod)); a group counts as one screen"""
    found = {}
    for path, group, mod in files:
        found.setdefault(mod, set()).add(group or path)
    return tuple(SLOW.format(screens=_count(len(keys), "screen"), mod=mod, verb="plays" if len(keys) == 1 else "play",
                             pronoun="it's" if len(keys) == 1 else "they're")
                 for mod, keys in sorted(found.items(), key=lambda item: str(item[0]).lower()))


def _by_rule(files) -> tuple[str, ...]:
    """The sentences for screens that Smooth UI leaves out for mods, one per mod and reason (files: their
    (path, group, mod, reason)); a group counts as one screen, and a long list is cut"""
    found = {}
    for path, group, mod, reason in files:
        name = group_name(group) if group else screen_name(path)
        found.setdefault((reason == mod_reviews.ALREADY_SMOOTH, mod), set()).add(name)
    sentences = []
    for (smooth, mod), names in sorted(found.items(), key=lambda item: (not item[0][0], str(item[0][1]).lower())):
        sentences.append(ALREADY_SMOOTH.format(screens=_count(len(names), "screen"), mod=mod,
                                               verb="runs" if len(names) == 1 else "run") if smooth
                         else LEFT_OUT_FOR.format(mod=mod, screens=_cut(names)))
    return tuple(sentences)


def _cause(file: FileState) -> Cause | FileStatus | State | str:
    """The CAUSES (or MOD_CAUSES) key for a file in a check"""
    if file.state is State.OVERRIDDEN:
        return _ENTRY if file.needs_build else State.OVERRIDDEN
    if file.state is State.UNDETERMINED:
        return _HELD_UNCLEAR if file.needs_build else State.UNDETERMINED
    return file.cause or file.state


def _changed_mod(file: FileState, found: Check) -> str | None:
    """The mod a file's cause is about: for a copy that changed, the mod that changed. For a removed mod, the
    one the last merge used; when another mod's copy is used now, the one the last merge used if it no
    longer ships the file (removed or disabled), else the one used now (new, or moved up). The game's own
    copy is always there, so when a mod's copy replaced it, that mod is what changed."""
    if file.state == State.NO_LONGER_NEEDED:
        return file.previous
    if file.cause is Cause.LOAD_ORDER and file.previous and file.previous != GAME_FILES:
        result = found.scan.files.get(file.path)
        if file.previous.lower() not in {mod.folder.lower() for mod in (result.shippers if result else [])}:
            return file.previous
    return file.winner


def _sentences(causes, notes=()) -> tuple[str, ...]:
    """One sentence per cause (see CAUSES), and per kind of cause about mods' copies (see MOD_CAUSES), from
    causes ((key, mod), the most important first), then notes. Only MAX_CAUSES of them: the last one that
    fits then says how many more there are."""
    # (A dict, as an ordered set: the sentences, and (kind,) where a kind about mods' copies first comes)
    order, kinds = {}, {}
    for key, mod in causes:
        if key in MOD_CAUSES and mod in (GAME_FILES, GAME_SCREENS):
            order[(GAME_COPIES if mod == GAME_FILES else GAME_SCREEN_COPIES)[MOD_CAUSES[key]]] = None
        elif key in MOD_CAUSES:
            if mod:
                kinds.setdefault(MOD_CAUSES[key], {}).setdefault(mod.lower(), mod)
                order[(MOD_CAUSES[key],)] = None
        else:
            order[CAUSES[key].format(mod=mod)] = None
    sentences = []
    for item in order:
        if isinstance(item, str):
            sentences.append(item)
            continue
        kind = item[0]
        names = sorted(kinds[kind].values(), key=str.lower)
        count = f"{NUMBERS[len(names)] if len(names) < len(NUMBERS) else len(names)} {'mod' if len(names) == 1 else 'mods'}"
        sentence = MODS[kind][len(names) > 1].format(count=count, mods=join_names(names))
        # Screens left out first: the rest (e.g. the HUD left out with them) follows from them
        if kind == "left out":
            sentences.insert(0, sentence)
        else:
            sentences.append(sentence)
    if len(sentences) > MAX_CAUSES:
        sentences[MAX_CAUSES - 1:] = [MORE_CAUSES.format(count=len(sentences) - MAX_CAUSES + 1)]
    return (*sentences, *notes)


def _patched(files) -> str:
    """E.g. "10 screens from 5 mods", for files ((mod, path, group)); a group counts as one screen, named
    first (e.g. "the HUD and 2 screens from 1 mod"); the game's own copies of other screens aren't counted"""
    groups = sorted({group_name(group) for _, _, group in files if group})
    screens = [mod for mod, _, group in files if not group and mod != GAME_FILES]
    mods = {mod.lower() for mod in screens}
    text = (f"{_count(len(screens), 'screen')} from {_count(len(mods), 'mod')}" if mods
            else _count(len(screens), "screen") if screens else "")
    return " and ".join([*(f"the {name}" for name in groups), *([text] if text else [])])


def _who(mod, file) -> str | None:
    """Whose copy a cause is about, for _sentences: GAME_SCREENS for the game's copy of a screen that isn't
    in a group"""
    return GAME_SCREENS if mod == GAME_FILES and not file.group else mod


def _count(number, noun) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def capitalized(text) -> str:
    """text with its first letter in upper case, unless it starts with a mod's folder name (the game loads only
    folders whose names start with "mod", e.g. modSortEverything)"""
    return text if text.startswith("mod") else text[:1].upper() + text[1:]


def _sentence(text) -> str:
    """A library message (e.g. "can't read ...: ...") as a sentence"""
    text = capitalized(text)
    return text if text.endswith((".", "!", "?")) else f"{text}."
