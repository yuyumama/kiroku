"""版11：失敗の見出し、失敗でない終了、リポジトリの外への書き込み、記録の健康診断。

2026-12 の利用者の報告：ワークツリー（同じリポジトリの別の作業フォルダ）で作業するプロジェクトで、
テストの結果を1件も取り込めず、失敗の見出しがフォルダごとに割れ、書き込みが黙って捨てられていた。
レポートはそれを目立たせず、書き込みの後のテストの数（0件）が、確かめていないことの根拠に使われた。

データはすべて作り物です（実在のプロジェクトのパスやコマンドは使わない）。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_kiroku import KIT, Sandbox, aggregate
import test_skeleton
from test_skeleton import SkeletonBase   # 試験の本体を持たない基底クラス

commands = aggregate.commands
commands_v12 = aggregate.commands_v12
skeleton = aggregate.skeleton
LEDGER = os.path.join(KIT, "ledger.py")
REVIEW = os.path.join(KIT, "review.py")
TWELFTH_FORMAT_VERSION = "474613d"   # 版12の骨組みを作っていた main（#40・#41 の前）
TENTH_FORMAT_VERSION = "3b78ee6"   # 版10の骨組みを作っていた main（PR #33 のマージ。記録の健康診断を足す前）
# Kiro を起動したフォルダの外（ワークツリー）で動かしたテスト。後ろの展開（$PYTEST_ARGS）のため、版10の見出しは
# 先頭の3語（`cd /work/proj-wt1/api &&`）になり、ワークツリーごとに別の型に割れていた。
WORKTREE_RUN = "cd /work/proj-wt%d/api && uv run pytest $PYTEST_ARGS -q"
NEW_KEY = "tool:uv run pytest $PYTEST_ARGS -q"


class FailureKeyTest(unittest.TestCase):
    """失敗の見出し（commands.failure_key）。シェルは実行せず、文面だけから決める。"""

    def test_setup_parts_and_wrappers_are_not_the_heading(self):
        cases = {
            "cd /work/proj-wt1/frontend && CI=1 npx vitest run 2>&1 | tail -20": "npx vitest run",
            "cd /work/proj-wt2/services/api && uv run pytest $ARGS -q": "uv run pytest $ARGS -q",
            "export AWS_PROFILE=dev AWS_REGION=xx && aws s3 ls": "aws s3 ls",
            "cd specs/feature-x; grep -n foo design.md": "grep -n foo design.md",
            "timeout 600 uv run pytest tests/test_a.py -q": "uv run pytest tests/test_a.py -q",
            "sleep 90 && tail -3 /tmp/x.log": "tail -3 /tmp/x.log",
            "setsid nohup sh -c 'uv run pytest -q' > /tmp/t.log 2>&1 &": "uv run pytest -q",
            "env -i PATH=/bin make test": "make test",
            "time -p npm run build": "npm run build",
            "nice -n 10 make lint": "make lint",
            "cd /x && \\\n  uv run pytest -q": "uv run pytest -q",
            "npm run build 2>&1 | tail -20": "npm run build",
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(commands.failure_key(command), expected)

    def test_worktrees_of_the_same_command_share_one_heading(self):
        keys = {commands.failure_key("cd /work/proj-wt%d/api && uv run pytest -q 2>&1 | tail -5" % n)
                for n in range(1, 4)}
        self.assertEqual(keys, {"uv run pytest -q"})
        # 版10までの見出しは、フォルダの名前で割れていた。以前のレポートのために残す。
        self.assertEqual(commands.key("cd /work/proj-wt1/api && uv run pytest $ARGS -q"), "cd /work/proj-wt1/api &&")

    def test_values_of_assignments_are_not_in_the_heading(self):
        self.assertEqual(commands.failure_key("export TOKEN_ID=123456789012"), "export TOKEN_ID=…")
        self.assertEqual(commands.failure_key("A=1 make test V=3"), "make test V=…")
        self.assertNotIn("123456789012", commands.failure_key("export B=123456789012 && echo 'broken"))

    def test_a_command_made_only_of_setup_keeps_its_own_heading(self):
        self.assertEqual(commands.failure_key("sleep 90"), "sleep 90")
        self.assertEqual(commands.failure_key("cd /x"), "cd /x")

    def test_expansions_stay_as_written(self):
        """`ls $A` と `ls $B`、`*.txt` と `'*.txt'` は、意味の違う実行なので、同じ見出しにしない。"""
        keys = {commands.failure_key(c) for c in ("ls $A", "ls $B", "printf '%s\\n' *.txt", "printf '%s\\n' '*.txt'")}
        self.assertEqual(len(keys), 4)


class InlineScriptKeyTest(unittest.TestCase):
    """#41 の3：版13の失敗の見出し。版11〜版12の見出し（commands_v12）は、台帳と以前のレポートのために残す。"""

    DIGEST = "（中身 [0-9a-f]{8}）"

    def test_scripts_given_inline_are_told_apart_by_their_content(self):
        first = "python3 - <<'PY'\nimport sys\nsys.exit(1)\nPY"
        second = "python3 - <<'PY'\nprint(1)\nraise SystemExit(2)\nPY"
        self.assertRegex(commands.failure_key(first), "^python3 - <<…%s$" % self.DIGEST)
        self.assertNotEqual(commands.failure_key(first), commands.failure_key(second))
        self.assertEqual(commands.failure_key(first), commands.failure_key(first))   # 同じ中身は同じ見出し
        node = ("node -e 'const a = 1;\nprocess.exit(1)'", "node -e 'const b = 2;\nthrow new Error(1)'")
        self.assertRegex(commands.failure_key(node[0]), "^node -e …%s$" % self.DIGEST)
        self.assertNotEqual(commands.failure_key(node[0]), commands.failure_key(node[1]))
        self.assertRegex(commands.failure_key("node - <<'JS'\nprocess.exit(1)\nJS"), "^node - <<…%s$" % self.DIGEST)
        # 1行のコードは、これまでどおり書かれたまま。プログラムでないもの（cat）の heredoc は、中身を見出しにしない
        self.assertEqual(commands.failure_key("python3 -c 'print(1)'"), "python3 -c 'print(1)'")
        self.assertEqual(commands.failure_key("cat > out.txt <<'EOF'\nhello\nEOF"), "cat <<…")
        # 版12までは、中身の違う失敗を、プログラム名だけの1つの見出しにまとめていた
        self.assertEqual({commands_v12.failure_key(c) for c in (first, second)}, {"python3 -"})
        self.assertEqual({commands_v12.failure_key(c) for c in node}, {"node -e 'const"})

    def test_assignments_loops_and_conditions_are_not_the_heading(self):
        cases = {
            "for x in $(seq 3); do echo $x; done": "echo $x",
            'for f in *.py; do python3 -m py_compile "$f"; done': 'python3 -m py_compile "$f"',
            "[ -f x ] && make test": "make test",
            "test -d build || npm run build": "npm run build",
            "if [ -f x ]; then make test; fi": "make test",
            "V=$(git rev-parse HEAD)": "git rev-parse HEAD",
            "git commit -m \"$(cat <<'EOF'\nfix: x\nEOF\n)\"": "git commit -m …",
            "bash <<'EOF'\nnpm run build\nEOF": "npm run build",
            "grep -n 'key=\"a\"' config.xml": "grep -n key=… config.xml",   # 値を見出しに出さない（これまでどおり）
        }
        for command, heading in cases.items():
            self.assertEqual(commands.failure_key(command), heading, command)
        # 代入の後の、改行を含むスクリプト。版12では、代入の語だけを捨てた、プログラム名の無い見出しだった
        script = "COUNT=$(ls logs | wc -l); node -e 'const n = 1;\nprocess.exit(n)' \"$COUNT\""
        self.assertRegex(commands.failure_key(script), '^node -e …%s "\\$COUNT"$' % self.DIGEST)
        self.assertEqual(commands_v12.failure_key(script), "logs | wc")
        rows = "ROWS=$(wc -l < data.csv); ruby -e 'n = 1\nexit(n)' \"$ROWS\""
        self.assertRegex(commands.failure_key(rows), '^ruby -e …%s "\\$ROWS"$' % self.DIGEST)
        self.assertEqual(commands_v12.failure_key("for x in $(seq 3); do echo $x; done"), "for x in $ seq 3")


