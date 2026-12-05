# v1.0.1

* Added: support mods based on [UIXL](https://www.nexusmods.com/witcher3/mods/15943), a framework that lets many mods change the same screen. Similar to Conjunction Map Framework / World Map Merger, but for *all* UI screens, not just the map.
* Improved: list screens shipped by a mod in bug reports

The main change here is to not try to merge UIXL's patches: it runs a "merger" of its own, *after* the Smooth UI Launcher (during the actual game launch). UIXL bases its changes on our merged output, so the Smooth UI Merger now ignores `mod00000_UIXL` to avoid a loop.

This also means that UIXL is an exception to the rule that the Smooth UI Merger's patches should be at max priority. The merger warns if you need to change the load order/priority of UIXL for it to work correctly.

# v1.0.0

* Fully support game version 5.02
  * Support new `mods.settings` format: the game now writes "Enabled=false" to mods.settings, whereas everybody (mod managers, Script Merger, Smooth UI Tools and so on) has been using 0 to mean disabled until now.
  * Warn when the game incorrectly tries to disable a mod by adding a duplicate section in `mods.settings`. Such a mod won't be merged (as we can't know whether it will load or not: it depends on whether its scripts have been fixed/updated); this will hopefully be changed in the next game update.
  * The game's panel/tab highlight behavior on mouseover (e.g. inventory, character, world map) changed in 5.02; the existing fix was updated to fix a new game issue (and still works with mods based on 5.01/5.01c files).
* Improved: `mods.settings` parsing is more closely aligned with the game's quirks. Files that the merger used to refuse now work (though it's unlikely anyone triggered such a rare case in practice), and a warning is shown when the game only reads part of the file (e.g. comments prior to the first section, an empty section like [] stops it from reading further).
* Improved: the merger now re-scans when the window is activated (when you switch to it), to avoid showing outdated information.
* Improved: never show "... and 1 other/and 1 more"; the one file is named instead. The message is still used when 2+ files are not shown.
* Improved: the merger checks whether the game is running or not prior to merging, to prevent issues (e.g. access denied).
* Improved: nicer-looking changelog layout. **Only visible for future updates, i.e. this (v1.0.0) changelog will still use the old layout.**
* Fixed: after an update, the merger no longer falsely says "your game works as it is" if there are actual issues that require a new merge. The end result was the same (a merge was recommended, since the update might have fixed issues present in the merged patches), but the message was misleading.
* Fixed: launching the game from Steam while the merger was already open made Steam think the game had exited immediately, so Steam features (e.g. Steam Input, Steam overlay, Steam Game Recording, game time counting) didn't work.
  * The merger also uses the launcher layout (e.g. "Merge and play" rather than "Merge") in these cases, and starts the game through the launcher (keeping Steam features like Steam Input, Steam overlay etc. working).

There is also some further behind-the-scenes work with code improvements/refactoring.

# v0.9.9

* Fixed: accept more Gwent mods by not failing on unknown flipbooks (animations it tries to make smoother). The mods still worked, but the animations that it *did* find were not made smoother. Also makes the lookup smarter and faster.
* Fixed: accept more mods in general by ignoring files that are missing SWF End tags: files that failed with "tag list at offset X has no End tag" should now merge.
* Fixed: accept more mods in general by not failing when crafting/alchemy screens lack the crafting progress bar (mostly relevant for huge UI reworks similar to Vladimir UI, Ink and Iron).

# v0.9.8

* Fixed: the new Gwent animation changes failed to apply fully on some mods (e.g. Gwent Opponent Names). The new code should work on all mods that don't rework FX entirely.
* Improved: about 30% faster merges. In part due to using up to 6 cores (vs 4 before), but also because of code improvements. On 4-core computers, only a small benefit, about 5%. Using 8+ cores isn't any faster, so the cap is 6.
* Improved: slightly faster launches (not noticeable): about 0.25 s vs 0.3 s on my system.

# v0.9.7

* Added: support for Smooth UI v0.3.4 (controller text scroll speed fixes, book fade fix, Gwent animation improvements): all are applied to other mods' screens when merged).
* Added: make additional HUD bars smooth (e.g. time left to make a dialog choice); I missed them for the previous version.
* Added: new optional change, "Remove the slide when a menu opens or closes". Removes slide-in/slide-out effects for the patched menus (including the Gwent deck builder). This can make menu loads smoother, since some menus stutter on load (and the slide makes that very obvious).
* Fixed: the wolf medallion was pulsing too fast (e.g. near a Place of Power)

# v0.9.6

* Added: smoother HUD bars: horse stamina/fear, breath, health (on regeneration), etc.
* Added: optional changes. There's currently only one: "remove the brighter glow/outline from the health bar". This is off by default.
* Changed: if one screen can't be merged, the entire mod is no longer left out; only the failed screen remains at the mod's original frame rate.
* Changed: sort the screen list by status first (failed at the top, then warning, info, all OK), then by mod name, then by screen: keeps the important things easily visible at the top. (The old behavior of locking the order during a merge is no longer needed: it was a workaround made obsolete by v0.9.5.)
* Improved: allow further mods to patch via more lenient patching: should resolve "texture chunk X: data size Y doesn't match the chunk (Z bytes after the header)" for the few mods that trigger it.

