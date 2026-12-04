"""モノレポのテストの結果（#39 の項目3と項目8）。

パッケージごとに JUnit を書く設定（`packages/*/reports/junit.xml`）で、1つのパッケージのテストだけを
動かすと、ほかのパッケージのレポートは古いまま残る。以前の版は、glob の一部が古いことを理由に
`report_partly_stale` として保留し、主のフォルダでもワークツリーでも、ほとんど取り込めなかった。
今は、実行の間に新しくできたか書き換わったファイルだけを、その実行の結果として読む。
パッケージをまたいで同じ名前のテストがありうるので、テストID の頭にレポートのフォルダを付ける。

データはすべて作り物です（実在のプロジェクトの名前やパスは使わない）。
"""
import json
import os
import time
import unittest
from pathlib import Path

from test_kiroku import REPORT, Sandbox, aggregate, junit
from test_worktree import WorktreeSandbox

PACKAGES = "packages/*/reports/junit.xml"
OLD_PASS = [("tests.test_x", "test_old", "passed")]
OLD_FAIL = [("tests.test_x", "test_old", "failed")]


def scoped(package, test_id="tests.test_x::test_y"):
    return "packages/%s/reports::%s" % (package, test_id)


class MonorepoSandbox(WorktreeSandbox):
    """パッケージ a と b があり、どちらにも同じ相対パスのテストファイル（tests/test_x.py）がある。"""

    def setUp(self):
        super().setUp()
        self.write(".gitignore", ".kiro/kiroku/data/\n**/reports/junit.xml\n")
        self.write(".kiro/kiroku/config.json", json.dumps(
            {"tests": [{"match": r"\bpytest\b", "report": PACKAGES, "format": "junit"}]}))
        for package in ("a", "b"):
            self.write("packages/%s/tests/test_x.py" % package, "def test_y():\n    pass\n")
        self.commit("packages")

    def report(self, package, cases, place=None):
        path = Path(place or self.root, "packages", package, "reports", "junit.xml")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(junit(cases), encoding="utf-8")

    def package_run(self, written, place=None, command="pytest -q"):
        """テストを動かしたことにする。written は {パッケージ: cases}（JUnit を書いたもの）。

        コマンドには場所を書かない（Kiro はシェルの作業フォルダを、コマンドの外で指定することがある）。
        """
        self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash", "tool_input": {"command": command}})
        time.sleep(0.02)   # レポートの更新時刻が、前の状態と変わるようにする
        for package, cases in written.items():
            self.report(package, cases, place)
        failed = any(status in ("failed", "error") for cases in written.values() for _, _, status in cases)
        self.shell(command, 1 if failed else 0)
        return self.runs()[-1]


class MonorepoReportTest(MonorepoSandbox):
    def test_only_the_package_that_ran_is_read_in_the_main_folder(self):
        """以前は、b のレポートが古いまま残るので `report_partly_stale` として保留していた。"""
        self.report("a", OLD_PASS)
        self.report("b", OLD_FAIL)
        run = self.package_run({"a": [("tests.test_x", "test_y", "passed")]})
        self.assertNotIn("note", run)
        self.assertEqual(run["id_scope"], "report_dir")
        self.assertEqual((run["results"]["passed"], run["results"]["failed"]), ([scoped("a")], []))

    def test_only_the_package_that_ran_is_read_in_a_worktree(self):
        place = self.worktree("wt1")
        self.report("a", OLD_PASS, place)
        self.report("b", OLD_PASS, place)
        run = self.package_run({"b": [("tests.test_x", "test_y", "failed")]}, place=place)
        self.assertEqual(run["worktree"], "../" + os.path.basename(place))
        self.assertNotIn("note", run)
        self.assertEqual((run["results"]["failed"], run["results"]["passed"]), ([scoped("b")], []))

    def test_a_package_without_an_earlier_report_is_read(self):
        self.report("a", OLD_PASS)
        run = self.package_run({"b": [("tests.test_x", "test_y", "passed")]})
        self.assertEqual(run["results"]["passed"], [scoped("b")])

    def test_packages_written_in_one_run_keep_their_own_test_names(self):
        same = [("tests.test_x", "test_y", "passed")]
        run = self.package_run({"a": same, "b": same})
        self.assertEqual(run["results"]["passed"], [scoped("a"), scoped("b")])

    def test_a_run_that_wrote_nothing_is_stale(self):
        self.report("a", OLD_PASS)
        run = self.package_run({})
        self.assertEqual((run["results"], run["note"]), (None, "report_stale"))
        self.assertNotIn("id_scope", run)

    def test_the_same_report_is_not_read_twice(self):
        self.package_run({"a": [("tests.test_x", "test_y", "passed")]})
        run = self.package_run({})
        self.assertEqual((run["results"], run["note"]), (None, "report_stale"))

    def test_runs_in_two_packages_one_after_another_are_both_read(self):
        """テスト駆動で、パッケージを行き来して何度も動かす。"""
        first = self.package_run({"a": [("tests.test_x", "test_y", "failed")]})
        second = self.package_run({"b": [("tests.test_x", "test_y", "passed")]})
        third = self.package_run({"a": [("tests.test_x", "test_y", "passed")]})
        self.assertEqual([first["results"]["failed"], second["results"]["passed"], third["results"]["passed"]],
                         [[scoped("a")], [scoped("b")], [scoped("a")]])
        health = aggregate.aggregate(self.root)["health"]["tests"]
        self.assertEqual((health["taken"], health["unknown"]), (3, 0))