class NoMatchTest(unittest.TestCase):
    """終了コード1が「一致なし」「違いあり」「偽」を表すだけの実行（commands.no_match）。"""

    def test_exit_one_of_a_search_or_comparison_is_not_a_failure(self):
        for command in ("grep -n foo design.md", "rg foo src", "diff a.txt b.txt", "cmp a b", "test -f x",
                        "[ -f x ]", "git grep -n foo", "timeout 5 grep x f", "grep x f > out.txt", "grep x f;",
                        "export A=1 && grep foo f", "sleep 5 && grep -c passed log",
                        "make test; grep -c FAIL out.log", "make test || grep -c FAIL out.log"):
            with self.subTest(command=command):
                self.assertTrue(commands.no_match(command, 1))

    def test_errors_and_ambiguous_exits_stay_failures(self):
        """grep の2は誤り。パイプの中（pipefail の有無で意味が変わる）と、cd の後（cd の失敗も1）は決めない。"""
        for command, code in (("grep -n foo design.md", 2), ("cat log | grep ERROR", 1),
                              ("uv run pytest -q | grep FAILED", 1), ("cd /x && grep foo f", 1),
                              ("make test && grep -c FAIL out.log", 1), ("uv run pytest -q", 1),
                              ("git diff --quiet", 1), ("grep x f\nmore", 1)):
            with self.subTest(command=command):
                self.assertFalse(commands.no_match(command, code))


