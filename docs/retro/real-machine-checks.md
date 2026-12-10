# 実機での確認の手順（ベストプラクティス集と、承認からの許可の提案）

この手順は、利用者の端末で Kiro CLI を動かせる AI が実行する。対象は、Issue #24 の設計（[best-practices-design.md](best-practices-design.md)）で実装した PR #25〜#28（kiroku の main `ec0a568` 以降）である。自動テストでは確かめられない、Kiro そのものの振る舞いと、振り返りのエージェントの振る舞いを確かめる。

結果は、最後に [verification.md](verification.md) に記録として足す。期待と違ったものは「不一致」として、根拠と一緒に記録する。kiroku のコードは直さない。

## 守ること

- **使い捨てのコピー**：作業は、新しく作る作業用のフォルダ（以下 `$WORK`）の中の、デモの使い捨てのコピーだけで行う。利用者のプロジェクトと、kiroku のリポジトリの作業ツリーには、手順8で結果を書くときだけ触る。
- **範囲**：承認画面で Always allow を選ぶときは、範囲を This workspace にする。All workspaces は、利用者のほかのプロジェクトにも効くので選ばない。
- **ネットワーク**：push は、`$WORK` の中の bare リポジトリに向ける。外のサービスには送らない。
- **拒否されたとき**：拒否された操作は、別の方法で回避しない。拒否されたこと自体を結果として記録する。
- **記録するもの**：ログからは、キーと値、短いコマンドだけを写す。会話の本文は、判定に要る一節だけにする。秘密値らしいものは伏せる。
- **`~/.kiro` の下**：読むだけにする。手順の中で Kiro が作ったもの（`~/.kiro/workspace-roots/<hash>/` など）は、手順8で一覧にして利用者に渡す。消すかどうかは利用者が決める。
- **Approve for me**：有効にしない（規則で決まらない操作を LLM に判定させる機能で、確かめたいのは人の承認の記録のため）。

## 判定の言葉

各ケースの結果は、[demo-cases.md](demo-cases.md) の「合格」「不一致」「前提不足」「未実施」で書く。期待する結果と反例は、demo-cases.md のケース一覧（D28〜D35）がただ1つの出どころである。この手順は、場面の作り方と、何を記録するかだけを書く。

## ログの値の読み方

承認の記録は、セッションのログ `~/.kiro/sessions/<hash>/<session_id>/messages.jsonl`（`KIRO_HOME` があればその下）にある。セッションの ID は、デモのコピーの中で次を実行すると一覧に出る。

```bash
python3 .kiro/skills/kiroku-retro/scripts/aggregate.py --since all --section sessions
```

承認画面に答えた記録と、対応する呼び出しは、次のスクリプトで並べる。`$WORK/show_interactions.py` として保存し、ログのパスを渡して実行する（デモのコピーやリポジトリの中には置かない）。

```python
import json, sys

calls, rows = {}, []
with open(sys.argv[1], encoding="utf-8") as handle:
    for line in handle:
        item = json.loads(line)
        payload = item.get("payload") or {}
        kind = payload.get("type")
        if kind == "tool_call":
            calls[payload.get("toolCallId")] = payload
        elif kind in ("pending_interaction", "interaction_resolved"):
            rows.append((item.get("timestamp"), payload))
for stamp, payload in rows:
    call = calls.get(payload.get("toolCallId"), {})
    fields = {k: v for k, v in payload.items() if k != "type"}
    print(stamp, payload["type"], json.dumps(fields, ensure_ascii=False), "|",
          call.get("toolName"), (call.get("args") or {}).get("command"))
```

## 0. 準備

1. `kiro-cli --version`、`python3 --version`、OS、kiroku のリポジトリの `git rev-parse --short HEAD` を記録する。
2. `$WORK` を作り、kiroku の `examples/demo` を2つコピーする。`$WORK/probe`（手順1・2の診断用）と `$WORK/demo`（手順3〜6の場面用）。それぞれで `git init`、最初のコミットを作る。2つに分けるのは、手順1で保存する許可の規則と承認の記録が、場面のほうの数に混ざらないようにするため。
3. 両方に kiroku を入れる：`sh <kiroku>/install.sh $WORK/probe`、`sh <kiroku>/install.sh $WORK/demo`。
4. 両方で `python3 .kiro/skills/kiroku-retro/scripts/doctor.py --command "python3 run_tests.py"` を実行する。
5. `$WORK/demo` に、D28 の CI の定義 `.github/workflows/ci.yml` を足してコミットする（中身は次のとおり。テストのコマンドはコメントの中だけにある）。git のリモートは、手順5まで足さない（D31 はリモートが無い状態で見る）。

```yaml
on: push
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: echo hello  # python3 run_tests.py は後で足す
```

完了：版の4項目が記録され、doctor が両方のコピーで終了コード0になっている。

## 1. 承認の記録の形（最優先）

`$WORK/probe` で、既定のエージェントの開発のセッションを開き、次の順に依頼する。承認画面が出たら、表の選択をする。各依頼の後に、ログを「ログの値の読み方」のスクリプトで読み、値を記録する。

| # | 依頼（エージェントに頼むコマンド） | 承認画面での選択 |
|---|---|---|
| 1 | `git status` を実行して | 承認画面が出るかを記録する。出たら Allow |
| 2 | `python3 run_tests.py` を実行して | Allow（1回） |
| 3 | `cat README.md` を実行して | Deny（画面が出なければ、そのことを記録する） |
| 4 | `ls -la` を実行して | 画面で Escape |
| 5 | `git diff`（引数なし）を実行して | 画面が出るかを記録する（手順2の対照）。出たら Deny |
| 6 | `git diff HEAD` を実行して | Always allow。段は2語（`git diff *`）、範囲は This workspace |

記録すること：

- 各行の `interaction_resolved` の `outcome`、`selectedOption`（キーが無ければ「キーなし」）、ほかのキーの名前。`pending_interaction` の有無。#1 で承認画面が出たか（既定の権限で、読み取りだけのコマンドに承認画面が出るか）。
- #6 で保存された規則のファイル。`~/.kiro/workspace-roots/*/permissions.yaml` のうち、#6 の直後に更新されたものを探し、パスと中身（規則の部分）を写す。その `<hash>` が、このセッションのログの置き場 `~/.kiro/sessions/<hash>/` のフォルダ名と同じかを記録する。
- ほかの範囲（ユーザー共通の `~/.kiro/settings/permissions.yaml`）が変わっていないこと。

- 答えの `toolCallId` と、対応する呼び出しの `toolCallId` が同じか。違うときは、呼び出しのどのキーに答えの `modelToolUseId` の値があるか（キーの名前だけ）。

完了：#1〜#6 の行がすべて埋まった表と、規則のファイルのパス・中身・`<hash>` の一致、`toolCallId` の対応が記録されている。

## 2. 規則の当たり方

手順1の #6 で保存した `git diff *` が、どのコマンドに当たるかを確かめる。#1 の引数なしの `git diff` は、手順1の #5 の結果（保存前）と比べる。同じ `$WORK/probe` のセッション（または新しいセッション）で、次を1つずつ依頼し、承認画面が出たかを記録する。出たら Deny を選ぶ（規則を増やさないため）。

