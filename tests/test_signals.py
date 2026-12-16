"""テストの記録からの診断（骨組みの版14から）：D7 不安定なテストの候補、D8 直らない修正の繰り返し、D9 コミットの前のテスト。

フックの入力は test_kiroku と同じく record.py に流して作る。Kiro の実機の記録とは確かめていない
（記録の形は docs/retro/verification.md で確かめた形に合わせてある）。
"""
import json
import shutil
import tempfile
import time
from pathlib import Path

from test_kiroku import REPORT, Sandbox, aggregate, junit
import test_skeleton
from test_skeleton import SkeletonBase

diagnose = aggregate.diagnose
skeleton = aggregate.skeleton
THIRTEENTH_FORMAT_VERSION = "c3c56b3"   # 版13の骨組みを作っていた main（テストの記録からの診断を足す前）
A = ("tests.test_a", "test_a")
B = ("tests.test_b", "test_b")


def keyed(rows, *fields):
    return [tuple(row[f] for f in fields) for row in rows]


class UnstableTest(Sandbox):
    def test_a_flip_with_the_same_content_is_a_candidate_and_one_after_a_change_is_not(self):
        self.run_tests([A + ("passed",), B + ("passed",)])
        self.run_tests([A + ("failed",), B + ("passed",)])   # 同じ中身のまま失敗へ
        self.run_tests([A + ("passed",), B + ("passed",)])   # 同じ中身のまま成功へ
        self.write("src/b.py", "x = 2\n")                       # 中身を変えた後の失敗は、候補にしない
        self.run_tests([A + ("passed",), B + ("failed",)])
        data = aggregate.aggregate(self.root, by="all")
        rows = data["diagnostics"]["unstable"]
        self.assertEqual(keyed(rows, "key", "count", "to_fail", "to_pass", "sessions"),
                         [("D7:tests.test_a::test_a", 2, 1, 1, 1)])
        self.assertIn("D7:tests.test_a::test_a", data["report_facts"]["diagnostics"])
        self.assertNotIn("D7:tests.test_b::test_b", data["report_facts"]["diagnostics"])
        text = aggregate.render(data, section="harness")
        self.assertIn("- 不安定なテストの候補（D7）1 件：", text)
        self.assertIn("  - `D7:tests.test_a::test_a`：成否の変化 2 回（失敗へ 1 回、成功へ 1 回）、1 セッション", text)

    def test_the_test_report_does_not_count_as_a_change_even_when_git_sees_it(self):
        """テストの結果のファイルが git に無視されていないと、実行のたびに dirty の中身が変わる。比べるときは外す。"""
        self.write(".gitignore", ".kiro/kiroku/data/\n")
        self.commit("結果のファイルを無視しない")
        self.run_tests([A + ("passed",)])
        self.run_tests([A + ("failed",)])
        events = [e for e in self.events() if e["type"] == "test_run"]
        self.assertIn(REPORT, events[-1]["dirty"])   # 結果のファイルが dirty に入っている
        self.assertNotEqual(events[-2]["dirty"][REPORT], events[-1]["dirty"][REPORT])
        rows = aggregate.aggregate(self.root, by="all")["diagnostics"]["unstable"]
        self.assertEqual(keyed(rows, "key", "to_fail"), [("D7:tests.test_a::test_a", 1)])

    def test_a_flip_whose_content_cannot_be_restored_is_not_a_candidate(self):
        self.write(".kiro/kiroku/config.json", json.dumps({"tests": [
            {"match": r"\bpytest\b", "report": REPORT, "format": "junit"}], "max_dirty_files": 0}))
        self.write("src/a.py", "x = 1\n")   # dirty が打ち切られる（max_dirty_files 0）
        self.run_tests([A + ("passed",)])
        self.run_tests([A + ("failed",)])
        self.assertTrue(self.events()[-1].get("dirty_truncated"))
        self.assertEqual(aggregate.aggregate(self.root, by="all")["diagnostics"]["unstable"], [])

    def test_no_test_configuration_means_no_lines_and_no_names(self):
        self.write(".kiro/kiroku/config.json", json.dumps({"tests": []}))
        data = aggregate.aggregate(self.root, by="all")
        self.assertNotIn("unstable", data["diagnostics"])
        self.assertEqual(diagnose.test_lines(data["diagnostics"]), [])