class OutsideWriteTest(Sandbox):
    """リポジトリの外への書き込みは、黙って捨てずに数える。このリポジトリのワークツリーの中は、記録する。"""

    def worktree(self):
        place = self.root + "-wt"
        self.addCleanup(shutil.rmtree, place, ignore_errors=True)
        self.git("worktree", "add", "-b", "wt", place)
        return place

    def write_tool(self, path):
        return self.hook({"hook_event_name": "PostToolUse", "tool_name": "fs_write", "tool_input": {"path": path}})

    def test_writes_outside_the_repository_are_counted_and_worktree_writes_are_recorded(self):
        place = self.worktree()
        inside_tree = os.path.join(place, "src", "app.py")
        os.makedirs(os.path.dirname(inside_tree))
        Path(inside_tree).write_text("x = 1\n", encoding="utf-8")
        elsewhere = tempfile.mkdtemp(prefix="kiroku-elsewhere-")
        self.addCleanup(shutil.rmtree, elsewhere, ignore_errors=True)
        loose = os.path.join(elsewhere, "note.txt")
        Path(loose).write_text("x\n", encoding="utf-8")
        for path in (inside_tree, inside_tree, loose):   # 同じファイルへの2回の書き込みは、1ファイルに数える
            done = self.write_tool(path)
            self.assertEqual((done.returncode, done.stdout), (0, ""))   # 記録の処理は、何も出さずに 0 で終わる
        outside = [e for e in self.events() if e["type"] == "write_outside"]
        self.assertEqual(len(outside), 1)
        self.assertNotIn("worktree", outside[0])
        written = [e for e in self.events() if e["type"] == "write"]
        self.assertEqual({(e["worktree"], e["path"]) for e in written}, {("../" + os.path.basename(place), "src/app.py")})
        data = aggregate.aggregate(self.root)
        self.assertEqual(data["health"]["outside"], {"files": 1, "sessions": 1, "worktree_files": 0, "worktrees": 0,
                                                     "temp_files": 0})
        self.assertEqual(data["health"]["worktrees"], {"files": 1, "worktrees": 1})
        text = aggregate.render(data)
        self.assertIn("リポジトリの外のファイルへの書き込み：1 ファイル（1 セッション）。kiroku は", text)
        self.assertIn("- ワークツリーの中の書き込み：1 ファイル（ワークツリー 1 個）。主のフォルダの書き込みと同じく"
                      "記録しています。", text)


class FailureCountTest(Sandbox):
    """集約：版11の見出しで型を作り、失敗でない終了は数えない。版10のレポートの検査には、以前の数え方を残す。"""

    def setUp(self):
        super().setUp()
        for session, place in (("sess_a", "/work/proj-wt1/api"), ("sess_b", "/work/proj-wt2/api")):
            self.session = session
            self.shell("cd %s && make check $FLAGS" % place, 2)
            self.shell("grep -n TODO notes.md", 1)

    def test_one_type_across_worktrees_and_no_match_exits_are_counted_apart(self):
        data = aggregate.aggregate(self.root)
        groups = {(r["command_key"], r["count"], r["sessions"]) for r in data["tool_failures"]}
        self.assertEqual(groups, {("make check $FLAGS", 2, 2)})
        self.assertEqual(data["no_match_exits"], 2)
        self.assertIn("grep の一致なしなど、終了コードが失敗を表さない実行 2 回は、失敗に数えていません。",
                      aggregate.render(data))
        self.assertEqual(sum(p["tool_failures"] for p in data["periods"].values()), 2)

    def test_reports_up_to_the_tenth_format_keep_the_earlier_types(self):
        data = aggregate.as_version(aggregate.aggregate(self.root), 10)
        self.assertEqual(set(data["report_facts"]["targets"]),
                         {"tool:cd /work/proj-wt1/api &&", "tool:cd /work/proj-wt2/api &&",
                          "tool:grep -n TODO notes.md"})
        self.assertIsNone(data["health"])


