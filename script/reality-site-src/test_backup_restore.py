#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""备份恢复回归：仅临时目录和模拟业务处理器，不联网、修改系统或执行回退脚本。"""
from contextlib import contextmanager
import copy
import datetime
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("reality_backup_test_module", Path(__file__).with_name("backup-restore.py"))
b = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = b
spec.loader.exec_module(b)


class StoreFixture:
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "backup-history"
        self.protected = set()
        self.store = b.BackupStore(self.root, protector=lambda: self.protected,
            expected_uid=os.getuid() if hasattr(os, "getuid") else 0,
            clock=lambda: datetime.datetime(2026, 12, 7, tzinfo=datetime.timezone.utc))

    def pending(self, value=1, feature="dns", **kwargs):
        return self.store.create(feature, {"servers": [str(value)]}, summary="DNS 修改前", **kwargs)

    def complete(self, value=1, feature="dns", **kwargs):
        return self.store.finish(self.pending(value, feature, **kwargs), result={"verified": True})["record"]


class StoreTests(StoreFixture, unittest.TestCase):
    def test_catalogue_matches_flat_24_item_menu_and_both_ipv6_features_are_mutable(self):
        expected = {
            "site": ("1",), "acme": ("2",), "nginx": ("3",),
            "sui-cn-route": ("4", "5"), "sui-youtube": ("6", "7"),
            "sui-panel": ("8", "9"), "sui-monthly": ("10",),
            "dns": ("11", "12"), "github-ipv6": ("13", "14"),
            "network-tune": ("15",), "kernel-check": ("16",),
            "kernel-upgrade": ("17",), "kernel-cleanup": ("18",),
            "hostname": ("19",), "timezone-shanghai": ("20",),
            "ipv6-address": ("21",), "ports": ("22",), "status": ("23",),
        }
        # 恢复入口是主菜单24，不把自己再次作为可恢复功能列入；旧原生
        # 材料保留独立只读入口。开启/关闭仍共享一个功能和五份额度。
        catalogue = {feature.key: feature for feature in b.FEATURES}
        self.assertEqual({key: feature.menus for key, feature in catalogue.items() if key != "legacy"}, expected)
        self.assertEqual({menu for menus in expected.values() for menu in menus},
                         {str(number) for number in range(1, 24)})
        self.assertEqual(len(catalogue), len(b.FEATURES))
        self.assertTrue(catalogue["github-ipv6"].mutable)
        self.assertTrue(catalogue["ipv6-address"].mutable)
        self.assertEqual({feature.key for feature in b.FEATURES if not feature.mutable},
                         {"kernel-check", "ports", "status", "legacy"})

    def test_read_only_listing_creates_nothing(self):
        self.assertEqual(self.store.list("dns"), [])
        self.assertFalse(self.root.exists())

    def test_record_has_exact_payload_private_schema_and_original_result(self):
        pending = self.pending()
        record = self.store.finish(pending, result={"verified": True, "secret": "no-display"})["record"]
        self.assertEqual(record.payload, {"servers": ["1"]})
        self.assertEqual(record.manifest["owner"], b.OWNER)
        self.assertEqual(record.manifest["schema"], b.SCHEMA)
        self.assertEqual(record.manifest["result"], {"verified": True, "secret": "[已隐藏]"})
        self.assertEqual(self.store.read(record.ref).version, record.version)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(record.directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((record.directory / "snapshot.json").stat().st_mode), 0o600)

    def test_rotation_only_on_finalization_keeps_five_per_feature(self):
        rows = [self.complete(value) for value in range(7)]
        self.assertEqual([self.store.read(row.ref).payload["servers"] for row in self.store.list("dns")],
                         [["6"], ["5"], ["4"], ["3"], ["2"]])
        self.assertFalse(rows[0].directory.exists())
        host = self.complete(8, "hostname")
        self.assertTrue(host.directory.exists())
        pending = self.pending(9)
        self.assertEqual(len(self.store.list("dns")), 6)
        self.assertEqual(self.store.list("dns")[0].ref, pending.ref)

    def test_active_external_reference_survives_outside_five_ordinary(self):
        first = self.complete(0)
        self.protected.add(first.ref)
        for value in range(1, 8):
            self.complete(value)
        self.assertTrue(first.directory.exists())
        self.assertEqual(len(self.store.list("dns")), 6)

    def test_pending_restore_pins_source_even_when_other_operations_complete(self):
        source = self.complete(0)
        pending = self.pending(1, source_backup=source.ref)
        for value in range(2, 9):
            self.complete(value)
        self.assertTrue(source.directory.exists())
        self.assertTrue(pending.directory.exists())
        self.assertEqual(len(self.store.list("dns")), 7)
        completed = self.store.finish(pending, status="recovery_pending")
        self.assertEqual(completed["record"].manifest["status"], "recovery_pending")
        self.store.prune("dns")
        self.assertTrue(source.directory.exists())

    def test_old_foreign_directory_is_never_adopted_or_removed(self):
        legacy = self.root.parent / "backups" / "20200101-old"
        legacy.mkdir(parents=True)
        (legacy / "rollback.sh").write_text("do-not-run")
        for value in range(8):
            self.complete(value)
        self.assertEqual((legacy / "rollback.sh").read_text(), "do-not-run")
        foreign = self.root / "dns" / "manual-folder"
        foreign.mkdir()
        (foreign / "note").write_text("retain")
        self.store.prune("dns")
        self.assertTrue(foreign.is_dir())

    def test_unknown_extra_member_pauses_rotation_after_success_without_false_failure(self):
        first = self.complete(0)
        (first.directory / "manual-note").write_text("retain")
        for value in range(1, 5):
            self.complete(value)
        result = self.store.finish(self.pending(5), result={"verified": True})
        self.assertEqual(result["record"].manifest["status"], "complete")
        self.assertIn("未知成员", result["rotation_error"])
        self.assertEqual(len(self.store.list("dns")), 6)
        self.assertTrue(first.directory.exists())

    def test_protection_read_failure_does_not_roll_back_successful_operation(self):
        self.complete(0)
        self.store.protector = lambda: None
        result = self.store.finish(self.pending(1), result={"verified": True})
        self.assertEqual(result["record"].manifest["status"], "complete")
        self.assertIsNotNone(result["rotation_error"])

    def test_native_reference_reader_exception_is_rotation_deferred(self):
        def failed_reader():
            raise RuntimeError("原生回执读取未完成")
        self.store.protector = failed_reader
        result = self.store.finish(self.pending(1), result={"verified": True})
        self.assertEqual(result["record"].manifest["status"], "complete")
        self.assertIn("未完成", result["rotation_error"])

    def test_iterator_feature_catalogue_is_preserved(self):
        store = b.BackupStore(self.root, features=iter(b.FEATURES), expected_uid=self.store.expected_uid)
        self.assertEqual(set(store.features), {feature.key for feature in b.FEATURES})

    def test_naive_clock_rejected_before_snapshot_directory_creation(self):
        self.store.clock = lambda: datetime.datetime(2026, 12, 7)
        with self.assertRaises(b.BackupError):
            self.pending()
        self.assertEqual(self.store.list("dns"), [])

    def test_snapshot_hash_corruption_refuses_read(self):
        record = self.complete()
        (record.directory / "snapshot.json").write_bytes(b"{}\n")
        with self.assertRaises(b.BackupError):
            self.store.read(record.ref)

    def test_manifest_owner_or_feature_corruption_refuses_read(self):
        record = self.complete()
        path = record.directory / "manifest.json"
        for key, value in (("owner", "other"), ("feature", "hostname"), ("status", "made-up")):
            changed = copy.deepcopy(record.manifest)
            changed[key] = value
            self.store._atomic_json(path, changed)
            with self.assertRaises(b.BackupError):
                self.store.read(record.ref)

    def test_terminal_record_cannot_be_overwritten(self):
        record = self.complete()
        with self.assertRaises(b.BackupError):
            self.store.finish(record, status="pending")

    def test_updated_pending_record_cannot_be_finalized_using_old_view(self):
        record = self.pending()
        self.store.finish(record, status="recovery_pending")
        with self.assertRaises(b.BackupError):
            self.store.finish(record)

    def test_path_traversal_and_missing_values_are_rejected(self):
        for ref in (b.RecordRef("../../etc", "a"), b.RecordRef("dns", "../../etc"),
                    b.RecordRef(None, None), "not-ref"):
            with self.subTest(ref=ref), self.assertRaises(b.BackupError):
                self.store.read(ref)

    def test_read_only_and_unknown_features_cannot_create_backups(self):
        for feature in ("status", "ports", "kernel-check", "legacy", "unknown", "../etc"):
            with self.subTest(feature=feature), self.assertRaises(b.BackupError):
                self.store.create(feature, {}, summary="no")
        self.assertFalse(self.root.exists())

    def test_hard_link_snapshot_refused(self):
        record = self.complete()
        destination = self.root.parent / "hardlink"
        try:
            os.link(record.directory / "snapshot.json", destination)
        except OSError:
            self.skipTest("本机不支持测试硬链接")
        with self.assertRaises(b.BackupError):
            self.store.read(record.ref)

    def test_symlink_source_refused(self):
        record = self.complete()
        path = record.directory / "snapshot.json"
        original = self.root.parent / "outside.json"
        original.write_bytes(path.read_bytes())
        path.unlink()
        try:
            path.symlink_to(original)
        except OSError:
            self.skipTest("本机不支持测试符号链接")
        with self.assertRaises(b.BackupError):
            self.store.read(record.ref)
        self.assertTrue(original.is_file())

    @unittest.skipIf(os.name == "nt", "Windows 权限位不代表 Linux 0600")
    def test_public_file_is_not_silently_chmod_and_adopted(self):
        record = self.complete()
        path = record.directory / "snapshot.json"
        path.chmod(0o644)
        with self.assertRaises(b.BackupError):
            self.store.read(record.ref)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)

    def test_result_redaction_and_non_finite_values(self):
        result = b.result_value({"changes": {"api-token": "s", "session_id": "s", "stdout": "s"},
                                 "verified": True, "paths": ["/etc/resolv.conf"]})
        self.assertEqual(set(result["changes"].values()), {"[已隐藏]"})
        self.assertEqual(result["paths"], ["/etc/resolv.conf"])
        with self.assertRaises(ValueError):
            self.store.create("dns", {"bad": float("nan")}, summary="bad")

    def test_document_references_nested_paths_and_explicit_ids(self):
        record = self.complete()
        document = {"current": {"backup": str(record.directory / "manifest.json")},
                    "pending": [{"feature": record.ref.feature, "identifier": record.ref.identifier}],
                    "legacy": str(self.root.parent / "backups" / "old"),
                    "unknown": {"feature": None, "identifier": None}}
        self.assertEqual(b.refs_in_documents(document, self.root), {record.ref})