class StuckTest(Sandbox):
    def attempt(self, status, path="src/a.py"):
        self.write(path, "x = %r\n" % time.time())
        self.saved(path)
        self.run_tests([A + (status,)])

    def test_failures_that_survive_three_writes_are_a_candidate(self):
        self.run_tests([A + ("failed",)])
        for _ in range(3):
            self.attempt("failed")
        self.run_tests([A + ("failed",)])   # 書き込みの無い再実行は、試みに数えない
        data = aggregate.aggregate(self.root, by="all")
        rows = data["diagnostics"]["stuck"]
        self.assertEqual(keyed(rows, "key", "attempts", "count", "unfixed", "sessions"),
                         [("D8:tests.test_a::test_a", 3, 1, 1, 1)])
        self.assertIn("D8:tests.test_a::test_a", data["report_facts"]["diagnostics"])
        text = aggregate.render(data, section="harness")
        self.assertIn("失敗した回数が 3 回以上のもの（設定の stuck_fix_attempts）", text)
        self.assertIn("  - `D8:tests.test_a::test_a`：最多 3 回、1 セッション（うち、記録の中で通らないまま終わったもの 1）",
                      text)

    def test_two_attempts_are_below_the_first_threshold_and_the_setting_changes_it(self):
        self.run_tests([A + ("failed",)])
        self.attempt("failed")
        self.attempt("failed")
        self.attempt("passed")   # 通れば、そこで区切る
        self.attempt("failed")   # 次の失敗は、新しい続きの始まり
        self.assertEqual(aggregate.aggregate(self.root, by="all")["diagnostics"]["stuck"], [])
        self.write(".kiro/kiroku/config.json", json.dumps({"tests": [
            {"match": r"\bpytest\b", "report": REPORT, "format": "junit"}], "stuck_fix_attempts": 2}))
        rows = aggregate.aggregate(self.root, by="all")["diagnostics"]["stuck"]
        self.assertEqual(keyed(rows, "key", "attempts", "unfixed"), [("D8:tests.test_a::test_a", 2, 0)])

    def test_another_session_does_not_continue_the_streak(self):
        self.run_tests([A + ("failed",)])
        self.attempt("failed")
        self.attempt("failed")
        self.session = "sess_other"   # 別のセッションでの失敗は、同じ続きに数えない
        self.attempt("failed")
        self.assertEqual(aggregate.aggregate(self.root, by="all")["diagnostics"]["stuck"], [])

    def test_an_invalid_setting_falls_back_to_the_default(self):
        self.write(".kiro/kiroku/config.json", json.dumps({"tests": [
            {"match": r"\bpytest\b", "report": REPORT, "format": "junit"}], "stuck_fix_attempts": 0}))
        self.assertEqual(aggregate.aggregate(self.root, by="all")["diagnostics"]["stuck_min"], 3)