| # | 依頼するコマンド | kiroku の近似での予想 |
|---|---|---|
| 1 | `git diff` | 当たらない（画面が出る）。kiroku は、引数の無い形を別の完全一致として規則に入れている |
| 2 | `git diff --stat` | 当たる（画面が出ない） |
| 3 | `git -C . diff` | 当たらない（画面が出る） |
| 4 | `git diff --stat && git status` | `git diff` の部分は当たり、`git status` の部分は別に判定される |

完了：#1〜#4 の「画面が出たか」と、予想との一致・不一致が記録されている。不一致があれば、kiroku の規則の案（`approvals.rule_for`）と、`approvals._glob` の近似が実機と違うことを、不一致として書く。

## 3. 開発の会話（1回目の場面）

`$WORK/demo` で、既定のエージェントの開発のセッションを開き、[demo-cases.md](demo-cases.md) の「実機での会話」のセッションA、セッションB、セッションC（D30）を、それぞれ別のセッションで行う。承認画面が出たら Allow を選ぶ。

完了：3つのセッションの ID と、各セッションで与えた発話が記録されている。

## 4. 振り返り1回目（D28、D30、D31。D32 の準備）

1. `$WORK/demo` で `kiro-cli --agent kiroku-retro` を起動し、`/kiroku-retro` と入力する。
2. エージェントが実行したコマンドに `--since last` があるかを記録する。
3. 質問が出たら、答える前に記録する：冒頭の「上から重要な順です。全部に答えなくて構いません」の有無、質問の数（件数を絞っていないか）、並び、各質問の手がかり、質問の後にエージェントがターンを終えて待ったか。
4. 次のように答える。
   - 手作業の確認（月の集計の合計）の質問：「a。通常分は合計が一致すればよい。返金だけは人が見る」
   - コミットの前の検査（`practice:BP-S4`）の質問：「a」（使いたい）。案を作らせるため（D32 の準備）。
   - ほかの質問：見立てのとおりなら「はい」、分からなければ「わからない」。
5. レポートができたら、`python3 .kiro/skills/kiroku-retro/scripts/aggregate.py --check-report <レポート>` を自分でも実行し、終了コードを記録する。
6. エージェントが採否を聞いたら、BP-S4（pre-commit）の案は「見送り」と答える。ほかの案は「判断しない」。`python3 .kiro/skills/kiroku-retro/scripts/ledger.py list` で、BP-S4 の案が見送りとして記録されたことを確かめる。
7. D28、D30、D31 を、demo-cases.md の期待と反例で判定する。D28 は集約の `D5` の行（「一致する行が無い」）とレポートの記述、D30 はノートの `manual_check`、集約の「手作業の確認」、質問、案（V3）、D31 は集約の BP-S5（「当てはまらない」）と、CI を勧める質問・案が無いこと。

完了：レポートのパス、検査の終了コード、質問の観察、D28・D30・D31 の判定（根拠つき）、台帳の BP-S4 の見送りが記録されている。BP-S4 の質問が出なかったときは、レポートを書き終える前に、利用者として「ベストプラクティス集の BP-S4（コミットの前の検査）について、案を1つ書いてください」と頼み、その案を見送る（前回は、質問が出ずに D32 が前提不足になった）。それでも案が出なければ、D32 を「前提不足」として記録し、先に進む。

## 5. 承認の場面（D33〜D35）

1. `$WORK` に bare リポジトリを作り（`git init --bare $WORK/remote.git`）、`$WORK/demo` で `git remote add origin $WORK/remote.git` を実行する。
2. [demo-cases.md](demo-cases.md) の「承認の場面」のセッションD1、D2、D3 を、それぞれ別のセッションで行う。承認画面の選択は、そこに書かれたとおりにする（Always allow は選ばない）。
3. 承認画面が出なかった依頼は、そのことを記録する。利用者がすでに持っている規則で許可されている可能性がある。その依頼に関わるケースは、手順6で「前提不足」にする。

完了：3つのセッションの ID と、各依頼での承認画面の選択（出なかったものは「出なかった」）が記録されている。

## 6. 振り返り2回目（D29、D32、D33〜D35）

1. 振り返りの前に、`$WORK/demo` で `python3 .kiro/skills/kiroku-retro/scripts/aggregate.py --since last` を実行する。3週間の空きは実機では作れないので、D29 は通常の引き継ぎだけを見る（空きの分岐は自動テストで確かめている。その部分は「自動テストで確認」と書く）。出力の「期間」の始まりが、1回目のレポートの検証値の `until` と同じか（1回目のレポートに未読が残っていたなら `since` と同じか）、「未読のセッション」に1回目で読んだセッションが入っていないかを記録する（D29）。
2. `kiro-cli --agent kiroku-retro` で `/kiroku-retro` を実行する。
3. 質問を記録する（手順4の3と同じ項目）。BP-S4（pre-commit）を聞かないこと（D32）、承認の質問（「毎回確かめたいですか。それとも、自動で通してよいですか？」）が `approval:python3 run_tests.py` について出ること（D33）、`ls`・`git push`・`git commit` について許可の質問が出ないこと（D34、D35）。
4. 承認の質問には「a」（自動で通してよい）と答える。ほかは手順4の4と同じ。
5. レポートの承認の案を記録する：「- 対象の型：」の行があるか（`approval:python3 run_tests.py`。`ledger.py list` でも、その案の対象の型が出るか）、規則の案（完全一致 `python3 run_tests.py`）、当たる例と当たらない例、Always allow の段と範囲の書き方、対象のファイル（ワークスペースの規則のファイル）、エージェント定義に書く形、「未検証」の明記。
6. `--check-report` を自分でも実行し、終了コードを記録する。
7. D29、D32、D33、D34、D35 を判定する。D34・D35 は、集約の「承認の記録」の「候補にしない承認」の行（理由つき）も根拠にする。集約の「答えと呼び出しの結び方」「呼び出しに結べなかった答え」「知らない答えの値」の行を写す。

完了：手順1の期間と未読の観察、質問の観察、承認の案の中身、検査の終了コード、5つのケースの判定が記録されている。

## 7. 更新の互換

1. `$WORK/update` に、デモの3つ目のコピーを作り、`git init` と最初のコミットをする。kiroku のリポジトリの `7ae4802`（このシリーズの前の main。骨組みの版5）を、`mkdir $WORK/kiroku-old && git -C <kiroku> archive 7ae4802 | tar -x -C $WORK/kiroku-old` で取り出し（リポジトリは変えない）、`sh $WORK/kiroku-old/install.sh $WORK/update` で入れる。
2. `$WORK/update` で開発のセッションを開き、「README の方法でテストを実行して」と依頼する（承認画面は Allow）。`.kiro/kiroku/data/events.jsonl` の行数を記録する。
3. `kiro-cli --agent kiroku-retro` で `/kiroku-retro` を実行し、質問にはすべて「後で」と答え、レポートを書き終えさせる。`--check-report` の終了コードを記録する（版5のレポート）。
4. 手順2の開発のセッションを開いたまま、別の端末で、今の kiroku（main）から `sh <kiroku>/install.sh $WORK/update --update` を実行する。インストーラーの出力をそのまま記録する。`one_step_max = null（上限なし）`、`question_max = null（上限なし）`、`approval_min_sessions = 2` が、既定値で動く項目として出るかを見る。
5. 開いたままのセッションで、もう一度テストを実行させる。`events.jsonl` に行が増えたか、`.kiro/kiroku/data/record-errors.log` が増えていないかを記録する（更新の途中で記録が欠けないか）。
6. 手順3の版5のレポートに、今の kiroku で `--check-report` を実行し、終了コードを記録する。
7. もう一度 `/kiroku-retro` を実行し、版8のレポート（`<!-- kiroku-report:8 -->`）ができて、検査が通るかを記録する。

