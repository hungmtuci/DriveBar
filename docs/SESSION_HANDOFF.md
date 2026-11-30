# DriveBar — Session Handoff

- **Updated:** 2026-12-01 03:40 (+07:00)
- **Machine:** MacBook (`hunglexuan`)
- **Repo:** `~/dev/drivebar` | **Branch:** `main`
- **Remotes:** `origin` (`git@git.spmph.edu.vn:apps/drivebar.git`), `github` (`git@github.com:hungmtuci/DriveBar.git`)
- **Release:** `v2.0.2` (Build 34, `HELPER_VERSION = "2.0.2"`)

## Completed in This Session
1. **Root-caused & fixed Shared Google Drive Link download failure (no OAuth token on MacBook):**
   - `Resources/gdrive_folder_sync.py` previously required a local Google Drive OAuth token even for 100% public ("Anyone with the link") folders/files, failing with `"Không tìm thấy token OAuth Google Drive hợp lệ."`.
   - Added pure-stdlib **Public Web Fallback** (Python 3.9+ compatible, zero external deps): parses `window['_DRIVE_ivd']` (UTF-8 Vietnamese & surrogate-safe JS unescaping) + `embeddedfolderview` fallback for >50-item folders, detects login redirects / access-denied / 404 accurately, handles large-file virus-scan confirmation forms + cookies via `drive.usercontent.google.com`, and exports public Google Docs/Sheets/Slides to `.docx`/`.xlsx`/`.pptx`.
   - OAuth Drive API v3 remains primary when configured (for private links shared with the user's account), falling back to Public Web automatically when OAuth is absent or returns 401/403/404 on a public link.
2. **Fixed misleading UI broken-link alert & path bugs (`FolderSyncDialogController.swift`, `LocalFolderDriveSyncService.swift`):**
   - `sharedInspectBanner` previously showed red `"⚠️ Shared link is locked or access was revoked!"` for ANY failure even when `isBroken == false`; now separates `isBroken == true` (red locked banner) from non-broken errors (orange banner showing actual `errorMessage`), and shows a clear public-link indicator when `accessMode == "public_web"`.
   - Prevented duplicate copies into `My Drive/00. Antigravity_Sync/` when the chosen shared-link target folder is already inside `~/Library/CloudStorage/GoogleDrive-*`.
   - Auto-upgrades empty `Shared_GDrive_Folder` placeholder paths to the real resolved folder name once inspection succeeds.
   - Increased command channel wait timeout for `.remoteSharedLink` from `60s` to `300s` and added `set_pair_running_flag` around remote shared link sync.
3. **Fixed IPC `write_json_atomic` chmod race (`syncd.log` `FileNotFoundError`):**
   - Handled `FileNotFoundError` on post-`os.replace` `os.chmod` (since `os.fchmod` already applies `0o600` before atomic rename), eliminating daemon warnings when Swift immediately consumes & unlinks `results/<cmdId>.json`.
4. **Verified & Deployed `v2.0.2`:**
   - Added 4 new unit tests (`test_14`–`test_17`) in `Tests/sync_engine_test.py` — **17/17 tests pass**.
   - Verified live download of `https://drive.google.com/drive/folders/1__7O4cT_BvGbPcr8VdrLjEylv-WiPgp2` (`Đề tài cơ sở 2026 - BM LLCT`: 3 subfolders, 6 valid PDF/DOCX files, 1.08 MB, idempotent re-sync = 0 re-downloads).
   - Built Universal Binary (`arm64` + `x86_64`), installed `/Applications/DriveBar.app` (`v2.0.2`), restarted `com.hunglx.DriveBar.syncd` (`v2.0.2`).

## Key Decisions
- Kept `gdrive_folder_sync.py` strictly stdlib-only (`urllib`, `http.cookiejar`, `html`, `re`, `json`) so it runs reliably under `/usr/bin/python3` (3.9.6) and Homebrew Python (3.11+) on both Macs without pip/venv setup.
- Bumped `HELPER_VERSION` and app version to `2.0.2` so iMac (`hunglx`) will auto-upgrade `~/.config/drivebar-sync/gdrive_folder_sync.py` and restart `launchd` on next build/install.

## Next Steps
- On iMac (`hunglx`): run `git -C ~/dev/drivebar pull --ff-only && ~/dev/drivebar/build_drivebar.sh --install` to upgrade iMac to `v2.0.2` as well (or install from `dist/DriveBar-Installer-v2.0.2.dmg`).
- Optional future enhancement: add an in-app OAuth Sign-In button in DriveBar Settings for MacBooks that also need to download *private* (non-public) shared Google Drive links or toggle share permissions via API.