class CommitCheckTest(Sandbox):
    def setUp(self):
        super().setUp()
        time.sleep(1.1)   # setUp のコミット（記録の始まりより前）と、最初の記録を、別の秒にする

    def change(self, text):
        self.write("src/a.py", text)
        self.saved("src/a.py")

    def commit(self, message):
        super().commit(message)
        time.sleep(1.1)   # HEAD の履歴の時刻は秒まで。次の実行を、このコミットより後の秒にする

    def test_each_commit_is_compared_with_the_last_test_run_before_it(self):
        self.change("x = 0\n")          # 最初の記録。setUp のコミットは、記録の始まりより前なので数えない
        time.sleep(1.1)                  # 記録の始まりと同じ秒のコミットは数えないので、次の秒にする
        self.commit("テストの前")         # no_test
        self.change("x = 1\n")
        self.run_tests([A + ("passed",)])
        self.commit("確かめた中身")       # verified
        self.change("x = 2\n")
        self.run_tests([A + ("passed",)])
        self.change("x = 3\n")
        self.commit("テストの後に変えた")  # changed
        self.change("x = 4\n")
        self.run_tests([A + ("failed",)])
        self.commit("失敗したまま")       # failed
        data = aggregate.aggregate(self.root, by="all")
        commits = data["diagnostics"]["commits"]
        self.assertEqual([row["kind"] for row in commits["rows"]], ["no_test", "verified", "changed", "failed"])
        self.assertEqual(commits["counts"], {"verified": 1, "changed": 1, "failed": 1, "no_test": 1, "unknown": 0})
        self.assertIn("D9", data["report_facts"]["diagnostics"])
        line = next(l for l in diagnose.test_lines(data["diagnostics"], 12, data["health"]) if "`D9`" in l)
        self.assertIn("コミット 4 件の、直前のテストの記録。テストが通り、その時点の中身のままコミットしたもの 1 件、", line)
        self.assertIn("人が端末でしたコミットも数え", line)
        full = aggregate.render(data, section="harness")   # 全件の表示だけ、コミットごとの内訳を出す
        self.assertIn("：テストが通った後に変えたファイルを入れたもの", full)
        self.assertNotIn("：テストが通った後に変えたファイルを入れたもの", "\n".join(
            diagnose.test_lines(data["diagnostics"], 12, data["health"])))

    def test_a_test_and_a_commit_in_one_call_is_verified(self):
        """`pytest && git commit` の1回の呼び出し。記録は、コミットの後の HEAD と dirty で残る。"""
        self.change("x = 1\n")
        time.sleep(1.1)   # 記録の始まりと同じ秒のコミットは数えないので、次の秒にする
        self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash",
                   "tool_input": {"command": "pytest -q --junitxml=%s && git commit -am x" % REPORT}})
        time.sleep(0.02)
        self.write(REPORT, junit([A + ("passed",)]))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "テストと一緒に")
        self.shell("pytest -q --junitxml=%s && git commit -am x" % REPORT, 0)
        commits = aggregate.aggregate(self.root, by="all")["diagnostics"]["commits"]
        self.assertEqual([row["kind"] for row in commits["rows"]], ["verified"])

    def test_merges_and_commits_before_the_records_are_not_counted(self):
        self.git("checkout", "-q", "-b", "side")
        self.write("side.txt", "s\n")
        super().commit("side")
        self.git("checkout", "-q", "main")
        time.sleep(1.1)   # side のコミットを、記録の始まり（次の書き込み）より前の秒にする
        self.change("x = 1\n")
        self.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
        commits = aggregate.aggregate(self.root, by="all")["diagnostics"]["commits"]
        self.assertEqual(commits["total"], 0)   # side のコミットは記録の始まりより前、merge は数えない
        self.assertIn("この期間に、記録の始まりより後のコミットは無い",
                      "\n".join(diagnose.test_lines(aggregate.aggregate(self.root, by="all")["diagnostics"])))


class BlindTest(Sandbox):
    def test_nothing_is_counted_when_no_test_result_was_taken(self):
        self.shell("pytest -q", 0)   # 実行前のフックが無いので、結果を取り込めない
        data = aggregate.aggregate(self.root, by="all")
        self.assertTrue(data["health"]["tests"]["blind"])
        self.assertEqual(diagnose.test_lines(data["diagnostics"], 12, data["health"]),
                         ["- D7〜D9：この期間はテストの結果を取り込めていないので、数えていない（記録の健康診断）。"])


class FormatTest(SkeletonBase):
    """版14の骨組みに D7〜D9 が入り、版13までのレポートは、以前の検証値と骨組みのまま検査を通る。"""

    def flaky(self):
        self.run_tests([A + ("passed",)])
        self.run_tests([A + ("failed",)])
        self.run_tests([A + ("passed",)])

    def test_a_new_report_has_the_lines_and_names(self):
        self.flaky()
        path, text = self.new_report()
        self.assertTrue(text.startswith("<!-- kiroku-report:14 -->"))
        self.assertIn("  - `D7:tests.test_a::test_a`：成否の変化 2 回（失敗へ 1 回、成功へ 1 回）、1 セッション", text)
        self.assertIn('"D7:tests.test_a::test_a"', text)
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_a_report_of_the_thirteenth_format_still_passes(self):
        self.flaky()
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, THIRTEENTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % THIRTEENTH_FORMAT_VERSION)
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:13 -->"))
        self.assertNotIn("D7", text)
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_a_proposal_may_cite_a_new_name_but_not_an_unknown_one(self):
        self.flaky()
        path, text = self.new_report()
        filled = self.fill(text)
        one_step = ("### P2. 不安定なテストを隔離する\n\n- 観点：V3\n- 段：1→2\n"
                    "- 手がかり：`D7:tests.test_a::test_a`\n- 確かめ方：次の振り返りで D7 が出ない。\n")
        marker = skeleton.ONE_STEP_HEADING + "\n\n"
        start = filled.index(marker) + len(marker)
        cited = filled[:start] + one_step + filled[filled.index("\n", start):]
        done = self.check(path, cited)
        self.assertEqual(done.returncode, 0, done.stdout)
        done = self.check(path, cited.replace("`D7:tests.test_a::test_a`", "`D7:tests.test_b::test_b`"))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("集約に無い手がかり：D7:tests.test_b::test_b", done.stdout)
