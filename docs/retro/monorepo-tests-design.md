# パッケージごとのテストの結果を取り込む：調査と設計

2026-12-03。調査と実装。[#39](https://github.com/yuyumama/kiroku/issues/39) の項目3（モノレポの glob）と項目8（「重なり」より先に「変わっていない」を判定する）に当たる。
実装は自動テストと、作り物のリポジトリでの模擬だけで確かめた。Kiro の実機では未検証。使い方は [README.md](README.md) の「パッケージごとのレポート（モノレポ）」。

## 要点

- 利用者の振り返りで、テストの記録設定に当たる実行の大半が、結果不明だった（レポートの中身は、このリポジトリに載せない）。
- 利用者の環境で確かめると、テストは設定どおりの場所に、毎回 JUnit を書いていた。原因は kiroku 側にあった。
- その使い方は、パッケージごとに JUnit を書くモノレポで、エージェントがワークツリーを作り、いくつもの会話が並んで動くもの。
- ワークツリーを記録する前の版は、ワークツリーで動いたテストを `report_stale`、会話の重なったテストを `ambiguous_test_run` にしていた。
- 今の版（`0651c44`）でも、1つのパッケージだけを動かすと、ほかのパッケージのレポートが古いまま残るので、`report_partly_stale` として保留していた。
- 直した。実行の間に新しくできたか書き換わったファイルだけを、その実行の結果として読む。
- 直すと、パッケージをまたいだ同じ名前のテストが、同じテストとして扱われる。テストID の頭にレポートのフォルダを付け、テストのファイルの候補も、そのフォルダに近いものに絞る。

## 1. 原因の調査

作り物のリポジトリ（パッケージ2つ。どちらにもレポートがある）に、フックの入力を流して比べた。

| 実行 | ワークツリーを記録する前の版 | `0651c44` | この変更の後 |
|---|---|---|---|
| ワークツリーで、1つのパッケージのテスト | `report_stale` | `report_partly_stale` | 取り込む |
| 2つの会話が、別々のワークツリーで同時にテスト（パッケージ1つ） | 2つとも `ambiguous_test_run` | 取り込む | 取り込む |
| 主のフォルダで、1つのパッケージのテスト | `report_partly_stale` | `report_partly_stale` | 取り込む |
| JUnit を書かない実行。裏で起動した実行の印が残っているとき | `ambiguous_test_run` | `ambiguous_test_run` | `report_stale` |

- ワークツリーを記録する前の版は、主のフォルダのレポートだけを見ていた。ワークツリーで書かれたレポートは見えず、主のフォルダのものは変わらないので `report_stale` になる。
- 同じ版は、同じレポートを使う実行が時間的に重なると、場所を問わず `ambiguous_test_run` にしていた。会話が並んで動く使い方では、多くの実行がこれに当たる。ワークツリーを記録する版（[worktree-design.md](worktree-design.md)）で、ワークツリーどうしの重なりは区別できるようになった。
- `0651c44` に残っていた原因は、glob に当たるファイルのうち1つでも実行の前と同じなら保留する決まり（`report_partly_stale`）。モノレポでは、ほかのパッケージのレポートが必ず古いまま残るので、2つ目のパッケージのレポートができた後は、ほとんど取り込めない。
- 重なりの判定が「実行の間にレポートが変わったか」の判定より先にあったので、何も書かれていない実行も `ambiguous_test_run` になっていた。裏で起動した実行の印は、レポートが変わるまで（最長 `test_start_max_seconds`）残るので、テストが JUnit を書かないことが、長い間「重なり」に見えた。

### 直すと表に出る問題

pytest の JUnit の classname は、ファイルのパスを `.` でつないだもので（[judgment-review.md](judgment-review.md) の「JUnit の形」。pytest 8.3.3 のソースで確認）、基準は pytest の設定ファイルのあるフォルダ（6節の本物の pytest で確認）。パッケージごとに設定ファイルがあると、どのパッケージでも `tests.test_a` のような同じ名前になる。

- **同じ名前のテスト**：kiroku はテストID（`classname::name`）で履歴を持つ。パッケージ a で通ったテストと同じ名前の、パッケージ b のテストが落ちると、a の記録を基準に回帰候補にしうる。
- **テストのファイル**：`tests.test_a` は、どのパッケージの `tests/test_a.py` にも当たる。テスト駆動で b のテストを書き換えて落ちても、候補が2つあって一部だけが変わったので「特定できず」になり、Red 候補ではなく回帰候補に入る。

## 2. 調べたこと

### 公式資料

- pytest の `--junit-xml=path` は、`path` に XML を書く（[How to manage logging and output](https://docs.pytest.org/en/stable/how-to/output.html) の「Creating JUnitXML format files」）。`junit_family` の既定は 6.1 から `xunit2`、`junit_suite_name` の既定は `pytest`（[API Reference](https://docs.pytest.org/en/stable/reference/reference.html)）。スイートの名前は、パッケージを区別しない。
- pytest の出力の頁の例には、testcase に `file` と `line` が付いた形がある。どの `junit_family` の例かは書かれていない。kiroku は、既定の `xunit2` では `file` を出さないことを、ソースで確かめた形に頼る（上の judgment-review.md）。pytest 9.1.1 の出力でも、`file` は無かった（6節）。
- vitest の JUnit レポーターの classname は、既定でプロジェクトのルートからの相対パス（[Reporters](https://vitest.dev/guide/reporters) の「JUnit Reporter」、`classnameTemplate`）。書き出す場所は `outputFile`（[outputFile](https://vitest.dev/config/outputfile)）。
- Kiro：フックの入力も、記録を取るときの順序も変えないので、Kiro の挙動には依存しない。

### 似た実装

| リポジトリ | 要点 | 採り入れる | 採り入れない |
|---|---|---|---|
| [jenkinsci/junit-plugin](https://github.com/jenkinsci/junit-plugin)（[`1b59deb`](https://github.com/jenkinsci/junit-plugin/blob/1b59debc0280bb82691da4c683adc0b7313fc6d8/src/main/java/hudson/tasks/junit/TestResult.java#L453-L465)） | `skipOldReports` が真なら、glob に当たるファイルのうち、ビルドの始まりより前に更新されたもの（3秒の幅を見る）を読まない（「only count files that were actually updated during this build」）。別々のファイルにある同じ名前のスイートは、1つにまとめる（[JENKINS-12457](https://github.com/jenkinsci/junit-plugin/blob/1b59debc0280bb82691da4c683adc0b7313fc6d8/src/main/java/hudson/tasks/junit/TestResult.java#L598-L618)） | ファイルごとに、新しいものだけを読む | 時刻の幅（kiroku は実行の前後のファイルの状態を比べるので、時計に頼らない）。スイートを名前でまとめること（パッケージをまたいで混ざる。pytest のスイートの名前は既定でどれも `pytest`） |
| [EnricoMi/publish-unit-test-result-action](https://github.com/EnricoMi/publish-unit-test-result-action)（[`a68780c`](https://github.com/EnricoMi/publish-unit-test-result-action/blob/a68780caa09a3511267101983a8f938b8a20b5c5/python/publish/unittestresults.py#L419-L422)） | テストを（ファイル、クラス名、テスト名）で数える。ファイルは testcase の `file` 属性で、`deduplicate_classes_by_file_name` が真のときだけ使う。既定は偽で、同じ名前のクラスの結果をまとめる（README の入力の表） | 同じ名前のテストを、場所で分ける考え | `file` 属性で分けること（pytest の既定の `xunit2` は出さない）。代わりに、レポートのフォルダで分ける |

## 3. 設計

1. **書き換わったファイルだけを読む**（`record.py` の `fresh_reports`）。実行の前に控えたファイルの状態（更新時刻・大きさ・置き換え）と比べ、新しくできたか書き換わったファイルだけを、その実行の結果として読む。主のフォルダでも、ワークツリーでも同じ。消えただけのファイルは、書き換わったものに数えない。
2. **判定の順**（#39 の項目8）。書き換わったファイルが1つも無ければ、重なった実行があっても `report_stale`。書き換わったファイルがあって、重なった実行があれば、これまでどおり `ambiguous_test_run`。
3. **テストID にレポートのフォルダを付ける**（`scoped_report`、`parse_junit`）。`report` のフォルダの部分に glob がある設定だけ（`packages/*/reports/junit.xml`、`**/junit.xml`）。テストID は `packages/a/reports::tests.test_a::test_x` になり、実行の記録に `id_scope: "report_dir"` を残す。ファイル名だけの glob（`reports/*.xml`）と、glob の無い設定は、フォルダが1つなので付けない（テストID は今までどおり）。
4. **テストのファイルの候補を絞る**（`aggregate.py` の `split_scope`、`nearest_to`）。印のある実行では、テストID からフォルダを外して classname を読み、候補のうちレポートのフォルダと上のフォルダを最も多く共有するものに絞る。どれも共有しなければ、絞らない。

レポートのフォルダを、パッケージのフォルダの代わりに使う。パッケージのフォルダ（`packages/a`）は、設定からは決められない。レポートは、パッケージの中に書く使い方が多いので、候補の絞り込みには、共有するフォルダの長さを使う。

## 4. 既存の導入先への影響

`--update` だけで済む。

- 配布するファイルの追加・改名・削除は無い。フックの定義も変えない。
- `config.json` の読み方は変えない。`report` の glob の意味（当たるファイル）は同じで、そのうち、どれを読むかが変わる。
- state（実行開始の記録、前回読んだレポートの状態）の形は変えない。更新の前に始まった実行の記録も、更新の後のスクリプトで、そのまま閉じられる。
- 記録には、印（`id_scope`）を足すだけ。印の無い記録（更新の前のもの、glob の無い設定のもの）は、今までどおり読む。以前の版が書いた `report_partly_stale` は、そのまま理由として数える。
- テストID が変わるのは、フォルダの部分に glob を使う設定だけ。その設定では、更新の前は、ほとんど取り込めていなかった。更新の前に取り込めていた結果とは、テストの履歴がつながらない。
- 以前に作ったレポートの検査（`--check-report`）は、そのころの記録で計算し直すので、結果は変わらない。骨組みの版は12のまま。

## 5. 残る制約

- 主のフォルダとワークツリーで時間の重なったテストは、どちらの実行がどちらのファイルを書いたか分からないので、両方とも保留する（ワークツリーを記録する版からの決まり。どの場所で動くかは、終わるまで分からない）。
- レポートのフォルダが実行のたびに変わる設定（日時の付いたフォルダなど）では、テストID も毎回変わるので、回帰候補の基準が見つからない。
- 「全テスト成功」（Red 候補の基準）は、パッケージごとに分けない。1つのパッケージだけを流して通った実行も、全テスト成功とみなす。一部のテストだけを流した実行と同じ扱いで、以前から変わらない。

## 6. 未検証

- Kiro の実機では確かめていない。更新の後の振り返りの「記録の健康診断」で、取り込めた数（ワークツリーで動いたものを含む）と、結果不明の理由として確かめられる。
- 本物の pytest（9.1.1）では確かめた。Kiro は使わず、フックの入力は作り物。
  - 作り物のリポジトリに、パッケージを2つ作った。それぞれの `pyproject.toml` の `addopts` で JUnit を書く。
  - 主のフォルダで3回、ワークツリーで3回、パッケージを行き来して動かし、記録フックと集約に通した。最後の1回は、テストを書き換えて落とした。
  - `0651c44` では、6回のうち4回が `report_partly_stale` で、落ちたテストは表に出なかった。
  - 変更の後は、6回とも取り込んだ。書き換えて落ちたテストは、Red 候補（「このテストが最後に通った後に、テストファイルが変更された」）になった。
  - どちらのパッケージの classname も `tests.test_x` で、`file` 属性は無かった。
- vitest では確かめていない。レポートが1つの設定は、今までと同じ読み方になる。
