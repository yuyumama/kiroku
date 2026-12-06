"""製品の実機試験ではなく、導入とログアダプターの契約を検証する。"""
import contextlib
import datetime
import io
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_kiroku import Sandbox, aggregate, excerpt, RECORD, REPORT, junit

spec = importlib.util.spec_from_file_location("installer", Path(__file__).resolve().parents[1] / "install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTest(unittest.TestCase):
    def test_installed_scripts_run_from_another_directory(self):
        with tempfile.TemporaryDirectory(prefix="kiroku 日本語 space ") as directory:
            root = Path(directory)
            installer.install(root)
            scripts = root / ".kiro/skills/kiroku-retro/scripts"
            payload = {"cwd": str(root), "session_id": "installed-session",
                       "hook_event_name": "UserPromptSubmit", "prompt": "保存しない本文"}
            done = subprocess.run([sys.executable, str(scripts / "record.py")],
                                  input=json.dumps(payload), capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout), (0, ""))
            done = subprocess.run([sys.executable, str(scripts / "aggregate.py"),
                                   "--root", str(root), "--since", "all", "--prompts", "--json"],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            data = json.loads(done.stdout)
            self.assertEqual(data["event_count"], 1)
            self.assertEqual(data["prompt_page"]["coverage"][0]["status"], "missing_log")
            self.assertNotIn("保存しない本文", done.stdout)

    def test_windows_commands_and_preserved_configuration(self):
        with tempfile.TemporaryDirectory(prefix="kiroku 日本語 space ") as directory:
            root = Path(directory)
            installer.install(root, python_command="py -3")
            hooks = json.loads((root / ".kiro/hooks/kiroku.json").read_text(encoding="utf-8"))
            self.assertTrue(all(h["action"]["command"].startswith("py -3 ") for h in hooks["hooks"]))
            agent = (root / ".kiro/agents/kiroku-retro.json").read_text(encoding="utf-8")
            self.assertIn("py -3 .kiro/", agent)
            self.assertNotIn("python3 .kiro/", agent)
            config = root / ".kiro/kiroku/config.json"
            config.write_text('{"tests": [{"match": "custom"}]}', encoding="utf-8")
            installer.install(root, update=True, python_command="python")
            self.assertEqual(json.loads(config.read_text())["tests"][0]["match"], "custom")
            self.assertEqual((root / ".gitignore").read_text(encoding="utf-8").count(".kiro/kiroku/data/"), 1)

    def test_conflict_is_checked_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / ".kiro/hooks/kiroku.json"
            path.parent.mkdir(parents=True)
            path.write_text("custom", encoding="utf-8")
            with self.assertRaises(ValueError):
                installer.install(root)
            self.assertEqual(path.read_text(), "custom")
            self.assertFalse((root / ".kiro/agents").exists())
            self.assertFalse((root / ".gitignore").exists())

    def test_update_migrates_old_data_and_removes_old_scripts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / ".kiro/retro"
            old.mkdir(parents=True)
            (old / "events.jsonl").write_text("data", encoding="utf-8")
            script = root / ".kiro/kiroku/record.py"
            script.parent.mkdir()
            script.write_text("old", encoding="utf-8")
            (root / ".gitignore").write_text(".kiro/retro/\n", encoding="utf-8")
            installer.install(root, update=True)
            self.assertFalse(script.exists())
            self.assertEqual((root / ".kiro/kiroku/data/events.jsonl").read_text(), "data")


class UpdateKeepsLauncherTest(unittest.TestCase):
    def test_the_last_line_asks_for_the_test_setting_only_when_it_is_missing(self):
        """#46：tests が設定済みでも「tests を設定してください」と出していた。"""
        with tempfile.TemporaryDirectory() as root:
            installer.install(root)
            self.assertIn("tests を設定してください", installer.finish_note(root))   # 配る config.json は tests が空
            path = Path(root) / ".kiro/kiroku/config.json"
            config = json.loads(path.read_text(encoding="utf-8"))
            config["tests"] = [{"match": "run_tests\\.py", "report": "reports/junit.xml", "format": "junit"}]
            path.write_text(json.dumps(config), encoding="utf-8")
            note = installer.finish_note(root)
            self.assertNotIn("設定してください", note)
            self.assertIn("1 件あります", note)
            path.write_text("{", encoding="utf-8")   # 読めなければ、今までどおり頼む
            self.assertIn("tests を設定してください", installer.finish_note(root))

    def test_update_warns_when_the_inherited_launcher_is_missing(self):
        """PR #13 のレビュー：引き継いだ起動名が動かないと、フックが黙って動かなくなる。
        再レビュー指摘3：代わりに案内する起動名も、実際に起動して確かめる。"""
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as bin_dir:
            installer.install(root, python_command="python3")
            # python3 は無く、python は終了コード1で終わる偽物、py は本物の Python を呼ぶ。
            fake = Path(bin_dir) / "python"
            fake.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            launcher = Path(bin_dir) / "py"
            launcher.write_text('#!/bin/sh\nif [ "$1" = "-3" ]; then shift; fi\nexec "%s" "$@"\n' % sys.executable,
                                encoding="utf-8")
            fake.chmod(0o755)
            launcher.chmod(0o755)
            with patch.dict(os.environ, {"PATH": bin_dir}):
                self.assertFalse(installer.python_works("python"))
                self.assertTrue(installer.python_works("py -3"))
                text = "\n".join(installer.runner_notes(root))
            self.assertIn("'python3' で起動しますが、この環境では Python 3.9 以降として動きません", text)
            self.assertIn("--update --python-command 'py -3'", text)
            # 再々レビュー指摘3：install.sh は python3 を呼ぶので、確かめた起動名で install.py を直接呼ぶ。
            self.assertNotIn("sh install.sh", text)
            posix = [line.strip() for line in text.splitlines() if "install.py" in line][0]
            self.assertTrue(posix.startswith("py -3 "), posix)
            with tempfile.TemporaryDirectory() as again:
                installer.install(again, python_command="python3")
                command = shlex.split(posix.replace("<導入先>", shlex.quote(again)))
                with patch.dict(os.environ, {"PATH": bin_dir + os.pathsep + os.environ.get("PATH", "")}):
                    done = subprocess.run(command, capture_output=True, text=True, cwd=again,
                                          env=dict(os.environ, PATH=bin_dir))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                hooks = json.loads((Path(again) / ".kiro/hooks/kiroku.json").read_text(encoding="utf-8"))
                self.assertTrue(all(h["action"]["command"].startswith("py -3 ") for h in hooks["hooks"]))
            self.assertNotIn("--python-command 'python'", text)
            launcher.unlink()
            with patch.dict(os.environ, {"PATH": bin_dir}):
                self.assertIn("どれも Python 3.9 以降として動きませんでした", "\n".join(installer.runner_notes(root)))
            self.assertEqual(installer.runner_notes(root), [])   # 本物の python3 がある環境では何も出さない

    def test_update_without_a_launcher_keeps_the_installed_one(self):
        """`python` で導入した先を、起動名を指定せずに更新しても、python3 に変えない。"""
        with tempfile.TemporaryDirectory() as root:
            for first in ("python", "py -3"):
                installer.install(root, update=True, python_command=first)
                installer.install(root, update=True)
                hooks = json.loads((Path(root) / ".kiro/hooks/kiroku.json").read_text(encoding="utf-8"))
                self.assertTrue(all(h["action"]["command"].startswith(first + " .kiro/")
                                    for h in hooks["hooks"]), first)
                self.assertIn(first + " .kiro/", (Path(root) / ".kiro/agents/kiroku-retro.json").read_text(
                    encoding="utf-8"))
            installer.install(root, update=True, python_command="python3")   # 明示すれば変えられる
            hooks = json.loads((Path(root) / ".kiro/hooks/kiroku.json").read_text(encoding="utf-8"))
            self.assertTrue(all(h["action"]["command"].startswith("python3 ") for h in hooks["hooks"]))


class AdapterTest(Sandbox):
    def test_concurrent_hooks_consume_junit_once_without_corrupting_events(self):
        self.hook({"hook_event_name": "PreToolUse", "tool_name": "execute_bash",
                   "tool_input": {"command": "pytest"}})
        self.write(REPORT, junit([("tests.test_a", "test_a", "passed")]))
        payload = json.dumps({"cwd": self.root, "session_id": self.session,
                              "hook_event_name": "PostToolUse", "tool_name": "execute_bash",
                              "tool_input": {"command": "pytest"},
                              "tool_response": "Output:\nok\nExit Code: 0"})
        processes = []
        for _ in range(6):
            process = subprocess.Popen([sys.executable, RECORD], cwd=self.root,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
            process.stdin.write(payload)
            process.stdin.close()
            process.stdin = None
            processes.append(process)
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            self.assertEqual((process.returncode, stdout, stderr), (0, "", ""))
        events = self.events()
        self.assertEqual(len(events), 6)
        self.assertEqual(sum(e.get("results") is not None for e in events), 1)
        self.assertEqual(sum(e.get("note") == "report_stale" for e in events), 5)

    def test_unknown_shell_format_reports_a_gap(self):
        self.hook({"hook_event_name": "PostToolUse", "tool_name": "execute_pwsh",
                   "tool_input": {"command": "pytest"},
                   "tool_response": {"unknown_result": "something"}})
        self.assertEqual(self.events()[0]["type"], "recording_gap")
        data = aggregate.aggregate(self.root)
        self.assertEqual(data["recording_gaps"][0]["reason"], "unknown_shell_response")
        self.assertIn("成功・失敗を判定できない", aggregate.render(data))

    def test_harness_inventory_includes_both_scopes_without_secrets(self):
        self.write(".kiro/steering/dev.md", "project rules")
        home = Path(self.root) / "user settings [1]"
        (home / "settings").mkdir(parents=True)
        (home / "settings/mcp.json").write_text('{"token": "PRIVATE_SECRET"}', encoding="utf-8")
        with patch.dict(os.environ, {"KIRO_HOME": str(home)}):
            data = aggregate.aggregate(self.root)
        entries = data["harness"]
        self.assertTrue(any(e["scope"] == "user" and e["path"].endswith("settings/mcp.json")
                            and e["status"] == "present" for e in entries))
        self.assertTrue(any(e["scope"] == "project" and e["path"].endswith("steering")
                            and e["status"] == "present" for e in entries))
        self.assertNotIn("PRIVATE_SECRET", aggregate.render(data))
        self.assertIn("比較対象の所在", aggregate.render(data))

    def test_unreadable_inventory_is_not_reported_as_absent(self):
        with patch("harness.Path.stat", side_effect=PermissionError("denied")):
            entries = aggregate.harness.inventory(self.root)
        self.assertTrue(all(e["status"] == "unreadable" for e in entries))

    def test_powershell_failure(self):
        result = self.hook({"hook_event_name": "PostToolUse", "tool_name": "execute_pwsh",
                            "tool_input": {"command": "Get-Item missing"},
                            "tool_response": "Output:\nmissing\n\nExit Code: 1"})
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertEqual(self.events()[0]["type"], "tool_failure")

    def test_append_tool_records_final_hash(self):
        self.write("a.txt", "appended")
        self.hook({"hook_event_name": "PostToolUse", "tool_name": "fs_append",
                   "tool_input": {"path": "a.txt"}})
        self.assertEqual(self.events()[0]["path"], "a.txt")
        self.assertIsNotNone(self.events()[0]["hash"])

    def test_exported_conversation_uses_both_roles_from_log(self):
        self.write(".kiro/kiroku/config.json", json.dumps({"sessions_dir": ".kiro/kiroku/data/exports"}))
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "fallback only"})
        relative = ".kiro/kiroku/data/exports/%s/messages.jsonl" % self.session
        rows = [None, {"payload": []}, {"timestamp": "2026-11-12T00:00:00Z",
                 "payload": {"type": "user", "content": "ログの質問"}},
                {"timestamp": "2026-11-12T00:00:01Z",
                 "payload": {"type": "assistant", "content": "ログの回答"}}]
        self.write(relative, "\n".join(json.dumps(r) for r in rows))
        talk = aggregate.aggregate(self.root, with_prompts=True)["prompt_page"]
        self.assertEqual(talk["chunks"][0]["text"], "ログの質問")
        self.assertEqual(len(talk["chunks"]), 1)
        os.remove(os.path.join(self.root, relative))
        talk = aggregate.aggregate(self.root, with_prompts=True)["prompt_page"]
        self.assertEqual(talk["coverage"][0]["status"], "missing_log")
        self.assertEqual(talk["chunks"], [])

    def test_distilled_session_view_and_note_status(self):
        home = Path(tempfile.mkdtemp(prefix="kiroku-home-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        self.addCleanup(os.environ.pop, "KIRO_HOME", None)
        os.environ["KIRO_HOME"] = str(home)
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "x"})
        log_dir = home / "sessions" / "0123456789abcdef" / self.session
        log_dir.mkdir(parents=True)
        now = datetime.datetime.now(datetime.timezone.utc)
        rows = [
            {"type": "user", "content": "設定の読み込みを作って。password=hunter2pw"},
            {"type": "tool_call", "toolName": "fs_write", "args": {"path": "a.py"}},
            {"type": "tool_result", "success": True, "content": "ok"},
            {"type": "tool_call", "toolName": "execute_bash", "args": {"command": "pytest"}},
            {"type": "tool_result", "success": False, "content": "boom"},
            {"type": "assistant", "content": "途中経過です"},
            {"type": "assistant", "content": "できました。" + "長" * 900},
            {"type": "assistant", "content": "..."},  # 実機のログに入る、中身のない応答
            {"type": "user", "content": "長い。結論から言って。" + "あ" * 4000 + "末尾の指示"},
            {"type": "assistant", "content": "結論です"},
        ]
        with open(log_dir / "messages.jsonl", "w", encoding="utf-8") as handle:
            for index, payload in enumerate(rows):
                stamp = (now - datetime.timedelta(minutes=1) + datetime.timedelta(seconds=index)).isoformat()
                handle.write(json.dumps({"id": str(index), "timestamp": stamp, "payload": payload}) + "\n")

        view = aggregate.prompts.distill(self.root, self.session)
        self.assertEqual([t["index"] for t in view["turns"]], [0, 8])
        first, second = view["turns"]
        self.assertEqual(first["tools"], {"fs_write": 1, "execute_bash": 1})
        self.assertEqual(first["tool_failures"], 1)
        self.assertEqual(first["reply"]["index"], 6)           # 次の発話の直前の応答
        self.assertLessEqual(len(first["reply"]["text"]), 301)
        self.assertNotIn("hunter2pw", first["text"])
        self.assertIn("長い。結論から言って。", second["text"])   # 頭と
        self.assertIn("末尾の指示", second["text"])              # 末尾を残す
        self.assertLess(len(second["text"]), 1600)
        text = aggregate.render_session(view)
        self.assertIn("ツール実行：execute_bash×1、fs_write×1、失敗 1 件", text)
        self.assertNotIn("途中経過です", text)

        row = aggregate.aggregate(self.root)["sessions"][0]
        self.assertEqual((row["log"], row["prompts"], row["note"]), ("ok", 2, "none"))
        notes = Path(self.root) / ".kiro" / "kiroku" / "data" / "notes"
        notes.mkdir(parents=True)
        note = notes / (self.session + ".json")
        note.write_text('{"findings": []}', encoding="utf-8")
        future = (now + datetime.timedelta(hours=1)).timestamp()
        os.utime(note, (future, future))
        # 要約表示で見せた記録の無いノート（以前の版が書いたもの）は、読み直しの対象にする。
        self.assertEqual(aggregate.aggregate(self.root)["sessions"][0]["note"], "uncovered")
        with contextlib.redirect_stdout(io.StringIO()):
            aggregate.main(["--root", self.root, "--since", "7d", "--session", self.session])
        self.assertEqual(aggregate.aggregate(self.root)["sessions"][0]["note"], "fresh")
        os.utime(note, (now.timestamp() - 3600, now.timestamp() - 3600))
        self.assertEqual(aggregate.aggregate(self.root)["sessions"][0]["note"], "stale")
        self.assertIn("ノートの後に発話あり", aggregate.render(aggregate.aggregate(self.root)))

    def test_missing_log_is_reported_in_session_view(self):
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "x"})
        view = aggregate.prompts.distill(self.root, self.session)
        self.assertEqual((view["status"], view["turns"]), ("missing_log", []))
        self.assertIn("会話に基づく判断を保留", aggregate.render_session(view))
        self.assertEqual(aggregate.aggregate(self.root)["sessions"][0]["log"], "missing_log")

    def test_session_id_cannot_select_unrelated_logs(self):
        self.assertIsNone(excerpt.find_log("../private", self.root))
        self.assertIsNone(excerpt.find_log("*", self.root))


