"""所有读写都局限于隔离的假 CODEX_HOME。"""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from console import skill_store
    from console.skill_editor import edit_skill
    from console.skill_store import SkillError, SkillStore
except ModuleNotFoundError:
    import skill_store
    from skill_editor import edit_skill
    from skill_store import SkillError, SkillStore


class SkillStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.local = self.home / 'skills'
        self.release = self.home / 'repo' / 'skills'
        self.store = SkillStore(self.home, self.release)
        self.entry = self.make_skill(self.local, 'alpha')
        self.make_skill(self.release, 'alpha')

    def make_skill(self, root, name):
        folder = root / name
        folder.mkdir(parents=True)
        path = folder / 'SKILL.md'
        path.write_text(f"---\nname: {name}\ndescription: 完整说明\n---\n# 示例\n正文", encoding='utf-8')
        return path

    def test_unquoted_on_and_off_names_can_be_read_and_edited(self):
        for name in ("on", "off"):
            with self.subTest(name=name):
                entry = self.make_skill(self.local, name)
                detail = self.store.detail(name)
                self.assertEqual(detail["issues"], [])
                edit_skill(self.store, name, detail["revision"], "新的正文")
                self.assertIn(f"name: {name}\n", entry.read_text())
                self.assertEqual(self.store.detail(name)["body"], "新的正文")

    def test_list_and_detail(self):
        self.make_skill(self.local, '.system')
        self.make_skill(self.local, 'beta')
        self.make_skill(self.release, 'uninstalled')
        self.assertEqual([(row['id'], row['source']) for row in self.store.list_skills()],
                         [('alpha', 'release'), ('beta', 'custom')])
        agents = self.entry.parent / 'agents'
        agents.mkdir()
        (agents / 'openai.yaml').write_text(
            'interface:\n  display_name: 正式名称\n  short_description: 简介\n  default_prompt: 请用 $alpha',
            encoding='utf-8',
        )
        row = self.store.list_skills()[0]
        self.assertEqual((row['title'], row['source'], row['summary']), ('正式名称', 'modified', '简介'))
        self.assertEqual(row['description'], '完整说明')
        detail = self.store.detail('alpha')
        self.assertEqual(row['revision'], detail['revision'])
        self.assertEqual(detail['description'], '完整说明')
        self.assertEqual(detail['body'], '# 示例\n正文')
        self.assertEqual(detail['prompt'], '请用 $alpha')
        self.assertEqual(detail['files'], ['SKILL.md', 'agents/openai.yaml'])

    def test_compare_direction_and_auto_backup(self):
        self.entry.write_text(self.entry.read_text().replace('正文', '本地修改'))
        script = self.entry.parent / 'script.sh'
        script.write_text('echo demo')
        script.chmod(0o700)
        (self.release / 'alpha' / 'new.md').write_text('新增')
        changes = self.store.compare('alpha')
        self.assertEqual({x['path']: x['status'] for x in changes['files']},
                         {'SKILL.md': 'changed', 'script.sh': 'removed', 'new.md': 'added'})
        self.assertIn('-本地修改', changes['files'][0]['diff'])
        self.assertIn('+正文', changes['files'][0]['diff'])
        result = self.store.restore('alpha', 'release', changes['revision'], changes['sourceRevision'])
        self.assertEqual(self.store.backups()[0]['kind'], 'auto')
        self.assertEqual(self.store.compare('alpha')['files'], [])
        self.assertFalse(script.exists())
        backup = result['backup']
        revert = self.store.compare('alpha', backup)
        self.store.restore('alpha', backup, revert['revision'], revert['sourceRevision'])
        self.assertEqual(self.store.detail('alpha')['revision'], changes['revision'])
        self.assertEqual(script.stat().st_mode & 0o777, 0o700)

    def test_permission_only_change_is_visible_and_restorable(self):
        script = self.entry.parent / 'run.sh'
        script.write_text('echo test')
        script.chmod(0o644)
        saved = self.store.backup(['alpha'])['id']
        script.chmod(0o755)
        diff = self.store.compare('alpha', saved)
        self.assertNotEqual(diff['revision'], diff['sourceRevision'])
        self.assertEqual([(x['path'], x['status']) for x in diff['files']], [('run.sh', 'changed')])
        self.assertIn('0755 → 0644', diff['files'][0]['diff'])
        result = self.store.restore('alpha', saved, diff['revision'], diff['sourceRevision'])
        self.assertEqual(script.stat().st_mode & 0o777, 0o644)
        undo = self.store.compare('alpha', result['backup'])
        self.store.restore('alpha', result['backup'], undo['revision'], undo['sourceRevision'])
        self.assertEqual(script.stat().st_mode & 0o777, 0o755)

    def test_empty_directories_and_directory_permissions_round_trip(self):
        folder = self.entry.parent
        folder.chmod(0o750)
        empty = folder / 'cache' / 'empty'
        empty.mkdir(parents=True)
        empty.chmod(0o710)
        diff = self.store.compare('alpha')
        items = {f['path']: f for f in diff['files']}
        self.assertEqual(items['cache/empty/']['status'], 'removed')
        self.assertIn('0710', items['cache/empty/']['diff'])
        res = self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        self.assertFalse(empty.exists())
        undo = self.store.compare('alpha', res['backup'])
        self.assertEqual(undo['sourceRevision'], diff['revision'])
        self.store.restore('alpha', res['backup'], undo['revision'], undo['sourceRevision'])
        self.assertEqual(empty.stat().st_mode & 0o777, 0o710)
        self.assertEqual(folder.stat().st_mode & 0o777, 0o750)

    def test_read_only_root_and_nested_directory_round_trip_through_backups(self):
        folder = self.entry.parent
        docs = folder / 'docs'
        docs.mkdir()
        (docs / 'guide.md').write_text('只读附件')
        docs.chmod(0o555)
        folder.chmod(0o555)
        saved = self.store.backup(['alpha'])['id']
        original = self.entry.read_bytes()
        folder.chmod(0o755)
        self.entry.write_bytes(original + b' writable')

        def restore(source, old_mode, new_mode, old_content, new_content):
            diff = self.store.compare('alpha', source)
            result = self.store.restore('alpha', source, diff['revision'], diff['sourceRevision'])
            auto = self.home / 'backups' / result['backup'] / 'original' / 'alpha'
            for path, mode, content in ((folder, new_mode, new_content), (auto, old_mode, old_content)):
                self.assertEqual(path.stat().st_mode & 0o777, mode)
                self.assertEqual((path / 'SKILL.md').read_bytes(), content)
                self.assertEqual((path / 'docs').stat().st_mode & 0o777, 0o555)
                self.assertEqual((path / 'docs/guide.md').read_text(), '只读附件')
            self.assertEqual(self.store.compare('alpha', source)['files'], [])
            self.assertEqual(self.store.compare('alpha', result['backup'])['sourceRevision'], diff['revision'])
            retained = self.home / result['retained']
            self.assertEqual(retained.stat().st_mode & 0o777, old_mode)
            self.assertEqual((retained / 'SKILL.md').read_bytes(), old_content)
            self.assertEqual((retained / 'docs').stat().st_mode & 0o777, 0o555)
            return result['backup']

        undo = restore(saved, 0o755, 0o555, original + b' writable', original)
        restore(undo, 0o555, 0o755, original, original + b' writable')

    def test_metadata_changes_in_backup_invalidate_it(self):
        self.entry.chmod(0o644)
        for change in ('permissions', 'empty', 'manifest'):
            with self.subTest(change=change):
                backup = self.store.backup(['alpha'])['id']
                base = self.home / 'backups' / backup
                source = base / 'original' / 'alpha'
                diff = self.store.compare('alpha', backup)
                if change == 'permissions':
                    (source / 'SKILL.md').chmod(0o755)
                elif change == 'empty':
                    (source / 'extra').mkdir()
                else:
                    (base / 'TREE-SHA256SUMS').unlink()
                self.assertEqual(self.store.backups(), [])
                with self.assertRaises(SkillError):
                    self.store.restore('alpha', backup, diff['revision'], diff['sourceRevision'])
                self.assertEqual(self.entry.stat().st_mode & 0o777, 0o644)

    def test_duplicate_file_and_tree_checksums_are_rejected_even_if_last_line_matches(self):
        backup = self.store.backup(['alpha'])['id']
        self.entry.write_text(self.entry.read_text() + '本地编辑')
        diff = self.store.compare('alpha', backup)
        self.assertNotEqual(diff['revision'], diff['sourceRevision'])
        for name in ('SHA256SUMS', 'TREE-SHA256SUMS'):
            manifest = self.home / 'backups' / backup / name
            original = manifest.read_bytes()
            digest, label = original.split(b'  ', 1)
            for duplicate in (digest, b'0' * 64):
                with self.subTest(name=name, conflicting=duplicate != digest):
                    # 正确行排在最后，防止仅保留末项的字典解析误通过。
                    manifest.write_bytes(duplicate + b'  ' + label + original)
                    self.assertEqual(self.store.backups(), [])
                    with self.assertRaisesRegex(SkillError, '备份校验'):
                        self.store.restore('alpha', backup, diff['revision'], diff['sourceRevision'])
                    self.assertEqual(self.store.detail('alpha')['revision'], diff['revision'])
                    manifest.write_bytes(original)
                    self.assertEqual([row['id'] for row in self.store.backups()], [backup])

    def test_permission_change_after_preview_stops_restore(self):
        self.entry.chmod(0o600)
        self.entry.write_text(self.entry.read_text() + '修改')
        diff = self.store.compare('alpha')
        self.entry.chmod(0o640)
        with self.assertRaisesRegex(SkillError, '重新对比'):
            self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        self.assertTrue(self.entry.read_text().endswith('修改'))
        self.assertEqual(self.store.backups(), [])

    def test_legacy_console_backup_still_works(self):
        label = 'skills-console-manual-20261229-013400-1234567890'
        folder = self.home / 'backups' / label
        path = self.make_skill(folder / 'original', 'alpha')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        (folder / 'SHA256SUMS').write_text(f'{digest}  alpha/SKILL.md\n')
        self.assertEqual(self.store.backups()[0]['kind'], 'manual')
        self.assertEqual(self.store.compare('alpha', label)['files'], [])

    def test_only_complete_verified_skill_backups_are_eligible(self):
        for label in ('other-project', 'skills-before-v0.3.1-ABC'):
            folder = self.home / 'backups' / label
            path = self.make_skill(folder / 'original', 'alpha')
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            (folder / 'SHA256SUMS').write_text(f'{digest}  alpha/SKILL.md\n')
        self.assertEqual(len(self.store.backups()), 1)
        self.assertEqual(self.store.backups()[0]['kind'], 'existing')
        # 即使篡改的是清单以外的额外文件，也不能带入安装目录。
        (path.parent / 'extra.py').write_text('unexpected')
        self.assertEqual(self.store.backups(), [])
        with self.assertRaises(SkillError):
            self.store.compare('alpha', label)

    def test_malformed_or_stale_backup_cannot_replace_installed_skill(self):
        saved = self.store.backup(['alpha'])
        self.entry.write_text(self.entry.read_text() + '修改')
        diff = self.store.compare('alpha', saved['id'])
        old = self.home / 'backups' / saved['id'] / 'original' / 'alpha' / 'SKILL.md'
        old.write_text('损坏')
        with self.assertRaises(SkillError):
            self.store.restore('alpha', saved['id'], diff['revision'], diff['sourceRevision'])
        self.assertTrue(self.entry.read_text().endswith('修改'))
        self.assertEqual(self.store.backups(), [])

    def test_stale_revision_on_either_side_requires_new_comparison(self):
        target = self.release / 'alpha' / 'SKILL.md'
        for changed in (target, self.entry):
            diff = self.store.compare('alpha')
            changed.write_text(changed.read_text() + '\nchanged')
            with self.assertRaises(SkillError):
                self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        self.assertEqual(self.store.backups(), [])

    def test_path_traversal_and_unrelated_files(self):
        for name in ['.system', '../other', '/tmp', 'a/b', 'a\\b', '..', None]:
            with self.subTest(name=name), self.assertRaises(SkillError):
                self.store.detail(name)
            with self.subTest(name=name), self.assertRaises(SkillError):
                self.store.backup([name])
        with self.assertRaises(SkillError):
            self.store.compare('alpha', '../backup')
        self.assertEqual(self.store.backups(), [])

    def test_links_and_special_files_are_never_copied(self):
        self.make_skill(self.home, 'unrelated')
        (self.local / 'alias').symlink_to(self.home / 'unrelated', target_is_directory=True)
        with self.assertRaises(SkillError):
            self.store.detail('alias')
        linked = self.entry.parent / 'linked'
        linked.symlink_to(self.home / 'unrelated', target_is_directory=True)
        with self.assertRaises(SkillError):
            self.store.backup(['alpha'])
        linked.unlink()
        os.mkfifo(linked)
        with self.assertRaises(SkillError):
            self.store.compare('alpha')
        self.assertEqual(self.store.backups(), [])

    def test_failed_install_restores_previous_directory(self):
        self.entry.write_text(self.entry.read_text() + '修改')
        diff = self.store.compare('alpha')
        with patch.object(skill_store, '_exchange_paths', side_effect=OSError), self.assertRaises(SkillError):
            self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        self.assertTrue(self.entry.read_text().endswith('修改'))
        self.assertEqual(self.store.backups()[0]['kind'], 'auto')
        self.assertEqual(list(self.local.glob('.skill-restore-*')), [])

    def test_late_write_to_old_directory_keeps_installed_version_and_original_inode(self):
        self.entry.write_text(self.entry.read_text() + '修改')
        diff = self.store.compare('alpha')
        exchange = skill_store._exchange_paths

        def append_after_install(fd, name, slot):
            exchange(fd, name, slot)
            if not os.path.samestat(self.entry.stat(), os.fstat(external.fileno())):
                external.write(b'late write')
                external.flush()

        with self.entry.open('ab') as external, patch.object(skill_store, '_exchange_paths', append_after_install):
            with self.assertRaisesRegex(SkillError, '回滚未完成') as caught:
                self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
            backup, = self.store.backups()
            self.assertIn(backup['retained'], str(caught.exception))
            retained = self.home / backup['retained'] / 'SKILL.md'
            self.assertTrue(os.path.samestat(retained.stat(), os.fstat(external.fileno())))
        self.assertTrue(retained.read_text().endswith('修改late write'))
        self.assertEqual(self.store.detail('alpha')['revision'], diff['sourceRevision'])
        self.assertEqual(self.store.compare('alpha', backup['id'])['sourceRevision'], diff['revision'])

    def test_failed_install_verification_does_not_roll_back_unverified_old_tree(self):
        self.entry.write_text(self.entry.read_text() + '原件')
        diff = self.store.compare('alpha')
        exchange = skill_store._exchange_paths

        def write_both_sides(fd, name, slot):
            exchange(fd, name, slot)
            (self.local / slot / 'note.txt').write_text('旧目录并发写入')
            self.entry.write_text('新目录并发写入')

        with patch.object(skill_store, '_exchange_paths', side_effect=write_both_sides) as swap:
            with self.assertRaisesRegex(SkillError, '回滚未完成') as caught:
                self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        swap.assert_called_once()
        backup, = self.store.backups()
        self.assertEqual(backup['kind'], 'auto')
        self.assertIn(backup['retained'], str(caught.exception))
        retained = self.home / backup['retained']
        self.assertEqual((retained / 'note.txt').read_text(), '旧目录并发写入')
        self.assertTrue((retained / 'SKILL.md').read_text().endswith('原件'))
        self.assertEqual(self.entry.read_text(), '新目录并发写入')
        self.assertFalse((self.entry.parent / 'note.txt').exists())
        self.assertEqual(self.store.compare('alpha', backup['id'])['sourceRevision'], diff['revision'])

    def test_write_after_final_read_and_after_return_stays_in_original(self):
        self.entry.write_text(self.entry.read_text() + '本地修改')
        before = self.entry.read_bytes()
        diff = self.store.compare('alpha')
        snapshot = skill_store._snapshot

        def read_then_write(folder):
            tree = snapshot(folder)
            if folder.name.startswith('.skill-restore-') and (folder / 'SKILL.md').read_bytes() == before:
                external.write(b' late')
                external.flush()
            return tree

        with self.entry.open('ab') as external, patch.object(skill_store, '_snapshot', read_then_write):
            result = self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
            retained = self.home / result['retained'] / 'SKILL.md'
            self.assertTrue(os.path.samestat(retained.stat(), os.fstat(external.fileno())))
            external.write(b' after return')
        self.assertEqual(retained.read_bytes(), before + b' late after return')
        self.assertEqual(self.store.backups()[0]['retained'], result['retained'])
        self.assertEqual(self.store.compare('alpha', result['backup'])['sourceRevision'], diff['revision'])
        self.assertEqual(self.entry.read_bytes(), (self.release / 'alpha/SKILL.md').read_bytes())
        self.assertEqual([row['id'] for row in self.store.list_skills()], ['alpha'])

    def test_success_never_needs_to_chmod_or_remove_the_old_directory(self):
        self.entry.write_text(self.entry.read_text() + '旧版')
        diff = self.store.compare('alpha')
        with patch.object(skill_store, '_remove_staging', side_effect=PermissionError) as remove:
            result = self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        remove.assert_not_called()
        self.assertEqual(self.store.detail('alpha')['revision'], diff['sourceRevision'])
        self.assertEqual(self.store.backups()[0]['id'], result['backup'])
        (self.home / result['retained']).rename(self.home / 'manually-archived')
        self.assertNotIn('retained', self.store.backups()[0])
        self.assertEqual(self.store.compare('alpha', result['backup'])['sourceRevision'], diff['revision'])

    def test_unfinished_rollback_keeps_old_and_interrupted_directories(self):
        self.entry.write_text(self.entry.read_text() + '修改')
        diff = self.store.compare('alpha')
        exchange = skill_store._exchange_paths

        def fail_rollback(fd, name, slot):
            if self.entry.read_text() == 'concurrent edit':
                raise OSError('rollback failed')
            exchange(fd, name, slot)
            self.entry.write_text('concurrent edit')

        with patch.object(skill_store, '_exchange_paths', fail_rollback), self.assertRaisesRegex(SkillError, '回滚未完成'):
            self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        work, = self.local.glob('.skill-restore-*')
        self.assertTrue((work / 'SKILL.md').read_text().endswith('修改'))
        self.assertEqual(self.entry.read_text(), 'concurrent edit')

    def test_rollback_keeps_edits_to_new_directory(self):
        self.entry.write_text(self.entry.read_text() + '修改')
        diff = self.store.compare('alpha')
        exchange = skill_store._exchange_paths

        def edit_after_install(fd, name, slot):
            exchange(fd, name, slot)
            if not self.entry.read_text().endswith('修改'):
                self.entry.write_text('concurrent edit')

        with patch.object(skill_store, '_exchange_paths', edit_after_install), self.assertRaisesRegex(SkillError, '校验失败'):
            self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        work, = self.local.glob('.skill-restore-*')
        self.assertEqual((work / 'SKILL.md').read_text(), 'concurrent edit')
        self.assertTrue(self.entry.read_text().endswith('修改'))
        self.assertEqual([row['id'] for row in self.store.list_skills()], ['alpha'])

    def test_rollback_does_not_displace_external_directory(self):
        self.entry.write_text(self.entry.read_text() + '修改')
        diff = self.store.compare('alpha')
        exchange = skill_store._exchange_paths
        moved = self.local / 'moved'

        def replace_after_install(fd, name, slot):
            exchange(fd, name, slot)
            self.entry.parent.rename(moved)
            self.make_skill(self.local, 'alpha')

        with patch.object(skill_store, '_exchange_paths', replace_after_install), self.assertRaisesRegex(SkillError, '回滚未完成'):
            self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        work, = self.local.glob('.skill-restore-*')
        self.assertTrue((work / 'SKILL.md').read_text().endswith('修改'))
        self.assertEqual(self.entry.read_bytes(), (moved / 'SKILL.md').read_bytes())


if __name__ == '__main__':
    unittest.main()
