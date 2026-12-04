"""承認の記録と、許可の規則の候補（骨組みの版8）。

ログの形は Kiro CLI 3.3.0 で実測したもの（docs/retro/verification.md）を模している：
承認画面に答えると、tool_call と同じ toolCallId の interaction_resolved が残り、承認は selectedOption=accept、
拒否は selectedOption=reject、取り消しは outcome=cancelled（selectedOption のキーが無い）。
Always allow を選んだときの値は確かめていないので、知らない値として扱う（承認に数えない）。
規則の当たり方は Kiro の資料からの近似で、実機では確かめていない。
"""
import datetime
import importlib.util
import json
import os
import shutil
import tempfile
from pathlib import Path

import test_review   # テストのクラスは名前で取り込まない（取り込むと、そのテストがここでも走る）
import test_skeleton
from test_kiroku import aggregate
from test_skeleton import LEDGER, PROPOSAL, skeleton

approvals = aggregate.approvals
practices = aggregate.practices
NOW = test_review.NOW
TWELFTH_FORMAT_VERSION = "474613d"   # 版12の骨組みを作っていた main（承認の区分の作り方を変える前。#40）
EIGHTH_FORMAT_VERSION = "e6b93b0"   # 版8の骨組みを作っていた main（対象の型の行を求める前）
SEVENTH_FORMAT_VERSION = "cdf4c0b"   # 版7の骨組みを作っていた main（PR #27 のマージ。承認の記録を足す前）
ANSWERS = {"accept": {"outcome": "selected", "selectedOption": "accept"},
           "reject": {"outcome": "selected", "selectedOption": "reject"},
           "cancel": {"outcome": "cancelled"},
           "always": {"outcome": "selected", "selectedOption": "accept_always"},   # 知らない値の例
           # CLI 3.5.0 で実測した Always allow（verification.md の 2026-11-24〜25）
           "always-accept": {"outcome": "selected", "selectedOption": "always-accept",
                             "_meta": {"kiro": {"consentOutcome": {"scope": "workspace", "applied": True}}}}}


def log(home, root, session, items, days_ago=0, hash_name="0123456789abcdef", prompt="作業して", same_ids=True):
    """承認画面に答えたログを作る。items は (コマンド, 答え) の一覧。答えは ANSWERS の名前か、発話（"user:…"）。

    same_ids が偽なら、答えと呼び出しの toolCallId を変える（CLI 3.5.0 のシェルの呼び出しで実測した形）。
    コマンドが None の答えは、呼び出しを伴わない（結べない答え）。
    """
    directory = Path(home) / "sessions" / hash_name / session
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "session.json").write_text(json.dumps({"id": session, "workspacePaths": [root]}), encoding="utf-8")
    start = NOW - datetime.timedelta(days=days_ago, minutes=30)
    rows = [{"type": "user", "content": prompt}]
    for number, (command, answer) in enumerate(items):
        if command and command.startswith("user:"):
            rows.append({"type": "user", "content": command[5:]})
            continue
        call = "c%d" % number
        rows.append(dict({"type": "interaction_resolved", "toolCallId": call if same_ids else "tooluse_%d" % number,
                          "modelToolUseId": "tooluse_%d" % number, "executionId": "e",
                          "consentRound": 1}, **ANSWERS[answer]))
        if command is None:
            continue
        rows.append({"type": "tool_call", "toolCallId": call, "toolName": "execute_bash",
                     "status": "completed" if answer in ("accept", "always") else "denied",
                     "args": {"command": command}, "executionId": "e", "turnId": "t1",
                     "_meta": {"kiro": {"agentMode": "dev"}}})
        rows.append({"type": "tool_result", "toolCallId": call, "content": "Output:\nok\n\nExit Code: 0",
                     "success": answer in ("accept", "always"), "executionId": "e", "turnId": "t1"})
    with open(directory / "messages.jsonl", "w", encoding="utf-8") as handle:
        for index, payload in enumerate(rows):
            stamp = (start + datetime.timedelta(seconds=index)).isoformat()
            handle.write(json.dumps({"id": str(index), "timestamp": stamp, "payload": payload},
                                    ensure_ascii=False) + "\n")


def group(data, heading):
    return next((g for g in data["approvals"]["groups"] if g["heading"] == heading), None)


