"""Patch the UI in .redswf files, keeping each file's size identical"""

from __future__ import annotations

import hashlib
import logging
import struct
import traceback
import zlib
from collections.abc import Sequence
from concurrent.futures import as_completed
from concurrent.futures.process import BrokenProcessPool
from dataclasses import asdict, dataclass
from typing import NamedTuple

from ..common import SmoothUIError, fail, profile_key
from ..log import DETAIL, SUBHEADING
from ..manifests import FixOutcome, Report
from ..parallel import make_pool, replay_records, run_logged, worker_count
from ..witcher3.bundle import BundleEntry, BundleError, make_entry
from ..witcher3.redswf import CR2W_VERSION, RedSwf, RedSwfError, replace_swf, swf_sha256
from . import dev_mode
from .dev_mode import dev_make_body_hook, resolve_dev_target
from .fixes import Phase, apply_fixes
from .game_timing import game_fps, not_game_timed
from .swf import (
    FPS_FIXED_POINT_SCALE,
    MAX_RAW_FPS,
    SWF_COMPRESSED_SIGS,
    SWF_HEADER_SIZE,
    SWF_SIGS,
    MalformedSwfError,
    header_fps,
    swf_get_header_offsets,
    swf_patch,
    valid_versions,
)
from .swf_patcher import (
    format_fix,
    format_unmet_rule,
    report_settings,
    rescale_body,
)
from .swf_patcher.movie import RescaleError
from .swf_patcher.place_object import clear_parse_cache
from .swf_patcher.swf_tags import cut_after_end_tag

log = logging.getLogger(__name__)

# The errors the patcher raises on purpose, whose message says what is wrong with the file. Anything else
# (a plain ValueError too) may well be a bug, so its traceback goes into the failure message.
EXPECTED_ERRORS = (SmoothUIError, RescaleError, RedSwfError)

# The only movie that loads others into its ActionScript class space is hud.redswf, which loads the HUD
# modules from this folder: elsewhere, the classes a file lacks are only Flash's own
SHARED_CLASSES_FOLDER = "gameplay/gui_new/swf/hud/"

@dataclass(frozen=True, slots=True)
class PatchSettings:
    """How to patch one file; see config/profile_default.txt"""
    target_fps: float
    rules: tuple = ()       # SpeedRules ("speed"); the first matching one applies
    include: tuple = ()     # class name regexes and SpriteRefs
    exclude: tuple = ()
    fixes: tuple = ()       # names of fixes for bugs in the game's file (see fixes/)
    source_fps: float | None = None     # the frame rate it plays at in game, where that isn't its header's
                                        # ("source fps"; e.g. HUD modules play at the root HUD movie's rate)
    retime: bool = True     # False ("retime: false"): only its fixes are applied, its frame rate stays

@dataclass(frozen=True, slots=True)
class FileHashes:
    """A patched file's source and output, as manifests record them (the field names are their keys)"""
    source_sha256: str
    output_sha256: str
    source_swf_sha256: str      # of the SWF inside (see redswf.swf_sha256)
    output_swf_sha256: str
    source_size: int
    output_size: int
    # As the game's bundle records it, so the launch check can tell a changed game file from its TOC
    source_crc32: int
    # As the bundle's table of contents records it, so an installed build can be identified without reading it
    output_crc32: int

    def to_json(self) -> dict:
        return asdict(self)

@dataclass(frozen=True, slots=True)
class PatchedFile:
    """A file patch_files changed (rescaled, or only fixed)"""
    path: str               # as in its SourceFile
    origin: str
    entry: BundleEntry      # the patched file, compressed, for write_bundle
    hashes: FileHashes
    fps: float              # its frame rate now
    report: Report          # the rescale report, with the fixes' records

@dataclass(frozen=True, slots=True)
class KeptFile:
    """A file patch_files left as it is: already at or above its target frame rate (or not to be retimed), with
    no fix that changed it"""
    path: str
    origin: str
    report: Report

@dataclass(frozen=True, slots=True)
class FailedFile:
    """A file patch_files couldn't patch"""
    path: str
    origin: str
    error: str              # the message

