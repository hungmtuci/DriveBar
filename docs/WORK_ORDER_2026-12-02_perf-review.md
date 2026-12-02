# Work order — DriveBar perf & stability review (2026-12-02)

Reviewer: Claude (independent verifier). Implementer: Antigravity.
Baseline: `main@7c974f5` (v2.0.2). iMac currently runs **v2.0.1** (`/Applications/DriveBar.app`).

## Evidence (iMac, DriveBar v2.0.1, uptime 15 days, idle)
- Idle CPU 0.6–5.6 % (5 samples × 2 s) — a menu-bar app should be ~0 %.
- `footprint`: **278 MB** (Malloc Small 148 MB + Malloc Large 81 MB), RSS 64 MB. Mach ports: 1811.
- Python daemon `gdrive_folder_sync.py --daemon`: 7.5 MB, 0 % CPU — fine.

## Items (one commit each, build + verify before the next)

### D1 — fix(switcher): permission watchdog never stops (P0)
`UI/WindowSwitcherController.swift`
- `start()` calls `refreshEventTapState()` (which invalidates the timer on success) and then **unconditionally** `startPermissionWatchdogIfNeeded()`. The existing-tap branch of `refreshEventTapState()` returns early without invalidating it. Result: a 1.2 s timer runs forever and each tick calls `WindowSwitcherService.refreshPermissionStates()` (re-publishes two `@Published` → SwiftUI invalidation) + `HotKeyService.registerAll()` (unregister + re-register every Carbon hotkey, resets `registrationWarning`).
- Fix: start the watchdog only while a permission is actually missing; stop it as soon as AX is trusted and the tap exists (also when the switcher is disabled). `refreshPermissionStates()` must assign only when the value changed. `registerAll()` must not be called from the watchdog when nothing changed — call it once on the trusted transition.
- Accept: after launch with permissions granted, no repeating timer remains (log/assert); idle CPU over 60 s ≤ 0.3 % average; hotkeys, window switcher, same-app switcher still work; revoking + re-granting Accessibility still recovers automatically.

### D2 — fix(switcher): thumbnail cache grows without bound (P0)
`Services/WindowSwitcherService.swift`
- `thumbnails: [CGWindowID: NSImage]` (up to 520 px each) is only ever added to; IDs of closed windows are never removed. `zoomedPreviewImage` also stays alive after the switcher closes.
- Fix: when the switcher hides, prune `thumbnails` to the window IDs of the current session (or clear entirely) and nil out `zoomedPreviewImage`; cap the dictionary (e.g. ≤ 40 entries, LRU). Write the batch into a local dict and publish once per batch (single assignment) instead of `thumbnails[k] = v` per item.
- Accept: script opens/closes ~50 windows and invokes the switcher 100×; `footprint -p <pid>` grows < 20 MB versus fresh launch and returns near baseline after the switcher closes. Report before/after numbers.

### D3 — perf(clipboard): reduce polling wakeups (P1)
`Services/ClipboardHistoryService.swift` — 0.65 s `Timer` with no tolerance.
- Set `tolerance` (≈ 0.2 s); pause polling while the screen is locked / system asleep (`NSWorkspace.screensDidSleepNotification`, `sessionDidResignActive`) and resume after. Keep detection latency < 1 s.
- Accept: copying text / image / files still appears in history; concealed (password manager) items still skipped.

### D4 — fix(ax): remove force casts on AX values (P1)
`as! AXUIElement` / `as! AXValue` at `SelectionCaptureService.swift:199`, `WindowSwitcherService.swift:1364, 1526, 1710, 1987, 1988, 2069`.
- Replace with a checked cast (`CFGetTypeID(x) == AXUIElementGetTypeID()` / `AXValueGetTypeID()`) and graceful fallback. A misbehaving app returning a different type must not crash DriveBar.

### D5 — chore: deploy to iMac
- After D1–D4: bump patch version (`2.0.3`, `HELPER_VERSION` too), `./build_drivebar.sh --install` on the iMac, confirm `/Applications/DriveBar.app` = 2.0.3 and the `com.hunglx.DriveBar.syncd` agent restarted with the new helper. Do not create a GitHub release unless asked.

## Verification to report
Per item: commit hash, what was measured, before → after (idle CPU over 60 s, `footprint` after the D2 script, Mach port count after 10 min idle). Existing tests: `python3 Tests/sync_engine_test.py` must stay 17/17 green; `swift build -c release` without new warnings.

## Git
Rules: `~/Documents/antigravity/scripts/GIT_WORKFLOW.md`. From repo root:
`~/Documents/antigravity/scripts/git-sync.sh "<conventional message>"` (pushes `origin` = Forgejo), then `git push github main` and verify `git rev-parse HEAD` == both `git ls-remote origin/github refs/heads/main`. No force-push, no `--no-verify`, no dist/*.app/*.dmg/*.zip in git. Update `docs/SESSION_HANDOFF.md` at the end.