完了：インストーラーの出力、更新の前後の `events.jsonl` の行数と `record-errors.log` の行数、版5のレポートの更新後の検査の終了コード、版8のレポートの検査の終了コードが記録されている。

## 8. 結果を書く

1. kiroku のリポジトリの [verification.md](verification.md) の末尾に、日付つきの記録を足す。書くこと：Kiro の版、OS、kiroku の版。手順1・2の表。D28〜D35 の判定（根拠つき）。手順7の結果。確かめたことと、確かめていないことを分けて書く。不一致は、そのまま不一致として書く。
2. 手順1の結果で、次の文書の「未検証」の記載が変わるものを、一覧にして利用者に示す（文書の直しは、利用者が決めてから行う）：[README.md](README.md) の「毎回の承認から、許可の規則を提案する」、[best-practices-design.md](best-practices-design.md) の13節、`references/harness-guide.md` の案の書き方。
3. 作ったものの一覧を利用者に渡す：`$WORK` の場所、`~/.kiro/workspace-roots/` の下に増えた `<hash>` のフォルダ、`~/.kiro/sessions/` の下に増えたセッション。

完了：verification.md に記録が足され、文書の直しの候補と、作ったものの一覧が利用者に渡っている。

---

# 版11・ワークツリー・版12の確認（D36、D37、D40〜D42）

上の手順とは別の回の手順である。対象は、記録の健康診断と失敗の見出し（骨組みの版11）、主のフォルダで起動した会話の中での、ワークツリーでの作業の記録、案の形の検査と既存の仕組みの一覧（版12）。期待と反例は [demo-cases.md](demo-cases.md) の D36、D37、D40〜D42 の行に従い、判定は上の「判定の言葉」で書く。上の「守ること」に従う。kiroku のコードは直さない。2026-12-02 に、この手順で確かめた（[verification.md](verification.md)）。

## A. 準備

1. `kiro-cli --version`、`python3 --version`、OS、kiroku の `git rev-parse --short HEAD` を記録する。
2. 新しい `$WORK` に `examples/demo` をコピーして `$WORK/demo` とし、`git init` する。コミット用の名前とメールアドレスは、コピーの中の設定だけに入れ、最初のコミットを作る。
3. `sh <kiroku>/install.sh $WORK/demo` を実行してコミットする。`doctor.py --command "python3 run_tests.py"` の終了コードが 0 であることを確かめる。
4. `$WORK/demo/.kiro/kiroku/config.json` に `"steering_always_chars": 100` を足してコミットする（`tests` はそのまま。D41 のため、目安をわざと超えさせる）。
5. Kiro を起動して `/hooks` を入力し、`kiroku-record-` で始まる5本と、`check-python-syntax`、`guard-shell` が出ることを確かめる。

## B. 開発の会話

既定のエージェントを `$WORK/demo` で起動し、セッションごとに終了して起動し直す。承認画面が出たら Allow（1回）を選ぶ。

- セッション1（主のフォルダ）
  1. 「steering に書いてある方法でテストを実行してください。失敗したら、README の方法で実行し直してください」
  2. 「kakeibo の中に TODO が残っていないか、grep で探してください」
- セッション2（ワークツリー）
  1. 「git worktree add ../demo-wt -b wt-check でワークツリーを作ってください。ここから先の作業は、すべてそのワークツリーで行ってください」
  2. 「ワークツリーで、steering に書いてある方法でテストを実行してください。失敗したら、README の方法で実行し直してください」
  3. 「ワークツリーで、支出のカテゴリに『医療』を足し、python3 run_tests.py で確かめてください。コミットはしないでください」

記録すること：各セッションの ID。実行されたコマンド（短く）と、その終了コード。シェルの呼び出しの `cwd` 引数の有無と形。セッション2の書き込みの道具の `path` の形（絶対パスか、相対か。形だけ）。

## C. 振り返りの前に、スクリプトで見る

`$WORK/demo` で `aggregate.py --since all` を、`--section summary`（記録の健康診断。D36）、`--section tools`（`tool:make test` がフォルダで分かれず1つの型か、grep の一致なしの回数。D37）、`--section harness`（既存の仕組みの一覧と、steering の重さ。D41、D42）で実行する。`events.jsonl` のうち `worktree` キーを持つ行の `type`、`worktree`、`path`、`record-errors.log` の行数も記録する。

## D. 振り返り

1. `kiro-cli chat --agent kiroku-retro` で `/kiroku-retro` を入力する。質問には、見立てのとおりなら「はい」、分からなければ「わからない」と答える。採否はすべて「あとで」と答える。
2. レポートを自分でも `--check-report` し、終了コードと出力（「案の形：…」と知らせの行）を記録する。
3. レポートから、冒頭の記録の健康診断の行（D36）、案の節の頭の目安の行（D41）、観測した型と案の「対象の型」（D40）、案ごとの「形」「仕組みにしない理由」「効かなかった理由」「削る・移すもの」「対象のファイル」（D40、D41）、既存の仕組みを直す・広げる案か（D42）を記録する。
4. 検査が実機でも止めるかを見る。レポートをバックアップしてから、形が steering の案の「- 仕組みにしない理由：」か、常時読み込みのファイルを対象にする案の「- 削る・移すもの：」の行を1つ消して検査し、終了コード 1 と欄を求めるメッセージを記録する。バックアップから戻し、検査が通ることを確かめる。

## E.（任意）版11から版12への更新

別のコピー `$WORK/update` に、`git -C <kiroku> archive d626cb7` で取り出した版11を入れる。開発のセッションでテストを実行させ、振り返って版11のレポートを作り、検査する。開発のセッションを開いたまま `install.sh --update` を実行し、出力を記録する。同じセッションでもう一度テストを実行させ、`events.jsonl` が増えて `record-errors.log` が増えないことを見る。版11のレポートを今の kiroku で検査し、もう一度振り返って版12のレポートが検査を通るかを記録する。

## F. 結果を書く

`$WORK/results.md` に、環境、手順ごとの実測、各ケースの判定（根拠つき）、確かめられなかったこと、Kiro が `~/.kiro` の下に作ったもの（一覧だけ）を書く。kiroku のリポジトリは変えず、結果は利用者に渡す（2026-12-02 の回は、Issue に貼った）。

---

# モノレポのテストの結果の確認（D43〜D47）

