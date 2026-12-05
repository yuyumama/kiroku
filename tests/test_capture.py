"""テストの結果をどれだけ取り込めたかを、記録の健康診断と D5 に出す（#39、骨組みの版13）。

テストの結果を取り込めない実行が大半でも、1件でも取り込めると、冒頭は「記録の欠けは見つかっていない」になり、
D5 と兆しは、前置きやランナー（`poetry run pytest` など）で動かしたテストを数えなかった。結果不明の内訳
（テストの実行か、名前への言及か）、裏に回したテスト（末尾の `&`）、一時フォルダへの書き込み、更新の前と後の
記録の混ざり、重なりで保留した実行の相手も、読み分けられなかった。

データはすべて作り物です（実在のプロジェクトのパスやコマンドは使わない）。末尾の `&` で裏に回したときの
フックの入力と、一時フォルダへの書き込みで Kiro が渡すパスは、Kiro の実機では未検証。
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_kiroku import KIT, REPORT, aggregate, junit, record
import test_health   # テストのクラスは名前で取り込まない（取り込むと、そのテストがここでも走る）
import test_skeleton
from test_skeleton import SkeletonBase

commands = aggregate.commands
diagnose = aggregate.diagnose
skeleton = aggregate.skeleton
DOCTOR = os.path.join(KIT, "doctor.py")
PATTERNS = (r"\bpytest\b", r"\bvitest\b", r"\bjest\b")
RUNNER_RUN = "cd packages/a && poetry run pytest -q"


class RunTargetTest(unittest.TestCase):
    """起動先で、テストの実行と、テストへの言及を見分ける（commands.runs_test。#39 の2）。"""

    def test_wrapped_and_runner_commands_are_runs(self):
        # #39 の表の書き方と、rtk のイシュー 1205 が挙げた場合（--、--with、uvx --from、入れ子）
        for command in ("pytest -q", "cd packages/a && pytest -q", "poetry run pytest -q", "pdm run pytest",
                        "pnpm exec vitest run", "bunx vitest run", "timeout 600 pytest -q",
                        "pytest -q 2>&1 | tail -20", RUNNER_RUN, "uv run -- pytest",
                        "uv run --with pytest-cov pytest", "uvx --from pytest-x pytest", "uv run uv run pytest",
                        "uv run python -m pytest", "npx --yes jest --ci", "npm exec -- vitest", "pnpm -r exec jest",
                        "pnpm --filter web exec vitest", "stdbuf -oL pytest -q", "stdbuf -o L pytest -q",
                        "PYTHONPATH=. pytest", "env CI=1 poetry run pytest", "uv tool run pytest",
                        "poetry -C api run pytest", "pdm run -k pre pytest", "bunx --cwd web vitest"):
            self.assertTrue(commands.runs_test(command, PATTERNS), command)

    def test_mentions_and_shell_strings_are_not_runs(self):
        for command in ("cat pytest-output.log", "grep -c passed pytest-output.log", "echo pytest",
                        "uv run --with pytest-cov python tools/report.py",   # オプションの値は照合しない
                        "npx -c 'jest --ci'", "pnpm exec -c 'vitest run'", "bash -c 'pytest -q'",
                        "uv add --dev pytest", "pip install pytest", "git commit -m 'fix pytest'",
                        "uv run $FLAGS pytest"):   # 展開を含む語は、値かコマンドかを決められない（数え漏れになる）
            self.assertFalse(commands.runs_test(command, PATTERNS), command)

    def test_a_config_written_with_the_runner_still_matches(self):
        self.assertTrue(commands.runs_test("uv run --with pytest-cov pytest -q", (r"uv run pytest",)))
        self.assertTrue(commands.runs_test("npx jest --ci", (r"^npx jest",)))

    def test_a_trailing_ampersand_without_wait_is_the_background(self):
        for command in ("pytest -q > /tmp/x.log 2>&1 &", "nohup pytest -q > out.log 2>&1 & echo $!",
                        "pytest -q |& tee out.log &", "cd api && pytest -q &", "setsid pytest -q &"):
            self.assertTrue(commands.background_test(command, PATTERNS), command)
        for command in ("pytest -q & wait", "pytest -q &> out.log", "sleep 100 & pytest -q", "pytest -q",
                        "pytest a & pytest b & wait"):
            self.assertFalse(commands.background_test(command, PATTERNS), command)