class MonorepoClassifyTest(MonorepoSandbox):
    def test_same_test_name_in_another_package_is_not_a_regression(self):
        """a で通ったテストと同じ名前の、b のテストの失敗。以前は同じテストの履歴として、回帰候補にしうる。"""
        self.package_run({"a": [("tests.test_x", "test_y", "passed")]})
        self.package_run({"b": [("tests.test_x", "test_y", "failed")]})
        classes, _ = self.classes()
        self.assertEqual(classes, {scoped("b"): aggregate.RED})

    def test_changed_test_file_is_found_in_the_package_that_wrote_the_report(self):
        """同じ相対パスのテストファイルが、パッケージごとにある。以前は候補が2つになり、
        テストを書き換えた失敗が「テストファイルは特定できず」の回帰候補になった。"""
        self.package_run({"b": [("tests.test_x", "test_y", "passed")]})
        self.write("packages/b/tests/test_x.py", "def test_y():\n    assert False\n")   # テスト駆動で書き換えた
        self.package_run({"b": [("tests.test_x", "test_y", "failed")]})
        _, data = self.classes()
        self.assertEqual([(row["test_id"], row["class"], row["basis"]) for row in data["test_failures"]],
                         [(scoped("b"), aggregate.RED, "このテストが最後に通った後に、テストファイルが変更された")])

    def test_failure_without_a_test_change_is_still_a_regression(self):
        self.package_run({"b": [("tests.test_x", "test_y", "passed")]})
        self.write("packages/a/tests/test_x.py", "def test_y():\n    assert 1\n")   # 別のパッケージの同じ名前
        self.package_run({"b": [("tests.test_x", "test_y", "failed")]})
        _, data = self.classes()
        self.assertEqual([(row["class"], row["basis"]) for row in data["test_failures"]],
                         [(aggregate.REGRESSION, "通っていたテストの失敗（このテストが最後に通った後、テストファイルは変更なし）")])


class FileNameGlobTest(Sandbox):
    def test_file_name_glob_reads_only_new_files_and_keeps_test_names(self):
        """ファイル名だけの glob（実行ごとに名前を変えて書くレポートなど）。フォルダは1つなので、テストID は今までどおり。"""
        self.write(".kiro/kiroku/config.json", json.dumps({"tests": [{"match": r"\bpytest\b", "report": "reports/*.xml"}]}))
        self.write("reports/run-1.xml", junit([("T", "old", "failed")]))
        self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash", "tool_input": {"command": "pytest"}})
        time.sleep(0.02)
        self.write("reports/run-2.xml", junit([("T", "new", "passed")]))
        self.shell("pytest", 0)
        run = self.events()[-1]
        self.assertEqual((run["results"]["passed"], run["results"]["failed"]), (["T::new"], []))
        self.assertNotIn("id_scope", run)


class UnwrittenRunTest(Sandbox):
    """#39 の項目8。実行の間にレポートが1つも変わらなければ、重なった実行があっても `report_stale`。

    以前は、重なりの判定が先にあったので、テストが JUnit を書いていないことが「重なり」に見えた。
    """

    def start(self, command, **extra):
        self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash",
                   "tool_input": dict({"command": command}, **extra)})

    def test_unwritten_run_after_a_background_start_is_stale(self):
        self.write(REPORT, junit([("T", "old", "passed")]))
        self.start("pytest", run_in_background=True)
        self.hook({"hook_event_name": "PostToolUse", "tool_name": "execute_bash",
                   "tool_input": {"command": "pytest", "run_in_background": True},
                   "tool_response": "Output:\n\n\nExit Code: 0"})
        for _ in range(2):
            self.start("pytest -q")
            self.shell("pytest -q", 0)   # JUnit を書かないテスト
            run = self.events()[-1]
            self.assertEqual((run["results"], run["note"]), (None, "report_stale"))

    def test_unwritten_run_after_an_interrupted_run_is_stale(self):
        self.write(REPORT, junit([("T", "old", "passed")]))
        self.start("pytest")   # 実行後のフックが来ない（止められた、中断した）
        self.start("pytest -q")
        self.shell("pytest -q", 0)
        run = self.events()[-1]
        self.assertEqual((run["results"], run["note"]), (None, "report_stale"))

    def test_written_report_during_an_overlap_is_still_held(self):
        self.write(REPORT, junit([("T", "old", "passed")]))
        self.start("pytest")   # 実行後のフックが来ない
        self.start("pytest -q")
        time.sleep(0.02)
        self.write(REPORT, junit([("T", "new", "passed")]))   # どちらが書いたか分からない
        self.shell("pytest -q", 0)
        run = self.events()[-1]
        self.assertEqual((run["results"], run["note"]), (None, "ambiguous_test_run"))

    def test_old_partly_stale_records_are_still_counted(self):
        """以前の版が書いた `report_partly_stale` は、そのまま理由として数える。"""
        self.write(REPORT, junit([("T", "old", "passed")]))
        self.start("pytest")
        self.shell("pytest", 0)
        path = Path(self.root, ".kiro", "kiroku", "data", "events.jsonl")
        path.write_text(path.read_text(encoding="utf-8").replace("report_stale", "report_partly_stale"),
                        encoding="utf-8")
        health = aggregate.aggregate(self.root)["health"]["tests"]
        self.assertEqual((health["unknown"], health["reasons"]), (1, [["report_partly_stale", 1]]))


if __name__ == "__main__":
    unittest.main()