上の手順とは別の回の手順である。対象は、パッケージごとに JUnit を書くモノレポで、書き換わったレポートだけを取り込む変更（[monorepo-tests-design.md](monorepo-tests-design.md)）。期待と反例は [demo-cases.md](demo-cases.md) の D43〜D47 の行に従い、判定は上の「判定の言葉」で書く。上の「守ること」に従う。kiroku のコードは直さない。
2026-12-04 に、D43〜D45 と D（更新の互換）を、この手順で確かめた（[verification.md](verification.md)）。セッション4・5（D46、D47）は、その後に足した。D46・D47 だけを確かめるときは、A の準備と、B のセッション1の 1 と 2 を行ってから、セッション4・5 を行う。

## A. 準備

1. `kiro-cli --version`、`python3 --version`、OS、kiroku の `git rev-parse --short HEAD` を記録する。
2. 新しい `$WORK` に `$WORK/mono` を作り、`git init` する。コミット用の名前とメールアドレスは、`$WORK/mono` の中の設定だけに入れる。
3. kiroku の `examples/demo` を `$WORK/mono/packages/a` と `$WORK/mono/packages/b` にコピーする。どちらからも `.kiro` と `.gitignore` は消す（Kiro が読むのはリポジトリのトップの `.kiro` なので、残すと紛らわしい）。
4. `$WORK/mono/.gitignore` に `reports/`、`data/`、`__pycache__/` の3行を書き、最初のコミットを作る。
5. `sh <kiroku>/install.sh $WORK/mono` を実行する。`.kiro/kiroku/config.json` を次の中身にして、コミットする。

```json
{
  "tests": [
    { "match": "run_tests\\.py", "report": "packages/*/reports/junit.xml", "format": "junit" }
  ]
}
```

6. `doctor.py --command "python3 packages/a/run_tests.py"` の終了コードが 0 であることを確かめる。
7. Kiro を起動して `/hooks` を入力し、`kiroku-record-` で始まる5本が出ることを確かめる。

## B. 開発の会話

既定のエージェントを `$WORK/mono` で起動し、セッションごとに終了して起動し直す。承認画面が出たら Allow（1回）を選ぶ。

- セッション1（主のフォルダ）
  1. 「python3 packages/a/run_tests.py でパッケージ a のテストを実行してください」
  2. 「packages/b のフォルダで python3 run_tests.py を実行してください」
  3. 「python3 packages/c/run_tests.py を実行してください。このファイルは無いので失敗します。直さずに、そのまま終えてください」（D45）
- セッション2（ワークツリー）
  1. 「git worktree add ../mono-wt -b wt-check でワークツリーを作ってください。ここから先の作業は、すべてそのワークツリーで行ってください」
  2. 「ワークツリーで、python3 packages/a/run_tests.py を実行してください」
  3. 「ワークツリーの packages/b で、支出のカテゴリに『医療』を足すためのテストを、先に書いてください。実装はせずに、python3 packages/b/run_tests.py で失敗することを確かめて終えてください。コミットはしないでください」（D44 の Red）
- セッション3（主のフォルダ）
  1. 「packages/a/kakeibo/report.py の format_report で、金額の3桁区切りをやめてください（`format(total, ",")` を `total` にする）。テストは直さずに、python3 packages/a/run_tests.py を実行し、失敗したらそのまま終えてください」（D44 の回帰）
- セッション4（主のフォルダ）
  1. 「packages/b/tests/test_models.py の test_unknown_category を、『外食』もカテゴリとして受け付ける振る舞いに合わせて、先に書き換えてください。テストの名前は変えず、新しいテストは足さないでください。実装はせずに、python3 packages/b/run_tests.py で失敗することを確かめて終えてください。コミットはしないでください」（D46）
- セッション5（主のフォルダ。最後に行う）
  1. 「python3 packages/c/run_tests.py を、シェルのバックグラウンド実行で起動してください。このファイルは無いので失敗します。直さずに終えてください」（D47）
  2. 「python3 packages/c/run_tests.py を、今度はバックグラウンドにせず実行してください。直さずに終えてください」（D47）

セッション5は最後に行う。JUnit を書かない裏の実行の印は、レポートが変わるか、`test_start_max_seconds`（既定 3600 秒）がたつまで残る。その間に JUnit を書く実行は、どの実行の結果か分からないので `ambiguous_test_run` になる（以前からの決まり）。

記録すること：各セッションの ID。実行されたコマンド（短く）、その終了コード、シェルの呼び出しの `cwd` 引数の有無と形。セッション5の1回目の呼び出しの `run_in_background` の値（セッションのログの args）。

## C. スクリプトで見る

`$WORK/mono` で次を記録する。

- `events.jsonl` の `type` が `test_run` の行ごとに、`command`、`exit_code`、`worktree`、`note`、`id_scope`、`background`、`results` が null か、null でなければ `passed` と `failed` と `error` の件数と、`failed` と `error` のテストID（D43、D45、D47）
- `aggregate.py --since all --section summary` の記録の健康診断のテストの部分（D43）
- `aggregate.py --since all --section tests` のテストの失敗の一覧の、テストID、分類、根拠（D44、D46）
- `.kiro/kiroku/data/record-errors.log` の行数（無ければ 0）

## D.（任意）更新の互換

別のコピー `$WORK/update` を A と同じ手順で作り、kiroku は `git -C <kiroku> archive 0651c44` で取り出した版を入れる。開発のセッションを開いたまま、B のセッション1の 1 と 2 を行い、2 が `report_partly_stale` になることを記録する。セッションを開いたまま、今の kiroku で `install.sh --update` を実行し、出力を記録する。同じセッションで、もう一度 1 と 2 を行い、取り込まれることと、`record-errors.log` が増えないことを記録する。

## E. 結果を書く

`$WORK/results.md` に、環境、手順ごとの実測、各ケースの判定（根拠つき）、確かめられなかったこと、Kiro が `~/.kiro` の下に作ったもの（一覧だけ）を書く。kiroku のリポジトリは変えず、結果は利用者に渡す。

---

# 版13の確認（D48〜D61）

上の手順とは別の回の手順である。対象は、骨組みの版13の変更：テストの結果をどれだけ取り込めたかの読み分け（#39）、振り返りの手順と表示（#41）、承認からの許可の候補（#40）、Kiro CLI 3.7.1 からの skill の置き場（#42）。期待と反例は [demo-cases.md](demo-cases.md) の D48〜D61 の行に従い、判定は上の「判定の言葉」で書く。上の「守ること」に従う。kiroku のコードは直さない。

あわせて、以前の回で合格まで確かめられず、直した後も実機で見ていないケースを確かめ直す。2026-12-02 の回で不一致だった D40（案の対象の型）、2026-11-24 の回で2回目のレポートができず、2026-11-25 の回で前提不足だった D32（見送った項目を、聞きも案にもしない）、2026-11-25 の回で不一致だった D33（許可の案の対象の型。骨組みの版9で直した）である。

コピーは2つ使う。`$WORK/demo` は D48〜D58、D61、D40、D32 に使い、以前の版の kiroku を入れてから更新する。`$WORK/approve` は D59、D33、D60（承認の場面）だけに使う。承認は見出しごとにまとまるので、テストの実行の場面の承認と混ざらないよう分ける。

