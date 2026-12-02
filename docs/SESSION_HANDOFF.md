# DriveBar — Session Handoff

- **Updated:** 2026-12-02 16:40 (+07:00)
- **Machine:** iMac (`hunglx`)
- **Repo:** `~/dev/drivebar` | **Branch:** `main`
- **Remotes:** `origin` (`git@git.spmph.edu.vn:apps/drivebar.git`), `github` (`git@github.com:hungmtuci/DriveBar.git`)
- **Release:** `v2.0.4` (Build 36, `HELPER_VERSION = "2.0.3"`, Universal Binary `arm64 + x86_64`, installed in `/Applications/DriveBar.app`, no GitHub Release created)

## Completed in This Session
### 1. Post-Upgrade Window Switcher Latency Fix (`v2.0.4`, Build 36)
- **Root cause:** D2 (`ab27113`) cleared `thumbnails`, `scWindowsByID`, and `items` completely on every hide and called synchronous `layoutSubtreeIfNeeded()` before `orderOut(nil)`, forcing full SwiftUI card teardown/rebuild (`59.4 ms` median dismiss, `209.6 ms` median / `584.8–693.5 ms` max open) and blank cards/previews during keyboard stepping (`←`/`→`/`Tab`) while 11 thumbnails re-captured serially; additionally, `collectSwitchableWindows()` ran 9 serial AX IPC calls per window (`avg 122.4 ms`, `max 297.6 ms`).
- **Fixes (`WindowSwitcherService.swift`, `WindowSwitcherController.swift`, `WindowSwitcherView.swift`):**
  - **Parallel batched AX discovery:** 4-way `.userInteractive` `DispatchGroup` + `AXUIElementCopyMultipleAttributeValues` (9 attributes in 1 IPC/window, `85 ms` hard wait cap) cut AX discovery to **`48.7 ms` median / `54.3 ms` avg / `77.4 ms` max** (identical window count).
  - **Warm bounded LRU cache on hide (preserving D2 bounds):** `handleSwitcherDidHide()` now nils the `1440px` `zoomedPreviewImage`, keeps `items` mounted, prunes `thumbnails` & `scWindowsByID` to live session windows capped at **`≤ 24` warm LRU on hide** (`≤ 40` active, `420px` = >2× Retina for `180×104` cards, `5.0s` freshness TTL), immediately purges terminated apps even while hidden, and runs a single non-repeating 3s post-hide `CGWindowList` prune for windows closed after hiding (verified `cache → 0` after closing 50 windows).
  - **Instant 0ms stepping & smooth dismiss:** 3-way parallel background thumbnail refresh prioritized outward from selection, single end-of-batch publish when all cards already have warm thumbnails (zero mid-step SwiftUI re-renders), `90 ms` zoom debounce without cancelling in-flight high-res capture for the same window, `appIconByPID` cache (`≤ 64`), `orderOut(nil)` first on dismiss without `layoutSubtreeIfNeeded()`, removed `.transition(.opacity)` on zoom preview, tightened keyboard scroll animation `0.12s → 0.06s`.
- **Verification:** `swift build -c release` clean (**0 Swift warnings**, **0 `as!`**), `python3 Tests/sync_engine_test.py` **17/17 OK**, Universal Binary (`x86_64 arm64`) deployed to `/Applications/DriveBar.app` (PID `45190`: **`99 MB`** footprint, **`0.0%`** avg idle CPU over 15s, `syncd` PID `45186` `0.0%` CPU / `12.8 MB` RSS).

### 2. Earlier Performance & Stability Work Order (`WORK_ORDER_2026-12-02_perf-review.md`, D1–D5)
1. **D1 (`e45bada`):** Stopped permission watchdog once AX tap is active + `com.apple.accessibility.api` auto-recovery (`3.34%` → `0.067%` 60s idle CPU).
2. **D2 (`ab27113`):** Bounded thumbnail LRU (`≤ 40`), batch publish, fixed `_CGSCopyManagedDisplaySpaces`/`_CGSCopySpacesForWindows` retain leaks.
3. **D3 (`dee63da`):** Clipboard timer tolerance (`0.2s`) + pause while locked/asleep.
4. **D4 (`48c8fe8`):** Replaced all 7 `as! AXUIElement` / `as! AXValue` force casts with `CFGetTypeID` checked casts.
5. **D5 (`d73b606`):** Deployed `v2.0.3` (Build 35) + `syncd` helper `2.0.3`.

## Pending Owner Action / Next Steps
- **Re-toggle TCC on iMac for DriveBar v2.0.4:** Ad-hoc rebuild changed CDHash — toggle **Accessibility** and **Screen Recording** OFF → ON for **DriveBar** in **System Settings → Privacy & Security**, then Quit & Reopen DriveBar once (or let the watchdog attach Accessibility automatically; Screen Recording takes effect on reopen).
- After re-granting TCC, verify live `⌘Tab` open/step/dismiss latency on v2.0.4 (`measure_live_switcher.swift`).
