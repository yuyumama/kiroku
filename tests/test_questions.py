"""利用者に確かめたこと（骨組みの版5）。答えの引用を、振り返り自身のセッションの利用者の発話と照合する。

ログの形は Kiro CLI 3.3.0 で実測したもの（docs/retro/verification.md）を模している。
エージェントが欄を埋める操作は、文字列の置き換えで模している。Kiro と LLM が実際にどう質問し、
利用者がどう答えるかは確かめていない。
"""
import json
import os

import test_skeleton   # テストのクラスは名前で取り込まない（取り込むと、そのテストがここでも走る）
from test_skeleton import LEDGER, PROPOSAL, aggregate, skeleton

QUESTION = ("### Q1. 作業の終わりに、テストを自動で実行する仕組みを使うか\n\n"
            "- 手がかり：`tool:make test`\n"
            "- 見立て：a（使ってみたい）。同じテストの失敗が続いている\n"
            "- 回答：a（見立てのとおり）\n"
            "- 引用（回答）：「はい」\n"
            "- 反映：P1 を出した")


class QuestionTest(test_skeleton.SkeletonBase):
    RETRO = "sess_retro"
    retro_log = test_skeleton.ReadRecordTest.retro_log
    call = test_skeleton.ReadRecordTest.call
    made = test_skeleton.ReadRecordTest.made

    def setUp(self):
        super().setUp()
        self.addCleanup(os.environ.pop, "KIRO_SESSION_ID", None)
        os.environ["KIRO_SESSION_ID"] = self.RETRO

    def started(self):
        """振り返りの始め：/kiroku-retro の発話と、手順1の集約。"""
        return [{"type": "user", "content": "/kiroku-retro"}] + self.call(
            "a1", "execute_bash",
            {"command": "python3 .kiro/skills/kiroku-retro/scripts/aggregate.py --since 7d --require-agent"})

    def answered(self, *texts):
        """振り返りを始め、利用者が答え、骨組みを作った、までのログの行。"""
        return self.started() + [{"type": "user", "content": text} for text in texts] + self.made()

    def ask(self, text, body):
        marker = skeleton.QUESTION_HEADING + "\n\n"
        start = text.index(marker) + len(marker)
        return text[:start] + body + text[text.index("\n", start):]

    def written(self, rows, body, proposal=PROPOSAL):
        if rows is not None:
            self.retro_log(rows)
        for stale in (self.data / "reports").glob("*.md"):
            stale.unlink()
        path, text = self.new_report()
        filled = self.ask(text, body).replace(skeleton.slot("確認済み／未確認"), "未確認")
        filled = skeleton.SLOT.sub("なし", self.propose(filled, proposal))
        filled = filled.replace("- 読めなかった範囲（未確認）：なし", "- 読めなかった範囲（未確認）：表のとおり")
        return path, filled

    def result(self, rows, body, proposal=PROPOSAL):
        path, filled = self.written(rows, body, proposal)
        done = self.check(path, filled)
        return done.returncode, done.stdout

    def setting(self, key, value):
        path = self.data.parent / "config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        config[key] = value
        path.write_text(json.dumps(config), encoding="utf-8")

    def test_the_section_comes_after_the_header_with_the_limit(self):
        path, text = self.new_report()
        self.assertIn(skeleton.QUESTION_HEADING + "\n\n【ここに書く：案を作る前に利用者に聞いた質問を、"
                      "件数の上限なし（あれば全部）。", text)
        self.assertLess(text.index("- 読めなかった範囲（未確認）："), text.index(skeleton.QUESTION_HEADING))
        self.assertIn("- 利用者に聞く質問の上限：なし。答えで変わる案が大きい順に並べる",
                      aggregate.render(aggregate.aggregate(self.root)))
        self.setting("question_max", 2)
        self.assertIn("最大 2 件", self.new_report()[1])
        self.assertIn("- 利用者に聞く質問の上限：2 問", aggregate.render(aggregate.aggregate(self.root)))

    def test_without_a_limit_every_question_asked_is_checked(self):
        """件数の上限の既定は無い（2026-11-24 の決定）。何問でも、引用の照合は1問ずつ行う。"""
        asked = "\n\n".join(QUESTION.replace("### Q1. ", "### Q%d. " % n) for n in range(1, 6))
        code, out = self.result(self.answered("はい"), asked)
        self.assertEqual(code, 0, out)
        wrong = asked.replace("### Q5. 作業の終わりに、テストを自動で実行する仕組みを使うか\n\n- 手がかり：`tool:make test`\n"
                              "- 見立て：a（使ってみたい）。同じテストの失敗が続いている\n- 回答：a（見立てのとおり）\n"
                              "- 引用（回答）：「はい」",
                              "### Q5. 作業の終わりに、テストを自動で実行する仕組みを使うか\n\n- 手がかり：`tool:make test`\n"
                              "- 見立て：a（使ってみたい）。同じテストの失敗が続いている\n- 回答：b\n"
                              "- 引用（回答）：「Q5=b」")
        code, out = self.result(self.answered("はい"), wrong)
        self.assertEqual(code, 1, out)
        self.assertIn("Q5：引用（回答）「Q5=b」が、この振り返りでの利用者の発話にありません", out)

    def test_an_answer_the_user_wrote_passes(self):
        code, out = self.result(self.answered("はい"), QUESTION)
        self.assertEqual(code, 0, out)

    def test_an_answer_the_user_never_wrote_fails(self):
        code, out = self.result(self.answered("Q1=b"), QUESTION)
        self.assertEqual(code, 1, out)
        self.assertIn("この振り返りでの利用者の発話にありません", out)

    def test_answers_before_the_retro_or_by_the_agent_are_not_answers(self):
        rows = [{"type": "user", "content": "はい"}] + self.started() \
            + [{"type": "assistant", "content": "はい"}] + self.made()
        code, out = self.result(rows, QUESTION)
        self.assertEqual(code, 1, out)
        self.assertIn("この振り返りでの利用者の発話にありません", out)

    def test_a_short_answer_must_be_the_whole_message(self):
        rows = self.answered("はい、Q2 は c")
        code, out = self.result(rows, QUESTION)
        self.assertEqual(code, 1, out)
        longer = QUESTION.replace("「はい」", "「はい、Q2 は c」")
        code, out = self.result(rows, longer)
        self.assertEqual(code, 0, out)
        hinted = QUESTION.replace("「はい」", "index 3「はい、Q2 は c」")
        code, out = self.result(rows, hinted)
        self.assertEqual(code, 0, out)

    def test_numbered_short_answers_can_be_quoted_from_one_message(self):
        """1通でまとめて答えたとき、「Q1 a」のような番号つきの答えは、質問ごとに引用できる（2026-11-25 の報告）。"""
        rows = self.answered("Q1 a、Q2 c")
        code, out = self.result(rows, QUESTION.replace("「はい」", "「Q1 a」"))
        self.assertEqual(code, 0, out)
        code, out = self.result(rows, QUESTION.replace("「はい」", "「Q3 b」"))   # 発話に無い
        self.assertEqual(code, 1, out)
        code, out = self.result(self.answered("Q12 a"), QUESTION.replace("「はい」", "「Q1 a」"))   # 別の番号の一部
        self.assertEqual(code, 1, out)
        code, out = self.result(rows, QUESTION.replace("「はい」", "「a」"))   # 番号の無い短い答えは、これまでどおり
        self.assertEqual(code, 1, out)

    def test_unanswered_needs_no_quote_but_an_answer_does(self):
        unanswered = QUESTION.replace("- 回答：a（見立てのとおり）", "- 回答：未回答").replace(
            "- 引用（回答）：「はい」\n", "").replace("- 反映：P1 を出した", "- 反映：見立てのまま、様子見に書いた")
        code, out = self.result(self.answered(), unanswered)
        self.assertEqual(code, 0, out)
        unquoted = QUESTION.replace("- 引用（回答）：「はい」\n", "")
        code, out = self.result(self.answered("はい"), unquoted)
        self.assertEqual(code, 1, out)
        self.assertIn("引用（回答）", out)

    def test_every_field_is_needed(self):
        code, out = self.result(self.answered("はい"), QUESTION.replace("- 見立て：a（使ってみたい）。同じテストの失敗が続いている\n", ""))
        self.assertEqual(code, 1, out)
        self.assertIn("Q1：見立て を書いてください", out)
        code, out = self.result(self.answered("はい"), "質問をして、答えをもらった")
        self.assertEqual(code, 1, out)
        self.assertIn("`### Q<番号>. `", out)
        code, out = self.result(self.answered(), "なし")
        self.assertEqual(code, 0, out)

    def test_the_number_of_questions_is_capped_by_the_setting(self):
        second = QUESTION.replace("### Q1. ", "### Q2. ")
        self.setting("question_max", 1)
        code, out = self.result(self.answered("はい"), QUESTION + "\n\n" + second)
        self.assertEqual(code, 1, out)
        self.assertIn("2 件あります。上限は 1 件", out)
        self.setting("question_max", 0)
        path, text = self.new_report()
        self.assertIn("質問しない設定（question_max が 0）", text)
        code, out = self.result(self.answered("はい"), QUESTION)
        self.assertEqual(code, 1, out)
        self.assertIn("上限は 0 件", out)
        code, out = self.result(self.answered(), "なし")
        self.assertEqual(code, 0, out)

    def test_question_numbers_are_unique(self):
        code, out = self.result(self.answered("はい"), QUESTION + "\n\n" + QUESTION)
        self.assertEqual(code, 1, out)
        self.assertIn("質問の番号 Q1 が 2 回", out)

    def test_the_clue_must_be_in_the_aggregate(self):
        general = QUESTION.replace("`tool:make test`", "テストは大事")
        code, out = self.result(self.answered("はい"), general)
        self.assertEqual(code, 1, out)
        self.assertIn("手がかりの無い一般的な質問はしません", out)
        unknown = QUESTION.replace("`tool:make test`", "`tool:npm run build`")
        code, out = self.result(self.answered("はい"), unknown)
        self.assertEqual(code, 1, out)
        for clue in ("`D5`", "`.kiro/steering/testing.md`", "`make test`"):
            code, out = self.result(self.answered("はい"), QUESTION.replace("`tool:make test`", clue))
            self.assertEqual(code, 0, clue + out)

    def test_a_file_in_the_harness_table_can_be_the_clue(self):
        """版6から、比べたハーネスの表のファイルも、質問の手がかりにできる（文書に書かれた手作業の確認を聞くため）。"""
        clued = QUESTION.replace("`tool:make test`", "`.kiro/skills/add-category/SKILL.md`")
        code, out = self.result(self.answered("はい"), clued)
        self.assertEqual(code, 0, out)
        # 版5までのレポートは、作ったときの規則のまま（集約の出力に無いパスは、手がかりにならない）。
        path, filled = self.written(self.answered("はい"), clued)
        done = self.check(path, test_skeleton.earlier(filled, 5))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("手がかりの無い一般的な質問はしません", done.stdout)

    def test_a_best_practice_item_can_be_the_clue(self):
        """版7から、ベストプラクティス集の項目（候補・未確認を含む、骨組みの控えにあるもの）を手がかりにできる。"""
        clued = QUESTION.replace("`tool:make test`", "`practice:BP-P1`")
        code, out = self.result(self.answered("はい"), clued)
        self.assertEqual(code, 0, out)
        code, out = self.result(self.answered("はい"), QUESTION.replace("`tool:make test`", "`practice:BP-X9`"))
        self.assertEqual(code, 1, out)

    def test_a_manual_check_topic_can_be_the_clue(self):
        """手作業の確認から、合格条件を聞く（references/harness-guide.md の雛形）。"""
        said = "月末の集計は、いつもどおり私が画面で合計を確かめておきます"
        rows = [{"type": "user", "content": said}]
        self.write(".kiro/kiroku/data/notes/sess_dev.json", json.dumps({"session_id": "sess_dev", "findings": [
            {"kind": "manual_check", "topic": "月末の集計の確認", "summary": "月末の合計を、毎回目で確かめている",
             "quote": said, "index": 0, "context": "未確認"}]}, ensure_ascii=False))
        test_skeleton.test_unrecorded.UnrecordedCallTest.session_log(self, "sess_dev", rows)
        asked = ("### Q1. 月末の集計で、何が一致すれば確認済みにできるか\n\n"
                 "- 手がかり：`topic:月末の集計の確認`\n"
                 "- 見立て：c（わからない）。何を見ているかが、会話からは分からない\n"
                 "- 回答：a。通常分は合計が一致すればよい。返金だけは人が見る\n"
                 "- 引用（回答）：「通常分は合計が一致すればよい。返金だけは人が見る」\n"
                 "- 反映：P1 を出した")
        path, filled = self.written(self.answered("通常分は合計が一致すればよい。返金だけは人が見る"), asked)
        done = self.check(path, filled)
        self.assertEqual(done.returncode, 0, done.stdout)
        # 1回の手作業の確認でも対象の型になり、型ごとの負担（D6）にも出る。
        self.assertIn('"topic:月末の集計の確認": {"count": 1, "sessions": 1}', filled)
        self.assertIn("`topic:月末の集計の確認`", filled.split("## ハーネスの診断", 1)[1])

    def test_reflected_proposals_must_be_in_the_report(self):
        code, out = self.result(self.answered("はい"), QUESTION.replace("P1 を出した", "P7 を出した"))
        self.assertEqual(code, 1, out)
        self.assertIn("反映に書いた P7 が、このレポートの案にありません", out)
        older = QUESTION.replace("P1 を出した", "P1 を出した。前回の回答（2026-11-13-0856#P2）による")
        code, out = self.result(self.answered("はい"), older)
        self.assertEqual(code, 0, out)

    def test_answers_that_cannot_be_checked_are_reported_but_not_a_failure(self):
        # ログがまだ骨組みの作成まで届いていない。
        code, out = self.result(self.started() + [{"type": "user", "content": "Q1=b"}], QUESTION)
        self.assertEqual(code, 0, out)
        self.assertIn("利用者に確かめたことの引用は照合できませんでした（ログに、今回の骨組みの作成", out)
        # 振り返りのログが無い。
        os.environ["KIRO_SESSION_ID"] = "sess_nolog"
        code, out = self.result(None, QUESTION)
        self.assertEqual(code, 0, out)
        self.assertIn("振り返りのセッションのログを読めません", out)

    def test_previous_answers_are_shown_and_questions_are_not_proposals(self):
        path, filled = self.written(self.answered("はい"), QUESTION)
        done = self.check(path, filled)
        self.assertEqual(done.returncode, 0, done.stdout)
        data = aggregate.aggregate(self.root)
        self.assertEqual([(row["id"], row["answer"]) for row in data["answers"]],
                         [("%s#Q1" % path.stem, "a（見立てのとおり）")])
        self.assertIn("## 前回までの回答（1 件）", aggregate.render(data))
        self.assertIn("- `%s#Q1` 作業の終わりに、テストを自動で実行する仕組みを使うか：a（見立てのとおり）（反映：P1 を出した）"
                      % path.stem, aggregate.render(data))
        # 検査するレポート自身と、その後のレポートの答えは、前回の答えに数えない。
        self.assertEqual(aggregate.answers.previous(self.root, before=path.stem), [])
        listing = self.cli("list", script=LEDGER).stdout
        self.assertIn("%s#P1" % path.stem, listing)
        self.assertNotIn("Q1", listing)

    def test_unanswered_questions_are_apart_and_asked_again_up_to_the_limit(self):
        """#41 の2：答えの無かった質問は「前回までの回答」に入れず、分けて出し、今回も当てはまるなら聞き直す。

        設計（questions-and-debug-design.md の 4.6）は「未回答の質問は、今回も当てはまるなら、もう一度聞いてよい」。
        版12までは、未回答も答えと同じ形で並べ、「新しい観測が無ければ、同じことを聞き直しません」と書いていた。
        """
        silent = QUESTION.replace("- 回答：a（見立てのとおり）\n- 引用（回答）：「はい」\n", "- 回答：未回答\n")
        path, filled = self.written(self.answered("はい"), silent)
        self.assertEqual(self.check(path, filled).returncode, 0)
        data = aggregate.aggregate(self.root)
        self.assertEqual([(r["id"], r["asked"], r["reask"]) for r in data["unanswered"]], [(path.stem + "#Q1", 1, True)])
        text = aggregate.render(data)
        self.assertNotIn("## 前回までの回答", text)
        self.assertIn("## 答えの無かった質問（1 件）", text)
        self.assertIn("今回も当てはまるなら、もう一度聞きます。", text)
        self.assertIn("- `%s#Q1` 作業の終わりに、テストを自動で実行する仕組みを使うか：答えの無かった回 1"
                      "（聞き直す。反映：P1 を出した）" % path.stem, text)
        # 続けて2回（question_reask_max の既定）答えが無ければ、聞き直さない。出すのは、いちばん新しい回だけ
        later = path.with_name(path.stem + "59.md")
        later.write_text(filled, encoding="utf-8")
        data = aggregate.aggregate(self.root)
        self.assertEqual([(r["id"], r["asked"], r["reask"]) for r in data["unanswered"]], [(later.stem + "#Q1", 2, False)])
        self.assertIn("答えの無かった回 2（聞き直さない。", aggregate.render(data))
        self.setting("question_reask_max", 3)
        self.assertTrue(aggregate.aggregate(self.root)["unanswered"][0]["reask"])
        self.setting("question_reask_max", 0)
        data = aggregate.aggregate(self.root)
        self.assertFalse(data["unanswered"][0]["reask"])
        self.assertIn("設定（question_reask_max）が 0 なので、聞き直しません。", aggregate.render(data))
        # 次の回で答えがあれば、答えの無かった質問から外れ、前回までの回答に出る
        answered = path.with_name(path.stem + "59-2.md")
        answered.write_text(filled.replace("- 回答：未回答\n", "- 回答：a（見立てのとおり）\n- 引用（回答）：「はい」\n"),
                            encoding="utf-8")
        data = aggregate.aggregate(self.root)
        self.assertEqual(data["unanswered"], [])
        self.assertIn("## 前回までの回答（1 件）", aggregate.render(data))
        # 手がかりの違う質問は、別の問いとして数える
        other = path.with_name(path.stem + "59-3.md")
        other.write_text(filled.replace("`tool:make test`", "`D2:.kiro/steering/build.md:make build`", 1),
                         encoding="utf-8")
        self.assertEqual([(r["id"], r["asked"]) for r in aggregate.aggregate(self.root)["unanswered"]],
                         [(other.stem + "#Q1", 1)])

    def test_drafts_are_not_read_for_previous_answers(self):
        path, text = self.new_report()
        path.write_text(self.ask(text, QUESTION), encoding="utf-8")   # 書きかけ（ほかの欄が残っている）
        self.assertTrue(skeleton.is_draft(path.read_text(encoding="utf-8")))
        self.assertEqual(aggregate.aggregate(self.root)["answers"], [])