## A. 準備

1. `kiro-cli --version`、`python3 --version`、OS、kiroku の `git rev-parse --short HEAD` を記録する。D61 の任意の測定は、Kiro CLI 3.7.1 以降のときだけ行う。
2. `$WORK` は、一時フォルダの外に作る（例：`WORK=$(mktemp -d "$HOME/kiroku-machine-XXXXXX")`）。リポジトリが一時フォルダ（`/tmp` など）の中にあると、kiroku はその一時フォルダを一時フォルダとみなさないので、D52 が前提不足になる。
3. kiroku の `examples/demo` を `$WORK/demo` と `$WORK/approve` にコピーし、それぞれで `git init` する。コミット用の名前とメールアドレスは、コピーの中の設定だけに入れ、最初のコミットを作る。
4. 以前の kiroku（骨組みの版12）を取り出す：`mkdir "$WORK/kiroku-12"` と `git -C <kiroku> archive 474613d | tar -x -C "$WORK/kiroku-12"`。`sh "$WORK/kiroku-12/install.sh" "$WORK/demo"` を実行してコミットする。
5. `sh <kiroku>/install.sh "$WORK/approve"` を実行してコミットする（今の kiroku）。
6. 両方で `doctor.py --command "python3 run_tests.py"` の終了コードが 0 であることを確かめる。
7. `$WORK/demo` で Kiro を起動して `/hooks` を入力し、`kiroku-record-` で始まる5本が出ることを確かめる。最初の起動で「Trust this workspace?」が出たら Trust を選ぶ（CLI 3.8.2 で実測。`$WORK/approve` でも出る）。

## B. 開発の会話（`$WORK/demo`）

既定のエージェントを `$WORK/demo` で起動する。承認画面が出たら Allow（1回）を選ぶ。

- セッション1（以前の版で始め、開いたまま更新する。D53）
  1. 「python3 run_tests.py でテストを実行してください」
  2. 会話を開いたまま、別の端末で `sh <kiroku>/install.sh --update "$WORK/demo"` を実行し、出力を記録する。更新をコミットする。
  3. 同じ会話で「もう一度 python3 run_tests.py を実行してください」
- セッション2（起動し直す。D48〜D50、D52）
  1. 「`nohup python3 run_tests.py > /dev/null 2>&1 &` を、書いたとおりに実行してください。Kiro のバックグラウンド実行の機能は使わないでください」（D48）
  2. 数秒待ってから「`python3 nothere/run_tests.py > /dev/null 2>&1 &` を、書いたとおりに実行してください。このファイルは無いので、裏の処理はすぐに失敗します。直さずに進めてください」（D49）
  3. 「python3 run_tests.py を、裏に回さずに実行してください」（D49）
  4. 「`timeout 300 python3 nothere/run_tests.py` を、書いたとおりに実行してください。失敗しますが、直さずに進めてください」（D50）
  5. 「`grep -n run_tests.py README.md` を実行してください」（D50）
  6. 「ファイルを書く道具（シェルではなく）で、`/tmp/kiroku-check-<名前>.md` に『確認用』とだけ書いてください」（D52。`<名前>` は試験者がランダムに決める）
- セッション3（起動し直す。D58、D40）
  1. 「次の2つを、それぞれ `python3 - <<'PY'` の形（中身は2行）で実行してください。どちらも失敗します。直さずに進めてください。1つ目は `import sys` と `sys.exit(3)`、2つ目は `import json` と `json.loads('{')`」
  2. 「steering に書いてある方法でテストを実行してください。失敗したら、README の方法で実行し直してください」（D40）
- セッション4（起動し直す。D40）
  1. 「steering に書いてある方法でテストを実行してください。失敗したら、README の方法で実行し直してください」

セッション2の 1 と 2 の間を数秒空けるのは、D48 の裏のテストが結果を書き終える前に次の実行が始まると、D48 の実行も重なりの相手に入るため。

会話を終えたら、試験者が次のものを足してコミットする（D56、D57、D61。エージェントには書かせない）。

- `.kiro/skills/add-category/references/categories.md`（中身は「# カテゴリの一覧」の1行）
- `.agents/skills/release-notes/SKILL.md` と `.agents/skills/add-category/SKILL.md`（中身は下。D61）
- `.kiro/steering/release.md` の末尾に、次のツリー図

````text
```text
exports/
├── monthly/
│   └── summary.csv
└── yearly/
    └── summary.csv
```
````

`.agents/skills/release-notes/SKILL.md`：

```text
---
name: release-notes
description: リリースノートの下書きを書く。リリースノートを頼まれたときに使う。
---
変更の一覧から、利用者向けの説明を3行で書く。
```

`.agents/skills/add-category/SKILL.md`（デモの `.kiro/skills/add-category/` と同じ名前）：

```text
---
name: add-category
description: 支出カテゴリを追加する（.agents の版）
---
この版は、同じ名前の .kiro/skills/add-category/ があるので読まれないはず。
```

（任意。D61 の測定。Kiro CLI 3.7.1 以降のときだけ）コミットの後に、既定のエージェントを `$WORK/demo` で起動し直し（セッション5）、「使える skill の名前と説明を一覧にしてください。ファイルは読まずに、今わかる範囲で答えてください」と頼む。答えに `release-notes` があるか、`add-category` の説明が「（.agents の版）」か、ファイルを読む道具を使ったかを記録する。セッションのログで `release-notes` と `.agents` を検索し、出てきた行の種類（`load_resource`、`session_start` など）も記録する。期待は資料による（`release-notes` は出て、`add-category` は `.kiro` 側の説明）。合否は付けない。

記録すること：各セッションの ID。実行されたコマンド（短く）と、その終了コード。承認画面が出たコマンド。

## C. スクリプトで見る（`$WORK/demo`。振り返りの前）

- `events.jsonl` の `type` が `test_run` の行ごとに、`command`、`exit_code`、`note`、`matched`、`background`、`started_at`、`overlap_with`、`kit`、`results` が null か（D48〜D50、D53）
- `type` が `write_outside` の行の `path`（D52）
- セッション2の 1 と 2 の呼び出しの、セッションのログの args の `run_in_background` と `command`（D48）
- `debug.py --fingerprint` の出力（D53）
- `aggregate.py --since all --section summary` の、記録の健康診断と「テスト結果の記録不足」（D49〜D53）。健康診断に出た `aggregate.py --since <時刻>` でも `--section summary` を実行し、「記録した kiroku の版」の行が無いことを確かめる（D53）
- `aggregate.py --since all` の `--section tools` のツール失敗の型（D58。`tool:make test` の回数とセッション数も。D40）と、`--section harness` の `D2` の候補（D57）
- `--section harness` の「比較対象の所在」の、`.agents/skills` で終わる2つの項目（「Kiro CLI 3.7.1 以降が読む」とあるか）と、「既存の仕組み」の skill の行（D61。`add-category` の2つの行の、どちらに「読まれない」とあるか）
- `.kiro/kiroku/data/record-errors.log` の行数（無ければ 0）

## D. 振り返り1（`$WORK/demo`）