PatchResult = PatchedFile | KeptFile | FailedFile

def print_file_result(result: PatchResult, *, is_reviewed=None):
    """on_file callback for patch_files: the result, and anything to check by hand.
    Bind is_reviewed(rel, warning) (see reviewed_warnings.py) to hide warnings already checked."""
    rel = result.path
    if isinstance(result, FailedFile):
        log.error(f"{rel}: {result.error}")
        return
    report = result.report
    why_kept = ("not retimed (retime: false)" if not report.retime
                else f"already at or above the target {report.target_fps:g} fps")
    if isinstance(result, KeptFile):
        log.info(f"KEEP {rel}: {report.old_fps:g} fps, {why_kept}")
        _print_fixes(report)
        return

    if report.new_fps is None:
        log.info(f"{rel}: {report.old_fps:g} fps, {why_kept}; fixed only")
    else:
        log.info(f"{rel}: {report.old_fps:g} -> {report.new_fps:g} fps", extra=DETAIL)
    _print_fixes(report)
    if report.unmet_rules:
        log.error(f"  {len(report.unmet_rules)} explicit rule(s) not followed (listed at the end)")
    warnings = [warning for warning in report.warnings
                if not (is_reviewed and is_reviewed(rel, warning))]
    if warnings:
        log.warning(f"  {len(warnings)} unreviewed warning(s):"
                    + "".join(f"\n    [{warning['key']}] {warning['message']}" for warning in warnings))

def _print_fixes(report):
    """The fixes' results; those that changed nothing are listed again at the end, as rule issues"""
    for fix in report.fixes:
        if fix.outcome is FixOutcome.APPLIED:
            log.info(f"  {format_fix(fix)}", extra=DETAIL)
        else:
            log.error(f"  {format_fix(fix)}")


def patch_files(inputs, profile, *, on_file=None,
                pool=None) -> tuple[list[PatchedFile], list[KeptFile], list[FailedFile]]:
    """Patch the given files (SourceFiles) in memory, each with its settings in profile ({profile key:
    PatchSettings}).

    The files are patched in parallel, in pool if given (see parallel.make_pool), else in a pool made for
    this call. They are patched in-process instead when there is only one file or one worker (see
    parallel.worker_count), or a dev hook is active (see dev_mode.py). Either way, each file's log output
    comes in one piece, as soon as the file is done (so the order of the files can differ between runs).

    on_file(result), with the file's PatchResult, is called as soon as each file's result is known, right
    after its log output.

    Returns (patched, kept, failed), in input order: lists of PatchedFile, KeptFile and FailedFile.

    A file fails on any exception: input the patcher can't read, doesn't support or misunderstands
    (e.g. a failed verification), or a bug. The other files are still patched, so that all problems
    are reported; what a failure means for them is the caller's to decide.
    """
    resolve_dev_target(profile)
    jobs = [(source, profile[source.path]) for source in inputs]

    results: list[PatchResult | None] = [None] * len(jobs)
    for i, result in _patch_jobs(jobs, pool):
        results[i] = result
        if on_file:
            on_file(result)
    patched = [result for result in results if isinstance(result, PatchedFile)]
    kept = [result for result in results if isinstance(result, KeptFile)]
    failed = [result for result in results if isinstance(result, FailedFile)]
    return patched, kept, failed

def _patch_jobs(jobs, pool):
    """(index, _patch_file's result) for each (SourceFile, PatchSettings) in jobs, as each is done"""
    if dev_mode.DEV_MODE or worker_count(len(jobs)) == 1:
        for i, (source, settings) in enumerate(jobs):
            yield i, _patch_file(source, settings, dev_make_body_hook(source.path))
    elif pool is None:
        with make_pool(worker_count(len(jobs))) as own_pool:
            yield from _patch_in_pool(own_pool, jobs)
    else:
        yield from _patch_in_pool(pool, jobs)