class NativeArtifactTests(StoreFixture, unittest.TestCase):
    """新原生材料和历史索引同额度轮换；旧材料、当前引用、未知结果保留。"""

    def setUp(self):
        super().setUp()
        self.native_sequence = 0

    def empty_native(self):
        self.store.native_root.mkdir(exist_ok=True, mode=0o700)
        self.store.native_root.chmod(0o700)
        self.native_sequence += 1
        folder = self.store.native_root / ("new-native-" + str(self.native_sequence))
        folder.mkdir(mode=0o700)
        folder.chmod(0o700)
        return folder

    def native(self, record, value=b"private native rollback"):
        folder = self.empty_native()
        updated = self.store.claim_artifact(record, folder)
        path = folder / "original.backup"
        path.write_bytes(value)
        path.chmod(0o600)
        return updated, folder

    def complete_native(self, value, feature="dns"):
        record, folder = self.native(self.pending(value, feature))
        final = self.store.finish(record, result={"verified": True})
        self.assertIsNone(final["rotation_error"])
        return final["record"], folder

    def test_claim_returns_latest_view_and_finish_seals_member_identity(self):
        original = self.pending()
        updated, folder = self.native(original)
        self.assertNotEqual(original.version, updated.version)
        self.assertEqual(updated.manifest["native_artifacts"][0]["state"], "claimed")
        with self.assertRaises(b.BackupError):
            self.store.finish(original)
        final = self.store.finish(updated)["record"]
        artifact = final.manifest["native_artifacts"][0]
        self.assertEqual(artifact["state"], "sealed")
        self.assertEqual(artifact["inventory"], self.store._native_inventory(artifact, final.ref))
        marker = json.loads((folder / b.NATIVE_MARKER).read_text("utf-8"))
        self.assertEqual(marker["feature"], "dns")
        self.assertEqual(marker["identifier"], original.ref.identifier)

    def test_same_descriptor_changed_during_hash_is_not_hidden_by_windows_cross_stat_exception(self):
        pending, _ = self.native(self.pending())
        artifact = pending.manifest["native_artifacts"][0]
        native_fstat = os.fstat
        calls = 0

        def changed_final_descriptor(descriptor):
            nonlocal calls
            info = native_fstat(descriptor)
            calls += 1
            # 第一次是归属标记只读打开；随后 native inventory 对该文件
            # fd-open/fd-finish 两次读回。在 finish fd 视图单独注入变化，
            # 原路径视图保持不动，确保不是靠最终路径核验才发现。
            if calls == 3:
                names = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_mtime_ns",
                         "st_ctime_ns", "st_nlink", "st_size")
                values = {name: getattr(info, name) for name in names}
                values["st_ctime_ns"] += 1
                return SimpleNamespace(**values)
            return info

        with mock.patch.object(b.os, "fstat", side_effect=changed_final_descriptor):
            with self.assertRaisesRegex(b.BackupError, "读取期间"):
                self.store._native_inventory(artifact, pending.ref)

    def test_native_and_history_share_latest_five_operation_quota(self):
        rows = [self.complete_native(value) for value in range(8)]
        for index, (record, folder) in enumerate(rows):
            self.assertEqual(record.directory.exists(), index >= 3)
            self.assertEqual(folder.exists(), index >= 3)
        self.assertEqual(len(self.store.list("dns")), 5)

    def test_multiple_native_subfolders_share_one_operation_quota(self):
        record = self.pending()
        record, first = self.native(record)
        record, second = self.native(record)
        final = self.store.finish(record)["record"]
        self.assertEqual(len(final.manifest["native_artifacts"]), 2)
        for value in range(5):
            self.complete_native(value + 1)
        self.assertFalse(final.directory.exists())
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        self.assertEqual(len(self.store.list("dns")), 5)

    def test_legacy_nonempty_folder_is_not_marked_adopted_or_deleted(self):
        legacy = self.empty_native()
        legacy.joinpath("rollback.sh").write_text("never execute or delete", encoding="utf-8")
        pending = self.pending()
        with self.assertRaises(b.BackupError):
            self.store.claim_artifact(pending, legacy)
        self.assertFalse(legacy.joinpath(b.NATIVE_MARKER).exists())
        self.store.finish(pending)
        for value in range(8):
            self.complete_native(value)
        self.assertEqual(legacy.joinpath("rollback.sh").read_text("utf-8"), "never execute or delete")

    def test_claim_cannot_leave_root_or_accept_nested_directory(self):
        pending = self.pending()
        base = self.empty_native()
        nested = base / "nested"
        nested.mkdir(mode=0o700)
        outside = self.root.parent / "outside"
        outside.mkdir(mode=0o700)
        for path in (nested, outside, self.store.native_root / ".." / "outside"):
            with self.subTest(path=path), self.assertRaises(b.BackupError):
                self.store.claim_artifact(pending, path)
        self.assertFalse(nested.joinpath(b.NATIVE_MARKER).exists())
        self.assertFalse(outside.joinpath(b.NATIVE_MARKER).exists())

    def test_claim_refuses_completed_record_and_duplicate_folder(self):
        record, folder = self.native(self.pending())
        with self.assertRaises(b.BackupError):
            self.store.claim_artifact(record, folder)
        final = self.store.finish(record)["record"]
        empty = self.empty_native()
        with self.assertRaises(b.BackupError):
            self.store.claim_artifact(final, empty)
        self.assertFalse(empty.joinpath(b.NATIVE_MARKER).exists())

    def test_final_success_with_unsealable_native_is_kept_and_not_retried(self):
        pending, folder = self.native(self.pending())
        hard_link = self.root.parent / "native-hardlink"
        try:
            os.link(folder / "original.backup", hard_link)
        except OSError:
            self.skipTest("本机不支持测试硬链接")
        outcome = self.store.finish(pending, result={"verified": True})
        self.assertEqual(outcome["record"].manifest["status"], "complete")
        self.assertIsNotNone(outcome["rotation_error"])
        self.assertEqual(outcome["record"].manifest["native_artifacts"][0]["state"], "claimed")
        for value in range(8):
            self.complete(value)
        self.assertTrue(folder.exists())
        self.assertTrue(outcome["record"].directory.exists())

    def test_aggregate_inventory_size_does_not_turn_success_into_false_failure(self):
        pending, folder = self.native(self.pending())
        for index in range(16):
            path = folder / ("additional-" + str(index) + ".json")
            path.write_bytes(b"{}\n")
            path.chmod(0o600)
        with mock.patch.object(b, "MAX_MANIFEST", 2048):
            outcome = self.store.finish(pending, result={"verified": True})
        self.assertEqual(outcome["record"].manifest["status"], "complete")
        self.assertIsNotNone(outcome["rotation_error"])
        self.assertEqual(outcome["record"].manifest["native_artifacts"][0]["state"], "claimed")
        self.assertIsNone(outcome["record"].manifest["native_artifacts"][0]["inventory"])
        self.assertTrue(folder.joinpath("additional-15.json").exists())

    def test_native_reference_protects_record_and_material_outside_five(self):
        record, folder = self.complete_native(0)
        self.store.protector = lambda: self.store.references_in_documents({
            "current_receipt": {"native_backup": str(folder / "original.backup")}})
        for value in range(1, 8):
            self.complete_native(value)
        self.assertTrue(record.directory.exists())
        self.assertTrue(folder.exists())
        self.assertEqual(len(self.store.list("dns")), 6)

    def test_native_owner_corruption_in_current_reference_pauses_rotation(self):
        record, folder = self.complete_native(0)
        marker_path = folder / b.NATIVE_MARKER
        marker = json.loads(marker_path.read_text("utf-8"))
        marker["owner"] = "foreign"
        self.store._atomic_json(marker_path, marker)
        self.store.protector = lambda: self.store.references_in_documents({"backup": str(folder)})
        result = self.store.finish(self.pending(1), result={"verified": True})
        self.assertEqual(result["record"].manifest["status"], "complete")
        self.assertIsNotNone(result["rotation_error"])
        self.assertTrue(record.directory.exists())
        self.assertTrue(folder.exists())

    def test_legacy_native_reference_does_not_adopt_it(self):
        legacy = self.empty_native()
        legacy.joinpath("original.backup").write_bytes(b"legacy")
        self.assertEqual(self.store.references_in_documents({"backup": str(legacy)}), set())
        self.assertFalse(legacy.joinpath(b.NATIVE_MARKER).exists())

    def test_all_victims_checked_before_deleting_any_native_or_history(self):
        self.store.keep = 2
        first, first_folder = self.complete_native(0)
        second, second_folder = self.complete_native(1)
        self.protected.update((first.ref, second.ref))
        self.complete_native(2)
        self.protected.clear()
        first_folder.joinpath("manual-note").write_text("retain", encoding="utf-8")
        pending, _ = self.native(self.pending(3))
        outcome = self.store.finish(pending, result={"verified": True})
        self.assertIsNotNone(outcome["rotation_error"])
        self.assertTrue(first.directory.exists())
        self.assertTrue(first_folder.exists())
        self.assertTrue(second.directory.exists())
        self.assertTrue(second_folder.exists())

    def test_nested_owned_regular_materials_are_sealed_and_rotated(self):
        record, folder = self.native(self.pending())
        subdir = folder / "details"
        subdir.mkdir(mode=0o700)
        subdir.chmod(0o700)
        subdir.joinpath("small.json").write_bytes(b"{}\n")
        subdir.joinpath("small.json").chmod(0o600)
        self.store.finish(record)
        for value in range(5):
            self.complete_native(value + 1)
        self.assertFalse(folder.exists())

    def test_native_operation_context_isolated_and_updates_latest_view(self):
        first = self.pending(1)
        second = self.pending(2, "hostname")
        with self.store.native_operation(first) as outer:
            first_folder = self.empty_native()
            b.claim_current_artifact(first_folder)
            with self.store.native_operation(second) as inner:
                second_folder = self.empty_native()
                b.claim_current_artifact(second_folder)
            third_folder = self.empty_native()
            b.claim_current_artifact(third_folder)
        self.assertEqual(len(outer.record.manifest["native_artifacts"]), 2)
        self.assertEqual(len(inner.record.manifest["native_artifacts"]), 1)
        self.assertIsNone(b.claim_current_artifact(self.root.parent / "not-created"))
        self.assertFalse(self.root.parent.joinpath("not-created").exists())
        self.store.finish(outer.record)
        self.store.finish(inner.record)

    def test_native_root_cannot_overlap_history_root(self):
        for path in (self.root, self.root / "nested", self.root.parent):
            with self.subTest(path=path), self.assertRaises(b.BackupError):
                b.BackupStore(self.root, native_root=path)

    def test_legacy_listing_reads_no_old_body_or_new_snapshot_credentials(self):
        legacy = self.empty_native()
        legacy.joinpath("manifest.json").write_text("private-token-in-legacy-body", encoding="utf-8")
        self.complete_native(1)
        reader = self.store._read_bytes

        def metadata_only(path, maximum):
            self.assertNotEqual(path, legacy / "manifest.json")
            self.assertIn(path.name, (b.NATIVE_MARKER, "manifest.json"))
            return reader(path, maximum)

        with mock.patch.object(self.store, "_read_bytes", side_effect=metadata_only):
            rows = self.store.list_legacy()
        self.assertEqual([row["path"] for row in rows], [str(legacy)])
        self.assertNotIn("private-token-in-legacy-body", json.dumps(rows))
        self.assertTrue(legacy.joinpath("manifest.json").exists())

    def test_legacy_read_only_listing_does_not_create_history(self):
        legacy = self.empty_native()
        legacy.joinpath("rollback.sh").write_text("never execute", encoding="utf-8")
        self.assertEqual(self.store.list_legacy()[0]["path"], str(legacy))
        self.assertFalse(self.root.exists())
        self.assertFalse(legacy.joinpath(b.NATIVE_MARKER).exists())

    def test_marked_material_without_history_is_visible_as_read_only(self):
        pending, folder = self.native(self.pending())
        pending.directory.joinpath("manifest.json").unlink()
        rows = self.store.list_legacy()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"], str(folder))
        self.assertIn("未关联", rows[0]["reason"])
        self.assertTrue(folder.joinpath("original.backup").exists())

    def test_corrupted_native_marker_visible_without_displaying_body(self):
        _, folder = self.native(self.pending())
        self.store._atomic_json(folder / b.NATIVE_MARKER, {"private_token": "never-display"})
        rows = self.store.list_legacy()
        self.assertEqual(rows[0]["path"], str(folder))
        self.assertIn("标记异常", rows[0]["reason"])
        self.assertNotIn("never-display", json.dumps(rows))


