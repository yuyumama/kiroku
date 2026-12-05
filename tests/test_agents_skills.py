"""Kiro CLI 3.7.1 からの skill の置き場（.agents/skills/、~/.agents/skills/）を見る（#42）。

Kiro の資料（kiro.dev/docs/skills/、2026-11-30 更新）：CLI 3.7.1 以降は、ワークスペースの .agents/skills/ と、
ホームの ~/.agents/skills/ の skill も読む。同じ範囲では .kiro/skills/ が同じ名前の .agents/skills/ に勝ち、
範囲をまたぐとワークスペースがユーザー共通に勝つ。実機では確かめていない（demo-cases.md の D61）。
"""
import os
import shutil
import tempfile
import types
from pathlib import Path
from unittest.mock import patch

from test_kiroku import aggregate
import test_health
import test_skeleton

import citations  # noqa: E402（test_kiroku が配布するスクリプトの場所を sys.path に足す）
import harness  # noqa: E402
import practices  # noqa: E402

SKILL = "---\nname: %s\ndescription: %s\n---\n%s\n"
MECHANISMS = "## 既存の仕組み（kiroku 以外の skill、エージェント、hook の説明文）"


class AgentsSkillsTest(test_skeleton.SkeletonBase):
    def skill(self, base, name, description, body="本文", attached=()):
        """base（リポジトリのルートかホーム）の .agents/skills/ に skill を置く。"""
        folder = Path(base) / ".agents" / "skills" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(SKILL % (name, description, body), encoding="utf-8")
        for relative in attached:
            (folder / relative).parent.mkdir(parents=True, exist_ok=True)
            (folder / relative).write_text("付属\n", encoding="utf-8")

    def mechanisms(self):
        output = aggregate.render(aggregate.aggregate(self.root))
        return output.split(MECHANISMS)[1].split("\n## ")[0]

    def test_the_locations_are_in_the_table_with_the_kiro_version_that_reads_them(self):
        path, text = self.new_report()
        self.assertIn("| プロジェクト内 | `.agents/skills`（Kiro CLI 3.7.1 以降） | なし | — | — |", text)
        self.assertIn("| ユーザー共通 | `~/.agents/skills`（Kiro CLI 3.7.1 以降） | なし | — | — |", text)
        self.skill(self.root, "release-notes", "リリースノートを書く", attached=["references/format.md"])
        self.skill(self.user_home, "write-notes", "メモを書く")
        path, text = self.new_report()
        self.assertIn("| プロジェクト内 | `.agents/skills/release-notes/SKILL.md`（Kiro CLI 3.7.1 以降。付属のファイル 1 個）"
                      " | あり |", text)
        self.assertIn("| ユーザー共通 | `~/.agents/skills/write-notes/SKILL.md`（Kiro CLI 3.7.1 以降） | あり |", text)
        self.assertIn("| プロジェクト内 | `.kiro/skills/add-category/SKILL.md` | あり |", text)   # .kiro の行は今までどおり
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)
        # ~/.agents は、KIRO_HOME の下ではなく、ホームの下（資料の書き方。KIRO_HOME を変えたときの Kiro は未検証）
        places = [row["path"] for row in aggregate.aggregate(self.root)["harness"] if row.get("since")]
        self.assertEqual(places, [os.path.join(self.root, ".agents", "skills"),
                                  os.path.join(self.user_home, ".agents", "skills")])
        # 版12までのレポートの所在には無い
        earlier = aggregate.as_version(aggregate.aggregate(self.root), 12)
        self.assertFalse([row for row in earlier["harness"] if ".agents" in row["path"]])

    def test_the_existing_mechanisms_show_which_skill_kiro_reads_for_a_name(self):
        self.write(".kiro/skills/add-category/SKILL.md", SKILL % ("add-category", "カテゴリを足す", "手順"))
        self.skill(self.root, "add-category", "カテゴリを足す（.agents の版）")
        self.skill(self.root, "release-notes", "リリースノートを書く")
        user = Path(self.home) / "skills" / "add-category" / "SKILL.md"   # ユーザー共通の .kiro（KIRO_HOME）
        user.parent.mkdir(parents=True)
        user.write_text(SKILL % ("add-category", "カテゴリを足す（ユーザー共通）", "手順"), encoding="utf-8")
        self.skill(self.user_home, "write-notes", "メモを書く")
        self.skill(self.user_home, "release-notes", "リリースノートを書く（ユーザー共通）")
        section = self.mechanisms()
        self.assertIn("- skill `add-category`（`.kiro/skills/add-category/SKILL.md`）：カテゴリを足す\n", section)
        # 同じ範囲では .kiro/skills/ が勝つ
        self.assertIn("- skill `add-category`（`.agents/skills/add-category/SKILL.md`、Kiro CLI 3.7.1 以降が読む）："
                      "カテゴリを足す（.agents の版）（読まれない。同じ名前の `.kiro/skills/add-category/SKILL.md` が"
                      "優先される）", section)
        # 範囲をまたぐと、ワークスペースが勝つ
        self.assertIn("- skill `add-category`（`~/.kiro/skills/add-category/SKILL.md`）：カテゴリを足す（ユーザー共通）"
                      "（読まれない。同じ名前の `.kiro/skills/add-category/SKILL.md` が優先される）", section)
        self.assertIn("- skill `release-notes`（`.agents/skills/release-notes/SKILL.md`、Kiro CLI 3.7.1 以降が読む）："
                      "リリースノートを書く\n", section)
        self.assertIn("- skill `release-notes`（`~/.agents/skills/release-notes/SKILL.md`、Kiro CLI 3.7.1 以降が読む）："
                      "リリースノートを書く（ユーザー共通）（読まれない。同じ名前の `.agents/skills/release-notes/SKILL.md` が"
                      "優先される）", section)
        self.assertIn("- skill `write-notes`（`~/.agents/skills/write-notes/SKILL.md`、Kiro CLI 3.7.1 以降が読む）："
                      "メモを書く\n", section)
        # 版13で足した一覧の行は、版12までのレポートの手がかりにならない（作ったときの照合のまま）
        data = aggregate.aggregate(self.root)
        self.assertIn(".agents/skills/release-notes/SKILL.md", aggregate.clues(data))
        self.assertNotIn(".agents/skills/release-notes/SKILL.md", aggregate.clues(aggregate.as_version(data, 12)))
        self.assertIn(".kiro/skills/add-category/SKILL.md", aggregate.clues(aggregate.as_version(data, 12)))

    def test_skills_only_in_the_agents_folders_meet_bp_g4(self):
        os.remove(os.path.join(self.root, ".kiro/skills/add-category/SKILL.md"))
        facts = types.SimpleNamespace(root=self.root, data={"harness": harness.inventory(self.root)})
        self.assertEqual(practices._skills(facts), [])
        self.skill(self.root, "release-notes", "リリースノートを書く", attached=["scripts/make.sh"])
        self.skill(self.user_home, "write-notes", "メモを書く")
        facts = types.SimpleNamespace(root=self.root, data={"harness": harness.inventory(self.root)})
        self.assertEqual(practices._skills(facts), [".agents/skills/release-notes/SKILL.md",
                                                    "~/.agents/skills/write-notes/SKILL.md"])

    def test_the_diagnosis_reads_the_project_agents_skills_and_older_reports_keep_their_range(self):
        line = "カテゴリの追加では、一覧の並びを変えずに末尾へ足す。"
        self.write(".kiro/skills/add-category/SKILL.md", SKILL % ("add-category", "カテゴリを足す", line))
        self.skill(self.root, "add-category", "カテゴリを足す（.agents の版）", body=line)
        self.skill(self.root, "release-notes", "リリースノートを書く", body="`make release` で出す。")
        found = aggregate.aggregate(self.root)["diagnostics"]
        broken = "D2:.agents/skills/release-notes/SKILL.md:make release"
        duplicated = "D3:.agents/skills/add-category/SKILL.md|.kiro/skills/add-category/SKILL.md"
        self.assertIn(broken, [row["key"] for row in found["broken"]])
        self.assertIn(duplicated, [row["key"] for row in found["duplicates"]])
        earlier = aggregate.as_version(aggregate.aggregate(self.root), 12)["diagnostics"]
        self.assertNotIn(broken, [row["key"] for row in earlier["broken"]])
        self.assertNotIn(duplicated, [row["key"] for row in earlier["duplicates"]])
        self.assertNotIn(broken, aggregate.as_version(aggregate.aggregate(self.root), 12)["report_facts"]["diagnostics"])
        # .agents/skills/ が無ければ、版12までの値を別に持たない
        shutil.rmtree(os.path.join(self.root, ".agents"))
        found = aggregate.aggregate(self.root)["diagnostics"]
        self.assertIsNone(found["duplicates_v12"])

    def test_quotes_and_reads_resolve_only_the_skills_under_the_home_agents(self):
        self.skill(self.user_home, "write-notes", "メモを書く")
        (Path(self.user_home) / ".agents" / "other.md").write_text("ほかの道具の設定\n", encoding="utf-8")
        self.assertEqual(citations.resolve(self.root, "~/.agents/skills/write-notes/SKILL.md"),
                         os.path.realpath(os.path.join(self.user_home, ".agents/skills/write-notes/SKILL.md")))
        self.assertIsNone(citations.resolve(self.root, "~/.agents/other.md"))
        self.assertIsNone(citations.resolve(self.root, "~/.agents/skills/../other.md"))
        # KIRO_HOME を変えても、~/.agents はホームの下
        with patch.dict(os.environ, {"KIRO_HOME": os.path.join(self.user_home, "elsewhere")}):
            self.assertEqual(harness.display(self.root, "user", os.path.join(self.user_home, ".agents/skills/x/SKILL.md")),
                             "~/.agents/skills/x/SKILL.md")

    def test_a_twelfth_format_report_still_passes_when_agents_skills_exist(self):
        """版12のスクリプトで作り、検査を通ったレポートが、.agents/skills/ を見るようになっても不一致にならない。"""
        line = "カテゴリの追加では、一覧の並びを変えずに末尾へ足す。"
        self.write(".kiro/skills/add-category/SKILL.md", SKILL % ("add-category", "カテゴリを足す", line))
        self.skill(self.root, "add-category", "カテゴリを足す（.agents の版）", body=line)
        self.skill(self.root, "release-notes", "リリースノートを書く", body="`make release` で出す。")
        self.skill(self.user_home, "write-notes", "メモを書く")
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, test_health.TWELFTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % test_health.TWELFTH_FORMAT_VERSION)
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:12 -->"))
        self.assertNotIn(".agents", text)
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)
        # 今の版の骨組みには出る
        path, text = self.new_report()
        self.assertIn("`.agents/skills/release-notes/SKILL.md`", text)
        self.assertIn("D2:.agents/skills/release-notes/SKILL.md:make release", text)