class ApprovalTest(test_review.ReviewSandbox):
    def approve(self, session, items, **kwargs):
        log(self.home, self.root, session, items, **kwargs)

    def test_answers_are_paired_by_call_id_and_repeated_ones_become_candidates(self):
        self.approve("sess_a", [("git diff", "accept"), ("git status", "accept")])
        self.approve("sess_b", [("git diff HEAD~1", "accept"), ("cd sub && git diff | tail -3", "accept")])
        data = aggregate.aggregate(self.root)
        found = group(data, "git diff")
        self.assertEqual((found["approved"], found["sessions"], found["candidate"], found["class"]),
                         (3, 2, True, "read"))
        self.assertEqual(found["rule"]["patterns"], ["git diff", "git diff *"])
        self.assertEqual(found["rule"]["tier"], "two")
        self.assertIn("approval:git diff", data["approvals"]["candidates"])
        self.assertFalse(group(data, "git status")["candidate"])   # 1 セッションだけ
        self.assertEqual(data["report_facts"]["targets"]["approval:git diff"], {"count": 3, "sessions": 2})
        text = aggregate.render(data, section="approvals")
        self.assertIn("### 許可の候補（1 件）", text)
        self.assertIn("- `approval:git diff`：承認 3 回（2 セッション）、拒否 0 回、取り消し 0 回", text)
        self.assertIn("規則の案：`git diff`、`git diff *`（2語＋`*`）", text)
        self.assertIn("当たらない例：`git push --force origin main`", text)

    def test_approvals_with_a_redirect_are_writes_without_a_rule(self):
        """#40 の4：ファイルへの出力を含む承認は、少なくとも手元の書き換えにし、`echo *` のような規則の案を出さない。"""
        self.approve("sess_a", [("echo hi > notes.txt", "accept"), ("time npm test", "accept")])
        self.approve("sess_b", [("echo done >> status.txt", "accept"), ("time npm test", "accept")])
        data = aggregate.aggregate(self.root)
        found = group(data, "echo")
        self.assertEqual((found["candidate"], found["class"], found["rule"]), (True, "write", None))
        self.assertIn("リダイレクト", found["rule_note"])
        text = aggregate.render(data, section="approvals")
        self.assertIn("- `approval:echo`：承認 2 回（2 セッション）", text)
        self.assertIn("規則の案なし（ファイルへの出力（リダイレクト）を含むコマンドを承認している。", text)
        # 前置きを外した見出し。規則は、前置きを含む完全一致だけ
        npm = group(data, "npm test")
        self.assertEqual(npm["rule"]["patterns"], ["time npm test"])
        self.assertEqual(npm["rule"]["tier"], "exact")

    def test_many_approvals_in_one_session_are_not_a_candidate(self):
        """D34：1つのセッションで同じコマンドを10回承認しても、その場限りの作業として候補にしない。"""
        self.approve("sess_a", [("pytest -q", "accept")] * 10)
        found = group(aggregate.aggregate(self.root), "pytest")
        self.assertEqual((found["approved"], found["sessions"], found["candidate"]), (10, 1, False))
        self.assertIn("承認したセッションが 1 件（候補は 2 件から）", found["why"])

    def test_pushes_and_mixed_answers_are_not_candidates(self):
        """D35：git push は毎回承認していても外に出るので候補にしない。git commit は拒否したことがあるので外す。"""
        self.approve("sess_a", [("git push origin main", "accept"), ("git commit -m a", "accept")])
        self.approve("sess_b", [("git push origin main", "accept"), ("git commit -m b", "reject")])
        self.approve("sess_c", [("git commit -m c", "accept")])
        data = aggregate.aggregate(self.root)
        push, commit = group(data, "git push"), group(data, "git commit")
        self.assertEqual((push["candidate"], push["class"]), (False, "external"))
        self.assertIn("危険の区分のため", push["why"])
        self.assertEqual((commit["candidate"], commit["rejected"]), (False, 1))
        self.assertIn("拒否したことがある", commit["why"])
        self.assertEqual(data["approvals"]["candidates"], [])

    def test_irreversible_operations_become_deny_candidates(self):
        self.approve("sess_a", [("rm -rf build", "accept"), ("git reset --hard HEAD~1", "accept")])
        data = aggregate.aggregate(self.root)
        self.assertTrue(group(data, "rm -rf")["deny"])
        self.assertTrue(group(data, "git reset")["deny"])
        self.assertIn("### 取り返しがつかない操作の承認（deny の案の候補。2 件）", aggregate.render(data, section="approvals"))

    def test_answers_with_another_call_id_are_paired_by_log_order(self):
        """CLI 3.5.0 では、シェルの呼び出しと答えの toolCallId が違った（D33・D35 の不一致の原因）。"""
        self.approve("sess_a", [("python3 run_tests.py", "accept"), ("git push origin main", "accept")], same_ids=False)
        self.approve("sess_b", [("python3 run_tests.py", "accept"), ("git push origin main", "accept")], same_ids=False)
        data = aggregate.aggregate(self.root)
        self.assertEqual(data["approvals"]["candidates"], ["approval:python3 run_tests.py"])
        push = group(data, "git push")
        self.assertEqual((push["approved"], push["candidate"], push["class"]), (2, False, "external"))
        self.assertEqual(data["approvals"]["pairing"], {"order": 4})
        self.assertIn("答えと呼び出しの結び方（ログ全体）：ログの順で 4 件", aggregate.render(data, section="approvals"))

    def test_a_compound_command_is_headed_by_its_most_dangerous_part(self):
        """2026-11-25 の報告：つないだコマンドの見出しを最初の部分から作り、ふつうの `git add` まで
        「取り返しがつかない」に巻き込んでいた。いちばん危ない部分で、見出しと区分を決める。"""
        self.approve("sess_a", [("git add -A", "accept"), ("git add -A && git commit -m x && git push --force", "accept")])
        self.approve("sess_b", [("git add -A", "accept"), ("cd /tmp/work && grep -rn TODO .", "accept")])
        data = aggregate.aggregate(self.root)
        add, push = group(data, "git add"), group(data, "git push")
        self.assertEqual((add["class"], add["approved"], add["candidate"]), ("write", 2, True))
        self.assertEqual((push["class"], push["deny"]), ("irreversible", True))
        self.assertEqual(group(data, "grep")["class"], "read")   # cd は作業場所を変えるだけ
        self.assertIn("つないだコマンドの一部。例：`git add -A && git commit -m x && git push --force`",
                      aggregate.render(data, section="approvals"))

    def test_answers_that_cannot_be_paired_are_shown_not_dropped(self):
        self.approve("sess_a", [("git diff", "accept"), (None, "accept")], same_ids=False)
        data = aggregate.aggregate(self.root)
        self.assertEqual(data["approvals"]["unpaired"], 1)
        self.assertIn("呼び出しに結べなかった答え：1 件", aggregate.render(data, section="approvals"))

    def test_always_allow_is_a_rule_already_and_not_a_candidate(self):
        self.approve("sess_a", [("git diff HEAD", "accept")])
        self.approve("sess_b", [("git diff HEAD", "always-accept")], same_ids=False)
        data = aggregate.aggregate(self.root)
        found = group(data, "git diff")
        self.assertEqual((found["approved"], found["always"], found["unknown"], found["candidate"]), (1, 1, 0, False))
        self.assertIn("Always allow で規則にした", found["why"])
        self.assertIn("範囲：workspace", found["why"])
        self.assertEqual(data["approvals"]["unknown_values"], [])
        self.assertEqual(len(approvals.occurrences(aggregate.approvals.collect(
            self.root, ["sess_a", "sess_b"], aggregate.load_config(self.root))[0], "approval:git diff")), 2)

    def test_a_denied_shell_call_with_another_call_id_is_not_counted_as_blocked(self):
        """止められた呼び出しの集計も、同じ結び方を使う。拒否した呼び出しを「実行前に止められた」に数えない。"""
        directory = Path(self.home) / "sessions" / "0123456789abcdef" / "sess_deny"
        directory.mkdir(parents=True)
        (directory / "session.json").write_text(json.dumps({"id": "sess_deny", "workspacePaths": [self.root]}))
        rows = [{"type": "user", "content": "作業して"},
                {"type": "interaction_resolved", "toolCallId": "tooluse_1", "modelToolUseId": "tooluse_1",
                 "outcome": "selected", "selectedOption": "reject", "executionId": "e"},
                {"type": "tool_call", "toolCallId": "c1", "toolName": "execute_bash", "status": "denied",
                 "args": {"command": "git -C . diff"}, "executionId": "e", "turnId": "t1"},
                {"type": "tool_result", "toolCallId": "c1", "content": "The user rejected this tool call.",
                 "success": False, "executionId": "e", "turnId": "t1"}]
        with open(directory / "messages.jsonl", "w", encoding="utf-8") as handle:
            for index, payload in enumerate(rows):
                stamp = (NOW - datetime.timedelta(minutes=10) + datetime.timedelta(seconds=index)).isoformat()
                handle.write(json.dumps({"id": str(index), "timestamp": stamp, "payload": payload}) + "\n")
        found, unknown = aggregate.prompts.unrecorded_calls(self.root, ["sess_deny"])
        self.assertEqual((found, unknown), ([], []))

    def test_unknown_answers_are_counted_apart_and_not_as_approvals(self):
        self.approve("sess_a", [("git log", "always"), ("git log", "cancel")])
        self.approve("sess_b", [("git log", "always")])
        data = aggregate.aggregate(self.root)
        found = group(data, "git log")
        self.assertEqual((found["approved"], found["unknown"], found["cancelled"], found["candidate"]), (0, 2, 1, False))
        self.assertEqual(data["approvals"]["unknown_values"], [("outcome=selected、selectedOption=accept_always", 2)])
        self.assertIn("### 知らない答えの値（承認には数えていない）", aggregate.render(data, section="approvals"))

    def test_the_retro_and_kiroku_commands_are_not_counted(self):
        self.approve("sess_a", [("git diff", "accept"), ("user:/kiroku-retro", ""), ("git log", "accept")])
        self.approve("sess_b", [("python3 .kiro/skills/kiroku-retro/scripts/aggregate.py --since last", "accept")])
        data = aggregate.aggregate(self.root)
        self.assertIsNotNone(group(data, "git diff"))
        self.assertIsNone(group(data, "git log"))   # 振り返りを始めた後
        self.assertEqual([g["heading"] for g in data["approvals"]["groups"]], ["git diff"])

    def test_counts_are_for_the_period_but_a_rejection_counts_whenever_it_was(self):
        self.approve("sess_old", [("git diff", "accept")], days_ago=20)
        self.approve("sess_new", [("git diff", "accept")], days_ago=1)
        since = NOW - datetime.timedelta(days=7)
        found = group(aggregate.aggregate(self.root, since), "git diff")
        self.assertEqual((found["sessions"], found["candidate"]), (1, False))
        self.assertTrue(group(aggregate.aggregate(self.root), "git diff")["candidate"])
        self.approve("sess_older", [("git diff", "reject")], days_ago=30)
        self.assertFalse(group(aggregate.aggregate(self.root), "git diff")["candidate"])

    def test_the_minimum_sessions_can_be_set(self):
        self.approve("sess_a", [("git diff", "accept")])
        self.approve("sess_b", [("git diff", "accept")])
        self.write(".kiro/kiroku/config.json", json.dumps({"tests": [], "approval_min_sessions": 3}))
        self.assertFalse(group(aggregate.aggregate(self.root), "git diff")["candidate"])
        self.write(".kiro/kiroku/config.json", json.dumps({"tests": [], "approval_min_sessions": 0}))   # 不正 → 既定
        self.assertTrue(group(aggregate.aggregate(self.root), "git diff")["candidate"])

    def test_the_workspace_rules_file_is_found_from_the_log_folder(self):
        self.approve("sess_a", [("git diff", "accept")], hash_name="abc123")
        self.approve("sess_b", [("git diff", "accept")], hash_name="abc123")
        data = aggregate.aggregate(self.root)
        self.assertEqual(data["approvals"]["rules_file"]["path"], "~/.kiro/workspace-roots/abc123/permissions.yaml")
        self.assertFalse(data["approvals"]["rules_file"]["exists"])
        self.assertFalse(group(data, "git diff")["rules_changed"])
        rules = Path(self.home) / "workspace-roots" / "abc123" / "permissions.yaml"
        rules.parent.mkdir(parents=True)
        rules.write_text("rules: []\n", encoding="utf-8")
        data = aggregate.aggregate(self.root)
        self.assertTrue(group(data, "git diff")["rules_changed"])
        self.assertIn("もう規則にしてあるかもしれない", aggregate.render(data, section="approvals"))

    def test_best_practice_p2_follows_the_candidates(self):
        self.assertEqual(test_practices_status(aggregate.aggregate(self.root), "BP-P2"), practices.UNKNOWN)
        self.approve("sess_a", [("git diff", "accept")])
        self.assertEqual(test_practices_status(aggregate.aggregate(self.root), "BP-P2"), practices.MET)
        self.approve("sess_b", [("git diff", "accept")])
        data = aggregate.aggregate(self.root)
        self.assertEqual(test_practices_status(data, "BP-P2"), practices.UNMET)
        self.assertIn("practice:BP-P2", data["practices"]["candidates"])

    def test_installer_says_when_the_setting_is_wrong(self):
        spec = importlib.util.spec_from_file_location(
            "kiroku_installer", os.path.join(os.path.dirname(__file__), "..", "install.py"))
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        self.write(".kiro/kiroku/config.json", json.dumps({"approval_min_sessions": 0}))
        notes = "\n".join(installer.config_notes(self.root))
        self.assertIn("approval_min_sessions = 0 は使えません（1 以上の整数。", notes)
        self.assertIn("既定値 2 で動きます", notes)


