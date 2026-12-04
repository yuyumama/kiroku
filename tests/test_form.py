"""版12：案を、仕組みの側に寄せる。

2026-12 の利用者の報告：一歩先の案のほかは、決まりの文章を足す案ばかりで、小手先に見えた。
毎回必ず行う確認は、文章ではなく仕組み（hook、テスト、lint）にしないと、同じ種類の手間が残る。
そこで、案の形を検査する。

- 形が steering の案には「仕組みにしない理由」が要る。
- 対象の型に既存の決まりがある案には「効かなかった理由」が要る。「文章では守れない」なら steering にしない。
- 常時読み込みの決まりが目安を超えているとき、常時読み込みのファイルを対象にする案には「削る・移すもの」が要る。
- 集約に、kiroku 以外の skill、エージェント、hook の説明文を出す。

データはすべて作り物です（実在のプロジェクトのパスやコマンドは使わない）。
"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from test_kiroku import KIT, aggregate
import test_skeleton
from test_skeleton import SkeletonBase   # 試験の本体を持たない基底クラス

reportcheck = aggregate.reportcheck
skeleton = aggregate.skeleton
REVIEW = os.path.join(KIT, "review.py")
ELEVENTH_FORMAT_VERSION = "d626cb7"   # 版11の骨組みを作っていた main（PR #35 のマージ。案の形の検査を足す前）

PROJECT = "## ハーネスへの改善案（プロジェクト内）"
RULE = "`.kiro/steering/testing.md`「テストは make test で実行する。」"
OBSERVED = "### 1. テストの動かし方を間違える\n\n- 対象の型：`tool:make test`\n- 対応する既存の決まり：%s\n" % RULE
NO_RULE = "### 1. テストの動かし方を間違える\n\n- 対象の型：`tool:make test`\n- 対応する既存の決まり：なし\n"
WHY_NOT = ("仕組みにしない理由", "人が場面ごとに決める方針で、機械的に判定できない")
BUDGET = {"files": [".kiro/steering/testing.md", "AGENTS.md"], "other": [".kiro/steering/style.md"],
          "total": 9000, "guide": 8000}


def proposal(form, *fields, number=1, files="`.kiro/steering/testing.md`"):
    lines = ["### P%d. テストの動かし方を直す" % number, "", "- 対象の型：`tool:make test`", "- 形：%s" % form,
             "- 対象のファイル：%s" % files]
    return "\n".join(lines + ["- %s：%s" % field for field in fields]) + "\n"


def report(*proposals, observed=NO_RULE, section=PROJECT):
    return "\n".join(["## 観測した型・継続方針", "", observed, section, ""] + list(proposals)
                     + ["## 様子見", "", "なし"]) + "\n"


class FormRuleTest(unittest.TestCase):
    """reportcheck.form_rules。欄の有無と、決まった言葉だけを見る。文章の意味は判定しない。"""

    def errors(self, text, budget=None):
        return reportcheck.form_rules(text, budget)[0]

    def test_a_steering_proposal_says_why_it_is_not_a_mechanism(self):
        missing = self.errors(report(proposal("steering。方針だから")))
        self.assertEqual(len(missing), 1, missing)
        self.assertIn("P1：形が steering の案には、「- 仕組みにしない理由：」を書いてください", missing[0])
        self.assertTrue(self.errors(report(proposal("Steering（常時読み込み）"))))   # 大文字・小文字を区別しない
        self.assertTrue(self.errors(report(proposal("steering", ("仕組みにしない理由", "なし")))))   # 「なし」は書いていない
        self.assertEqual(self.errors(report(proposal("steering。方針だから", WHY_NOT))), [])
        self.assertEqual(self.errors(report(proposal("hook。毎回の機械的な確認だから"))), [])
        # 一歩先の案も同じ
        self.assertTrue(self.errors(report(proposal("steering"), section="## 一歩先の改善案")))
        self.assertTrue(self.errors(report(proposal("steering"), section="## ハーネスへの改善案（ユーザー共通）")))

    def test_a_type_with_an_existing_rule_needs_why_the_rule_did_not_work(self):
        missing = self.errors(report(proposal("hook"), observed=OBSERVED))
        self.assertEqual(len(missing), 1, missing)
        self.assertIn("対象の型 `tool:make test` には、既存の決まりがあります", missing[0])
        self.assertTrue(self.errors(report(proposal("hook", ("効かなかった理由", "よく分からない")), observed=OBSERVED)))
        self.assertEqual(self.errors(report(proposal("hook", ("効かなかった理由", "文章では守れない。毎回の確認だから")),
                                            observed=OBSERVED)), [])
        self.assertEqual(self.errors(report(proposal("steering", WHY_NOT, ("効かなかった理由", "文面が曖昧。例が無い")),
                                            observed=OBSERVED)), [])
        # 文章では守れないとした決まりを、また文章にしない
        again = self.errors(report(proposal("steering", WHY_NOT, ("効かなかった理由", "文章では守れない")),
                                   observed=OBSERVED))
        self.assertEqual(len(again), 1, again)
        self.assertIn("「文章では守れない」とした決まりを、steering に書き足しています", again[0])
        # 既存の決まりが無い型には求めない
        self.assertEqual(self.errors(report(proposal("hook"), observed=NO_RULE)), [])

    def test_over_the_guide_an_always_loaded_target_says_what_to_cut_or_move(self):
        steering = proposal("steering", WHY_NOT)
        missing = self.errors(report(steering), BUDGET)
        self.assertEqual(len(missing), 1, missing)
        self.assertIn("常時読み込みの決まりは 9000 文字で、目安（8000 文字）を超えています", missing[0])
        self.assertIn("`.kiro/steering/testing.md`", missing[0])
        paid = proposal("steering", WHY_NOT, ("削る・移すもの", "`AGENTS.md` のテストの節を消す"))
        self.assertEqual(self.errors(report(paid), BUDGET), [])
        self.assertEqual(self.errors(report(proposal("hook", files="`.kiro/hooks/check.json`（新規）")), BUDGET), [])
        self.assertEqual(self.errors(report(steering), dict(BUDGET, total=8000)), [])   # 目安以下
        self.assertEqual(self.errors(report(steering), None), [])   # 控えが無い
        self.assertTrue(self.errors(report(proposal("steering", WHY_NOT, files="`./AGENTS.md`")), BUDGET))

    def test_over_the_guide_a_new_rule_file_counts_as_always_loaded(self):
        """新しい steering は既定で常時読み込み、AGENTS.md は条件を指定できない。足すのと同じに扱う。"""
        for target in ("`.kiro/steering/new.md`（新規）", "`src/AGENTS.md`（新規）", "`~/.kiro/steering/notes.md`（新規）"):
            missing = self.errors(report(proposal("steering", WHY_NOT, files=target)), BUDGET)
            self.assertEqual(len(missing), 1, target)
            self.assertIn("新しい steering か AGENTS.md（%s）" % target.split("（")[0], missing[0])
        # 既にある条件付きの steering に足すのは、常時読み込みを増やさない
        self.assertEqual(self.errors(report(proposal("steering", WHY_NOT, files="`.kiro/steering/style.md`")), BUDGET), [])
        conditional = proposal("steering", WHY_NOT, ("削る・移すもの", "増やさない。fileMatch で、src を触るときだけ読む"),
                               files="`.kiro/steering/new.md`（新規）")
        self.assertEqual(self.errors(report(conditional), BUDGET), [])

    def test_a_topic_target_with_a_record_type_in_the_proposal_is_told(self):
        """2026-12-02 の実機の確認（D40）：`make test` の失敗への案の対象の型が、会話からの型になった。

        会話からの型は、のちのノートが同じトピックの名前を使ったときだけ数えられる。同じ出来事なら、記録からの型を
        対象の型にしたほうが、採用した後の効果を記録から追える。同じ出来事かは決められないので、不一致にはしない。
        """
        topic = ("### P1. テストのコマンドを直す\n\n- 対象の型：`topic:テストの頼み方`\n- 形：hook\n"
                 "- 手がかり：`tool:make test`、`topic:テストの頼み方`\n- 対象のファイル：`.kiro/hooks/check.json`（新規）\n")
        errors, notices = reportcheck.form_rules(report(topic))
        self.assertEqual(errors, [])
        self.assertIn("P1：対象の型は会話からの型 `topic:テストの頼み方` ですが、この案に記録からの型（`tool:make test`）が"
                      "あります。", notices[0])
        # 記録からの型を対象の型にしたとき、記録からの型が無いとき、は知らせない
        for body in (topic.replace("- 対象の型：`topic:テストの頼み方`", "- 対象の型：`tool:make test`"),
                     topic.replace("`tool:make test`、", "")):
            self.assertEqual(reportcheck.form_rules(report(body))[1], ["案の形：hook 1 件"])

    def test_the_forms_are_counted_for_the_reader(self):
        text = report(proposal("steering", WHY_NOT), proposal("hook", number=2), proposal("Steering", WHY_NOT, number=3),
                      "### P4. 形を書かない案\n\n- 対象の型：`tool:make test`\n")
        errors, notices = reportcheck.form_rules(text)
        self.assertEqual(errors, [])
        self.assertEqual(notices, ["案の形：steering 2 件、hook 1 件、記載なし 1 件"])


class FormReportTest(SkeletonBase):
    """骨組みの版12。目安を超えているかは、骨組みを作った時点の控えで決める。"""

    OBSERVED_BODY = ("### 1. テストの動かし方を間違える\n\n- 対象の型：`tool:make test`\n"
                     "- 引用（ファイル）：%s\n- 対応する既存の決まり：`.kiro/steering/testing.md`\n" % RULE)
    STEERING = ("### P1. テストの動かし方を、決まりに書き足す\n\n- 対象の型：`tool:make test`\n"
                "- 形：steering。方針として書く\n- 対象のファイル：`.kiro/steering/testing.md`\n"
                "- 引用（ファイル）：%s\n- 変更の内容：…\n" % RULE)

    def configure(self, **values):
        path = Path(self.root, ".kiro/kiroku/config.json")
        config = json.loads(path.read_text(encoding="utf-8"))
        config.update(values)
        path.write_text(json.dumps(config), encoding="utf-8")

    def place(self, text, heading, body):
        """節の欄（目印の行）を body に置き換える。スクリプトが書いた行（目安の行など）は残す。"""
        lines = text.split("\n")
        for index in range(lines.index(heading) + 1, len(lines)):
            if skeleton.SLOT.search(lines[index]):
                lines[index] = body.rstrip("\n")
                return "\n".join(lines)
        raise AssertionError("欄がありません：" + heading)

    def filled(self, text, proposal, observed=None):
        body = self.place(text, PROJECT, proposal)
        if observed:
            body = self.place(body, "## 観測した型・継続方針", observed)
        return skeleton.SLOT.sub("なし", body).replace(skeleton.slot("確認済み／未確認"), "確認済み")

    def test_the_check_holds_a_steering_proposal_and_an_existing_rule_to_the_form(self):
        path, text = self.new_report()
        self.assertTrue(text.startswith(skeleton.MARK))   # 版12から（版13は承認の区分だけを変えた）
        self.assertNotIn("目安（", text)   # 目安を超えていなければ、骨組みは何も書かない
        done = self.check(path, self.filled(text, self.STEERING, self.OBSERVED_BODY))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("「- 仕組みにしない理由：」", done.stdout)
        self.assertIn("「- 効かなかった理由：」", done.stdout)
        shaped = self.STEERING.replace("- 変更の内容：", "- 仕組みにしない理由：%s\n- 効かなかった理由：文面が曖昧。例が無い\n"
                                       "- 変更の内容：" % WHY_NOT[1])
        done = self.check(path, self.filled(text, shaped, self.OBSERVED_BODY))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("案の形：steering 1 件", done.stdout)

    def test_the_guide_comes_from_the_settings_and_the_check_uses_the_kept_figures(self):
        self.configure(steering_always_chars=10)
        total = aggregate.aggregate(self.root)["steering"]["always_total"]
        self.assertGreater(total, 10)
        path, text = self.new_report()
        line = ("常時読み込みの決まりは %d 文字で、目安（10 文字）を超えています。常時読み込みのファイル"
                "（`.kiro/steering/testing.md`）や、新しい steering・AGENTS.md を対象にする案には、"
                "「削る・移すもの」を書きます。" % total)
        self.assertEqual(text.count(line), 2, text)   # 一歩先の改善案と、プロジェクト内の改善案の頭
        shaped = self.STEERING.replace("- 変更の内容：", "- 仕組みにしない理由：%s\n- 変更の内容：" % WHY_NOT[1])
        done = self.check(path, self.filled(text, shaped))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("「- 削る・移すもの：」", done.stdout)
        paid = shaped.replace("- 変更の内容：", "- 削る・移すもの：古い手順の節を消す\n- 変更の内容：")
        done = self.check(path, self.filled(text, paid))
        self.assertEqual(done.returncode, 0, done.stdout)
        # 目安の行は、スクリプトが書いた行。案で上書きすると不一致。節の中身にも数えない
        overwritten = skeleton.SLOT.sub("なし", self.propose(text, paid)).replace(
            skeleton.slot("確認済み／未確認"), "確認済み")
        self.assertIn("スクリプトが書いた行が、消えているか、書き換えられています：常時読み込みの決まりは",
                      self.check(path, overwritten).stdout)
        emptied = self.filled(text, paid).replace(skeleton.ONE_STEP_HEADING + "\n\n" + line + "\n\nなし\n",
                                                  skeleton.ONE_STEP_HEADING + "\n\n" + line + "\n\n")
        self.assertIn("欄が空のままです", self.check(path, emptied).stdout)
        # 骨組みを作った後に設定やファイルを直しても、このレポートは作った時点の控えで検査する
        self.configure(steering_always_chars=8000)
        self.write(".kiro/steering/testing.md", "テストは make test で実行する。\n" * 3)
        done = self.check(path, self.filled(text, paid))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(self.check(path, self.filled(text, shaped)).returncode, 1)
        # 控えが無い（消えた、形が違う）ときは、その検査をせず、そう知らせる
        state_path = self.data / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["report_budget"] = {path.stem: {"files": "壊れた控え"}}
        state_path.write_text(json.dumps(state), encoding="utf-8")
        done = self.check(path, self.filled(text, shaped))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("常時読み込みの決まりの控えが無いので", done.stdout)

    def test_a_setting_that_is_not_a_positive_number_runs_on_the_default(self):
        for value in (0, -1, "8000", None):
            self.configure(steering_always_chars=value)
            self.assertEqual(aggregate.aggregate(self.root)["steering"]["guide"], 8000, value)

    def test_reports_before_the_twelfth_format_keep_their_rules(self):
        path, text = self.new_report()
        filled = self.filled(text, self.STEERING, self.OBSERVED_BODY)
        self.assertEqual(self.check(path, filled).returncode, 1)
        earlier = filled.replace(skeleton.MARK, "<!-- kiroku-report:11 -->")
        done = self.check(path, earlier)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertNotIn("案の形：", done.stdout)

    def test_eleventh_format_report_from_the_previous_version_still_passes(self):
        """版11（案の形の検査を足す前の main）で作り、検査を通ったレポートが、更新しただけで不一致にならない。"""
        work = Path(tempfile.mkdtemp(prefix="kiroku-old-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        scripts = test_skeleton.old_scripts(work, ELEVENTH_FORMAT_VERSION)
        if scripts is None:
            self.skipTest("以前の版（%s）が git の履歴にありません" % ELEVENTH_FORMAT_VERSION)
        old = self.cli("--since", "7d", "--new-report", script=str(scripts / "aggregate.py"))
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        path = sorted((self.data / "reports").glob("*.md"), key=lambda p: p.stem)[-1]
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- kiroku-report:11 -->"))
        filled = self.filled(text, self.STEERING, self.OBSERVED_BODY)
        path.write_text(filled, encoding="utf-8")
        before = self.cli("--check-report", str(path), script=str(scripts / "aggregate.py"))
        self.assertEqual(before.returncode, 0, before.stdout)
        after = self.cli("--check-report", str(path))
        self.assertEqual(after.returncode, 0, after.stdout)
        # 更新の後に作るレポートは今の版（版12以降）
        newer, made = self.new_report()
        self.assertTrue(made.startswith(skeleton.MARK))


class MechanismTest(SkeletonBase):
    """既存の仕組みの一覧。説明文だけを出し、kiroku 自身のものは出さない。"""

    def test_skills_agents_and_hooks_are_listed_with_their_descriptions(self):
        self.write(".kiro/skills/add-category/SKILL.md",
                   "---\nname: add-category\ndescription: >\n  カテゴリを足す手順。\n  カテゴリの追加を頼まれたときに使う。\n---\n本文\n")
        self.write(".kiro/agents/reviewer.json", json.dumps({"name": "reviewer", "description": "変更を読んで指摘する"}))
        self.write(".kiro/agents/kiroku-retro.json", json.dumps({"name": "kiroku-retro", "description": "kiroku 自身"}))
        self.write(".kiro/hooks/checks.json", json.dumps({"version": "v1", "hooks": [
            {"name": "check-syntax", "trigger": "PostToolUse", "description": "保存したファイルの構文を確かめる"},
            {"name": "kiroku-record-tool", "trigger": "PostToolUse", "description": "kiroku 自身"}]}))
        self.write(".kiro/hooks/broken.json", "{")
        long_text = "長い説明。" * 60
        skill = self.home / "skills" / "write-notes" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: write-notes\ndescription: %s\n---\n" % long_text, encoding="utf-8")
        output = aggregate.render(aggregate.aggregate(self.root))
        section = output.split("## 既存の仕組み（kiroku 以外の skill、エージェント、hook の説明文）")[1].split("\n## ")[0]
        self.assertIn("- skill `add-category`（`.kiro/skills/add-category/SKILL.md`）：カテゴリを足す手順。"
                      " カテゴリの追加を頼まれたときに使う。", section)
        self.assertIn("- エージェント `reviewer`（`.kiro/agents/reviewer.json`）：変更を読んで指摘する", section)
        self.assertIn("- hook `check-syntax`（`.kiro/hooks/checks.json`、トリガー PostToolUse）：保存したファイルの構文を"
                      "確かめる", section)
        self.assertIn("- skill `write-notes`（`~/.kiro/skills/write-notes/SKILL.md`）：%s…" % long_text[:160], section)
        # 読めない定義は、黙って飛ばさない（その hook は動いていないかもしれない）
        self.assertIn("- 読めない定義 `broken.json`（`.kiro/hooks/broken.json`）：ファイルを読めない、または JSON として読めない",
                      section)
        self.assertNotIn("kiroku", section)
        # 版12で足した一覧のパスは、版12のレポートの手がかりになる。版11までは、作ったときのまま
        self.assertIn(".kiro/agents/reviewer.json", aggregate.clues(aggregate.aggregate(self.root)))
        earlier = aggregate.as_version(aggregate.aggregate(self.root), 11)
        self.assertNotIn(".kiro/agents/reviewer.json", aggregate.clues(earlier))

    def test_no_mechanism_is_said_plainly(self):
        os.remove(os.path.join(self.root, ".kiro/skills/add-category/SKILL.md"))
        output = aggregate.render(aggregate.aggregate(self.root))
        self.assertIn("## 既存の仕組み（kiroku 以外の skill、エージェント、hook の説明文）", output)
        section = output.split("## 既存の仕組み（kiroku 以外の skill、エージェント、hook の説明文）")[1].split("\n## ")[0]
        self.assertTrue(section.rstrip().endswith("なし"), section)


class ReviewFormTest(SkeletonBase):
    def test_the_review_summary_counts_proposals_by_form(self):
        self.report("2026-11-01-0900", "### P1. 決まりを足す\n- 対象の型：`tool:make test`\n- 形：steering。方針だから\n\n"
                                       "### P2. 確認を hook にする\n- 対象の型：`tool:make test`\n- 形：Hook（コマンド）\n\n"
                                       "### P3. 以前の案\n- 対象の型：`tool:make test`\n")
        self.decide("2026-11-01-0900#P2", "adopted", 3)
        summary = self.cli(script=REVIEW).stdout
        self.assertIn("案の形（最初に書いた形）：", summary)
        table = summary.split("案の形（最初に書いた形）：")[1]
        for row in ("| hook | 1 | 0 | 0 |", "| steering | 0 | 0 | 1 |", "| 記載なし | 0 | 0 | 1 |"):
            self.assertIn(row, table)


if __name__ == "__main__":
    unittest.main()