class RestoreFixture(StoreFixture):
    def setUp(self):
        super().setUp()
        self.registry = b.FeatureRegistry()
        self.live = {"servers": ["normal"]}
        self.apply_calls = []
        self.verified = True
        self.lock_depth = 0

        @contextmanager
        def business_lock():
            self.lock_depth += 1
            try:
                yield
            finally:
                self.lock_depth -= 1

        def prepare(payload):
            return b.RestorePlan(copy.deepcopy(self.live), copy.deepcopy(payload),
                                 ("只恢复 DNS 服务器列表",), {"backend": "fixture"})

        def apply(plan):
            self.assertEqual(self.lock_depth, 1)
            self.apply_calls.append(plan)
            self.live = copy.deepcopy(plan.candidate)
            return {"changed": True}

        self.registry.register("dns", b.RestoreHandler(prepare, apply,
                               lambda plan, result: self.verified and self.live == plan.candidate, business_lock))
        self.coordinator = b.RestoreCoordinator(self.store, self.registry)


class RestoreTests(RestoreFixture, unittest.TestCase):

    def claim_restore_native(self):
        self.store.native_root.mkdir(mode=0o700, exist_ok=True)
        self.store.native_root.chmod(0o700)
        folder = self.store.native_root / "restore-native-material"
        folder.mkdir(mode=0o700)
        folder.chmod(0o700)
        b.claim_current_artifact(folder)
        folder.joinpath("original.backup").write_bytes(b"native restore proof")
        folder.joinpath("original.backup").chmod(0o600)
        return folder

    def test_restore_cancellation_creates_no_backup_or_business_mutation(self):
        record = self.complete("unlocked")
        prepared = self.coordinator.prepare(record.ref)
        count = len(self.store.list("dns"))
        for approved in (False, None, "n", "y", "APPLY", 1):
            self.assertEqual(self.coordinator.restore(prepared, approved=approved)["status"], "cancelled")
        self.assertEqual(len(self.store.list("dns")), count)
        self.assertFalse(self.apply_calls)

    def test_restore_creates_before_snapshot_then_verifies_and_rotates(self):
        record = self.complete("unlocked")
        outcome = self.coordinator.restore(self.coordinator.prepare(record.ref), approved=True)
        self.assertEqual(outcome["status"], "restored")
        self.assertEqual(self.live, {"servers": ["unlocked"]})
        before = self.store.read(outcome["backup"])
        self.assertEqual(before.payload, {"servers": ["normal"]})
        self.assertEqual(before.manifest["source_backup"],
                         {"feature": record.ref.feature, "identifier": record.ref.identifier})
        self.assertEqual(before.manifest["status"], "complete")
        self.assertEqual(len(self.apply_calls), 1)

    def test_restore_uses_same_native_scope_and_finishes_latest_record(self):
        original = self.registry.handlers["dns"]
        folders = []

        def apply(plan):
            folders.append(self.claim_restore_native())
            return original.apply(plan)

        self.registry.handlers["dns"] = b.RestoreHandler(original.prepare, apply, original.verify, original.lock)
        source = self.complete("unlocked")
        outcome = self.coordinator.restore(self.coordinator.prepare(source.ref), approved=True)
        recovered = self.store.read(outcome["backup"])
        self.assertEqual(recovered.manifest["native_artifacts"][0]["state"], "sealed")
        self.assertEqual(recovered.manifest["status"], "complete")
        self.assertTrue(folders[0].joinpath(b.NATIVE_MARKER).exists())
        self.assertIsNone(b.claim_current_artifact(self.root.parent / "absent"))
        self.assertEqual(len(self.apply_calls), 1)

    def test_unknown_apply_after_claim_retains_native_and_source_without_retry(self):
        original = self.registry.handlers["dns"]
        folders = []

        def apply(plan):
            self.assertEqual(self.lock_depth, 1)
            folders.append(self.claim_restore_native())
            raise TimeoutError("unknown native apply")

        self.registry.handlers["dns"] = b.RestoreHandler(original.prepare, apply, original.verify, original.lock)
        source = self.complete("unlocked")
        with self.assertRaises(TimeoutError):
            self.coordinator.restore(self.coordinator.prepare(source.ref), approved=True)
        latest = self.store.list("dns")[0]
        self.assertEqual(latest.manifest["status"], "recovery_pending")
        self.assertEqual(latest.manifest["native_artifacts"][0]["state"], "claimed")
        for value in range(8):
            self.complete(value)
        self.assertTrue(source.directory.exists())
        self.assertTrue(latest.directory.exists())
        self.assertTrue(folders[0].joinpath("original.backup").is_file())
        self.assertEqual(len(folders), 1)
        self.assertIsNone(b.claim_current_artifact(self.root.parent / "absent"))

    def test_noop_restore_creates_no_duplicate_record(self):
        record = self.complete("normal")
        outcome = self.coordinator.restore(self.coordinator.prepare(record.ref), approved=True)
        self.assertEqual(outcome["status"], "unchanged")
        self.assertEqual(len(self.store.list("dns")), 1)
        self.assertFalse(self.apply_calls)

    def test_live_change_during_confirmation_refuses_before_backup_and_apply(self):
        record = self.complete("unlocked")
        prepared = self.coordinator.prepare(record.ref)
        self.live = {"servers": ["external-change"]}
        with self.assertRaises(b.BackupError):
            self.coordinator.restore(prepared, approved=True)
        self.assertEqual(len(self.store.list("dns")), 1)
        self.assertFalse(self.apply_calls)

    def test_source_change_during_confirmation_refuses_apply(self):
        record = self.complete("unlocked")
        prepared = self.coordinator.prepare(record.ref)
        manifest = copy.deepcopy(record.manifest)
        manifest["summary"] = ["changed"]
        self.store._atomic_json(record.directory / "manifest.json", manifest)
        with self.assertRaises(b.BackupError):
            self.coordinator.restore(prepared, approved=True)
        self.assertFalse(self.apply_calls)

    def test_unconfirmed_restore_preserves_source_and_before_without_retry(self):
        source = self.complete("unlocked")
        self.verified = False
        with self.assertRaises(b.BackupError):
            self.coordinator.restore(self.coordinator.prepare(source.ref), approved=True)
        self.assertEqual(len(self.apply_calls), 1)
        rows = self.store.list("dns")
        self.assertEqual(rows[0].manifest["status"], "recovery_pending")
        for value in range(8):
            self.complete(value)
        self.assertTrue(source.directory.exists())
        self.assertTrue(rows[0].directory.exists())
        with self.assertRaises(b.BackupError):
            self.coordinator.prepare(rows[0].ref)

    def test_missing_handler_pending_and_audit_only_records_cannot_restore(self):
        cases = [self.complete(1, "kernel-upgrade", restorable=False),
                 self.complete(2, "hostname"), self.pending(3)]
        for record in cases:
            with self.subTest(ref=record.ref), self.assertRaises(b.BackupError):
                self.coordinator.prepare(record.ref)
        self.assertFalse(self.apply_calls)

    def test_handler_cannot_be_selected_by_payload_or_overwritten(self):
        record = self.store.finish(self.store.create("dns", {"command": "delete-system", "handler": "evil"},
                                   summary="no execution"))["record"]
        self.coordinator.restore(self.coordinator.prepare(record.ref), approved=True)
        self.assertEqual(self.live, {"command": "delete-system", "handler": "evil"})
        self.assertEqual(len(self.apply_calls), 1)  # 只复制 fixture 字典，未执行任何字符串。
        with self.assertRaises(b.BackupError):
            self.registry.register("dns", self.registry.handlers["dns"])