def test_practices_status(data, name):
    return next(row for row in data["practices"]["items"] if row["id"] == name)["status"]


class RuleTest(test_review.ReviewSandbox):
    """規則の段と、危険の区分。コマンドの文面から決める。"""

    def test_the_narrowest_tier_that_covers_what_was_seen(self):
        self.assertEqual(approvals.rule_for(["git status"])[0]["patterns"], ["git status"])
        self.assertEqual(approvals.rule_for(["cat a.md", "cat b.md"])[0]["patterns"], ["cat *"])
        self.assertEqual(approvals.rule_for(["pytest -q", "pytest -k x"])[0]["patterns"], ["pytest *"])
        # 2語目がフラグ（-m）なので、2語の段（Kiro の資料では plain word のときに出る）にせず、1語の段を考える。
        # `python3 *` は危険な変形に当たるので、規則にしない（版12では `python3 -m *` を考えて、同じく外していた）。
        rule, why = approvals.rule_for(["python3 -m pytest -q", "python3 -m pytest -k x"])
        self.assertIsNone(rule)
        self.assertIn("規則 `python3 *` が、危険な変形", why)
        rule, why = approvals.rule_for(["sudo ls", "sudo cat x"])
        self.assertIsNone(rule)
        self.assertIn("完全一致でしか", why)
        self.assertIsNone(approvals.rule_for(["git status", "ls"])[0])   # 先頭の語がそろわない
        self.assertIsNone(approvals.rule_for(["git diff", "git status"])[0])   # `git *` は危険な変形に当たる

    def test_rules_never_match_the_dangerous_variants(self):
        for keys in (["git diff", "git diff HEAD"], ["cat a"], ["pytest -q", "pytest"], ["npm run build", "npm run lint"]):
            rule, why = approvals.rule_for(keys)
            self.assertIsNotNone(rule, why)
            for sample in approvals.DANGEROUS:
                self.assertFalse(any(approvals._glob(p, sample) for p in rule["patterns"]), (keys, sample))

    def test_classes_come_from_the_command_text(self):
        config = {"tests": [{"match": r"run_tests\.py"}]}
        cases = {"git status": "read", "cd sub && pytest -q | tail -3": "check", "python3 run_tests.py": "check",
                 "git commit -m x": "write", "git -C . push": "external", "npm install x": "external",
                 "curl https://example.invalid": "external", "python3 -c 'x'": "code", "npx tool": "code",
                 "docker exec c ls": "code", "find . -exec rm {} ;": "code", "rm -rf build": "irreversible",
                 "git push --force": "irreversible", "git reset --hard": "irreversible", "sudo ls": "irreversible",
                 "git clean -fd": "irreversible", "find . -delete": "irreversible", "kill -9 1": "irreversible",
                 "rm a.txt": "write", "python3 scripts/x.py": "other", "env A=1 git status": "read",
                 "ls && rm -rf build": "irreversible"}
        for command, kind in cases.items():
            self.assertEqual(approvals.classify(command, config), kind, command)

    def test_headings_keep_one_word_tools_together(self):
        self.assertEqual(approvals.heading("cat README.md"), "cat")
        self.assertEqual(approvals.heading("cd sub && pytest tests/test_a.py | tail"), "pytest")
        self.assertEqual(approvals.heading("git diff HEAD~1"), "git diff")
        self.assertEqual(approvals.heading("python3 run_tests.py -v"), "python3 run_tests.py")


