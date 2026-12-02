"""ワークツリーでの作業を記録する（docs/retro/worktree-design.md の案2。主のフォルダで Kiro を起動し、
エージェントがワークツリーを作って作業する使い方）。

テストがどのワークツリーで動いたかは、コマンドの書き方ではなく、どのワークツリーのテストの結果の
ファイルが書き換わったかで決める。書き込みは、書いたファイルのパスで決める。
データはすべて作り物です。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from test_kiroku import REPORT, Sandbox, aggregate, junit, record
import test_skeleton
from test_skeleton import PROPOSAL, SkeletonBase   # 試験の本体を持たない基底クラス

skeleton = aggregate.skeleton
ELEVENTH_FORMAT_VERSION = "c5572bd"   # 版11の main（PR #34 のマージ。ワークツリーを記録する前）


class WorktreeSandbox(Sandbox):
    """主のフォルダ（self.root）の外に、このリポジトリのワークツリーを作る道具。"""

    def worktree(self, name):
        place = self.root + "-" + name
        self.addCleanup(shutil.rmtree, place, ignore_errors=True)
        self.git("worktree", "add", "-b", name, place)
        return place

    def tree_tests(self, place, cases, command="pytest -q"):
        """そのワークツリーでテストを動かしたことにする。コマンドには、場所を書かない（cd の持ち越しなどを模す）。"""
        self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash", "tool_input": {"command": command}})
        time.sleep(0.02)   # レポートの更新時刻が前回と変わるようにする
        report = os.path.join(place, REPORT)
        os.makedirs(os.path.dirname(report), exist_ok=True)
        Path(report).write_text(junit(cases), encoding="utf-8")
        failed = any(status in ("failed", "error") for _, _, status in cases)
        return self.shell(command, 1 if failed else 0)

    def runs(self):
        return [e for e in self.events() if e["type"] == "test_run"]


class WorktreeTestRunTest(WorktreeSandbox):
    def test_results_are_taken_from_the_worktree_whose_report_changed(self):
        place = self.worktree("wt1")
        self.write("app.py", "x = 1\n")   # 主のフォルダには、変更中のファイルがある
        Path(place, "feature.py").write_text("y = 2\n", encoding="utf-8")
        done = self.tree_tests(place, [("T", "a", "passed"), ("T", "b", "failed")])
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        run = self.runs()[-1]
        self.assertEqual(run["worktree"], "../" + os.path.basename(place))
        self.assertEqual((run["results"]["passed"], run["results"]["failed"]), (["T::a"], ["T::b"]))
        # その実行の時点の HEAD と変更中のファイルは、ワークツリーで読む。
        self.assertEqual(run["head"], subprocess.run(["git", "-C", place, "rev-parse", "HEAD"], capture_output=True,
                                                     text=True).stdout.strip())
        self.assertIn("feature.py", run["dirty"])
        self.assertNotIn("app.py", run["dirty"])
        health = aggregate.aggregate(self.root)["health"]["tests"]
        self.assertEqual((health["taken"], health["taken_in_worktrees"], health["blind"]), (1, 1, False))
        self.assertIn("すべて結果を取り込めました（うち、ワークツリーで動いたもの 1 件）",
                      aggregate.render(aggregate.aggregate(self.root)))

    def test_runs_in_the_main_folder_are_read_as_before(self):
        self.worktree("wt1")
        self.run_tests([("T", "a", "passed")])
        run = self.runs()[-1]
        self.assertNotIn("worktree", run)
        self.assertEqual(run["results"]["passed"], ["T::a"])

    def test_two_changed_worktrees_are_held_as_ambiguous(self):
        first, second = self.worktree("wt1"), self.worktree("wt2")
        self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash", "tool_input": {"command": "pytest"}})
        time.sleep(0.02)
        for place in (first, second):
            os.makedirs(os.path.join(place, "reports"))
            Path(place, REPORT).write_text(junit([("T", "a", "passed")]), encoding="utf-8")
        self.shell("pytest", 0)
        run = self.runs()[-1]
        self.assertEqual((run["results"], run.get("note")), (None, "ambiguous_test_run"))
        self.assertNotIn("worktree", run)

    def test_runs_at_the_same_time_in_two_worktrees_are_not_mixed_up(self):
        """別々の会話が、別々のワークツリーで同時にテストを動かす（利用者の使い方）。"""
        first, second = self.worktree("wt1"), self.worktree("wt2")
        for session in ("sess_a", "sess_b"):
            self.session = session
            self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash",
                       "tool_input": {"command": "pytest -q"}})
        time.sleep(0.02)
        os.makedirs(os.path.join(first, "reports"))
        Path(first, REPORT).write_text(junit([("T", "a", "passed")]), encoding="utf-8")
        self.session = "sess_a"
        self.shell("pytest -q", 0)   # a の実行が先に終わる。b はまだ動いている
        time.sleep(0.02)
        os.makedirs(os.path.join(second, "reports"))
        Path(second, REPORT).write_text(junit([("T", "b", "failed")]), encoding="utf-8")
        self.session = "sess_b"
        self.shell("pytest -q", 1)
        runs = {run["session_id"]: run for run in self.runs()}
        self.assertEqual((runs["sess_a"]["worktree"], runs["sess_a"]["results"]["passed"]),
                         ("../" + os.path.basename(first), ["T::a"]))
        self.assertEqual((runs["sess_b"]["worktree"], runs["sess_b"]["results"]["failed"]),
                         ("../" + os.path.basename(second), ["T::b"]))

    def test_a_start_written_before_the_update_is_read_as_before(self):
        """更新の前に始まったテスト実行の控え（ワークツリーの控えが無い）でも、記録は欠けない（今までどおり）。"""
        place = self.worktree("wt1")
        command = "pytest -q"
        payload = {"session_id": self.session, "tool_name": "execute_bash", "tool_input": {"command": command}}
        key = record.start_key(payload, self.root)
        data_dir = Path(self.root, ".kiro", "kiroku", "data")
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "state.json").write_text(json.dumps({"test_starts": {key: {
            "before": [], "report": REPORT, "count": 1, "overlap": False, "at": time.time(),
            "session": self.session, "tool": "execute_bash"}}}), encoding="utf-8")
        os.makedirs(os.path.join(place, "reports"))
        Path(place, REPORT).write_text(junit([("T", "a", "passed")]), encoding="utf-8")
        done = self.shell(command, 0)
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        run = self.runs()[-1]
        self.assertEqual((run["results"], run.get("note")), (None, "report_not_found"))
        self.assertNotIn("worktree", run)

    def test_failures_are_classified_against_runs_in_the_same_worktree(self):
        """主のフォルダで通ったテストを基準に、ワークツリーの失敗を回帰候補にしない（別のブランチのことがある）。"""
        place = self.worktree("wt1")
        self.run_tests([("T", "a", "passed"), ("T", "b", "passed")])   # 主のフォルダで、すべて通った
        self.tree_tests(place, [("T", "a", "failed"), ("T", "b", "passed")])   # ワークツリーでは、まだ基準が無い
        self.tree_tests(place, [("T", "a", "passed"), ("T", "b", "passed")])   # ワークツリーで、すべて通った
        self.tree_tests(place, [("T", "a", "failed"), ("T", "b", "passed")])   # ワークツリーで、通っていたものが落ちた
        rows = {(row["class"], row["test_id"]) for row in aggregate.aggregate(self.root, by="all")["test_failures"]}
        self.assertEqual(rows, {(aggregate.OTHER, "T::a"), (aggregate.REGRESSION, "T::a")})


class WorktreeWriteTest(WorktreeSandbox):
    def write_tool(self, path):
        return self.hook({"hook_event_name": "PostToolUse", "tool_name": "fs_write", "tool_input": {"path": path}})

    def test_writes_in_a_worktree_inside_the_repository_are_found(self):
        """ワークツリーは、リポジトリの中に作られることもある（`.worktrees/<名前>` など）。"""
        self.write(".gitignore", ".kiro/kiroku/data/\nreports/\n.worktrees/\n")
        self.commit("ignore worktrees")
        place = os.path.join(self.root, ".worktrees", "inner")
        self.git("worktree", "add", "-b", "inner", place)
        target = os.path.join(place, "src", "x.py")
        os.makedirs(os.path.dirname(target))
        Path(target).write_text("x = 1\n", encoding="utf-8")
        self.write_tool(target)
        self.write("src/y.py", "y = 1\n")
        self.write_tool(os.path.join(self.root, "src", "y.py"))
        written = {(e.get("worktree"), e["path"]) for e in self.events() if e["type"] == "write"}
        self.assertEqual(written, {(".worktrees/inner", "src/x.py"), (None, "src/y.py")})

    def test_rework_and_fix_candidates_are_kept_per_worktree(self):
        place = self.worktree("wt1")
        target = os.path.join(place, "src", "app.py")
        os.makedirs(os.path.dirname(target))
        for content in ("a = 1\n", "a = 2\n"):
            self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "直して"})
            Path(target).write_text(content, encoding="utf-8")
            self.write_tool(target)
        self.write("src/app.py", "main = 1\n")   # 主のフォルダの、同じ名前のファイル（別のもの）
        self.write_tool(os.path.join(self.root, "src", "app.py"))
        Path(target).write_text("a = 3  # 人が直した\n", encoding="utf-8")
        data = aggregate.aggregate(self.root)
        name = "../" + os.path.basename(place)
        self.assertEqual([(row.get("worktree"), row["path"], row["turns"]) for row in data["rework_candidates"]],
                         [(name, "src/app.py", 2)])
        self.assertEqual([(row.get("worktree"), row["path"]) for row in data["fix_candidates"]], [(name, "src/app.py")])
        self.assertIn("`%s/src/app.py`：変更" % name, aggregate.render(data))
        # ワークツリーを消した後は、今の中身が無いので、手直しかどうかを決めない（落ちない）。
        self.git("worktree", "remove", "--force", place)
        data = aggregate.aggregate(self.root)
        self.assertEqual(data["fix_candidates"], [])
        self.assertEqual(len(data["rework_candidates"]), 1)   # 記録は、ワークツリーを消しても残る


class EleventhFormatTest(SkeletonBase):
    """版11（ワークツリーを記録する前の main）で作ったレポートが、更新しただけで不一致にならない。"""

    def old_hook(self, script, payload):
        payload = dict({"cwd": self.root, "session_id": self.session}, **payload)
        return subprocess.run([sys.executable, str(script)], input=json.dumps(payload), capture_output=True,
                              text=True, cwd=self.root)

    def test_eleventh_format_report_from_the_previous_version_still_passes(self):
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, ELEVENTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % ELEVENTH_FORMAT_VERSION)
        place = self.root + "-wt1"
        self.addCleanup(shutil.rmtree, place, ignore_errors=True)
        self.git("worktree", "add", "-b", "wt1", place)
        # 更新の前の記録：ワークツリーのテストは取り込めず、ワークツリーの書き込みは数えるだけだった。
        old_record = scripts / "record.py"
        self.old_hook(old_record, {"hook_event_name": "PreToolUse", "tool_name": "execute_bash",
                                   "tool_input": {"command": "pytest -q"}})
        os.makedirs(os.path.join(place, "reports"))
        Path(place, REPORT).write_text(junit([("T", "a", "passed")]), encoding="utf-8")
        self.old_hook(old_record, {"hook_event_name": "PostToolUse", "tool_name": "execute_bash",
                                   "tool_input": {"command": "pytest -q"},
                                   "tool_response": "Output:\nok\n\n\nExit Code: 0"})
        Path(place, "app.py").write_text("x = 1\n", encoding="utf-8")
        self.old_hook(old_record, {"hook_event_name": "PostToolUse", "tool_name": "fs_write",
                                   "tool_input": {"path": os.path.join(place, "app.py")}})
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:11 -->"))
        self.assertIn("テストの結果を1件も取り込めていない", text)
        filled = skeleton.SLOT.sub("なし", self.propose(text, PROPOSAL)).replace(
            skeleton.slot("確認済み／未確認"), "確認済み")
        path.write_text(filled, encoding="utf-8")
        before = self.cli("--check-report", str(path), script=str(scripts / "aggregate.py"))
        self.assertEqual(before.returncode, 0, before.stdout)
        after = self.cli("--check-report", str(path))
        self.assertEqual(after.returncode, 0, after.stdout)


if __name__ == "__main__":
    unittest.main()
