"""振り返りの期間の終わり（#41 の1、骨組みの版13）。

振り返りは、手順1の集約から骨組みを作るまでに、何度も集約を動かす。その間に利用者が別の会話で発話すると、
手順1で見せた未読の数と、骨組みの検証値が食い違い、未読が残ったレポートの次の回は、同じ期間を読み直していた。
手順1の集約（--require-agent を付け、--new-report・--session・--section を付けない実行）で期間の終わりを
state に控え、同じ振り返り（KIRO_SESSION_ID）のほかの集約と骨組みは、その時刻で切る。

KIRO_SESSION_ID と、振り返りのセッションのログ（agentMode が kiroku-retro）は作り物。Kiro の実機では未検証。
"""
import datetime
import json
import os

import test_skeleton   # テストのクラスは名前で取り込まない（取り込むと、そのテストがここでも走る）
from test_skeleton import aggregate, skeleton


class PeriodEndTest(test_skeleton.SkeletonBase):
    RETRO = "sess_retro"
    retro_log = test_skeleton.ReadRecordTest.retro_log

    def setUp(self):
        super().setUp()
        self.addCleanup(os.environ.pop, "KIRO_SESSION_ID", None)
        os.environ["KIRO_SESSION_ID"] = self.RETRO
        self.retro_log([{"type": "user", "content": "/kiroku-retro"}])

    def state(self):
        path = self.data / "state.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def hold(self, value, session=None):
        state = self.state()
        state[aggregate.PERIOD_END] = {session or self.RETRO: value}
        (self.data / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def facts(self):
        done = self.cli("--since", "7d", "--section", "facts")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.split("```kiroku-facts\n", 1)[1].split("\n```", 1)[0])

    def late_prompt(self):
        """振り返りの途中に、利用者が別の会話で発話し、作業した（手順1の集約の後）。"""
        self.session = "sess_late"
        self.hook({"hook_event_name": "UserPromptSubmit", "prompt": "別の作業"})
        self.shell("npm run lint", 1)

    def test_the_first_aggregate_fixes_the_end_for_the_rest_of_the_retro(self):
        first = self.cli("--since", "7d", "--require-agent")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("期間の終わりを、この時刻に決めました。", first.stdout)
        self.assertIn(self.RETRO, self.state()[aggregate.PERIOD_END])
        before = self.facts()
        self.late_prompt()
        middle = self.cli("--since", "7d")   # 手順3の集約
        self.assertIn("期間の終わりは、この振り返りの最初の集約の時刻です。", middle.stdout)
        self.assertNotIn("npm run lint", middle.stdout)
        self.assertEqual(self.facts(), before)   # 未読の数も、検証値も変わらない
        path, text = self.new_report()
        made = json.loads(text.split("```kiroku-facts\n", 1)[1].split("\n```", 1)[0])
        self.assertEqual(made, before)
        self.assertNotIn("npm run lint", text)
        # 骨組みを作ったら、控えは使い終わり。検査は、レポートの検証値の期間で照合する
        self.assertNotIn(self.RETRO, self.state().get(aggregate.PERIOD_END, {}))
        done = self.check(path, self.fill(text))
        self.assertEqual(done.returncode, 0, done.stdout)
        # その後の発話は、次の回に読む
        self.assertIn("tool:npm run lint", json.dumps(self.facts(), ensure_ascii=False))

    def test_the_next_first_aggregate_makes_a_new_end(self):
        """前回の振り返りが、骨組みを作る前に終わって控えが残っていても、次の手順1で作り直す。"""
        self.hold("2026-12-01T00:00:00+00:00")
        first = self.cli("--since", "7d", "--require-agent")
        self.assertIn("期間の終わりを、この時刻に決めました。", first.stdout)
        self.assertGreater(self.state()[aggregate.PERIOD_END][self.RETRO], "2026-12-01T00:00:00+00:00")

    def test_an_end_already_read_by_a_finished_report_or_of_another_session_is_not_used(self):
        # 控えの後に、別の振り返りがレポートを書き終えた（控えの時刻の後までを読んだ）。控えは古いので使わない。
        # 期間の始まりとは比べない（`--since 7d` は控えの時刻から数えるので、古い控えを見分けられない）。
        earlier = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=2)
        self.hold(earlier.isoformat())
        os.environ["KIRO_SESSION_ID"] = "sess_other"
        path, text = self.new_report()
        self.assertEqual(self.check(path, self.fill(text)).returncode, 0)
        os.environ["KIRO_SESSION_ID"] = self.RETRO
        self.assertIn(self.RETRO, self.state()[aggregate.PERIOD_END])   # 別のセッションの骨組みは、控えを消さない
        done = self.cli("--since", "7d")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("この振り返りの最初の集約の時刻", done.stdout)
        self.assertNotIn("〜 %s" % earlier.isoformat(), done.stdout)   # 期間の終わりは、実行した時刻
        # 別のセッションの振り返りの控えは使わない
        first = self.cli("--since", "7d", "--require-agent")
        self.assertEqual(first.returncode, 0, first.stdout)
        os.environ["KIRO_SESSION_ID"] = "sess_other"
        self.late_prompt()
        self.assertIn("tool:npm run lint", json.dumps(self.facts(), ensure_ascii=False))

    def test_without_a_session_or_with_an_explicit_end_the_time_of_the_run_is_the_end(self):
        os.environ.pop("KIRO_SESSION_ID")
        done = self.cli("--since", "7d")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(aggregate.PERIOD_END, self.state())
        self.assertNotIn("期間の終わりを、この時刻に決めました。", done.stdout)
        # --until を付けた集約は、控えより --until を使う
        os.environ["KIRO_SESSION_ID"] = self.RETRO
        self.assertEqual(self.cli("--since", "7d", "--require-agent").returncode, 0)
        self.late_prompt()
        explicit = self.cli("--since", "7d", "--until", "2099-01-01", "--section", "facts")
        self.assertNotIn("この振り返りの最初の集約の時刻", explicit.stdout)
        self.assertIn("tool:npm run lint", explicit.stdout)


if __name__ == "__main__":
    import unittest
    unittest.main()