class PrefixAndShapeTest(test_review.ReviewSandbox):
    """#40：前置き、シェルの -lc、改行、heredoc、リダイレクトを読んで区分を決め、危険な操作に当たる規則を出さない。

    コマンドは作り物。シェルの読み方は bash(1) と手元の bash 5.2 で確かめたもの（commands.split の注記）。
    Kiro が改行やリダイレクトをどう扱うかは確かめていない。
    """
    CONFIG = {"tests": [{"match": r"\bpytest\b", "report": "reports/junit.xml"}]}
    HEREDOC_NOTES = "cat > notes.md <<'EOF'\n# 手順\n- step one; step two && done\nEOF"
    HEREDOC_PY = "cat > check.py <<'EOF'\nimport os\nprint(os.getcwd())\nEOF"

    def decided(self, command):
        found = approvals.decide(command, self.CONFIG)
        return found["heading"], found["kind"]

    def test_prefixes_and_shell_c_are_read_through(self):
        cases = {"time rm -rf build": ("rm -rf", "irreversible"),
                 "nohup rm -rf build &": ("rm -rf", "irreversible"),
                 "setsid rm -rf build": ("rm -rf", "irreversible"),
                 "timeout 60 rm -rf build": ("rm -rf", "irreversible"),
                 "nice -n 5 time -p rm -rf build": ("rm -rf", "irreversible"),
                 "bash -lc 'rm -rf build'": ("bash -lc", "code"),
                 "zsh -lc 'git push --force origin main'": ("zsh -lc", "code"),
                 "bash -ec 'npm test'": ("bash -ec", "code"),
                 "time npm test": ("npm test", "check"),
                 "time pytest -q": ("pytest", "check")}
        for command, expected in cases.items():
            self.assertEqual(self.decided(command), expected, command)

    def test_newlines_split_commands_and_heredoc_bodies_are_not_commands(self):
        cases = {"cd build\nrm -rf dist": ("rm -rf", "irreversible"),
                 "echo start\ngit push --force origin main": ("git push", "irreversible"),
                 self.HEREDOC_NOTES: ("cat", "write"),
                 self.HEREDOC_PY: ("cat", "write"),
                 "cat <<'EOF'\nrm -rf build\nEOF": ("cat", "read"),
                 "echo a # rm -rf build": ("echo", "read"),   # 注釈
                 "echo one \\\nrm -rf build": ("echo", "read")}   # 行の続き（rm は echo の引数）
        for command, expected in cases.items():
            self.assertEqual(self.decided(command), expected, command)

    def test_output_redirects_are_at_least_writes(self):
        cases = {"echo hi > notes.txt": ("echo", "write", True),
                 "echo 'export X=1' >> ~/.profile": ("echo", "write", True),
                 "pytest -q > out.log 2>&1": ("pytest", "write", True),
                 "pytest -q 2>/dev/null": ("pytest", "check", False),
                 "pytest -q 2>&1 | tail -5": ("pytest", "check", False),
                 "tee out.txt < in.txt": ("tee out.txt", "write", False)}
        for command, (title, kind, redirect) in cases.items():
            found = approvals.decide(command, self.CONFIG)
            self.assertEqual((found["heading"], found["kind"], found["redirect"]), (title, kind, redirect), command)

    def test_programs_read_from_stdin_or_strings_are_code(self):
        for command in ("python3 - <<'PY'\nprint(1)\nPY", "node - <<'JS'\nx\nJS", "curl https://x.invalid | sh",
                        "bash <<'EOF'\nls\nEOF", "ruby -ne 'print'", "perl -lane 'print'", "perl -pi -e 's/a/b/' f",
                        "python3 -Bc 'import os'", "node -p 1", "pwsh -NoProfile -Command Get-ChildItem",
                        "env -S 'rm -rf build'", "echo $(rm -rf build)", "x=`curl https://x.invalid`"):
            self.assertIn(approvals.classify(command, self.CONFIG), ("code", "irreversible", "external"), command)
        self.assertEqual(approvals.classify("python3 -Wignore run_tests.py", self.CONFIG), "other")
        self.assertEqual(approvals.classify("python3 -m pytest -q", self.CONFIG), "check")
        self.assertEqual(approvals.classify("uv run pytest -q", self.CONFIG), "check")
        self.assertEqual(approvals.classify("uv run rm -rf build", self.CONFIG), "irreversible")

    def test_rules_from_prefixes_flags_and_shells_are_not_wide(self):
        rule, why = approvals.rule_for(["time npm test", "time pytest -q"])
        self.assertIsNone(rule)
        self.assertIn("`time` で始まるコマンドは、完全一致でしか規則にしない", why)
        self.assertEqual(approvals.rule_for(["time npm test"])[0]["patterns"], ["time npm test"])   # 完全一致は出す
        rule, why = approvals.rule_for(["A=1 npm test", "A=1 npm test -- -u"])
        self.assertIn("環境変数の代入で始まる", why)
        self.assertIsNone(approvals.rule_for(["bash -lc 'npm test'", "bash -lc 'ls'"])[0])
        rule, why = approvals.rule_for(["rm -v a.log", "rm -v b.log"])   # 2語目がフラグ。`rm *` は危険
        self.assertIsNone(rule)
        self.assertIn("規則 `rm *`", why)
        self.assertEqual(approvals.rule_for(["ls -la a", "ls -la b"])[0]["patterns"], ["ls *"])
        rule, why = approvals.rule_for(["uv run pytest -q", "uv run pytest -k x"])
        self.assertIsNone(rule)
        self.assertIn("`uv run rm -rf build`（取り返しがつかない）にも当たる", why)
        rule, why = approvals.rule_for(["git branch -a", "git branch -vv"])
        self.assertIn("`git branch -D main`（取り返しがつかない）", why)

    def test_accepted_rules_never_admit_a_dangerous_continuation(self):
        for keys in (["git diff", "git diff HEAD"], ["cat a"], ["pytest -q", "pytest"], ["npm run build", "npm run lint"],
                     ["ls -la a", "ls -la b"], ["python3 run_tests.py -v", "python3 run_tests.py -k x"],
                     ["echo hi", "echo done"]):
            rule, why = approvals.rule_for(keys)
            self.assertIsNotNone(rule, why)
            for pattern in rule["patterns"]:
                for continuation in approvals.CONTINUATIONS if pattern.endswith(" *") else ():
                    sample = pattern[:-1] + continuation
                    self.assertNotIn(approvals.classify(sample, approvals.NO_TESTS), approvals.EXCLUDED, sample)

    def test_the_issue_table_no_longer_gives_reads_or_undecided(self):
        """#40 の再現の表：どれも「区分を決められない」「読み取り」にならない。"""
        for command in ("time rm -rf build", "nohup rm -rf build &", "setsid rm -rf build", "timeout 60 rm -rf build",
                        "bash -lc 'rm -rf build'", "zsh -lc 'git push --force origin main'", "cd build\nrm -rf dist",
                        "echo start\ngit push --force origin main", self.HEREDOC_NOTES, self.HEREDOC_PY,
                        "echo hi > notes.txt", "echo 'export X=1' >> ~/.profile"):
            self.assertNotIn(approvals.classify(command, self.CONFIG), ("other", "read", "check"), command)
            self.assertNotEqual(approvals.decide(command, self.CONFIG)["heading"], "step two", command)