def _patch_in_pool(pool, jobs):
    # The largest files first, so that a slow one starts at once instead of waiting for a free worker
    order = sorted(range(len(jobs)), key=lambda i: -jobs[i][0].size)
    futures = {pool.submit(run_logged, _patch_file, *jobs[i]): i for i in order}
    try:
        for future in as_completed(futures):
            result, records = future.result()
            replay_records(records)
            yield futures[future], result
    except BrokenProcessPool as e:
        fail(f"a worker process stopped while patching files: {e}")
    finally:
        for future in futures:
            future.cancel()

def _patch_file(source, settings, body_hook=None) -> PatchResult:
    """Patch one file; returns its result for patch_files"""
    log.info(source.path, extra={**SUBHEADING, **DETAIL})
    try:
        data = source.read()
    except (OSError, BundleError) as e:
        return FailedFile(source.path, source.origin, f"can't read it from {source.file}: {e}")

    # Most of a .redswf's data is textures, which pass through unchanged: only the SWF is patched, and
    # the container's data is copied as few times as possible (big files are 10-20 MiB)
    try:
        assert 1 <= settings.target_fps <= 256
        redswf = RedSwf(data)
        if "header file size" in redswf.stale:
            log.warning(f"The .redswf's header states a file size of {redswf.file_size} bytes, but the file has "
                        f"{len(data)}; this is ignored")
        for problem in redswf.texture_problems:
            log.warning(f"{problem}; it is copied as it is")
        if redswf.version != CR2W_VERSION:
            log.info(f"The .redswf is CR2W version {redswf.version}: it is written as version {CR2W_VERSION}")
        shares_classes = source.path.startswith(SHARED_CLASSES_FOLDER)
        report_data, new_swf_bytes = process(redswf.swf, settings, body_hook, shares_classes=shares_classes,
                                             game_rate=game_fps(source.path))
        report = Report(report_data)
        del redswf
        if new_swf_bytes is None:
            return KeptFile(source.path, source.origin, report)
        out = replace_swf(data, new_swf_bytes)
        source_sha256, source_swf_sha256, source_size, source_crc32 = (
            hashlib.sha256(data).hexdigest(), swf_sha256(data), len(data), zlib.crc32(data))
        del data
        entry = make_entry(source.path, out)
        hashes = FileHashes(source_sha256=source_sha256, output_sha256=hashlib.sha256(out).hexdigest(),
                            source_swf_sha256=source_swf_sha256, output_swf_sha256=swf_sha256(out),
                            source_size=source_size, output_size=len(out), source_crc32=source_crc32,
                            output_crc32=entry.crc)
    except Exception as e:  # noqa: BLE001 (see patch_files)
        return FailedFile(source.path, source.origin, _failure_message(e))
    finally:
        clear_parse_cache()

    fps = report.new_fps or report.old_fps    # not rescaled: only fixed
    return PatchedFile(source.path, source.origin, entry, hashes, fps, report)

def _failure_message(e: Exception) -> str:
    if isinstance(e, EXPECTED_ERRORS):
        return str(e)
    trace = "".join(traceback.format_exception(type(e), e, e.__traceback__)).rstrip()
    return f"unexpected {type(e).__name__}: {e} (a bug, or a file the patcher doesn't understand)\n{trace}"

class RuleIssue(NamedTuple):
    """A message about one explicit setting; str() gives it with its file"""
    path: str | None        # the file, as patch_files names it; None for a setting of a profile's "*" block
    message: str            # starting with the setting, as written in a profile
    fix: str | None = None  # the fix's name, if the setting is a fix

    def __str__(self):
        return f"{self.path}: {self.message}" if self.path is not None else f"* {self.message}"

    @property
    def is_speed(self) -> bool:
        """Whether the setting is a speed rule (see report_settings and RuleIssue.message)"""
        return self.message.startswith("speed ")

class RuleIssues(NamedTuple):
    """Issues with explicit settings (speed, include, exclude, ...); see find_rule_issues"""
    errors: list[RuleIssue]     # settings that were not followed: the output is NOT as configured
    warnings: list[RuleIssue]   # inherited settings that matched in the release but no longer match
                                # anything: the output is as configured, but may need a look
    soft: Sequence[RuleIssue] = ()  # speed rules that would be in errors or warnings, if find_rule_issues is asked
                                # to set them apart (speed_as_soft): the file is still fine to use, with
                                # sprites at another speed than the rule asked for, or the rule unused

