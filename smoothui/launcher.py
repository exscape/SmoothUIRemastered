"""The launcher (SmoothUILauncher.exe, see launcher.py): starts the game, and first opens the merger when the
package is stale (see merger/state.py: check) or the merger has never run.

Mod managers and Steam start it instead of the game, with the game's command or its arguments (see
merger/game.py: game_command), and track it as the game: so it waits for the game, and exits with its exit
code. It starts the game itself, even when a merger was open already (see merger_already_open): Steam (Steam
Input, its overlay) only knows the game as a child of the launcher it started. It must never keep anyone from
playing: when the check or the merger fails, it says so in a message box, then starts the game anyway. Only a
game that can't start ends it.

It writes nothing but its logs (data\\launcher.log, and the two before it); failing to write them stops
nothing. Light: no Qt, and none of the patcher (see tests/test_state.py: LightImports).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

from .common import SmoothUIError
from .files import check_data_writable, make_dirs, rotate
from .merger import tools_version
from .merger.game import (
    GameCommand,
    Settings,
    find_games,
    game_command,
    game_path,
    load_settings,
    mods_settings,
    scan_options,
)
from .merger.gui_texts import TITLE
from .merger.screens import by_group, file_name
from .merger.state import check
from .paths import APP_DIR, DATA_DIR, FROZEN
from .windows import (
    MB_ICONERROR,
    bring_to_front,
    exit_code_when_ended,
    find_window,
    ms_since_process_start,
    msg_box,
    only_instance,
    release_mutexes,
    window_process,
)

LOG_FILE = "launcher.log"
MERGER_EXE = "SmoothUIMerger.exe"
LAUNCHER_EXE = "SmoothUILauncher.exe"

# The merger's exit codes when the launcher opened it (--stale). Only PLAY starts the game: a button that says
# so. Any other code means it crashed (an unhandled exception, or ended in Task Manager, gives 1).
PLAY = 10
CLOSED = 0          # its window was closed, or Don't start the game
UPDATING = 12       # it is updating itself: don't start the game

DETAILS = r"Details are in data\launcher.log."

# The start of the window class of Qt's windows, to find the merger's window
QT_WINDOW_CLASS = "Qt"
# Held while the launcher waits for a merger (see open_merger)
LAUNCHER_WAITS = "SmoothUILauncher.Waits"

# Set (to anything) by build-tools.py's test of the built exe: only the check runs, on the game folder and
# mods.settings of the test variables, and the exit code says whether it worked (no message box, no game, no merger)
CHECK_ONLY_ENV = "SMOOTHUI_LAUNCHER_CHECK_ONLY"


class Log:
    """data\\launcher.log (the last three kept: launcher.1.log, launcher.2.log), in merger.log's format: the
    date and time, the level, the text"""
    def __init__(self, path: Path):
        self.start = time.perf_counter()
        self.offset = ms_since_process_start() or 0.0
        try:
            make_dirs(path.parent)
            rotate(path.parent, [path.name])
            self.file = open(path, "w", encoding="utf-8")   # noqa: SIM115 (open while the launcher runs)
        except (SmoothUIError, OSError):
            self.file = None

    def __call__(self, text: str, level: str = "INFO"):
        if self.file is None:
            return
        now = time.time()
        stamp = f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))},{int(now % 1 * 1000):03d}"
        try:
            self.file.write(f"{stamp} {level:7} {text}\n")
            self.file.flush()
        except OSError:
            pass

    def ms(self) -> float:
        """The time since the process was created (the launcher's speed: how soon the game starts)"""
        return self.offset + (time.perf_counter() - self.start) * 1000

    def failure(self, what: str, e: BaseException) -> str:
        """Log a failure with its traceback (unless it's a SmoothUIError, whose message says it all);
        returns its text for a message box"""
        text = str(e) if isinstance(e, SmoothUIError) else f"{type(e).__name__}: {e}"
        self(f"{what}: {text}", "ERROR")
        if not isinstance(e, SmoothUIError):
            self("".join(traceback.format_exception(e)).rstrip(), "ERROR")
        return text


def main(args: list[str], log: Log) -> int:
    try:
        version = tools_version()
    except Exception as e:  # noqa: BLE001 (logged only)
        version = f"unknown ({e})"
    log(f"Smooth UI launcher {version}, started {log.ms():.0f} ms after its process was created; arguments: "
        f"{subprocess.list2cmdline(args) or '(none)'}")

    if os.environ.get(CHECK_ONLY_ENV):
        return check_only(log)
    settings = read_settings(log)
    game = game_path(settings)
    log(f"Game folder: {game or 'not chosen yet'}")

    if not check_data_writable(DATA_DIR):
        log("The data folder can't be written to: starting the game without the check", "WARNING")
    elif settings is None:
        log("The merger has never run: opening it")
        if not open_merger(log):
            return 0
        # It asks for the game folder on its first run
        game = game_path(read_settings(log))
        log(f"Game folder: {game or 'still not chosen'}")
    elif game is not None and package_stale(game, log, scan_options(settings)) and not open_merger(log):
        return 0
    return start_game(command_for(args, game, log), log)


def check_only(log: Log) -> int:
    try:
        game = game_path(None)
        assert game is not None     # the test sets the game folder's variable too
        found = check(game, mods_settings())
    except Exception as e:  # noqa: BLE001 (the exit code says so)
        log.failure("The check failed", e)
        return 1
    log(f"Checked: {found.scan.installed.message}")
    return 0


def read_settings(log: Log) -> Settings | None:
    try:
        return load_settings()
    except Exception as e:  # noqa: BLE001 (the merger says so too, and writes them again)
        log.failure("The merger's settings can't be read", e)
        return None


def command_for(args: list[str], game: Path | None, log: Log) -> GameCommand | None:
    """The game command (see game_command), logged. Without a game folder (the merger's settings don't name
    one) and no exe given, the first game folder find_games finds."""
    command = game_command(args, game)
    if command is None:
        found = find_games()
        if found:
            log(f"Game folder found: {found[0].path}")
            command = game_command(args, found[0].path)
    if command is not None:
        log(f"Game command: {subprocess.list2cmdline(command.args)}")
        if command.note:
            log(f"Note: {command.note}")
    return command


def package_stale(game: Path, log: Log, off=None) -> bool:
    """Whether the check says to open the merger (off: the scan options from the settings, see
    game.scan_options); False if it fails (after a message box)"""
    start = time.perf_counter()
    try:
        found = check(game, mods_settings(), **(off or {}))
    except Exception as e:  # noqa: BLE001 (the game starts anyway)
        text = log.failure("The check failed", e)
        msg_box(f"Smooth UI couldn't check whether your merged patches are up to date:\n\n{text}\n\n"
                f"The game starts anyway. {DETAILS}")
        return False
    log(f"Checked in {(time.perf_counter() - start) * 1000:.0f} ms: {found.scan.installed.message}")
    if found.package_without_smoothui:
        log("A package is installed, without a usable Smooth UI")
    if found.scan.conflicts:
        log(f"Other mods ship files of the Smooth UI that can't be used: {', '.join(found.scan.conflicts)}")
    def said(state):
        return f"{state.state.value} ({state.severity.name.lower()}): {state.message}"

    for label, state in by_group([state for state in found.states if state.severity is not None], said):
        log(f"  {label}: {said(state)}")
    for built in found.loads_late:
        lost = ", ".join(f"{file_name(key)} ({mod}'s)" for key, mod in built.lost.items())
        log(f"{built.mod.folder}, built by {built.tool.name}, loads too late: the game uses other copies of {lost}")
    if not found.stale:
        log("Up to date")
        return False
    assert found.severity is not None   # stale
    log(f"Stale (playing without merging: {found.severity.name.lower()}): opening the merger")
    return True


def open_merger(log: Log) -> bool:
    """Run the merger in stale mode and wait for it (or for the one open already); returns whether to start
    the game. Meanwhile LAUNCHER_WAITS is held: the merger's Play then exits with PLAY instead of starting the
    game itself, and a second launcher (the game started twice) knows that this one starts it."""
    if not only_instance(LAUNCHER_WAITS):
        log("Another launcher waits for the merger already: it starts the game")
        if (hwnd := find_window(TITLE, QT_WINDOW_CLASS)) is not None:
            bring_to_front(hwnd)
        release_mutexes()
        return False
    try:
        code = merger_already_open(log)
        if code is None:
            if FROZEN:
                command = [str(APP_DIR / MERGER_EXE), "--stale"]
            else:
                command = [sys.executable, str(APP_DIR / "merger-gui.py"), "--stale"]
            try:
                code = subprocess.run(command, check=False).returncode
            except Exception as e:  # noqa: BLE001 (the game starts anyway)
                text = log.failure("The merger can't be started", e)
                msg_box(f"Smooth UI Merger can't be started:\n\n{text}\n\nThe game starts anyway. {DETAILS}")
                return True
    finally:
        release_mutexes()   # (a merger opened while the game runs must start it itself)
    if code == PLAY:
        log("The merger says: play")
        return True
    if code in (CLOSED, UPDATING):
        log(f"The merger says: don't start the game ({'closed' if code == CLOSED else 'updating'})")
        return False
    log(f"The merger stopped unexpectedly (exit code {code})", "ERROR")
    msg_box(f"Smooth UI's merger stopped unexpectedly (exit code {code}).\n\nThe game starts anyway. {DETAILS}")
    return True


def merger_already_open(log: Log) -> int | None:
    """When a merger's window is open already: bring it to the front, wait until that merger exits, and return
    its exit code. None if no merger's window is open (none runs, or one is starting or finishing an update:
    the merger started then just brings that window to the front), or it closed meanwhile."""
    if (hwnd := find_window(TITLE, QT_WINDOW_CLASS)) is None or (pid := window_process(hwnd)) is None:
        return None
    log("A merger is open already: waiting for it")
    bring_to_front(hwnd)
    return exit_code_when_ended(pid)


def start_game(command: GameCommand | None, log: Log) -> int:
    if command is None:
        log("The game wasn't found", "ERROR")
        msg_box("The game wasn't found. Start SmoothUIMerger.exe to choose its folder.", MB_ICONERROR)
        return 1
    log(f"Starting the game, {log.ms():.0f} ms after the launcher's process was created (in {command.cwd or Path.cwd()})")
    try:
        code = subprocess.run(command.args, cwd=command.cwd, check=False).returncode
    except Exception as e:  # noqa: BLE001 (nothing to start)
        text = log.failure("The game can't be started", e)
        msg_box(f"The game can't be started:\n\n{text}\n\nCommand: {subprocess.list2cmdline(command.args)}\n\n"
                f"{DETAILS}", MB_ICONERROR)
        return 1
    log(f"The game exited with code {code}")
    # Windows' exit codes are unsigned 32-bit (e.g. 0xC0000005 for a crash); sys.exit takes a signed one
    return code - (1 << 32) if code >= 1 << 31 else code


def run():
    """The exe's entry point"""
    log = Log(DATA_DIR / LOG_FILE)
    try:
        code = main(sys.argv[1:], log)
    except Exception as e:  # noqa: BLE001 (a windowed exe has no console)
        text = log.failure("Unexpected error", e)
        msg_box(f"Smooth UI Launcher failed:\n\n{text}\n\n{DETAILS}", MB_ICONERROR)
        code = 1
    sys.exit(code)