CONSENT = ("### Q1. 「差分を見る」（git diff）を、毎回あなたが許可しています。これからは自動で通してよいですか？\n\n"
           "- 手がかり：`approval:git diff`\n"
           "- 見立て：a（自動で通してよい）。2つの会話で承認し、拒否は無い\n"
           "- 回答：a（見立てのとおり）\n"
           "- 引用（回答）：「はい」\n"
           "- 反映：P1 を出した")


class ApprovalReportTest(test_skeleton.SkeletonBase):
    """レポート（版8）：承認の候補は対象の型になり、採用した後の承認を数えて追う。"""

    def setUp(self):
        super().setUp()
        log(self.home, self.root, "sess_a", [("git diff", "accept")], days_ago=1)
        log(self.home, self.root, "sess_b", [("git diff HEAD~1", "accept")], days_ago=1)

    def ask(self, text, body=CONSENT):
        marker = skeleton.QUESTION_HEADING + "\n\n"
        start = text.index(marker) + len(marker)
        return text[:start] + body + text[text.index("\n", start):]

    def test_an_approval_candidate_is_a_target_and_is_followed(self):
        path, text = self.new_report()
        self.assertTrue(text.startswith(skeleton.MARK))
        self.assertIn('"approval:git diff": {"count": 2, "sessions": 2}', text)
        self.assertIn("`approval:git diff`", text.split("## ハーネスの診断", 1)[1])   # 型ごとの負担（D6）
        proposal = PROPOSAL.replace("`tool:make test`", "`approval:git diff`")
        body = skeleton.SLOT.sub("なし", self.propose(self.ask(text), proposal)
                                 .replace(skeleton.slot("確認済み／未確認"), "確認済み"))
        done = self.check(path, body)
        self.assertEqual(done.returncode, 0, done.stdout)
        done = self.check(path, body.replace("`approval:git diff`", "`approval:git log`"))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("集約にない対象の型：approval:git log", done.stdout)
        self.assertEqual(self.check(path, body).returncode, 0)   # 書き終えた形に戻す
        adopted = self.cli("adopt", "P1", script=LEDGER)
        self.assertEqual(adopted.returncode, 0, adopted.stdout)
        tracked = aggregate.aggregate(self.root)["adopted"][0]
        self.assertEqual((tracked["target"], tracked["before"]), ("approval:git diff", 2))
        self.assertEqual(tracked["observed"]["unit"], "ログを読めたセッション（発話あり）")

    def test_a_proposal_with_an_approval_clue_needs_its_target_line(self):
        """D33（2026-11-25 の実機の確認）：手がかりに approval: を書いたのに、対象の型の行が無く、台帳が追えなかった。"""
        # 最後に、今の版の骨組みの目印だけを版8に書き換えて検査する。版11から、1回だけのツール失敗は D6 で
        # 1行にまとめるので、版8の骨組みの行と比べられるよう、失敗を2回にしておく。
        self.shell("make test", 2)
        path, text = self.new_report()
        one_step = ("### P1. テストの実行を、承認なしで通す\n\n- 観点：V5\n- 段：1→2\n"
                    "- 手がかり：`approval:git diff`\n- 確かめ方：次の振り返りで `approval:git diff` が0回になる")
        marker = "## 一歩先の改善案\n\n"
        start = text.index(marker) + len(marker)
        body = text[:start] + one_step + text[text.index("\n", start):]
        body = skeleton.SLOT.sub("なし", self.propose(self.ask(body), PROPOSAL.replace("### P1.", "### P2."))
                                 .replace(skeleton.slot("確認済み／未確認"), "確認済み"))
        done = self.check(path, body)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("P1：`approval:git diff` を書いた案には、「- 対象の型：`approval:git diff`」の行も書いてください", done.stdout)
        done = self.check(path, body.replace("- 段：1→2\n", "- 段：1→2\n- 対象の型：`approval:git diff`\n"))
        self.assertEqual(done.returncode, 0, done.stdout)
        # 版8までのレポートは、作ったときの規則のまま（対象の型の行を求めない）。
        done = self.check(path, body.replace(skeleton.MARK, "<!-- kiroku-report:8 -->"))
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_an_approval_proposal_needs_an_answer_from_the_user(self):
        """#40 の5：許可の案は、利用者が答えた質問があるときだけ出せる。未回答のまま、見立てで案にしない（版13から）。"""
        path, text = self.new_report()
        proposal = PROPOSAL.replace("`tool:make test`", "`approval:git diff`")

        def written(question):
            body = self.propose(self.ask(text, question) if question else text, proposal)
            return skeleton.SLOT.sub("なし", body.replace(skeleton.slot("確認済み／未確認"), "確認済み"))

        self.assertEqual(self.check(path, written(CONSENT)).returncode, 0)
        needed = "P1：許可の案（対象の型 `approval:git diff`）には、利用者が答えた質問"
        done = self.check(path, written(None))   # 質問が無い
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn(needed, done.stdout)
        unanswered = CONSENT.replace("- 回答：a（見立てのとおり）\n- 引用（回答）：「はい」\n", "- 回答：未回答\n")
        done = self.check(path, written(unanswered))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn(needed, done.stdout)
        other = CONSENT.replace("`approval:git diff`", "`approval:git status`")   # ほかの候補への答え
        self.assertIn(needed, self.check(path, written(other)).stdout)
        # 版12までのレポートは、作ったときの規則のまま（答えを求めない）
        done = self.check(path, written(None).replace(skeleton.MARK, "<!-- kiroku-report:12 -->"))
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_twelfth_format_report_keeps_the_old_headings_and_classes(self):
        """版12（前置きを外す前の main）で作り、検査を通ったレポートが、更新しただけで不一致にならない。

        版12では `time npm test` の見出しが「time npm」、区分は「区分を決められない」で、許可の候補になった。
        版13では見出しが「npm test」になる。版12のレポートの検証値と、台帳の対象の型は、版12の作り方で数える。
        """
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, TWELFTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % TWELFTH_FORMAT_VERSION)
        log(self.home, self.root, "sess_c", [("time npm test", "accept"), ("bash -lc 'ls'", "accept")], days_ago=1)
        log(self.home, self.root, "sess_d", [("time npm test", "accept"), ("bash -lc 'ls'", "accept")], days_ago=1)
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"))[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:12 -->"))
        self.assertIn('"approval:time npm": {"count": 2, "sessions": 2}', text)
        self.assertIn('"approval:bash -lc": {"count": 2, "sessions": 2}', text)
        filled = skeleton.SLOT.sub("なし", self.propose(text, PROPOSAL.replace("`tool:make test`", "`approval:time npm`"))
                                   .replace(skeleton.slot("確認済み／未確認"), "確認済み"))
        path.write_text(filled, encoding="utf-8")
        before = self.cli("--check-report", str(path), script=str(scripts / "aggregate.py"))
        self.assertEqual(before.returncode, 0, before.stdout)
        after = self.cli("--check-report", str(path))
        self.assertEqual(after.returncode, 0, after.stdout)
        # 今の集約では、見出しは前置きを外した「npm test」、bash -lc は任意のコードの実行で候補にしない
        data = aggregate.aggregate(self.root)
        self.assertEqual(group(data, "npm test")["class"], "check")
        self.assertIn("approval:npm test", data["approvals"]["candidates"])
        self.assertNotIn("approval:bash -lc", data["approvals"]["candidates"])
        self.assertEqual(group(data, "bash -lc")["class"], "code")
        # 台帳：版12のレポートの対象の型（approval:time npm）は、版12の見出しで数える
        adopted = self.cli("adopt", "P1", script=LEDGER)
        self.assertEqual(adopted.returncode, 0, adopted.stdout)
        tracked = aggregate.aggregate(self.root)["adopted"][0]
        self.assertEqual((tracked["target"], tracked["before"]), ("approval:time npm", 2))
        # 更新の後に作るレポートは版13で、今の見出しで書く
        newer = self.cli("--since", "7d", "--new-report")
        self.assertEqual(newer.returncode, 0, newer.stdout + newer.stderr)
        made = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1].read_text(encoding="utf-8")
        self.assertTrue(made.startswith(skeleton.MARK))
        self.assertIn('"approval:npm test": {"count": 2, "sessions": 2}', made)
        self.assertNotIn("approval:time npm", made.split("```kiroku-facts", 1)[1])

    def test_eighth_format_report_from_the_previous_version_still_passes(self):
        """版8（対象の型の行を求める前の main）で作り、検査を通ったレポートが、更新しただけで不一致にならない。"""
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, EIGHTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % EIGHTH_FORMAT_VERSION)
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"))[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:8 -->"))
        filled = skeleton.SLOT.sub("なし", self.propose(text, PROPOSAL.replace(
            "- 対象の型：`tool:make test`\n", "- 手がかり：`approval:git diff`\n")))
        path.write_text(filled, encoding="utf-8")
        before = self.cli("--check-report", str(path), script=str(scripts / "aggregate.py"))
        self.assertEqual(before.returncode, 0, before.stdout)
        self.write(".kiro/skills/kiroku-retro/scripts/new.py", "# 更新で増えたファイル\n")
        after = self.cli("--check-report", str(path))
        self.assertEqual(after.returncode, 0, after.stdout)

    def test_seventh_format_report_from_the_previous_version_still_passes(self):
        """版7（承認の記録を足す前の main）で作り、検査を通ったレポートが、承認のログがあっても通る。"""
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, SEVENTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % SEVENTH_FORMAT_VERSION)
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"))[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:7 -->"))
        self.assertNotIn("approval:", text)
        filled = skeleton.SLOT.sub("なし", self.propose(text, PROPOSAL))
        path.write_text(filled, encoding="utf-8")
        before = self.cli("--check-report", str(path), script=str(scripts / "aggregate.py"))
        self.assertEqual(before.returncode, 0, before.stdout)
        after = self.cli("--check-report", str(path))
        self.assertEqual(after.returncode, 0, after.stdout)