class HealthReportTest(SkeletonBase):
    """レポート：記録の健康診断は、まとめより前の行と、記録の不足の前の節に、スクリプトが書く。"""

    def outside_runs(self):
        """テストを、Kiro を起動したフォルダの外で動かした。結果のファイルは、見ている場所に書かれない。"""
        for number, session in enumerate(("sess_a", "sess_b"), 1):
            self.session = session
            self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash",
                       "tool_input": {"command": WORKTREE_RUN % number}})
            self.shell(WORKTREE_RUN % number, 1)

    def test_the_header_says_first_that_no_test_result_was_taken_in(self):
        self.outside_runs()
        path, text = self.new_report()
        self.assertTrue(text.startswith(skeleton.MARK))
        header = text.split(skeleton.SUMMARY_HEADING)[0]
        self.assertIn("- 記録の健康診断：テストの結果を1件も取り込めていない（下の「記録の健康診断」）", header)
        order = [text.index(h) for h in ("## ハーネスの診断", "## 記録の健康診断", "## 記録の不足、確認事項")]
        self.assertEqual(order, sorted(order))
        # 版13から、結果不明の内訳を書く（#39 の7）。`uv run pytest …` は、ランナーを外した起動先でテストの実行
        self.assertIn("結果を取り込めたもの 0 件、結果不明 2 件。結果不明の内訳は、テストの実行 2 件（多い理由："
                      "`report_not_found` 2 件）。", text)
        self.assertIn("この期間は、テストの結果を1件も取り込めていません。", text)
        # 0件と書くと、確かめていないことの根拠に読まれる。数を出さず、数えていないと書く。
        self.assertIn("この期間はテストの結果を取り込めていないので、書き込みの後のテストは数えていない", text)
        self.assertNotIn("最後の書き込みの後に同じターンでテスト実行の記録があるもの", text)
        self.assertIn('"%s": {"count": 2, "sessions": 2}' % NEW_KEY, text)
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_no_gap_is_said_plainly_and_single_failures_are_folded(self):
        path, text = self.new_report()
        self.assertIn("- 記録の健康診断：記録の欠けは見つかっていない（下の「記録の健康診断」）", text)
        self.assertIn("- テストの結果：テストの記録設定に当たる実行は、この期間にありません。", text)
        self.assertIn("- リポジトリの外のファイルへの書き込み：なし。", text)
        self.assertIn("- このほか、1回だけのツール失敗とタイムアウト：1 種類（一覧は `aggregate.py --section tools`）。", text)
        self.assertNotIn("- `tool:make test`：1 回", text)
        self.assertIn('"tool:make test": {"count": 1, "sessions": 1}', text)   # 検証値と対象の型には残る
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_the_debug_section_gets_the_gap_from_the_script(self):
        self.outside_runs()
        done = self.cli("--since", "7d", "--new-report", "--debug")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertIn("- 記録の健康診断の欠け：テストの結果を1件も取り込めていない。", text)
        # 版13から（#41）：欠けがあるのに、不具合の候補が「なし」だけなら不一致。見立てを候補として書かせる。
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("記録の健康診断に欠けがあります", done.stdout)
        slots = list(skeleton.SLOT.finditer(text))
        last = slots[-1]   # デバッグの節は末尾にあるので、最後の欄がそれ
        explained = text[:last.start()] + self.GAP_BUG + text[last.end():]
        done = self.check(path, self.fill(explained))
        self.assertEqual(done.returncode, 0, done.stdout)
        # 版12までのレポートは、作ったときの規則のまま（「なし」だけで通る）。版13で、テストの実行の数え方と健康診断の
        # 文面を変えたので（#39）、目印を書き換えた文章ではなく、版12のスクリプトで作ったレポートで確かめる。
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, TWELFTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % TWELFTH_FORMAT_VERSION)
        old = self.cli("--since", "7d", "--new-report", "--debug", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:12 -->"))
        self.assertIn("- 記録の健康診断の欠け：テストの結果を1件も取り込めていない。", text)
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)

    GAP_BUG = ("### B1. テストの結果を取り込めていない\n\n"
               "- 現象：テストの記録設定に当たる実行の結果を、1件も取り込めていない。\n"
               "- 期待：設定した場所の結果のファイルから、結果を取り込む。\n"
               "- 根拠：原因は分からない。テストを、Kiro を起動したフォルダの外で動かしたのかもしれない。\n"
               "- 再現の手がかり：ワークツリーでテストを動かし、振り返りの記録の健康診断を見る。\n"
               "- 確度：推定\n"
               "- 影響：書き込みの後のテストの数を出せない。")

    def test_practice_signs_do_not_use_the_after_writes_count_without_test_results(self):
        self.write("tests/test_app.py", "def test_app():\n    pass\n")   # テストがある（BP-S2 が当てはまる）
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "直してください"})
        self.write("src/app.py", "x = 1\n")
        self.saved("src/app.py")

        def signs():
            items = aggregate.aggregate(self.root)["practices"]["items"]
            return next(row for row in items if row["id"] == "BP-S2")["signals"]

        self.assertTrue(any("書き込みのあったターン" in sign for sign in signs()))
        self.outside_runs()
        self.assertFalse(any("書き込みのあったターン" in sign for sign in signs()))

    def test_review_summary_counts_the_gaps(self):
        self.outside_runs()
        self.shell("grep -n TODO notes.md", 1)
        summary = self.cli(script=REVIEW).stdout
        self.assertIn("- 失敗に数えなかった終了（grep の一致なしなど）：1 回", summary)
        self.assertIn("- テストの記録設定に当たる実行：2 件（結果を取り込めたもの 0、結果不明 2）", summary)
        self.assertIn("- リポジトリの外のファイルへの書き込み：0 ファイル（うち、このリポジトリのワークツリーの中 0）", summary)

    def test_tenth_format_report_from_the_previous_version_still_passes_and_is_tracked(self):
        """版10（記録の健康診断を足す前の main）で作り、検査を通ったレポートが、更新しただけで不一致にならない。

        その案の対象の型は、版10の見出しのまま追い、今の見出しを添えて表示する。
        """
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, TENTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % TENTH_FORMAT_VERSION)
        self.outside_runs()
        self.shell("grep -n TODO notes.md", 1)   # 版10は、失敗に数えていた
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:10 -->"))
        self.assertIn('"tool:cd /work/proj-wt1/api &&": {"count": 1, "sessions": 1}', text)
        self.assertIn('"tool:cd /work/proj-wt2/api &&": {"count": 1, "sessions": 1}', text)
        self.assertIn('"tool:grep -n TODO notes.md"', text)
        proposal = ("### P1. テストの動かし方を直す\n\n- 対象の型：`tool:cd /work/proj-wt1/api &&`\n"
                    "- 対象のファイル：`.kiro/steering/testing.md`\n"
                    "- 引用（ファイル）：`.kiro/steering/testing.md`「テストは make test で実行する。」\n- 変更の内容：…")
        filled = skeleton.SLOT.sub("なし", self.propose(text, proposal)).replace(
            skeleton.slot("確認済み／未確認"), "確認済み")
        path.write_text(filled, encoding="utf-8")
        before = self.cli("--check-report", str(path), script=str(scripts / "aggregate.py"))
        self.assertEqual(before.returncode, 0, before.stdout)
        after = self.cli("--check-report", str(path))
        self.assertEqual(after.returncode, 0, after.stdout)
        self.assertEqual(self.cli("adopt", "P1", script=LEDGER).returncode, 0)
        data = aggregate.aggregate(self.root)
        tracked = data["adopted"][0]
        self.assertEqual((tracked["target"], tracked["before"]), ("tool:cd /work/proj-wt1/api &&", 1))
        self.assertEqual(tracked["now"], [NEW_KEY])
        self.assertIn("今の見出しでは `%s`" % NEW_KEY, aggregate.render(data))
        # 更新の後に作るレポートは版11。今の見出しで、一致なしの grep は入らない。
        newer, made = self.new_report()
        self.assertTrue(made.startswith(skeleton.MARK))
        self.assertIn('"%s": {"count": 2, "sessions": 2}' % NEW_KEY, made)
        self.assertNotIn('"tool:grep -n TODO notes.md"', made)

    def test_types_in_the_eleventh_format_are_tracked_with_the_new_heading(self):
        self.outside_runs()
        path, text = self.new_report()
        proposal = PROPOSAL_FOR % NEW_KEY
        done = self.check(path, skeleton.SLOT.sub("なし", self.propose(text, proposal)).replace(
            skeleton.slot("確認済み／未確認"), "確認済み"))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(self.cli("adopt", "P1", script=LEDGER).returncode, 0)
        tracked = aggregate.aggregate(self.root)["adopted"][0]
        self.assertEqual((tracked["target"], tracked["before"], tracked["now"]), (NEW_KEY, 2, []))

    def test_twelfth_format_report_keeps_its_headings_diagram_and_table(self):
        """版12（#41 の前の main）で作り、検査を通ったレポートが、更新しただけで不一致にならない。

        版12では、中身の違う heredoc の失敗が1つの見出し（`python3 -`）にまとまり、ツリー図の行が1行ずつ D2 の
        候補になり、skill の付属のファイルが比較表に1行ずつ並び、前回の未判断の案の節の見出しは
        「引き継がなかった案」だった。版12のレポートの検証値と、台帳の対象の型は、版12の作り方で数える。
        """
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, TWELFTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % TWELFTH_FORMAT_VERSION)
        for session, body in (("sess_a", "import sys\nsys.exit(1)"), ("sess_b", "print(1)\nraise SystemExit(2)")):
            self.session = session
            self.shell("python3 - <<'PY'\n%s\nPY" % body, 1)
        self.write(".kiro/skills/add-category/references/steps.md", "手順\n")
        self.write(".kiro/skills/add-category/scripts/check.py", "")
        self.write(".kiro/steering/folders.md", "```text\nnotes/\n├── drafts/\n└── todo.md\n```\n")
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:12 -->"))
        self.assertIn('"tool:python3 -": {"count": 2, "sessions": 2}', text)
        self.assertIn("\n## 引き継がなかった案\n", text)
        self.assertIn("| `.kiro/skills/add-category/references/steps.md` | あり |", text)
        self.assertIn("D2:.kiro/steering/folders.md:drafts/", text)
        filled = skeleton.SLOT.sub("なし", self.propose(text, PROPOSAL_FOR % "tool:python3 -")).replace(
            skeleton.slot("確認済み／未確認"), "確認済み")
        path.write_text(filled, encoding="utf-8")
        before = self.cli("--check-report", str(path), script=str(scripts / "aggregate.py"))
        self.assertEqual(before.returncode, 0, before.stdout)
        after = self.cli("--check-report", str(path))
        self.assertEqual(after.returncode, 0, after.stdout)
        # 台帳：版12のレポートの対象の型（tool:python3 -）は、版12の見出しで数え、今の見出しを添える
        self.assertEqual(self.cli("adopt", "P1", script=LEDGER).returncode, 0)
        tracked = aggregate.aggregate(self.root)["adopted"][0]
        self.assertEqual((tracked["target"], tracked["before"]), ("tool:python3 -", 2))
        self.assertEqual(len(tracked["now"]), 2, tracked["now"])
        self.assertTrue(all(key.startswith("tool:python3 - <<…（中身 ") for key in tracked["now"]), tracked["now"])
        # 更新の後に作るレポートは版13で、今の見出し・ツリー図・表で書く
        newer, made = self.new_report()
        self.assertTrue(made.startswith(skeleton.MARK))
        facts = made.split("```kiroku-facts", 1)[1]
        self.assertNotIn('"tool:python3 -"', facts)
        self.assertEqual(facts.count('"tool:python3 - <<…（中身 '), 2)
        self.assertIn("\n## 前回の未判断の案\n", made)
        self.assertNotIn("## 引き継がなかった案", made)
        self.assertIn("| `.kiro/skills/add-category/SKILL.md`（付属のファイル 2 個） | あり |", made)
        self.assertNotIn("references/steps.md` | あり", made)
        self.assertIn("D2:.kiro/steering/folders.md:notes/", made)
        self.assertNotIn("D2:.kiro/steering/folders.md:drafts/", made)
        done = self.check(newer, self.fill(made))
        self.assertEqual(done.returncode, 0, done.stdout)


PROPOSAL_FOR = ("### P1. テストの動かし方を直す\n\n- 対象の型：`%s`\n- 対象のファイル：`.kiro/steering/testing.md`\n"
                "- 引用（ファイル）：`.kiro/steering/testing.md`「テストは make test で実行する。」\n- 変更の内容：…")


if __name__ == "__main__":
    unittest.main()