def file_rule_issues(entry: PatchedFile | KeptFile, shared=(), recorded: dict[str, Report] | None = None, *,
                     speed_as_soft=False) -> tuple[RuleIssues, set[str]]:
    """find_rule_issues for one file: its RuleIssues, and the settings that matched (in that file)"""
    errors, warnings, soft = [], [], []
    matched_anywhere = set()
    path, report = entry.path, entry.report

    def add(issues: list[RuleIssue], issue: RuleIssue):
        (soft if speed_as_soft and issue.is_speed else issues).append(issue)

    for unmet in report.unmet_rules:
        add(errors, RuleIssue(path, format_unmet_rule(unmet)))
    unmet = {unmet["rule"] for unmet in report.unmet_rules}   # already reported
    not_rescaled = report.new_fps is None
    release = (recorded or {}).get(profile_key(path))
    inherited = dict(report_settings(release)) if release is not None else {}
    # Why a fix changed nothing, in place of "matched no sprite"
    fixes = {f"fix: {fix.name}": fix for fix in report.fixes}
    fix_details = {setting: f"{fix.outcome}: {fix.detail}" for setting, fix in fixes.items()}
    for setting, matched in report_settings(report):
        fix = fixes[setting].name if setting in fixes else None
        if matched:
            matched_anywhere.add(setting)
        elif setting in unmet:
            continue
        elif setting in inherited:
            if inherited[setting] and (fix or not not_rescaled):
                detail = f" ({fix_details[setting]})" if setting in fix_details else ""
                cant_apply = fix and fixes[setting].outcome is FixOutcome.CANT_APPLY
                add(errors if cant_apply else warnings,
                    RuleIssue(path, f"{setting}: matched sprite(s) {inherited[setting]} in the Smooth UI release, "
                                    f"but nothing in this mod's version of the file{detail}", fix))
        elif setting not in shared:
            add(errors, RuleIssue(path, f"{setting}: {fix_details.get(setting, 'matched no sprite')}", fix))
    return RuleIssues(errors, warnings, soft), matched_anywhere

def find_rule_issues(patched: list[PatchedFile], kept: list[KeptFile], shared=(),
                     recorded: dict[str, Report] | None = None, *, speed_as_soft=False) -> RuleIssues:
    """Check explicit settings against the reports in patch_files' patched and kept lists.

    Errors: a setting that couldn't be followed (an unmet rule), or that matches no sprite in its
    file (for a fix: that changed nothing). Settings in shared (a profile's "*" block, as written
    there) only need to match in at least one file.

    For compat builds, recorded maps profile keys to the reports the Smooth UI release recorded.
    A setting from there that matches nothing in the other mod's version of a file is only a
    warning, and only if it matched something in the release (otherwise it is not reported); for a fix
    that can't be applied to the other mod's version (not one that isn't needed there), an error. A file that
    wasn't rescaled (already at or above the target frame rate, so only fixed) has no use for the rescale's
    settings (speed rules, include, exclude), so those are not reported for it: only its fixes are.

    speed_as_soft: the issues of speed rules (RuleIssue.is_speed) are in the result's soft list, not in
    errors or warnings: the merger uses a file whose sprites play at another speed than a rule asked for
    (or whose rule no longer matches anything), as that is no reason to leave the mod's changes out. Include,
    exclude and fixes are as before."""
    errors, warnings, soft = [], [], []
    matched_anywhere = set()
    for entry in [*patched, *kept]:
        issues, matched = file_rule_issues(entry, shared, recorded, speed_as_soft=speed_as_soft)
        errors += issues.errors
        warnings += issues.warnings
        soft += issues.soft
        matched_anywhere |= matched
    for setting in shared:
        if setting not in matched_anywhere:
            issue = RuleIssue(None, f"{setting}: matched no sprite in any file")
            (soft if speed_as_soft and issue.is_speed else errors).append(issue)
    return RuleIssues(errors, warnings, soft)