class MenuTests(RestoreFixture, unittest.TestCase):
    def menu(self, answers, confirmer=None):
        values = iter(answers)
        output = []
        menu = b.RestoreMenu(self.store, self.registry, ask=lambda prompt: next(values),
                             say=output.append, confirmer=confirmer)
        return menu, output

    def test_menu_lists_every_feature_and_does_not_create_read_only_backups(self):
        menu, output = self.menu(["0"])
        menu.run()
        joined = "\n".join(output)
        for feature in b.FEATURES:
            self.assertIn(feature.label, joined)
        self.assertFalse(self.root.exists())

    def test_restore_menu_nested_selection_y_and_zero_return(self):
        self.complete("unlocked")
        position = next(index for index, feature in enumerate(b.FEATURES, 1) if feature.key == "dns")
        menu, output = self.menu([str(position), "1", "y", "0", "0"])
        menu.run()
        self.assertEqual(self.live, {"servers": ["unlocked"]})
        self.assertEqual(len(self.apply_calls), 1)
        self.assertIn("恢复已核验", "\n".join(output))

    def test_confirmation_enter_and_keyword_cancel_no_new_backup(self):
        for answer in ("", "n", "N", "yes", "APPLY"):
            with self.subTest(answer=answer):
                if not self.store.list("dns"):
                    self.complete("unlocked")
                menu, output = self.menu(["1", answer, "0"])
                menu.feature_menu(self.registry.catalogue["dns"])
                self.assertIn("未创建新备份", "\n".join(output))
                self.assertEqual(len(self.store.list("dns")), 1)
                self.assertFalse(self.apply_calls)

    def test_blank_single_selection_does_not_choose_first_backup(self):
        self.complete("unlocked")
        menu, output = self.menu(["", "0"])
        menu.feature_menu(self.registry.catalogue["dns"])
        self.assertIn("请输入一个备份序号", "\n".join(output))
        self.assertFalse(self.apply_calls)

    def test_explicit_confirmer_must_return_boolean_true(self):
        self.complete("unlocked")
        menu, output = self.menu(["1", "0"], confirmer=lambda prompt: "n")
        menu.feature_menu(self.registry.catalogue["dns"])
        self.assertFalse(self.apply_calls)

    def test_legacy_menu_single_selection_only_explains_and_preserves_materials(self):
        self.store.native_root.mkdir(mode=0o700, exist_ok=True)
        self.store.native_root.chmod(0o700)
        folder = self.store.native_root / "older-unknown-operation"
        folder.mkdir(mode=0o700)
        folder.chmod(0o700)
        folder.joinpath("rollback.sh").write_text("do not run this old script", encoding="utf-8")
        menu, output = self.menu(["1", "0"])
        menu.feature_menu(self.registry.catalogue["legacy"])
        self.assertIn("不能证明功能", "\n".join(output))
        self.assertNotIn("do not run this old script", "\n".join(output))
        self.assertTrue(folder.joinpath("rollback.sh").exists())
        self.assertFalse(self.root.exists())
        self.assertFalse(self.apply_calls)


class FileSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.first = self.root / "first.conf"
        self.second = self.root / "second.conf"
        self.first.write_bytes(b"original\x00\r\n")
        self.files = {"first": self.first, "second": self.second}
        self.uid = os.getuid() if hasattr(os, "getuid") else 0

    def capture(self):
        return b.capture_files(self.files, expected_uid=self.uid)

    def test_roundtrip_retains_binary_bytes_modes_and_absence(self):
        original = self.capture()
        self.first.write_bytes(b"changed")
        self.second.write_bytes(b"added")
        current = self.capture()
        outcome = b.replace_files(original, self.files, expected=current, expected_uid=self.uid)
        self.assertTrue(outcome["files_verified"])
        self.assertEqual(self.first.read_bytes(), b"original\x00\r\n")
        self.assertFalse(self.second.exists())
        self.assertEqual(self.capture(), original)

    def test_unlisted_file_and_payload_paths_never_written(self):
        original = self.capture()
        foreign = self.root / "foreign.conf"
        foreign.write_bytes(b"retain")
        poisoned = copy.deepcopy(original)
        poisoned["files"][str(foreign)] = poisoned["files"]["first"]
        with self.assertRaises(b.BackupError):
            b.replace_files(poisoned, self.files, expected=original, expected_uid=self.uid)
        self.assertEqual(foreign.read_bytes(), b"retain")
        self.assertEqual(self.first.read_bytes(), b"original\x00\r\n")

    def test_cas_refuses_manual_change_after_confirmation(self):
        original = self.capture()
        self.first.write_bytes(b"external")
        with self.assertRaises(b.BackupError):
            b.replace_files(original, self.files, expected=original, expected_uid=self.uid)
        self.assertEqual(self.first.read_bytes(), b"external")

    def test_later_file_changed_during_batch_is_not_overwritten(self):
        original_first = self.first.read_bytes()
        self.second.write_bytes(b"original-second")
        self.first.write_bytes(b"target-first")
        self.second.write_bytes(b"target-second")
        candidate = self.capture()
        self.first.write_bytes(original_first)
        self.second.write_bytes(b"original-second")
        before = self.capture()
        native_replace = os.replace

        def replace_and_change_later(source, destination):
            outcome = native_replace(source, destination)
            if Path(destination) == self.first:
                self.second.write_bytes(b"manual-new-second")
            return outcome

        with mock.patch.object(b.os, "replace", side_effect=replace_and_change_later):
            with self.assertRaisesRegex(b.BackupError, "批次期间"):
                b.replace_files(candidate, self.files, expected=before, expected_uid=self.uid)
        self.assertEqual(self.first.read_bytes(), b"target-first")
        self.assertEqual(self.second.read_bytes(), b"manual-new-second")

    def test_later_file_changed_during_batch_is_not_deleted_as_absent(self):
        original_first = self.first.read_bytes()
        self.first.write_bytes(b"target-first")
        candidate = self.capture()  # second 缺省，恢复候选要求删除它。
        self.first.write_bytes(original_first)
        self.second.write_bytes(b"original-second")
        before = self.capture()
        native_replace = os.replace

        def replace_and_change_later(source, destination):
            outcome = native_replace(source, destination)
            if Path(destination) == self.first:
                self.second.write_bytes(b"manual-new-second")
            return outcome

        with mock.patch.object(b.os, "replace", side_effect=replace_and_change_later):
            with self.assertRaisesRegex(b.BackupError, "批次期间"):
                b.replace_files(candidate, self.files, expected=before, expected_uid=self.uid)
        self.assertEqual(self.first.read_bytes(), b"target-first")
        self.assertEqual(self.second.read_bytes(), b"manual-new-second")

    def test_bad_hash_encoding_owner_and_setuid_mode_are_rejected(self):
        original = self.capture()
        for key, value in (("sha256", "bad"), ("content_base64", "invalid!"),
                           ("uid", self.uid + 1), ("mode", 0o4755)):
            poisoned = copy.deepcopy(original)
            poisoned["files"]["first"][key] = value
            with self.subTest(key=key), self.assertRaises(b.BackupError):
                b.validate_files(poisoned, self.files, expected_uid=self.uid)

    def test_directory_and_hard_link_targets_are_not_replaced(self):
        self.second.mkdir()
        with self.assertRaises(b.BackupError):
            self.capture()
        self.second.rmdir()
        duplicate = self.root / "duplicate"
        try:
            os.link(self.first, duplicate)
        except OSError:
            self.skipTest("本机不支持测试硬链接")
        with self.assertRaises(b.BackupError):
            self.capture()
        self.assertEqual(duplicate.read_bytes(), b"original\x00\r\n")

    def test_symbolic_target_requires_explicit_runtime_whitelist(self):
        link = self.root / "timezone"
        try:
            link.symlink_to("known-zone")
        except OSError:
            self.skipTest("本机不支持测试符号链接")
        files = {"timezone": link}
        with self.assertRaises(b.BackupError):
            b.capture_files(files, expected_uid=self.uid)
        old = b.capture_files(files, symlink_targets={"timezone": ("known-zone", "new-zone")}, expected_uid=self.uid)
        candidate = copy.deepcopy(old)
        candidate["files"]["timezone"]["target"] = "new-zone"
        b.replace_files(candidate, files, expected=old, symlink_targets={"timezone": ("known-zone", "new-zone")},
                        expected_uid=self.uid)
        self.assertEqual(os.readlink(link), "new-zone")
        candidate["files"]["timezone"]["target"] = "../../unknown"
        with self.assertRaises(b.BackupError):
            b.validate_files(candidate, files, symlink_targets={"timezone": ("known-zone", "new-zone")},
                             expected_uid=self.uid)


if __name__ == "__main__":
    unittest.main()