# v0.9.5
**Note:** All previous versions can randomly fail during updates (about 10% of the time).  
If the update fails: close the errors (likely two of them; the game starts anyway), then start SmoothUIMerger.exe directly to update again. You can also re-download from Nexus Mods, just this once.

* **Critical fix:** Fix update notices for launcher-only users, who never saw them before
* Fixed: occasional crash on update from the launcher, see above
* Fixed: screens that aren't merged now **keep the mod's changes**, including the mod's frame rate. Previously, if Smooth UI's folder came first in the load order, the game used Smooth UI's copy instead, without the mod's changes.
* Changed: if the launcher starts the merger, the game now only starts when you click a button that says "play" (e.g. "Merge and play")
* Changed: buttons in the screen list no longer merge right away: changes that need a merge are marked, and one merge applies them all (or undo them first)
* Changed: "Use the smooth version" and "Use the mod's own copy" replace "Merge anyway", "Don't merge", "Turn merging on again" and "Revert". "Merged anyway" is now "Merged with warnings".
* Added: You can choose to "Use the mod's own copy" for screens that merged cleanly, for troubleshooting
* Added: warn in Settings when game settings (FPS limiter, frame generation settings) would cause slow-motion menus or HUD

This is marked as a critical update, as that is the only way I can reach some users: all older versions hide all non-critical updates when started by the launcher, which means most users still use the version they first downloaded.

# v0.9.4
* Changed: "Merge the HUD too" is now called "Smooth HUD".
* Added: Any FPS: 60 to 240 fps, no longer only Smooth UI's 60 and 120 fps downloads. The merger builds every screen for it from the game's files (Settings > Frame rate). Mod screens that already run at 100+ fps are kept as they are.
* Added: Smooth HUD gets its own frame rate, since gameplay usually runs slower than menus. Frame generation is taken into account.
* Added: after a game update, the merger tries to rebuild changed screens from the new game files, without waiting for a new Smooth UI release.
* Improved: support for more mods, e.g. Map Remastered (Map and Icons Remastered), with and without Smooth Map and World Map Merger.
* Improved: more lenient patcher: fixes "unexpected bytes after the End tag" issue that happened with some mods (e.g. Better Vanilla UI v0.1).
* Docs: on Steam and GOG Galaxy, I now recommend starting the launcher from there. On Steam, this keeps the overlay working.

Existing setups don't change until you change your frame rate settings. If your gameplay runs below your Smooth UI download's frame rate, set Smooth HUD's frame rate in Settings, or the HUD plays slowly. For more information on how to choose them, see "Frame rates" on the Nexus page or in README_tools.md.

# v0.9.3
* Improved: fewer "not merged" warnings: the merger is smarter, and doesn't need to ask as often.
* Improved: support rescaling mods that raise a screen's frame rate only (e.g. Community GUI, HoodSlots), restoring the original animation speed but adding smoothness.
* Improved: support rescaling mods that ship unused game files (e.g. Community GUI's "Events", "Restored Content - Storybook", "Barber Anywhere").
* Improved: accept further mods with unusual formats (older .redswf versions, multiple DoABC tags).

These are fairly large changes behind the scenes.

**Resolves issues with:**
* Spectre (Remastered Edition): previously failed entirely
* Reforge and Transmog Overhaul: previously failed entirely
* Community GUI: mod's animation speedup resolved, now works at 120 fps
* Restored Content - Storybook: mod's animation speedup resolved, now works at 120 fps
* Barber Anywhere: now works at 120 fps

...and most likely many others I haven't tested.

# v0.9.2
* Added: support for me (the dev) marking screens/mods as "known not to work with Smooth UI", to avoid every user getting warnings about them, every time.
* Added: support for the user saying "don't merge, and don't ask again" for a mod's screen, to handle cases similar to the above not yet handled by me; the screen is then shown as "Turned off" instead of as a warning.
* Improved: clean up text during warnings/failures: the very technical information is now in the log, and a more reasonable explanation shown in the merger GUI. The log is also cleaned up.
* Improved: HUD merge failures shouldn't spam the logs as much (one warning for all files left out, instead of one per HUD file).
* Fixed: some mods giving errors (not just warnings) despite working well in-game. The merger is now more lenient, and able to merge/patch more mods.
* Fixed: Smooth UI "fixes" (including Gwent speed options) can be applied to more files, as some were incorrectly excluded before.
* Fixed: multiple HUD mods could cause GUI texts to be cut off unless you manually resized the window.

**Mods that should now work:**
* HoodSlots
* Expanded Buff Menu
* CMF Minimap Panel (part of Conjunction Map Framework -- the map screen is 60 fps and cannot be safely patched)
* UI Remastered Edition (except the HUD): only Gwent is relevant, which now gets the Smooth UI speed settings

# v0.9.1

* Added: support merging the HUD, making the entire HUD high frame rate. Also tested together with a few of the top HUD mods (SAHUD, Friendly HUD).
* Fixed: allow mods with empty .bundle CRC values. Will allow some mods that previously failed to merge properly.
* Fixed: the merger could report "The game was updated" when in fact mods are what had changed.
* Build process reworked (use Nuitka instead of PyInstaller).

Note: HUD support requires Smooth UI v0.3.3 or later. Earlier builds will work with the merger, but the HUD will be ignored.

# v0.9.0

Initial release.  