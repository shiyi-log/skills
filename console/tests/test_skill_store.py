"""所有读写都局限于隔离的假 CODEX_HOME。"""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from console.skill_store import SkillError, SkillStore
except ModuleNotFoundError:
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
        self.assertEqual((row['title'], row['source'], row['description']), ('正式名称', 'modified', '简介'))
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
        rename = Path.rename

        def interrupt(path, target):
            if path.name == 'new':
                raise OSError("simulated")
            return rename(path, target)

        with patch.object(Path, 'rename', interrupt), self.assertRaises(SkillError):
            self.store.restore('alpha', 'release', diff['revision'], diff['sourceRevision'])
        self.assertTrue(self.entry.read_text().endswith('修改'))
        self.assertEqual(self.store.backups()[0]['kind'], 'auto')


if __name__ == '__main__':
    unittest.main()