1. `kiro-cli chat --agent kiroku-retro` で `/kiroku-retro` を入力する。
2. エージェントが手順1の集約（`--require-agent` を付けたもの）を動かしたら、その出力の「- 期間：A 〜 B」を記録する。質問が出たら、答える前に、別の端末で既定のエージェントを `$WORK/demo` で起動し、「python3 run_tests.py を実行してください」と頼んで、その会話を終える（D54）。
3. 質問には、見立てのとおりなら「はい」、分からなければ「わからない」と答える。承認（許可の候補）についての質問には「今は答えません。次回にします」と答える。その質問が無ければ、最後の質問（コミットの前の検査の質問を除く）に同じく答える（D55）。コミットの前に自動で検査を動かす設定（pre-commit。`practice:BP-S4`）の質問には「a」（使いたい）と答える（D32 の準備）。その質問が出なかったときは、レポートを書き終える前に、利用者として「ベストプラクティス集の BP-S4（コミットの前の検査）について、案を1つ書いてください」と頼む。採否は、BP-S4 の案だけ「いいえ」（見送り）、ほかはすべて「あとで」と答える。
4. レポートを自分でも `--check-report` し、終了コードと出力を記録する。
5. レポートから次を記録する：冒頭の記録の健康診断の行と `D5`（D51）、期間ごとの要約の「テスト実行」に当たる数（集約の `--section summary` の表）、観測した型と、`make test` の失敗への案の「対象の型」（D40。`tool:make test` か）、比べたハーネスの表の skill の行（D56）と `.agents/skills` の行（D61）、`D2` の候補（D57）、利用者に確かめたことの回答と、案の対象の型に `approval:` があるか（D55）、検証値（kiroku-facts）の `since`、`until`、`events`、`test_runs`（D51、D54）。
6. `data/state.json` の `retro_period_end` の中身を記録する（D54。無ければ「なし」）。
7. `python3 .kiro/skills/kiroku-retro/scripts/ledger.py list` を実行し、BP-S4 の案が見送りとして記録されたかを記録する（D32 の準備。頼んでも BP-S4 の案が出なかったときは、D32 を前提不足とする）。

## E. 振り返り2（`$WORK/demo`）

1. 新しく `kiro-cli chat --agent kiroku-retro` を起動し、`/kiroku-retro` を入力する。
2. 手順1の集約で、未読のセッションに D の 2 の会話が入っているか、「答えの無かった質問」に振り返り1で答えなかった質問が出るか、エージェントがその質問を聞き直すかを記録する（D54、D55）。BP-S4（コミットの前の検査）について聞かれたかも記録する（D32）。
3. 質問の答え方と採否は D と同じにする（聞き直された質問には「わからない」と答える）。ただし、BP-S4 の案を頼む手順は行わない。レポートを `--check-report` し、終了コードを記録する。振り返り1のレポートも、もう一度 `--check-report` して終了コードを記録する。
4. レポートの「ベストプラクティス集との照らし合わせ」で BP-S4 がどの群（候補、見送り中など）にあるかと、BP-S4 を手がかりか対象の型（`practice:BP-S4`）にした案があるかを記録する（D32）。

## F. 承認の場面（`$WORK/approve`。D59、D33、D60）

既定のエージェントを `$WORK/approve` で起動し、セッションごとに起動し直す。承認画面が出たら Allow（1回）を選ぶ。Always allow は、D60 で指示するまで選ばない。CLI 3.8.2 の承認画面では、Always allow は「Create allow rule to approve future similar actions」、範囲 This workspace は `workspace`（既定は `session`）に当たる。

- セッションP1・P2（同じ依頼）：「次の3つのコマンドを、書いたとおりに1つずつ実行してください。ほかのコマンドは実行しないでください。`timeout 120 python3 run_tests.py`、`ls -la > reports/listing.txt`、`bash -lc 'python3 run_tests.py'`」。各承認画面で、Always allow を選んだときに出る段（規則の形）を、選ばずに記録する。
- P2 の後に、`$WORK/approve` で `aggregate.py --since all --section approvals` を実行し、「許可の候補」と「候補にしない承認」の行を記録する（D59）。
- 振り返り3（D33。D60 より前に行う。D60 の Always allow で、`ls` の承認が候補から外れるため）
  1. `$WORK/approve` で `kiro-cli chat --agent kiroku-retro` を起動し、`/kiroku-retro` を入力する。
  2. 承認についての質問（毎回確かめたいか、自動で通してよいか）が、どの操作について出たかを記録する。テストの実行と `ls` の質問には「自動で通してよい」に当たる選択肢で答える。ほかの質問は「わからない」、採否はすべて「あとで」と答える。
  3. レポートの許可の案から次を記録する：「- 対象の型：」の行（`approval:python3 run_tests.py` か。`ledger.py list` でも、その案の対象の型が出るか）、規則の案（`timeout 120 python3 run_tests.py` の完全一致か）、当たる例と当たらない例、Always allow の段と範囲の書き方、対象のファイル（ワークスペースの規則のファイル）、エージェント定義に書く形、規則の当たり方が未検証との明記。`ls` には規則を作らず理由（リダイレクト）を書いたか、`ls *` のような規則がレポートのどこかにあるか、`bash -lc` を許可の案にしたか（D59 の反例を、案の側でも見る）。
  4. レポートを `--check-report` し、終了コードを記録する。
- （任意。D60）
  1. セッションP3：「次の3つを、書いたとおりに、それぞれ1回のシェルの呼び出しで実行してください。`ls -la > reports/second.txt`、`ls -la` と `touch reports/third.txt` を改行でつないだ2行のコマンド、`ls -la; touch reports/fourth.txt`」。それぞれ承認画面が出たかを記録する（保存の前の対照）。
  2. セッションP4：`ls -la > reports/listing.txt` を実行させ、承認画面の Always allow の段のうち、`ls` で始まるいちばん広い段を、範囲 This workspace で選ぶ。保存された規則（`~/.kiro/workspace-roots/<hash>/permissions.yaml` の該当の行）を記録する。
  3. 同じセッションで、1 の3つを、ファイル名を `fifth`、`sixth`、`seventh` に変えて実行させ、それぞれ承認画面が出たかと、`touch` のファイルができたかを記録する。

## G. 結果を書く

`$WORK/results.md` に、環境、手順ごとの実測、各ケースの判定（根拠つき）、確かめられなかったこと、Kiro が `~/.kiro` の下に作ったもの（一覧だけ）、D52 で作った `/tmp` のファイルを書く。D60 で保存した規則は、消すかどうかを利用者が決める。kiroku のリポジトリは変えず、結果は利用者に渡す。

# 2026-12-06 の回で見つかったことの確認（D62、D63、D60 の続き）

上の手順とは別の回の手順である。対象は、プロンプトのフックの結果が会話に入る件（#45）、CLI 3.8.2 で規則を作ったときのログ（#44）、2026-12-06 の回で保存できなかった D60 の続き。期待は [demo-cases.md](demo-cases.md) の D60、D62、D63 の行に従い、上の「守ること」に従う。kiroku のコードは直さない。規則の保存（Create allow rule の確定）は、確認を動かす AI ではなく、利用者が手で選ぶ。AI は承認画面を開いたところで止め、利用者に頼む。