def process(data, settings, body_hook=None, *, shares_classes=True, game_rate=None):
    """Find the SWF payload in data, apply its fixes and rescale it. data is normally the SWF taken from
    a .redswf (RedSwf(...).swf); a whole .redswf works too, but more slowly, as it is searched for the SWF.
    shares_classes: whether other movies may share its ActionScript classes (see RescaleOptions). game_rate:
    the header frame rate of the game's own copy of the file, if known (see game_timing.py).

    Returns (report, new_swf_bytes): the rescale report, and the new SWF (None if the file was left
    unchanged). Raises MalformedSwfError unless there is exactly one SWF it can read, and RescaleError
    (or anything else; see patch_files) if it can't be patched.
    """
    result = None
    new_swf_bytes = None
    first_error = None
    for sig in SWF_SIGS:
        pos = data.find(sig)
        while pos != -1:
            try:
                payload = read_and_patch_swf(data, pos, sig, settings, body_hook, shares_classes, game_rate)
            except MalformedSwfError as e:
                # Compressed data contains a signature and a valid-looking version byte by chance now and
                # then (in about one big file in a few): keep looking, and only fail if there is nothing else
                first_error = first_error or e
                payload = None
            if payload is None:
                pos = data.find(sig, pos + len(sig))
                continue

            end, found, returned_bytes = payload
            if found is not None:
                if result is not None:
                    raise MalformedSwfError("found more than 1 payload (expected 1)")
                result = found
                new_swf_bytes = returned_bytes
            pos = data.find(sig, end)

    if result is None:
        raise first_error or MalformedSwfError("found 0 payloads (expected 1); corrupt file?")
    return result, new_swf_bytes

def read_and_patch_swf(data, pos, sig, settings, body_hook=None, shares_classes=True, game_rate=None):
    """Check for an SWF header at data[pos] and patch the payload if found."""
    if pos + SWF_HEADER_SIZE > len(data):
        return None
    if not data[pos + 3] in valid_versions:
        return None

    if sig not in SWF_COMPRESSED_SIGS:
        raise MalformedSwfError("SWF was not compressed: please contact me (GitHub/Nexus Mods) about this and I'll add support.")
    return patch_fps(data, pos, settings, body_hook, shares_classes, game_rate)

# A mod's file at this rate or more is taken to be rescaled already: it is kept as it is, at any target.
# Rescaling it again would apply its retiming twice (speed rules, the mod's own tween choices), and
# lowering its rate isn't something the patcher does.
ALREADY_RESCALED_FPS = 100

def patch_fps(data, pos, settings, body_hook=None, shares_classes=True, game_rate=None):
    """Set the frame rate of the compressed SWF at data[pos] and interpolate animations,
    applying its fixes before or after that (see fixes/). body_hook (see dev_mode.py) runs on the result.
    game_rate: as for process; a mod's file that only raised its header's frame rate above it is rescaled
    from it instead (see rescale_from_game_rate). Any other file with a header of ALREADY_RESCALED_FPS or
    more is kept unchanged, also below the target, as is any file whose settings say not to retime it.

    Returns:
    None if there is no valid SWF stream at pos, or
    (stream_end, report, new_swf_bytes): report is the rescale report, with the fixes' records under
    "fixes" (see fixes.apply_fixes). report["new_fps"] is None if the frame rate was left unchanged;
    new_swf_bytes is None if the file was left unchanged entirely (no fix changed it either)."""

    def patch(body):
        """Helper that is called on the decompressed SWF bytes, and patches them in place"""
        cut_after_end_tag(body)
        # Most fixes go first, so the rescale (and its verification) works on the fixed file
        fixed, fix_records = apply_fixes(body, settings.fixes, Phase.BEFORE_RESCALE)
        if fixed is not None:
            body[:] = fixed
        result, keep = None, not settings.retime
        if settings.retime and settings.source_fps is None and game_rate is not None:
            result = rescale_from_game_rate(body, settings, game_rate, shares_classes)
            keep = result is None and (header_fps(body) or 0) >= ALREADY_RESCALED_FPS
        if result is None:
            # Rescale from the rate it really plays at, keeping its speed in game
            if settings.source_fps is not None and patch_fps_in_body(body, settings.source_fps) is None:
                raise MalformedSwfError("can't read the frame rate in its header")
            result = rescale_body(body, settings.target_fps, rules=settings.rules, include=settings.include,
                                  exclude=settings.exclude, shares_classes=shares_classes, keep=keep)
            assert result is not None   # only None when accept_plan rejects the plan
        if result.new_fps is not None:
            body[:] = result.body
        fixed_after, records_after = apply_fixes(body, settings.fixes, Phase.AFTER_RESCALE)
        if fixed_after is not None:
            body[:] = fixed_after
        fix_records = sorted(fix_records + records_after, key=lambda record: settings.fixes.index(record.name))
        changed = result.new_fps is not None or fixed is not None or fixed_after is not None
        report = {**result.report, "fixes": [record.to_json() for record in fix_records]}
        if settings.source_fps is not None:
            report["source_fps"] = settings.source_fps     # old_fps is then this, not the header's
        if not settings.retime:
            report["retime"] = False
        return changed, report

    return swf_patch(data, pos, patch, body_hook)