class PowerShellWrapperTest(unittest.TestCase):
    """Issue #12 指摘5：-Update だけで、python の無い環境でも共通のインストーラーまで届くこと。

    PowerShell を実行していない。スクリプトの文面だけを確かめる（実行での確認は未検証）。
    """

    def test_wrappers_search_for_a_python_when_none_is_given(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("install.ps1", "uninstall.ps1"):
            raw = (root / name).read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), name)   # Windows PowerShell 5.1 が UTF-8 と読むため
            text = raw.decode("utf-8-sig")
            self.assertIn("foreach ($candidate in @('python', 'py -3', 'python3'))", text, name)
            self.assertIn("sys.version_info >= (3, 9)", text, name)
            self.assertIn("$launcher = if ($explicit) { $PythonCommand } else { Find-KirokuPython }", text, name)
            self.assertIn("CommandNotFoundException", text, name)
            # PR #13 のレビュー指摘4：明示した起動名にも、同じ起動確認をする。
            self.assertIn("$problem = Test-KirokuPython $PythonCommand", text, name)
            self.assertIn("を使えません：$problem", text, name)
            self.assertNotIn("& $runner[0] @arguments", text, name)   # 既定の python で直接起動しない
        install = (root / "install.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("if ($explicit -or -not $Update) {\n    $arguments += @('--python-command', $launcher)", install)
