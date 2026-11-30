#!/opt/homebrew/bin/python3.11
"""
Comprehensive unit tests for DriveBar Local Folder <-> Google Drive Sync Engine.
Covers:
1. Initial sync (both directions) & idempotent second run (0 copies)
2. 3-way conflict detection (local edit only, Drive edit only, simultaneous edit -> conflict copy)
3. Single-side deletion (local delete -> Drive trashed; Drive delete -> local trashed)
4. Empty/unmounted Drive target protection (0 deletions, status = error or needs_confirmation)
5. Mass-deletion ratio guard & user resolution (apply_deletions / restore_from_other)
6. File rename (delete old + add new without data loss)
7. Legacy migration from knownRelativeFiles & bare-array sync_pairs.json (never deletes on first run)
8. Concurrent single-writer command channel & sync loop (schemaVersion 2 integrity)
9. Ignored names (.DS_Store, ~$*, .git/, node_modules/, .drivebar_sync_tmp_*, .gdoc)
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import List


ENGINE_PATH = Path(__file__).resolve().parent.parent / "Resources" / "gdrive_folder_sync.py"
spec = importlib.util.spec_from_file_location("gdrive_folder_sync", str(ENGINE_PATH))
assert spec and spec.loader
sync_mod = importlib.util.module_from_spec(spec)
sys.modules["gdrive_folder_sync"] = sync_mod
spec.loader.exec_module(sync_mod)


class SyncEngineTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = tempfile.TemporaryDirectory(prefix="drivebar_sync_test_")
        self.root = Path(self.tmp_root.name)
        self.cfg_dir = self.root / "config"
        self.local_dir = self.root / "local"
        self.drive_dir = self.root / "drive"
        self.trash_dir = self.root / "trash"

        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        self.local_dir.mkdir(parents=True, exist_ok=True)
        self.drive_dir.mkdir(parents=True, exist_ok=True)
        self.trash_dir.mkdir(parents=True, exist_ok=True)

        os.environ["DRIVEBAR_SYNC_CONFIG_DIR"] = str(self.cfg_dir)
        os.environ["DRIVEBAR_TEST_TRASH_DIR"] = str(self.trash_dir)
        self.trashed_paths: List[str] = []

        def fake_trash(path_str: str) -> bool:
            if not os.path.lexists(path_str):
                return False
            self.trashed_paths.append(path_str)
            dst = self.trash_dir / f"{len(self.trashed_paths)}_{ os.path.basename(path_str.rstrip('/')) }"
            shutil.move(path_str, dst)
            return True

        sync_mod.TRASH_HANDLER = fake_trash

    def tearDown(self) -> None:
        sync_mod.TRASH_HANDLER = None
        sync_mod.DATALESS_DETECTOR = None
        sync_mod.MATERIALIZE_HANDLER = None
        self.tmp_root.cleanup()

    def _write_file(self, base: Path, rel: str, content: str, mtime: float | None = None) -> Path:
        full = base / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")
        if mtime is not None:
            os.utime(full, (mtime, mtime))
        return full

    # ------------------------------------------------------------
    # 1. Initial sync both directions & idempotent second run
    # ------------------------------------------------------------
    def test_01_initial_sync_and_idempotency(self) -> None:
        self._write_file(self.local_dir, "a.txt", "from local", mtime=1700000000.0)
        self._write_file(self.local_dir, "sub/nested_local.txt", "nested local", mtime=1700000010.0)
        self._write_file(self.drive_dir, "b.txt", "from drive", mtime=1700000020.0)
        self._write_file(self.drive_dir, "sub2/nested_drive.txt", "nested drive", mtime=1700000030.0)

        rep1 = sync_mod.sync_single_pair(
            str(self.local_dir), str(self.drive_dir), pair_id="PAIR-INIT-1"
        )
        self.assertTrue(rep1["ok"])
        self.assertEqual(rep1["copiedToDrive"], 2)
        self.assertEqual(rep1["copiedToLocal"], 2)
        self.assertEqual(rep1["trashedCount"], 0)
        self.assertEqual(rep1["totalFiles"], 4)

        self.assertEqual((self.drive_dir / "a.txt").read_text(encoding="utf-8"), "from local")
        self.assertEqual((self.local_dir / "b.txt").read_text(encoding="utf-8"), "from drive")

        # Second run immediately after -> 0 copies, 0 trashed
        rep2 = sync_mod.sync_single_pair(
            str(self.local_dir), str(self.drive_dir), pair_id="PAIR-INIT-1"
        )
        self.assertTrue(rep2["ok"])
        self.assertEqual(rep2["copiedToDrive"], 0)
        self.assertEqual(rep2["copiedToLocal"], 0)
        self.assertEqual(rep2["trashedCount"], 0)

    # ------------------------------------------------------------
    # 2. Edit local only, Drive only, and both (3-way conflict)
    # ------------------------------------------------------------
    def test_02_three_way_edits_and_conflict_copy(self) -> None:
        t0 = 1700001000.0
        self._write_file(self.local_dir, "doc.txt", "v1", mtime=t0)
        sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-3WAY")

        # Edit local only -> propagates to Drive even if mtime is only +5s or even older than t0 with different size
        self._write_file(self.local_dir, "doc.txt", "v2 local edit", mtime=t0 + 10.0)
        rep_l = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-3WAY")
        self.assertEqual(rep_l["copiedToDrive"], 1)
        self.assertEqual(rep_l["copiedToLocal"], 0)
        self.assertEqual((self.drive_dir / "doc.txt").read_text(encoding="utf-8"), "v2 local edit")

        # Edit Drive only -> propagates to local
        self._write_file(self.drive_dir, "doc.txt", "v3 drive edit longer", mtime=t0 + 25.0)
        rep_d = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-3WAY")
        self.assertEqual(rep_d["copiedToLocal"], 1)
        self.assertEqual(rep_d["copiedToDrive"], 0)
        self.assertEqual((self.local_dir / "doc.txt").read_text(encoding="utf-8"), "v3 drive edit longer")

        # Edit BOTH sides since baseline -> conflict copy created on both sides, neither version lost!
        self._write_file(self.local_dir, "doc.txt", "v4 local older branch", mtime=t0 + 50.0)
        self._write_file(self.drive_dir, "doc.txt", "v4 drive newer winner", mtime=t0 + 90.0)
        rep_c = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-3WAY")
        self.assertTrue(rep_c["ok"])
        self.assertEqual(len(rep_c["conflicts"]), 1)
        conflict_rel = rep_c["conflicts"][0]
        self.assertIn("(conflict ", conflict_rel)

        # Winner ("v4 drive newer winner") at original path on both sides
        self.assertEqual((self.local_dir / "doc.txt").read_text(encoding="utf-8"), "v4 drive newer winner")
        self.assertEqual((self.drive_dir / "doc.txt").read_text(encoding="utf-8"), "v4 drive newer winner")
        # Loser ("v4 local older branch") preserved at conflict_rel on both sides
        self.assertEqual((self.local_dir / conflict_rel).read_text(encoding="utf-8"), "v4 local older branch")
        self.assertEqual((self.drive_dir / conflict_rel).read_text(encoding="utf-8"), "v4 local older branch")

    # ------------------------------------------------------------
    # 3. Single-file deletion on local vs Drive
    # ------------------------------------------------------------
    def test_03_single_side_deletions_move_to_trash(self) -> None:
        t0 = 1700002000.0
        for i in range(5):
            self._write_file(self.local_dir, f"f{i}.txt", f"content {i}", mtime=t0)
        sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DEL")

        # Delete f0.txt on local -> Drive copy moved to fake Trash
        (self.local_dir / "f0.txt").unlink()
        rep1 = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DEL")
        self.assertTrue(rep1["ok"])
        self.assertEqual(rep1["trashedCount"], 1)
        self.assertFalse((self.drive_dir / "f0.txt").exists())

        # Delete f1.txt on Drive -> local copy moved to fake Trash
        (self.drive_dir / "f1.txt").unlink()
        rep2 = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DEL")
        self.assertTrue(rep2["ok"])
        self.assertEqual(rep2["trashedCount"], 1)
        self.assertFalse((self.local_dir / "f1.txt").exists())
        self.assertEqual(len(self.trashed_paths), 2)

    # ------------------------------------------------------------
    # 4. Empty / unmounted Drive target protection
    # ------------------------------------------------------------
    def test_04_empty_or_unmounted_drive_aborts_without_deletions(self) -> None:
        t0 = 1700003000.0
        for i in range(6):
            self._write_file(self.local_dir, f"important_{i}.txt", "critical data", mtime=t0)
        sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-UNMOUNT")

        # Case A: Drive folder completely removed (unmounted)
        shutil.rmtree(self.drive_dir)
        rep_missing = sync_mod.sync_single_pair(
            str(self.local_dir), str(self.drive_dir), pair_id="PAIR-UNMOUNT"
        )
        self.assertFalse(rep_missing["ok"])
        self.assertEqual(rep_missing["status"], "error")
        self.assertEqual(len(self.trashed_paths), 0)
        self.assertEqual(len(list(self.local_dir.glob("important_*.txt"))), 6)

        # Case B: Drive folder exists as empty directory (0 files scanned while baseline > 0)
        self.drive_dir.mkdir(parents=True, exist_ok=True)
        rep_empty = sync_mod.sync_single_pair(
            str(self.local_dir), str(self.drive_dir), pair_id="PAIR-UNMOUNT"
        )
        self.assertFalse(rep_empty["ok"])
        self.assertEqual(rep_empty["status"], "needs_confirmation")
        self.assertEqual(len(self.trashed_paths), 0)
        self.assertEqual(len(list(self.local_dir.glob("important_*.txt"))), 6)

    # ------------------------------------------------------------
    # 5. Deletion ratio guard & confirmation resolution
    # ------------------------------------------------------------
    def test_05_mass_deletion_guard_and_resolution(self) -> None:
        t0 = 1700004000.0
        for i in range(30):
            self._write_file(self.local_dir, f"item_{i:02d}.txt", f"payload {i}", mtime=t0)
        sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-GUARD")

        # Delete 22 files on Drive (> max(20, 20% of 30 = 6)) -> trips guard!
        for i in range(22):
            (self.drive_dir / f"item_{i:02d}.txt").unlink()

        rep_trip = sync_mod.sync_single_pair(
            str(self.local_dir), str(self.drive_dir), pair_id="PAIR-GUARD"
        )
        self.assertFalse(rep_trip["ok"])
        self.assertEqual(rep_trip["status"], "needs_confirmation")
        self.assertIsNotNone(rep_trip["pendingDeletionPlan"])
        self.assertEqual(len(rep_trip["pendingDeletionPlan"]["localDeletes"]), 22)
        self.assertEqual(len(self.trashed_paths), 0)

        # Resolve with "restore_from_other" -> copies the 22 local files back to Drive
        rep_restore = sync_mod.sync_single_pair(
            str(self.local_dir),
            str(self.drive_dir),
            pair_id="PAIR-GUARD",
            resolution="restore_from_other",
        )
        self.assertTrue(rep_restore["ok"])
        self.assertEqual(rep_restore["status"], "ok")
        self.assertEqual(rep_restore["copiedToDrive"], 22)
        self.assertEqual(len(list(self.drive_dir.glob("item_*.txt"))), 30)

        # Now delete 22 files again and resolve with "apply_deletions"
        for i in range(22):
            (self.drive_dir / f"item_{i:02d}.txt").unlink()
        rep_apply = sync_mod.sync_single_pair(
            str(self.local_dir),
            str(self.drive_dir),
            pair_id="PAIR-GUARD",
            resolution="apply_deletions",
        )
        self.assertTrue(rep_apply["ok"])
        self.assertEqual(rep_apply["trashedCount"], 22)
        self.assertEqual(len(list(self.local_dir.glob("item_*.txt"))), 8)

    # ------------------------------------------------------------
    # 6. Rename = delete old + add new without data loss
    # ------------------------------------------------------------
    def test_06_rename_propagates_cleanly(self) -> None:
        t0 = 1700005000.0
        self._write_file(self.local_dir, "keep.txt", "stay", mtime=t0)
        self._write_file(self.local_dir, "old_name.txt", "renamed body", mtime=t0)
        sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-RENAME")

        (self.local_dir / "old_name.txt").rename(self.local_dir / "new_name.txt")
        rep = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-RENAME")
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["copiedToDrive"], 1)
        self.assertEqual(rep["trashedCount"], 1)
        self.assertFalse((self.drive_dir / "old_name.txt").exists())
        self.assertEqual((self.drive_dir / "new_name.txt").read_text(encoding="utf-8"), "renamed body")

    # ------------------------------------------------------------
    # 7. Migration from legacy knownRelativeFiles & bare-array sync_pairs.json
    # ------------------------------------------------------------
    def test_07_legacy_migration_never_deletes_on_first_run(self) -> None:
        t0 = 1700006000.0
        self._write_file(self.local_dir, "legacy_local_only.txt", "preserve me", mtime=t0)
        self._write_file(self.drive_dir, "legacy_drive_only.txt", "preserve drive too", mtime=t0)

        legacy_pairs = [
            {
                "id": "LEGACY-PAIR-1",
                "localPath": str(self.local_dir),
                "driveTargetPath": str(self.drive_dir),
                "syncMode": "two_way_mirror",
                "isEnabled": True,
                "createdAt": t0 - 100,
                "lastSyncedAt": t0 - 50,
                "knownRelativeFiles": ["legacy_local_only.txt", "legacy_drive_only.txt"],
            }
        ]
        (self.cfg_dir / "sync_pairs.json").write_text(json.dumps(legacy_pairs), encoding="utf-8")

        loaded = sync_mod.load_shared_pairs()
        self.assertEqual(len(loaded), 1)
        self.assertNotIn("knownRelativeFiles", loaded[0])

        # Verify sync_pairs.json upgraded to schemaVersion 2
        raw_saved = json.loads((self.cfg_dir / "sync_pairs.json").read_text(encoding="utf-8"))
        self.assertEqual(raw_saved.get("schemaVersion"), 2)

        # Run sync on migrated pair -> must NOT delete either file; must copy both so both sides match!
        rep = sync_mod.run_sync_all()
        self.assertTrue(rep["ok"])
        self.assertEqual(len(self.trashed_paths), 0)
        self.assertTrue((self.local_dir / "legacy_drive_only.txt").exists())
        self.assertTrue((self.drive_dir / "legacy_local_only.txt").exists())

    # ------------------------------------------------------------
    # 8. Concurrent command submissions + sync loop integrity
    # ------------------------------------------------------------
    def test_08_concurrent_command_channel_and_sync_loop(self) -> None:
        env = dict(os.environ)
        env["DRIVEBAR_SYNC_CONFIG_DIR"] = str(self.cfg_dir)
        env["DRIVEBAR_TEST_TRASH_DIR"] = str(self.trash_dir)

        total_pairs = 8
        for i in range(total_pairs):
            l_p = self.root / f"conc_local_{i}"
            d_p = self.root / f"conc_drive_{i}"
            l_p.mkdir(parents=True, exist_ok=True)
            d_p.mkdir(parents=True, exist_ok=True)
            (l_p / f"hello_{i}.txt").write_text(f"world {i}", encoding="utf-8")
            sync_mod.submit_command_file(
                op="add",
                pair_id=f"CONC-PAIR-{i}",
                payload={
                    "localPath": str(l_p),
                    "driveTargetPath": str(d_p),
                    "syncMode": "two_way_mirror",
                    "syncImmediately": True,
                },
                command_id=f"CMD-ADD-{i}",
            )

        # Spawn 2 concurrent "--process-commands" workers + 1 "--sync-all" worker
        procs = [
            subprocess.Popen(
                [sys.executable, str(ENGINE_PATH), "--process-commands"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ),
            subprocess.Popen(
                [sys.executable, str(ENGINE_PATH), "--process-commands"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ),
            subprocess.Popen(
                [sys.executable, str(ENGINE_PATH), "--sync-all"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ),
        ]
        for p in procs:
            p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0)

        # Ensure any remaining commands are processed
        sync_mod.process_pending_commands()

        raw_cfg = json.loads((self.cfg_dir / "sync_pairs.json").read_text(encoding="utf-8"))
        self.assertEqual(raw_cfg["schemaVersion"], 2)
        pair_ids = {p["id"] for p in raw_cfg["pairs"]}
        for i in range(total_pairs):
            self.assertIn(f"CONC-PAIR-{i}", pair_ids)
            res_file = self.cfg_dir / "results" / f"CMD-ADD-{i}.json"
            self.assertTrue(res_file.exists())

    # ------------------------------------------------------------
    # 9. Ignored names never synced
    # ------------------------------------------------------------
    def test_09_ignored_files_and_directories_never_synced(self) -> None:
        t0 = 1700007000.0
        self._write_file(self.local_dir, "valid.txt", "ok", mtime=t0)
        self._write_file(self.local_dir, ".DS_Store", "junk", mtime=t0)
        self._write_file(self.local_dir, "~$lock.docx", "word lock", mtime=t0)
        self._write_file(self.local_dir, ".drivebar_sync_tmp_1234", "temp", mtime=t0)
        self._write_file(self.local_dir, ".git/config", "git config", mtime=t0)
        self._write_file(self.local_dir, "node_modules/pkg/index.js", "js", mtime=t0)
        self._write_file(self.drive_dir, "Sheet.gsheet", "stub", mtime=t0)
        self._write_file(self.drive_dir, "Doc.gdoc", "stub", mtime=t0)

        rep = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-IGNORE")
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["copiedToDrive"], 1)
        self.assertEqual(rep["copiedToLocal"], 0)
        self.assertEqual(rep["trashedCount"], 0)

        self.assertTrue((self.drive_dir / "valid.txt").exists())
        self.assertFalse((self.drive_dir / ".DS_Store").exists())
        self.assertFalse((self.drive_dir / "~$lock.docx").exists())
        self.assertFalse((self.drive_dir / ".git").exists())
        self.assertFalse((self.drive_dir / "node_modules").exists())
        # Cloud stubs on Drive must neither copy to local nor get trashed on Drive
        self.assertFalse((self.local_dir / "Sheet.gsheet").exists())
        self.assertTrue((self.drive_dir / "Sheet.gsheet").exists())
        self.assertTrue((self.drive_dir / "Doc.gdoc").exists())

    # ------------------------------------------------------------
    # 10. Both changed, Drive dataless & materialization fails -> deferred, nothing overwritten, baseline unchanged
    # ------------------------------------------------------------
    def test_10_dataless_conflict_materialization_fails_defers_without_overwrite(self) -> None:
        t0 = 1700008000.0
        self._write_file(self.local_dir, "report.txt", "baseline v1", mtime=t0)
        sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-10")
        base_before = sync_mod.load_pair_baseline("PAIR-DL-10")["files"]["report.txt"]

        # Edit both sides (case A: local is newer than Drive; Drive file is dataless and cannot materialize)
        self._write_file(self.local_dir, "report.txt", "local v2 newer", mtime=t0 + 90.0)
        drive_file = self._write_file(self.drive_dir, "report.txt", "drive v2 online only", mtime=t0 + 40.0)

        dataless_set = {os.path.abspath(str(drive_file))}
        sync_mod.DATALESS_DETECTOR = lambda full_p, st, is_cloud: bool(is_cloud and os.path.abspath(full_p) in dataless_set)
        sync_mod.MATERIALIZE_HANDLER = lambda full_p, timeout: False

        rep1 = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-10")
        self.assertTrue(rep1["ok"])
        self.assertEqual(rep1["deferred"], ["report.txt"])
        self.assertEqual(rep1["copiedToDrive"], 0)
        self.assertEqual(rep1["copiedToLocal"], 0)
        self.assertEqual(rep1["conflicts"], [])
        # Neither side overwritten
        self.assertEqual((self.local_dir / "report.txt").read_text(encoding="utf-8"), "local v2 newer")
        self.assertEqual((self.drive_dir / "report.txt").read_text(encoding="utf-8"), "drive v2 online only")
        # Baseline entry preserved unchanged
        base_after_1 = sync_mod.load_pair_baseline("PAIR-DL-10")["files"]["report.txt"]
        self.assertEqual(base_after_1, base_before)

        # Case B: Drive is newer than local while both changed and materialization fails
        self._write_file(self.drive_dir, "report.txt", "drive v3 newer online only", mtime=t0 + 150.0)
        rep2 = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-10")
        self.assertTrue(rep2["ok"])
        self.assertEqual(rep2["deferred"], ["report.txt"])
        self.assertEqual(rep2["copiedToDrive"], 0)
        self.assertEqual(rep2["copiedToLocal"], 0)
        self.assertEqual((self.local_dir / "report.txt").read_text(encoding="utf-8"), "local v2 newer")
        self.assertEqual((self.drive_dir / "report.txt").read_text(encoding="utf-8"), "drive v3 newer online only")
        base_after_2 = sync_mod.load_pair_baseline("PAIR-DL-10")["files"]["report.txt"]
        self.assertEqual(base_after_2, base_before)

    # ------------------------------------------------------------
    # 11. Both changed, Drive dataless & materialization succeeds -> normal conflict copy, both preserved
    # ------------------------------------------------------------
    def test_11_dataless_conflict_materialization_succeeds_preserves_both_versions(self) -> None:
        t0 = 1700009000.0
        self._write_file(self.local_dir, "budget.txt", "baseline v1", mtime=t0)
        sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-11")

        # Both changed: local is newer, Drive is older and initially dataless
        self._write_file(self.local_dir, "budget.txt", "local v2 winner", mtime=t0 + 120.0)
        drive_file = self._write_file(self.drive_dir, "budget.txt", "drive v2 loser", mtime=t0 + 60.0)

        dataless_set = {os.path.abspath(str(drive_file))}
        sync_mod.DATALESS_DETECTOR = lambda full_p, st, is_cloud: bool(is_cloud and os.path.abspath(full_p) in dataless_set)

        def succeed_materialize(full_p: str, timeout: float) -> bool:
            dataless_set.discard(os.path.abspath(full_p))
            return True

        sync_mod.MATERIALIZE_HANDLER = succeed_materialize

        rep = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-11")
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["deferred"], [])
        self.assertEqual(len(rep["conflicts"]), 1)
        conflict_rel = rep["conflicts"][0]

        # Canonical path has winner ("local v2 winner") on both sides
        self.assertEqual((self.local_dir / "budget.txt").read_text(encoding="utf-8"), "local v2 winner")
        self.assertEqual((self.drive_dir / "budget.txt").read_text(encoding="utf-8"), "local v2 winner")
        # Conflict copy has Drive's real content ("drive v2 loser") on both sides!
        self.assertEqual((self.local_dir / conflict_rel).read_text(encoding="utf-8"), "drive v2 loser")
        self.assertEqual((self.drive_dir / conflict_rel).read_text(encoding="utf-8"), "drive v2 loser")

    # ------------------------------------------------------------
    # 12. Drive-only change on dataless file -> deferred on failure (next run does NOT push local over Drive), copied down on success
    # ------------------------------------------------------------
    def test_12_dataless_drive_only_change_materializes_or_defers_safely(self) -> None:
        t0 = 1700010000.0
        self._write_file(self.local_dir, "notes.txt", "v1 initial", mtime=t0)
        sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-12")
        base_before = sync_mod.load_pair_baseline("PAIR-DL-12")["files"]["notes.txt"]

        # Remote edit arrives on Drive as online-only (dataless) file; local is untouched
        drive_file = self._write_file(self.drive_dir, "notes.txt", "v2 remote cloud update", mtime=t0 + 80.0)
        dataless_set = {os.path.abspath(str(drive_file))}
        sync_mod.DATALESS_DETECTOR = lambda full_p, st, is_cloud: bool(is_cloud and os.path.abspath(full_p) in dataless_set)
        sync_mod.MATERIALIZE_HANDLER = lambda full_p, timeout: False

        # Run 1: materialization fails -> deferred, baseline unchanged
        rep1 = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-12")
        self.assertTrue(rep1["ok"])
        self.assertEqual(rep1["deferred"], ["notes.txt"])
        self.assertEqual(rep1["copiedToDrive"], 0)
        self.assertEqual(rep1["copiedToLocal"], 0)
        self.assertEqual(sync_mod.load_pair_baseline("PAIR-DL-12")["files"]["notes.txt"], base_before)

        # Run 2 while still failing -> must NOT push local v1 over Drive v2!
        rep2 = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-12")
        self.assertTrue(rep2["ok"])
        self.assertEqual(rep2["deferred"], ["notes.txt"])
        self.assertEqual(rep2["copiedToDrive"], 0)
        self.assertEqual((self.drive_dir / "notes.txt").read_text(encoding="utf-8"), "v2 remote cloud update")

        # Run 3: materialization succeeds -> copied down to local!
        def succeed_materialize(full_p: str, timeout: float) -> bool:
            dataless_set.discard(os.path.abspath(full_p))
            return True

        sync_mod.MATERIALIZE_HANDLER = succeed_materialize
        rep3 = sync_mod.sync_single_pair(str(self.local_dir), str(self.drive_dir), pair_id="PAIR-DL-12")
        self.assertTrue(rep3["ok"])
        self.assertEqual(rep3["deferred"], [])
        self.assertEqual(rep3["copiedToLocal"], 1)
        self.assertEqual(rep3["copiedToDrive"], 0)
        self.assertEqual((self.local_dir / "notes.txt").read_text(encoding="utf-8"), "v2 remote cloud update")

    # ------------------------------------------------------------
    # 13. OAuth, sync_pairs, state, command, and result files enforce 0600 permissions
    # ------------------------------------------------------------
    def test_13_secret_and_state_files_enforced_0600_permissions(self) -> None:
        import stat as stat_mod

        oauth_path = self.cfg_dir / "gdrive_oauth.json"
        # Simulate a legacy 0644 oauth file
        oauth_path.write_text(json.dumps({"client_id": "test-client", "personal": {"storedInKeychain": True}}), encoding="utf-8")
        os.chmod(oauth_path, 0o644)
        self.assertEqual(stat_mod.S_IMODE(oauth_path.stat().st_mode), 0o644)

        # enforce_secret_file_permissions tightens it to 0600
        sync_mod.enforce_secret_file_permissions()
        self.assertEqual(stat_mod.S_IMODE(oauth_path.stat().st_mode), 0o600)

        # write_json_atomic with mode=0o600 writes 0600 directly
        sync_mod.write_json_atomic(oauth_path, {"client_id": "test-client-2"}, indent=2, mode=0o600)
        self.assertEqual(stat_mod.S_IMODE(oauth_path.stat().st_mode), 0o600)

        # Syncing a pair and submitting a command produces 0600 on sync_pairs.json, state/*.json, commands/*.json, results/*.json
        self._write_file(self.local_dir, "perm.txt", "secret check", mtime=1700011000.0)
        cmd_id = sync_mod.submit_command_file(
            op="add",
            pair_id="PAIR-PERM-13",
            payload={
                "localPath": str(self.local_dir),
                "driveTargetPath": str(self.drive_dir),
                "syncMode": "two_way_mirror",
                "syncImmediately": True,
            },
            command_id="CMD-PERM-13",
        )
        cmd_files = list((self.cfg_dir / "commands").glob("*.json"))
        self.assertEqual(len(cmd_files), 1)
        self.assertEqual(stat_mod.S_IMODE(cmd_files[0].stat().st_mode), 0o600)

        sync_mod.process_pending_commands()

        pairs_file = self.cfg_dir / "sync_pairs.json"
        state_file = self.cfg_dir / "state" / "PAIR-PERM-13.json"
        res_file = self.cfg_dir / "results" / f"{cmd_id}.json"

        self.assertEqual(stat_mod.S_IMODE(pairs_file.stat().st_mode), 0o600)
        self.assertEqual(stat_mod.S_IMODE(state_file.stat().st_mode), 0o600)
        self.assertEqual(stat_mod.S_IMODE(res_file.stat().st_mode), 0o600)
        # Also verify SHA-1 is persisted in baseline for small files (<= 64 MB)
        st_data = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertIn("sha1", st_data["files"]["perm.txt"])

    # ------------------------------------------------------------
    # 14. Public Google Drive HTML/IVD/Embedded/Confirm parsing (Vietnamese UTF-8 safe)
    # ------------------------------------------------------------
    def test_14_public_drive_ivd_and_embedded_parsing(self) -> None:
        # Simulate Google Drive window['_DRIVE_ivd'] with \x22 escapes and raw Vietnamese UTF-8
        ivd_payload = [
            [
                [
                    "SUBFOLDER_ID_1234567",
                    ["ROOT_ID_1234567890"],
                    "Bản sắc nghề nghiệp - Hường ",
                    "application/vnd.google-apps.folder",
                    None, None, None, None, None,
                    1796007843004,
                ],
                [
                    "FILE_ID_123456789012",
                    ["ROOT_ID_1234567890"],
                    "Biên bản đề tài.pdf",
                    "application/pdf",
                    None, None, None, None, None,
                    1796008029905,
                    None, None, None,
                    226562,
                ],
            ],
            "NEXT_PAGE_TOKEN_XYZ",
        ]
        js_encoded = json.dumps(ivd_payload, ensure_ascii=False).replace('"', r"\x22").replace("/", r"\/")
        html_doc = f"<html><head><title>Đề tài cơ sở 2026 - Google Drive</title></head><body><script>window['_DRIVE_ivd'] = '{js_encoded}';</script></body></html>"

        items, next_tok = sync_mod._parse_drive_ivd_items(html_doc)
        self.assertIsNotNone(items)
        self.assertEqual(len(items), 2)
        self.assertEqual(next_tok, "NEXT_PAGE_TOKEN_XYZ")
        self.assertEqual(items[0]["name"], "Bản sắc nghề nghiệp - Hường ")
        self.assertEqual(items[0]["mimeType"], "application/vnd.google-apps.folder")
        self.assertEqual(items[1]["name"], "Biên bản đề tài.pdf")
        self.assertEqual(items[1]["size"], 226562)
        self.assertAlmostEqual(items[1]["modifiedEpoch"], 1796008029.905, places=2)

        # Embedded folder view parsing (folder, doc, binary file + resourcekey)
        emb_html = (
            '<div class="flip-entries">'
            '<div class="flip-entry" id="entry-EXTRA_DOC_123456789"><div class="flip-entry-info">'
            '<a href="https://docs.google.com/document/d/EXTRA_DOC_123456789/edit?resourcekey=0-abcXYZ">'
            '<div class="flip-entry-title">Thuyết minh &amp; Kế hoạch</div></a></div></div>'
            '</div>'
        )
        emb_items = sync_mod._parse_embedded_folder_view_items(emb_html)
        self.assertEqual(len(emb_items), 1)
        self.assertEqual(emb_items[0]["id"], "EXTRA_DOC_123456789")
        self.assertEqual(emb_items[0]["name"], "Thuyết minh & Kế hoạch")
        self.assertEqual(emb_items[0]["mimeType"], "application/vnd.google-apps.document")
        self.assertEqual(emb_items[0]["resourceKey"], "0-abcXYZ")

        # Virus-scan confirmation form URL extraction for large files
        warn_html = (
            '<form id="download-form" action="https://drive.usercontent.google.com/download" method="get">'
            '<input type="hidden" name="id" value="BIG_FILE_123456789">'
            '<input type="hidden" name="export" value="download">'
            '<input type="hidden" name="confirm" value="t">'
            '<input type="hidden" name="uuid" value="u-999">'
            '</form>'
        )
        confirm_url = sync_mod._extract_download_confirm_url(
            warn_html, "https://drive.usercontent.google.com/download?id=BIG_FILE_123456789"
        )
        self.assertIsNotNone(confirm_url)
        self.assertIn("uuid=u-999", confirm_url)
        self.assertIn("confirm=t", confirm_url)

    # ------------------------------------------------------------
    # 15. Public shared folder inspect + recursive sync works with ZERO OAuth tokens
    # ------------------------------------------------------------
    def test_15_public_shared_folder_inspect_and_sync_without_oauth(self) -> None:
        from unittest import mock

        root_id = "1__7O4cT_BvGbPcr8VdrLjEylv-WiPgp2"
        sub_id = "1YJqKifP4DZwoopqQrPEzalg5-hnByAAx"
        pdf_id = "1grugf_idbf-HImi-az3idZj9WT6OLA3Y"
        gdoc_id = "1docIDExample1234567890abcdef"

        def make_folder_html(title: str, raw_items: list) -> str:
            js_str = json.dumps([raw_items, None], ensure_ascii=False).replace('"', r"\x22")
            return f"<html><head><title>{title} - Google Drive</title></head><body><script>window['_DRIVE_ivd'] = '{js_str}';</script></body></html>"

        root_html = make_folder_html(
            "Đề tài cơ sở 2026 - BM LLCT",
            [[sub_id, [root_id], "Bản sắc nghề nghiệp - Hường ", "application/vnd.google-apps.folder", None, None, None, None, None, 1796007843004]],
        )
        sub_html = make_folder_html(
            "Bản sắc nghề nghiệp - Hường",
            [
                [pdf_id, [sub_id], "BienBan.pdf", "application/pdf", None, None, None, None, None, 1796008029000, None, None, None, 12],
                [gdoc_id, [sub_id], "DeCuong", "application/vnd.google-apps.document", None, None, None, None, None, 1796008030000],
            ],
        )

        def fake_public_get(url: str, timeout: float = 20.0):
            if root_id in url:
                return 200, url, root_html
            if sub_id in url:
                return 200, url, sub_html
            raise AssertionError(f"Unexpected URL: {url}")

        dl_calls = []

        def fake_public_dl(item_id: str, dst_file: str, mtime: float, mime_type: str = "", item_rk=None) -> bool:
            dl_calls.append((item_id, os.path.basename(dst_file), mime_type))
            os.makedirs(os.path.dirname(dst_file), exist_ok=True)
            data = b"%PDF-1.7-abc" if item_id == pdf_id else b"PK-fake-docx"
            with open(dst_file, "wb") as f:
                f.write(data)
            os.utime(dst_file, (mtime, mtime))
            return True

        target_local = self.root / "public_dl_target"
        with mock.patch.object(sync_mod, "get_valid_oauth_token", return_value=None), \
             mock.patch.object(sync_mod, "_public_web_get", side_effect=fake_public_get), \
             mock.patch.object(sync_mod, "_download_public_stream", side_effect=fake_public_dl), \
             mock.patch.object(sync_mod, "set_finder_badge", return_value=None):

            info = sync_mod.inspect_remote_shared_folder(f"https://drive.google.com/drive/folders/{root_id}")
            self.assertTrue(info["ok"])
            self.assertFalse(info["isBroken"])
            self.assertEqual(info["accessMode"], "public_web")
            self.assertEqual(info["folderName"], "Đề tài cơ sở 2026 - BM LLCT")

            rep1 = sync_mod.sync_remote_shared_folder(
                f"https://drive.google.com/drive/folders/{root_id}",
                str(target_local),
                str(target_local),
                force_full=True,
            )
            self.assertTrue(rep1["ok"])
            self.assertFalse(rep1["isBrokenLink"])
            self.assertEqual(rep1["copiedToLocal"], 2)
            self.assertEqual(rep1["totalFiles"], 2)
            self.assertTrue((target_local / "Bản sắc nghề nghiệp - Hường" / "BienBan.pdf").exists())
            self.assertTrue((target_local / "Bản sắc nghề nghiệp - Hường" / "DeCuong.docx").exists())

            # Re-sync should be idempotent (0 new downloads)
            dl_calls.clear()
            rep2 = sync_mod.sync_remote_shared_folder(
                f"https://drive.google.com/drive/folders/{root_id}",
                str(target_local),
                str(target_local),
                force_full=True,
            )
            self.assertTrue(rep2["ok"])
            self.assertEqual(rep2["copiedToLocal"], 0)
            self.assertEqual(len(dl_calls), 0)

    # ------------------------------------------------------------
    # 16. Locked / login-redirected public link sets isBroken=True & preserves downloaded files
    # ------------------------------------------------------------
    def test_16_locked_public_link_detected_as_broken_and_preserves_files(self) -> None:
        from unittest import mock

        locked_id = "1LockedFolderID1234567890abcd"
        target_local = self.root / "locked_target"
        self._write_file(target_local, "already_saved.pdf", "keep me safe", mtime=1700012000.0)

        def fake_login_redirect(url: str, timeout: float = 20.0):
            return 200, "https://accounts.google.com/ServiceLogin?continue=" + url, "<html><title>Google Drive: Sign-in</title></html>"

        with mock.patch.object(sync_mod, "get_valid_oauth_token", return_value=None), \
             mock.patch.object(sync_mod, "_public_web_get", side_effect=fake_login_redirect), \
             mock.patch.object(sync_mod, "set_finder_badge", return_value=None):

            info = sync_mod.inspect_remote_shared_folder(f"https://drive.google.com/drive/folders/{locked_id}")
            self.assertFalse(info["ok"])
            self.assertTrue(info["isBroken"])

            rep = sync_mod.sync_remote_shared_folder(
                f"https://drive.google.com/drive/folders/{locked_id}",
                str(target_local),
                str(target_local),
                force_full=True,
            )
            self.assertFalse(rep["ok"])
            self.assertTrue(rep["isBrokenLink"])
            self.assertEqual(rep["status"], "broken_link")
            self.assertEqual(rep["totalFiles"], 1)
            self.assertEqual((target_local / "already_saved.pdf").read_text(encoding="utf-8"), "keep me safe")

    # ------------------------------------------------------------
    # 17. write_json_atomic survives immediate unlink after os.replace (IPC race)
    # ------------------------------------------------------------
    def test_17_write_json_atomic_survives_concurrent_unlink(self) -> None:
        from unittest import mock

        target = self.cfg_dir / "results" / "RACE-TEST.json"
        orig_replace = os.replace

        def replace_then_unlink(src, dst):
            orig_replace(src, dst)
            os.unlink(dst)

        with mock.patch("os.replace", side_effect=replace_then_unlink):
            sync_mod.write_json_atomic(target, {"ok": True}, indent=None, mode=0o600)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