def rescale_from_game_rate(body, settings, game_rate, shares_classes):
    """The rescale of a file whose header's frame rate is above the game's (game_rate), from the game's
    rate, if its plan shows that the file is the game's sped up (see game_timing.py); else None, to rescale
    it from the header's rate. Its report then also holds the header's rate ("header_fps")."""
    header = header_fps(body)
    if header is None:
        return None
    if not game_rate < header or game_rate >= settings.target_fps:
        return None
    from_game_rate = bytearray(body)
    patch_fps_in_body(from_game_rate, game_rate)
    problem = None

    def accept_plan(movie, plan):
        nonlocal problem
        problem = not_game_timed(movie, plan)
        return problem is None

    result = rescale_body(from_game_rate, settings.target_fps, rules=settings.rules, include=settings.include,
                          exclude=settings.exclude, shares_classes=shares_classes, accept_plan=accept_plan)
    if result is None:
        kept = header >= ALREADY_RESCALED_FPS or header >= settings.target_fps
        log.info(f"The mod raised the frame rate from the game's {game_rate:g} fps to {header:g}, and has "
                 f"{problem}: " + ("kept as it is" if kept else
                                   f"rescaled from {header:g} fps, so it plays as fast as with the mod alone"))
        return None
    log.info(f"The mod raised the frame rate from the game's {game_rate:g} fps to {header:g}, but its "
             f"animations are the game's: rescaled from {game_rate:g} fps, so they play at the game's speed")
    result.report["header_fps"] = header
    return result

def patch_fps_in_body(body, new_fps):
    """The method that actually patches the frame rate bytes.

    Set the frame rate in an SWF body (the data following the 8-byte file header).
    Patches body in place.
    Returns (old_fps, new_fps) if body is a valid SWF stream (new_fps == old_fps when
    no change is needed), or None if body doesn't look like a valid SWF stream.
    """
    fps_offset, _ = swf_get_header_offsets(body)
    if fps_offset is None:
        return None

    raw_fps, frame_count = struct.unpack_from("<HH", body, fps_offset)
    if raw_fps == 0 or frame_count == 0:
        # Not plausible for a real SWF; probably a false signature match
        return None

    old_fps = raw_fps / FPS_FIXED_POINT_SCALE
    if old_fps == new_fps:
        # No change needed; don't return None as that suggests something was wrong
        return old_fps, new_fps

    new_raw_fps = round(new_fps * FPS_FIXED_POINT_SCALE)
    if not 1 <= new_raw_fps <= MAX_RAW_FPS:
        raise ValueError(f"fps {new_fps:.2f} out of range (max 255.99)")
    struct.pack_into("<H", body, fps_offset, new_raw_fps)

    return raw_fps / FPS_FIXED_POINT_SCALE, new_raw_fps / FPS_FIXED_POINT_SCALE