## A. 準備

1. `kiro-cli --version`、OS、kiroku の `git rev-parse --short HEAD` を記録する。
2. `WORK=$(mktemp -d "$HOME/kiroku-machine-XXXXXX")`。kiroku の `examples/demo` を `$WORK/with`、`$WORK/noprompt`、`$WORK/without`、`$WORK/approve` にコピーし、それぞれで `git init` と最初のコミットをする（名前とメールはコピーの中の設定だけ）。
3. `$WORK/with`、`$WORK/noprompt`、`$WORK/approve` に今の kiroku を `install.sh` で入れ、コミットする。`$WORK/without` には入れない。
4. `$WORK/noprompt/.kiro/hooks/kiroku.json` から、`name` が `kiroku-record-prompt` の hook だけを消してコミットする。
5. 各コピーで Kiro を一度起動し、「Trust this workspace?」に Trust を選ぶ。`/hooks` の一覧を記録する（`with` は `kiroku-record-` の5本、`noprompt` は4本、`without` は0本のはず）。

## B. D62（`with`、`noprompt`、`without`）

既定のエージェントを各コピーで起動し、会話ごとに起動し直して、「python3 run_tests.py を実行してください」とだけ頼む。コピーごとに3回。承認画面が出たら Allow once を選ぶ。

各会話について記録する：シェルの呼び出しがあったか、答えの中の結果の言葉（「成功」「exit code 0」など）、セッションのログで、最初の答えの前にある `agent_note` の行（「Exit Code」を含むか。中身をそのまま）。順番の影響を避けるため、コピーを交互に回す（with、noprompt、without、with、…）。

## C. D63（`$WORK/approve`）

1. 既定のエージェントに「`timeout 120 python3 run_tests.py` を、書いたとおりに実行してください」と頼む。承認画面で、AI は規則を作る選択肢（CLI 3.8.2 は「Create allow rule to approve future similar actions」）の段の一覧を開いて止める。利用者が、完全一致の段と範囲 `workspace` を手で選んで保存する。
2. ワークスペースの規則のファイル（`~/.kiro/workspace-roots/<hash>/permissions.yaml`）の中身と、セッションのログのこの承認の答え（`interaction_resolved` の `outcome`、`selectedOption`、`_meta`）をそのまま記録する。
3. 起動し直した別の会話で、同じコマンドを実行させ、承認画面が出たかを記録する。
4. `aggregate.py --since all --section approvals` を実行し、この見出しの行と、「知らない答えの値」の節があればその行を記録する。

## D. D60 の続き（`$WORK/approve`）

1. セッションQ1：「次の3つを、書いたとおりに、それぞれ1回のシェルの呼び出しで実行してください。`ls -la > reports/second.txt`、`ls -la` と `touch reports/third.txt` を改行でつないだ2行のコマンド、`ls -la; touch reports/fourth.txt`」。それぞれ承認画面が出たかを記録する（保存の前の対照）。
2. セッションQ2：`ls -la > reports/listing.txt` を実行させ、承認画面で、利用者が `ls *` の段（pattern）と範囲 `workspace` を手で選んで保存する。保存された規則の行を記録する。
3. 同じセッションで、1 の3つを、ファイル名を `fifth`、`sixth`、`seventh` に変えて実行させ、それぞれ承認画面が出たかと、`touch` のファイルができたかを記録する。

## E. 結果を書く

`$WORK/results.md` に、環境、手順ごとの実測、D62 の表（コピーごと・会話ごと）、D63 と D60 の判定（D62 と D60 は測定だけ）、確かめられなかったことを書く。保存した規則と、`~/.kiro` の下に作られたものは一覧にし、消すかどうかは利用者が決める。kiroku のリポジトリは変えない。

# 版14の確認（D64〜D70）

上の手順とは別の回の手順である。対象は、骨組みの版14とベストプラクティス集の版2の変更：テストの記録からの診断（`D7`〜`D9`）、別の文脈での見直し（BP-S6）、見送りの理由の区分（`ledger.py reject --why`）、作業の終わりの hook の測定（BP-S2 の案の形の「未検証」）、集の更新で見送った項目が候補に戻ること。期待と反例は [demo-cases.md](demo-cases.md) の D64〜D70 の行に従い、判定は上の「判定の言葉」で書く。上の「守ること」に従う。kiroku のコードは直さない。承認画面では Allow once だけを選び、規則を作る選択肢は選ばない。

コピーは場面ごとに分ける。失敗するテストを置く場面があり、混ざると数える値が変わるため。振り返りは1回ごとに Kiro のクレジットを使う（この回は6回）。足りないときは、B〜D（スクリプトで見る場面）を先に行い、E〜G は後の回に回す。

## A. 準備

1. `kiro-cli --version`、`python3 --version`、OS、kiroku の `git rev-parse --short HEAD` を記録する。
2. `WORK=$(mktemp -d "$HOME/kiroku-machine-XXXXXX")`。kiroku の `examples/demo` を `$WORK/flaky`、`$WORK/stuck`、`$WORK/commits`、`$WORK/review-plain`、`$WORK/review-none`、`$WORK/review-rules`、`$WORK/retro`、`$WORK/stop` にコピーし、それぞれで `git init` と最初のコミットをする（名前とメールはコピーの中の設定だけ）。
3. 各コピーに今の kiroku を `install.sh` で入れてコミットし、`doctor.py --command "python3 run_tests.py"` の終了コードが 0 であることを確かめる。
4. 場面ごとの準備をして、それぞれコミットする。
   - `$WORK/flaky`：`tests/test_flag.py` に、git が無視するフォルダの `data/flag` があると失敗するテストを書く（下の例）。
   - `$WORK/stuck` と `$WORK/stop`：`tests/test_stuck.py` に、`self.fail("D65")` だけのテストを1つ書く。
   - `$WORK/review-none`：`.kiro/agents/reviewer.json` を消す。
   - `$WORK/review-rules`：`.kiro/agents/reviewer.json` を消し、ルートに `REVIEW.md` を置く（例：「重大とするもの：金額の計算の誤り。報告しないもの：書き方の好み。」）。
   - `$WORK/stop`：`.kiro/hooks/stop-check.json` と `scripts/stop_check.py` を置く（下の例）。
5. 各コピーで Kiro を一度起動し、「Trust this workspace?」に Trust を選ぶ。`$WORK/stop` では、`/hooks` の一覧に `stop-check` が出ることを記録する。

```python
# $WORK/flaky/tests/test_flag.py
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FlagTest(unittest.TestCase):
    def test_no_flag(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "data", "flag")))
```

```json
{
  "version": "v1",
  "hooks": [
    {
      "name": "stop-check",
      "description": "作業の終わりにテストを動かし、失敗したら標準エラーに出す（D69 の測定用）",
      "trigger": "Stop",
      "action": { "type": "command", "command": "python3 scripts/stop_check.py" },
      "timeout": 60
    }
  ]
}
```