class CaptureTest(SkeletonBase):
    def pre(self, command, **tool_input):
        return self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash",
                          "tool_input": dict({"command": command}, **tool_input)})

    def turn(self, number, command=None):
        """発話、書き込み、テストの実行の1ターン。command が無ければ、結果を取り込める実行にする。"""
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "直してください %d" % number})
        self.write("src/app_%d.py" % number, "x = %d\n" % number)
        self.saved("src/app_%d.py" % number)
        if command is None:
            self.run_tests([("T", "t%d" % number, "passed")])
        else:
            self.pre(command)
            self.shell(command, 0)

    def mostly_untaken(self):
        """#39 の1・2の再現：10件のターンのうち、結果を取り込めたのは最初の1件だけ。"""
        self.turn(0)
        for number in range(1, 10):
            self.turn(number, RUNNER_RUN)
        gaps = [e for e in self.events() if e["type"] == "test_run" and e["results"] is None]
        self.assertEqual({(e.get("matched"), e.get("note")) for e in gaps}, {("text", "report_stale")})

    def state(self):
        path = self.data / "state.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def summary(self):
        done = self.cli("--since", "7d", "--section", "summary")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def test_one_taken_run_in_ten_is_in_the_header_and_runner_runs_are_counted(self):
        self.mostly_untaken()
        path, text = self.new_report()
        header = text.split(skeleton.SUMMARY_HEADING)[0]
        self.assertIn("- 記録の健康診断：テストの結果を取り込めたのは、テストの実行 10 件のうち 1 件"
                      "（下の「記録の健康診断」）", header)
        self.assertIn("書き込みのあったターン 10 件のうち、最後の書き込みの後に同じターンでテスト実行の記録が"
                      "あるもの 10 件", text)
        self.assertIn('"test_runs": 10,', text)
        self.assertIn("結果不明 9 件。結果不明の内訳は、テストの実行 9 件（多い理由：`report_stale` 9 件）。", text)
        self.assertIn("結果不明のテストの実行のうち 9 件は `report_stale`", text)
        self.assertIn("`aggregate.py --section summary`", text)
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)
        # 要約では、文面での一致を、ランナーを外した起動先で実行と決め直したことを添える
        self.assertIn("（前置きやランナーを外した起動先がテストに当たるので、テストの実行に数える）", self.summary())

    def test_a_twelfth_format_report_is_checked_with_the_counts_of_its_time(self):
        """版12（#39 の前）で作り、検査を通ったレポートが、更新しただけで不一致にならない。"""
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, test_health.TWELFTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % test_health.TWELFTH_FORMAT_VERSION)
        self.mostly_untaken()
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:12 -->"))
        self.assertIn("- 記録の健康診断：記録の欠けは見つかっていない", text)   # 版12の数え方のまま
        self.assertIn('"test_runs": 1,', text)
        self.assertIn("あるもの 1 件", text)
        path.write_text(self.fill(text), encoding="utf-8")
        before = self.cli("--check-report", str(path), script=str(scripts / "aggregate.py"))
        self.assertEqual(before.returncode, 0, before.stdout)
        after = self.cli("--check-report", str(path))
        self.assertEqual(after.returncode, 0, after.stdout)

    def test_unknown_results_are_split_into_runs_background_and_mentions(self):
        # JUnit を書かないテスト（設定の場所のレポートは古いまま）と、ログを読むだけのコマンド（#39 の7）
        self.write(REPORT, junit([("T", "old", "passed")]))
        for command in ("pytest -q", "cat pytest-output.log", "grep -c passed pytest-output.log",
                        "pytest -q tests/test_a.py", "nohup pytest -q > out.log 2>&1 &"):
            self.pre(command)
            self.shell(command, 0)
        health = aggregate.aggregate(self.root)["health"]["tests"]
        self.assertEqual((health["taken"], health["runs"], health["background"], health["mentions"]), (0, 2, 1, 2))
        lines = "\n".join(diagnose.health_lines(aggregate.aggregate(self.root)["health"]))
        self.assertIn("結果不明 5 件。結果不明の内訳は、テストの実行 2 件（多い理由：`report_stale` 2 件）、"
                      "裏で起動したテスト 1 件（終わる前に記録したので、結果を読んでいない）、"
                      "文面だけで一致したコマンド 2 件（テストの名前に触れただけのものを含む）。", lines)
        self.assertIn("結果不明のテストの実行のうち 2 件は `report_stale`", lines)
        self.assertIn("テストを裏に回さずに動かします。", lines)
        summary = self.summary()
        self.assertEqual(summary.count("（文面で一致。テストの実行か、名前への言及かは未確認）"), 2)
        self.assertEqual(summary.count("（バックグラウンドで起動。"), 1)

    def test_a_test_put_in_the_background_with_an_ampersand_is_not_read(self):
        command = "pytest -q > /tmp/kiroku-run.log 2>&1 &"
        self.pre(command)
        self.shell(command, 0)
        started = self.events()[-1]
        self.assertEqual((started["results"], started["note"], started.get("background")),
                         (None, "background_not_finished", True))
        marks = [s for s in self.state()["test_starts"].values() if s.get("background")]
        self.assertEqual(len(marks), 1)   # 裏の処理は、これからレポートを書く可能性がある
        # 裏の処理がまだ書いていない間に、通常の実行がレポートを書いた。重なりで保留し、相手は裏で起動した実行（#39 の8）
        self.pre("pytest -x")
        time.sleep(0.02)
        self.write(REPORT, junit([("T", "foreground", "passed")]))
        self.shell("pytest -x", 0)
        held = self.events()[-1]
        self.assertEqual((held["results"], held["note"]), (None, "ambiguous_test_run"))
        self.assertEqual(held["overlap_with"], [started["started_at"]])
        self.assertIn("ambiguous_test_run（重なった相手：裏で起動した実行 1 件）", self.summary())
        # wait で終わりを待つなら、裏ではない
        self.assertFalse(commands.background_test("pytest -q & wait", PATTERNS))

    def test_the_header_counts_test_runs_as_the_breakdown_and_the_periods_do(self):
        """冒頭の「テストの実行 N 件」は、内訳と期間の表の「テストの実行」と同じ数え方（裏で起動したテストは別に書く）。"""
        self.turn(0)                                      # 取り込めた実行
        self.turn(1, "nohup pytest -q > out.log 2>&1 &")   # 裏で起動したテスト
        data = aggregate.aggregate(self.root)
        self.assertEqual(diagnose.health_problems(data["health"]), ["裏で起動したテスト 1 件の結果を読んでいない"])
        self.turn(2, RUNNER_RUN)                          # 結果を取り込めなかったテストの実行
        data = aggregate.aggregate(self.root)
        self.assertEqual(diagnose.health_problems(data["health"]),
                         ["テストの結果を取り込めたのは、テストの実行 2 件のうち 1 件",
                          "裏で起動したテスト 1 件の結果を読んでいない"])
        self.assertEqual(sum(row["test_runs"] for row in data["periods"].values()), 2)
        self.assertEqual(data["report_facts"]["test_runs"], 2)
        lines = "\n".join(diagnose.health_lines(data["health"]))
        self.assertIn("結果を取り込めたもの 1 件、結果不明 2 件。結果不明の内訳は、テストの実行 1 件", lines)
        self.assertIn("- 記録の健康診断：テストの結果を取り込めたのは、テストの実行 2 件のうち 1 件。"
                      "裏で起動したテスト 1 件の結果を読んでいない（下の「記録の健康診断」）",
                      diagnose.health_summary(data["health"]))

    def test_an_old_record_of_an_ampersand_run_is_read_as_the_background(self):
        """更新の前の記録（文面だけの一致、report_stale）も、集約のときに裏の実行と決め直し、実行に数えない。"""
        moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
        old = {"type": "test_run", "v": 2, "ts": moment.isoformat().replace("+00:00", "Z"), "session_id": "sess_old",
               "command": "nohup pytest -q > out.log 2>&1 &", "exit_code": 0, "head": None, "dirty": [],
               "results": None, "test_files": {}, "matched": "text", "note": "report_stale"}
        self.data.mkdir(parents=True, exist_ok=True)
        with open(self.data / "events.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(old) + "\n")
        data = aggregate.aggregate(self.root)
        self.assertEqual(sum(row["test_runs"] for row in data["periods"].values()), 0)
        self.assertEqual(data["health"]["tests"]["background"], 1)
        self.assertEqual(data["test_result_gaps"][0]["kind"], "background")
        # 版12までのレポートの検査では、そのころの数え方（数えない）のまま
        self.assertEqual(sum(row["test_runs"] for row in aggregate.as_version(data, 12)["periods"].values()), 0)

    def test_a_cancelled_background_run_leaves_no_mark(self):
        """起動したと分からない呼び出し（終了コード -1）は、裏の処理が残る印にしない。"""
        self.pre("pytest -q", run_in_background=True)
        self.hook({"hook_event_name": "PostToolUse", "tool_name": "execute_bash",
                   "tool_input": {"command": "pytest -q", "run_in_background": True},
                   "tool_response": "Output:\nThe user cancelled the tool call.\n\n\nExit Code: -1"})
        self.assertEqual(self.state().get("test_starts"), {})

    def test_the_partner_of_an_overlap_is_told_apart(self):
        """重なりで保留した実行の相手が、実行後のフックが来なかった実行か、同時に動いた実行かを要約に出す（#39 の8）。"""
        self.pre("pytest -k first")   # 実行後のフックが来ない
        self.pre("pytest -k second")
        time.sleep(0.02)
        self.write(REPORT, junit([("T", "second", "passed")]))
        self.shell("pytest -k second", 0)
        self.hook({"hook_event_name": "Stop"})   # ターンの終わりに、来なかった実行を閉じる
        self.pre("pytest -k third")
        self.pre("pytest -k fourth")
        time.sleep(0.02)
        self.write(REPORT, junit([("T", "fourth", "passed")]))
        self.shell("pytest -k third", 0)
        self.shell("pytest -k fourth", 0)
        held = [e for e in self.events() if e["type"] == "test_run"]
        self.assertEqual([e["note"] for e in held], ["ambiguous_test_run"] * 3)
        self.assertTrue(all(len(e["overlap_with"]) == 1 for e in held))
        summary = self.summary()
        self.assertEqual(summary.count("（重なった相手：実行後のフックが来なかった実行 1 件）"), 1)
        self.assertEqual(summary.count("（重なった相手：同時に動いた実行 1 件）"), 2)

    def test_records_carry_the_kit_and_mixed_versions_show_the_since_command(self):
        moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)
        old = {"type": "prompt", "v": 2, "ts": moment.isoformat().replace("+00:00", "Z"), "session_id": "sess_old"}
        self.data.mkdir(parents=True, exist_ok=True)
        with open(self.data / "events.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(old) + "\n")   # 更新の前の版が書いた行（版の印が無い）
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "直してください"})
        new = self.events()[-1]
        self.assertEqual(new["kit"], record.fingerprint(KIT))
        first = min(e["ts"] for e in self.events() if e.get("kit"))
        lines = "\n".join(diagnose.health_lines(aggregate.aggregate(self.root)["health"]))
        self.assertIn("- 記録した kiroku の版：この期間の記録を書いた kiroku の版は 2 個です（版の印の無い、印を入れる前の版の"
                      "記録 1 件を含む）。いちばん新しい版 `%s` の最初の記録は %s です。更新の後の記録だけで確かめるときは、"
                      "`aggregate.py --since %s` で期間を区切ります。" % (new["kit"], first, first), lines)
        # 示した --since で区切ると、1つの版の記録だけになり、この行は出ない
        done = self.cli("--since", first, "--section", "summary")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("## 記録の健康診断", done.stdout)
        self.assertNotIn("記録した kiroku の版", done.stdout)

    def test_writes_in_the_temp_folder_are_not_a_gap(self):
        scratch = Path(os.path.realpath(tempfile.mkdtemp(prefix="kiroku-scratch-")))   # 一時フォルダ（TMPDIR）
        elsewhere = Path(os.path.realpath(tempfile.mkdtemp(prefix="kiroku-elsewhere-")))   # 別のリポジトリなど
        for place in (scratch, elsewhere):
            self.addCleanup(shutil.rmtree, place, ignore_errors=True)
            (place / "work.txt").write_text("x\n", encoding="utf-8")
            self.hook({"hook_event_name": "PostToolUse", "tool_name": "fs_write",
                       "tool_input": {"path": str(place / "work.txt")}})
        self.assertEqual(len([e for e in self.events() if e["type"] == "write_outside"]), 2)
        with mock.patch.dict(os.environ, {"TMPDIR": str(scratch)}), mock.patch.object(aggregate.tempfile, "tempdir", None):
            health = aggregate.aggregate(self.root)["health"]
        self.assertEqual((health["outside"]["files"], health["outside"]["temp_files"]), (1, 1))
        self.assertEqual(diagnose.health_problems(health),
                         ["リポジトリの外のファイルへの書き込み（1 ファイル）を記録していない"])
        self.assertIn("- 一時フォルダへの書き込み：1 ファイル。作業用のファイルとみなし、記録の欠けに数えていません。",
                      diagnose.health_lines(health))
        # リポジトリを置いた場所（ここでは /tmp の下）そのものは、一時フォルダとみなさない
        self.assertNotIn(os.path.normcase(os.path.dirname(self.root)), aggregate.temp_roots(self.root))

    def test_the_check_uses_the_temp_folders_of_the_time_the_skeleton_was_made(self):
        """一時フォルダの場所は、環境変数（TMPDIR など）で変わる。骨組みを作った環境と違う環境で検査しても、
        スクリプトが書いた行は変わらない（骨組みを作った時点の場所を state に控え、検査はそれを使う）。"""
        scratch = Path(os.path.realpath(tempfile.mkdtemp(prefix="kiroku-scratch-")))
        elsewhere = Path(os.path.realpath(tempfile.mkdtemp(prefix="kiroku-elsewhere-")))
        for place in (scratch, elsewhere):
            self.addCleanup(shutil.rmtree, place, ignore_errors=True)
        (scratch / "work.txt").write_text("x\n", encoding="utf-8")
        self.hook({"hook_event_name": "PostToolUse", "tool_name": "fs_write",
                   "tool_input": {"path": str(scratch / "work.txt")}})
        with mock.patch.dict(os.environ, {"TMPDIR": str(scratch)}):
            path, text = self.new_report()
        self.assertIn("- 一時フォルダへの書き込み：1 ファイル。", text)
        self.assertIn("- 記録の健康診断：記録の欠けは見つかっていない", text)
        self.assertIn("- リポジトリの外のファイルへの書き込み：なし。", text)
        self.assertIn(os.path.normcase(str(scratch)), self.state()["report_temp"][path.stem])
        with mock.patch.dict(os.environ, {"TMPDIR": str(elsewhere)}):   # 検査は、別の一時フォルダの環境で
            done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)
        # 控えの無いレポート（この変更の前に作ったもの）は、検査のときの環境で数える（以前の動き）
        kept = self.state()
        del kept["report_temp"][path.stem]
        (self.data / "state.json").write_text(json.dumps(kept), encoding="utf-8")
        with mock.patch.dict(os.environ, {"TMPDIR": str(elsewhere)}):
            done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 1, done.stdout)
        with mock.patch.dict(os.environ, {"TMPDIR": str(scratch)}):
            done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_doctor_tells_how_the_command_is_counted(self):
        def notes(command):
            done = subprocess.run([sys.executable, DOCTOR, "--root", self.root, "--command", command, "--json"],
                                  capture_output=True, text=True, cwd=self.root)
            return "\n".join(json.loads(done.stdout)["notes"])

        self.assertIn("ランナーを外した起動先で照合し直し、テストの実行に数えます", notes("poetry run pytest -q"))
        self.assertIn("末尾の `&` で裏に回したテストです", notes("pytest -q > out.log 2>&1 &"))
        self.assertIn("テストの実行には数えません", notes("cat pytest-output.log"))
        self.assertEqual(notes("pytest -q"), "")


if __name__ == "__main__":
    unittest.main()
