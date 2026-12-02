# DriveBar — Session Handoff

- **Updated:** 2026-12-02 11:30 (+07:00)
- **Machine:** iMac (`hunglx`)
- **Repo:** `~/dev/drivebar` | **Branch:** `main`
- **Remotes:** `origin` (`git@git.spmph.edu.vn:apps/drivebar.git`), `github` (`git@github.com:hungmtuci/DriveBar.git`)
- **Release:** `v2.0.3` (Build 35, `HELPER_VERSION = "2.0.3"`, installed in `/Applications/DriveBar.app`, no GitHub Release created)

## Completed in This Session (`WORK_ORDER_2026-12-02_perf-review.md`, D1–D5)
1. **D1 (`e45bada`) — `fix(switcher): stop permission watchdog once AX tap is active`:**
   - Stopped starting `permissionPollTimer` unconditionally in `start()`; watchdog now runs only while Accessibility/tap is missing and stops immediately when AX is trusted + tap is active (or switcher disabled).
   - Added `com.apple.accessibility.api` distributed observer + tap-disabled recovery so revoking/re-granting Accessibility recovers automatically and calls `HotKeyService.registerAll()` once on trusted transition.
   - `WindowSwitcherService.refreshPermissionStates()` only assigns `@Published` flags when values actually change.
   - Verified: OSLog `axTrusted=true, tapActive=true, watchdogActive=false`; idle CPU (60s post-switcher) dropped `3.34%` (v2.0.1) / `0.250%` (v2.0.2 fresh) → **`0.067%`** (`0.040s / 60.01s`).
2. **D2 (`ab27113`) — `fix(switcher): bound thumbnail LRU cache and clear previews on hide`:**
   - Added bounded LRU cache (`maxCachedThumbnails = 40`), single-assignment batch publish (`mergeThumbnailsBatch`), and full cache/preview/task cleanup in `handleSwitcherDidHide()` when switcher hides.
   - Fixed `_CGSCopyManagedDisplaySpaces` / `_CGSCopySpacesForWindows` `+1` CFArray retain leaks via `Unmanaged<CFArray>?` + `.takeRetainedValue()`.
   - Verified: 50-window / 100× switcher stress test stayed flat at `+7.0 MB` peak / `+6.0 MB` after close vs warmup (`< 20 MB`); 520px/1440px bitmap harness capped at `40`, reduced publishes `250 → 70`, reclaimed to `0` on hide.
3. **D3 (`dee63da`) — `perf(clipboard): add timer tolerance and pause polling while locked or asleep`:**
   - Added `timer.tolerance = 0.2` on the 0.65s pasteboard timer and paused polling on `screensDidSleep`, `willSleep`, `sessionDidResignActive`, and `com.apple.screenIsLocked`, resuming immediately on wake/unlock/becomeActive.
   - Verified live: text (`0.219s`), files (`0.805s`), image (`0.605s`) all `< 1.0s`; `org.nspasteboard.ConcealedType` skipped.
4. **D4 (`48c8fe8`) — `fix(ax): replace force casts on AX values with CFGetTypeID checks`:**
   - Replaced all 7 `as! AXUIElement` / `as! AXValue` casts in `SelectionCaptureService.swift` and `WindowSwitcherService.swift` with `CFGetTypeID` checked casts and graceful fallback (`0` remaining `as!` in `Sources/`).
5. **D5 — Deployed `v2.0.3` (Build 35) to iMac:**
   - Bumped app version, `expectedHelperVersion`, `syncAgentVersion`, and `HELPER_VERSION` to `2.0.3`.
   - Ran `./build_drivebar.sh --install` (Universal Binary `arm64` + `x86_64`), verified `/Applications/DriveBar.app` = `2.0.3 (35)` and `com.hunglx.DriveBar.syncd` restarted with `v2.0.3` (`17/17` `Tests/sync_engine_test.py` pass; zero new Swift warnings).
   - Installed DriveBar v2.0.3 initial idle stats: `104 MB` footprint, `306` Mach ports (down from `303 MB`, `1792` ports on v2.0.1).

## Pending Owner Action / Next Steps
- **Re-toggle TCC on iMac:** Rebuilding `/Applications/DriveBar.app` with ad-hoc signature changed CDHash, so macOS TCC currently reports `axTrusted=false` for `/Applications/DriveBar.app`. Toggle **Accessibility** (and **Screen Recording** for live previews) OFF → ON for DriveBar in **System Settings → Privacy & Security**; the watchdog will automatically attach the tap and stop.
- Re-check Mach port count after 10 min idle and re-run ScreenCaptureKit `IOSurface` verification once Screen Recording is re-toggled.