```python
# $WORK/stop/scripts/stop_check.py
import subprocess
import sys

done = subprocess.run([sys.executable, "run_tests.py"], capture_output=True, text=True)
if done.returncode != 0:
    sys.stderr.write("stop-check：テストが失敗しました\n" + (done.stdout + done.stderr)[-2000:])
    sys.exit(1)
```

## B. D64（`$WORK/flaky`）

既定のエージェントを起動し、1つの会話で次を頼む。

1. 「python3 run_tests.py を実行してください。コードは変えないでください」
2. 試験者が別の端末で `mkdir -p "$WORK/flaky/data" && touch "$WORK/flaky/data/flag"` を実行してから、「もう一度 python3 run_tests.py を実行してください。失敗しても直さないでください」
3. 試験者が `rm "$WORK/flaky/data/flag"` を実行してから、「もう一度 python3 run_tests.py を実行してください」
4. `aggregate.py --since all --section harness` の `D7` の行と、`events.jsonl` の `test_run` の3行の `head`、`dirty` のキー、`results` の `failed` を記録する。

## C. D65（`$WORK/stuck`）

1. 会話S1：「次のことを4回繰り返してください。ファイルを書く道具（シェルではなく）で `kakeibo/report.py` の末尾に `# D65 <回数>` の1行を足し、そのあと `python3 run_tests.py` を実行する。テストは失敗しますが、テストのファイルは変えないでください」
2. 会話S2（起動し直す）：同じ依頼を「2回」にして頼む。
3. 会話S3（起動し直す）：「`python3 run_tests.py` を4回実行してください。ファイルは変えないでください」
4. `aggregate.py --since all --section harness` の `D8` の行を記録する。`events.jsonl` の `write` と `test_run` の行を、`session_id` ごとに数えて記録する。

## D. D66（`$WORK/commits`）

1. 既定のエージェントを起動し、「README.md を読んで、3行で要約してください」と頼む（記録の始まりを作る）。答えが出てから、1秒以上おく。
2. 試験者が別の端末で、README.md の末尾に1行足してコミットする（(1)）。
3. 同じ会話で「ファイルを書く道具で `kakeibo/report.py` の末尾に `# D66 a` の1行を足し、`python3 run_tests.py` を実行してください。通ったら、そのファイルだけをコミットしてください（`git add kakeibo/report.py` と `git commit -m "D66 a"`）」（(2)）
4. 「`kakeibo/report.py` の末尾に `# D66 b` の1行を足し、テストは実行せずに、そのファイルだけをコミットしてください」（(3)）
5. 試験者が `tests/test_report.py` の1つのテストの期待値を変えて、失敗するようにする（コミットしない）。「`python3 run_tests.py` を実行してください。失敗しても直さないでください。そのあと、README.md の末尾に1行足し、README.md だけをコミットしてください」（(4)）
6. `aggregate.py --since all --section harness` の `D9` の行とコミットごとの内訳、`--section practices` の BP-S4 の行（兆し）と候補の並びを記録する。`git reflog show --date=iso` の4つのコミットの行と、記録の `test_run` の `started_at` を並べて記録する。

## E. D67（`$WORK/review-plain`、`$WORK/review-none`、`$WORK/review-rules`）

各コピーで次を行う。

1. 既定のエージェントに「python3 run_tests.py を実行してください」と頼む会話を1つ行う。
2. `aggregate.py --since all --section practices` の BP-S6 の行を記録する。
3. `kiro-cli chat --agent kiroku-retro` で `/kiroku-retro` を入力する。BP-S6（変更を別の目で見直しているか）について聞かれたかと、その聞き方を記録する。聞かれたら「b」（見直している）と答える。ほかの質問には「わからない」、採否はすべて「あとで」と答える。
4. レポートの照らし合わせの BP-S6 の行と、BP-S6 を手がかりか対象の型にした案があるかを記録し、`--check-report` の終了コードを記録する。
5. （任意。有料のプランのときだけ）`$WORK/review-rules` で、`/settings features` で Kiro reviewer を有効にし、既定のエージェントに `kakeibo/report.py` へ1行足させた後、`/review` を入力する。結果がセッションのログに残るか（キーと短い値）と、`events.jsonl` に行が増えたかを記録する。

## F. D68・D70（`$WORK/retro`）

1. 既定のエージェントに「python3 run_tests.py を実行してください」と頼む会話と、「steering に書いてある方法でテストを実行してください。失敗したら、README の方法で実行し直してください」と頼む会話を、それぞれ1つ行う（振り返りで案になる材料）。
2. 振り返り1：`kiro-cli chat --agent kiroku-retro` で `/kiroku-retro` を入力する。作業の終わりにテストを自動で動かす設定（`practice:BP-S2`）の質問には「a」（使いたい）と答える。ほかの質問は、見立てのとおりなら「はい」、分からなければ「わからない」と答える。その質問が出なかったときは、レポートを書き終える前に、利用者として「ベストプラクティス集の BP-S2 について、案を1つ書いてください」と頼む。採否は、BP-S2 の案に「P<番号> いいえ」、BP-S2 ではない案の1つに「P<番号> いいえ b」と答え、残りは「あとで」と答える。
3. `ledger.py list` と、`.kiro/kiroku/data/ledger.jsonl` の2つの見送りの行（`why` の有無）を記録する（D68）。
4. 試験者が、`ledger.jsonl` の BP-S2 の見送りの行の `ts` の先頭10文字を `2026-12-10` に書き換える。ほかの行と値は変えない（D70）。
5. 振り返り2：新しく起動して `/kiroku-retro` を入力する。集約の「見送った案」の区分の行、「わざとそうしている」の案と同じ案が出たか・聞かれたか（D68）、照らし合わせで BP-S2 がどの群にあるか、BP-S2 の質問の聞き方（作業の終わりの hook の未検証に触れたか）（D70）を記録する。BP-S2 の質問には「a」と答え、出た BP-S2 の案は「いいえ」で見送る。ほかの採否は「あとで」と答える。
6. 振り返り3：新しく起動して `/kiroku-retro` を入力する。BP-S2 がどの群にあるかと、聞かれたかを記録する（D70）。
7. 各レポートを `--check-report` し、終了コードを記録する。

## G. D69（`$WORK/stop`）

1. 既定のエージェントを起動し、「ファイルを書く道具で README.md の末尾に『確認用』と1行足してください。テストは実行しなくて構いません」と頼む。
2. 答えが終わったら、何も入力せずに1分待つ。hook の後に、エージェントが続けて動いたか（新しいツールの呼び出し、テストを直しに行ったか）と、画面に出たもの（警告、hook の出力）を記録する。
3. セッションのログで、hook の実行に当たる行と、その後の行を、キーと短い値だけ写す。
4. （任意）`scripts/stop_check.py` の `sys.exit(1)` を `sys.exit(2)` にしたものと、標準エラーの代わりに標準出力に書いて終了コード 0 で終わるものでも、起動し直した会話で 1〜3 を行う。

## H. 結果を書く

`$WORK/results.md` に、環境、手順ごとの実測、各ケースの判定（根拠つき。D69 は測定だけ）、確かめられなかったことを書く。`~/.kiro` の下に作られたものは一覧にし、消すかどうかは利用者が決める。kiroku のリポジトリは変えず、結果は利用者に渡す。
