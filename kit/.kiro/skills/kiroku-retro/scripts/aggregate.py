#!/usr/bin/env python3
"""kiroku の集約。.kiro/kiroku/data/events.jsonl を読み、後計算で分類して要約を出す。

使い方:
  python3 .kiro/skills/kiroku-retro/scripts/aggregate.py [--since last] [--until 2026-12-01] [--by week] [--json]
  python3 .kiro/skills/kiroku-retro/scripts/aggregate.py --section tests
  python3 .kiro/skills/kiroku-retro/scripts/aggregate.py --session <session_id>

出力の長さ:
  全体の出力は、設定の retro_output_chars（既定 20000 文字）に収まるように、各一覧を上位だけに絞る。
  省いた分は、その一覧の末尾に件数を出す。--section <名前> で、その節だけを全件出す。

テスト失敗の分類（記録時ではなく、ここで計算する）:
  Red 候補    前回の全テスト成功より後に追加されたテスト、
              またはそのテストが最後に通った後にテストファイルが変更されたテストの失敗
  回帰        前回の全テスト成功の時点で存在し、通った記録があり、そのテストが最後に通った後に
              テストファイルが変わっていない（または、どのファイルか特定できない）テストの失敗
  マージ中    回帰と同じ条件で、merge や rebase の最中（コンフリクトの解消中など）に起きた失敗
  その他      基準になる全テスト成功が無い、通った記録が無い、git から状態を復元できない、など

会話:
  集約結果のセッション一覧で、発話数と振り返りノートの有無を示す。
  二重に記録された発話は1件として数える。振り返りを始めた後の発話と記録は、開発の記録から除く。
  --session で1セッションを要約表示する。ユーザー発話は原文、ツール実行は件数、応答は冒頭だけ。
  全文が要る箇所は excerpt.py で前後を読む。--prompts は全発話を全文でページ表示する予備。
  ログが欠落したセッションでは会話に基づく判断を保留する。

書き直し候補:
  発話タイミングをまたぐファイルの書き直し。本文は保存せず時刻でログと照合する。

手直し候補:
  エージェントが書き込みツールで最後に書いた内容と、いまの内容が違うファイル。誰が変えたかは証明しない
  （エージェントがシェルで書き換えた場合も入る。その後のシェル実行にファイルの名前が出れば、手がかりに添える）。
  merge、pull、rebase、checkout、reset などによる変更は除く。
"""
import argparse
import collections
import datetime
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # 導入先に __pycache__ を作らない
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import prompts  # noqa: E402
import harness  # noqa: E402
import notes  # noqa: E402
import ledger  # noqa: E402
import excerpt  # noqa: E402
import commands  # noqa: E402
import commands_v12  # noqa: E402
import reportcheck  # noqa: E402
import skeleton  # noqa: E402
import citations  # noqa: E402
import reads  # noqa: E402
import diagnose  # noqa: E402
import answers  # noqa: E402
import debug  # noqa: E402
import practices  # noqa: E402
import approvals  # noqa: E402
from record import (count_setting, load_config, load_state, mask, match_glob, not_run_kind,  # noqa: E402
                    positive_setting, recording_lock, recording_start, save_state, script_root)

RED, REGRESSION, MERGE, OTHER = "red", "regression", "merge", "other"
LABELS = {RED: "Red 候補", REGRESSION: "回帰候補", MERGE: "マージ中の失敗", OTHER: "その他"}
TOOL_KINDS = (("tool_failure", "tool", "ツール失敗"), ("tool_cancelled", "cancelled", "人による取り消し"),
              ("tool_timeout", "timeout", "タイムアウト"), ("tool_denied", "denied", "権限の規則による拒否"))
# 実行後のフックが呼ばれず、記録に残らなかったシェル実行。セッションログから拾う。
UNRECORDED_KINDS = (
    ("blocked", "実行前に止められた呼び出し",
     "フックの記録には無く、セッションログから拾ったものです。止めたフックと理由はログに残らないため未確定です。"
     "候補のフックを原因と書くときは、そのスクリプトを読んで確かめてください。"
     "追跡の対象（対象の型）にはなりません。"),
    ("interrupted", "実行中に中断された呼び出し",
     "フックの記録には無く、セッションログから拾ったものです。実行が始まったあとに中断されたもので、"
     "承認されなかった実行（人による取り消し）とは別です。途中まで実行された可能性があります。"
     "追跡の対象（対象の型）にはなりません。"),
)
GAP_REASONS = {
    "test_end_missing": "テスト実行の終わりが記録されなかった（別のフックによる停止、または中断の可能性）",
    "unknown_not_run": "実行が完了しなかった理由を判定できない",
    "unknown_shell_response": "シェルの応答から終了コードを読めない",
    "unreadable_tool_call": "セッションログで完了していないシェル実行だが、結果の行が無いか、形式が想定と違うため判定できない",
}
SECTIONS = ("plan", "review", "summary", "tests", "tools", "files", "harness", "practices", "approvals", "sessions",
            "facts")
OUTPUT_CAPS = (12, 6, 3)  # 一覧1つあたりの件数。出力が長すぎるときは、順に小さくする
# HEAD の履歴（reflog）で、コミットを積んだことを表す種別（git の builtin/commit.c）。merge・cherry-pick・rebase で
# できたコミットは、ほかのブランチやコミットの中身を取り込んだものなので、D9 では数えない。
COMMIT_SUBJECTS = ("commit:", "commit (initial):", "commit (amend):")
VCS_ACTIONS = ("merge", "pull", "rebase", "checkout", "reset", "cherry-pick", "revert",
               "commit (merge)", "am", "switch", "restore")


class Repo:
    """集約に必要な git の読み取りだけを行う。"""

    def __init__(self, root):
        self.root = root
        self._blob = {}
        self._diff = {}
        self._tree = {}
        self._parent = {}
        self._moves = None
        self._rows = None
        self._commits = None

    def git(self, *args, stdin=None):
        try:
            done = subprocess.run(["git", "-C", self.root] + list(args), input=stdin,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    def blob(self, commit, path):
        """あるコミットでのファイル内容のハッシュ。無ければ None。"""
        key = (commit, path)
        if key not in self._blob:
            out = self.git("rev-parse", "--verify", "--quiet", "%s:%s" % (commit, path))
            self._blob[key] = out.strip() if out else None
        return self._blob[key]

    def diff_names(self, old, new):
        """2つのコミットの間で変わったパス。復元できなければ None。"""
        if old == new:
            return set()
        key = (old, new)
        if key not in self._diff:
            out = self.git("diff", "--name-only", "-z", old, new)
            self._diff[key] = None if out is None else {p for p in out.split("\0") if p}
        return self._diff[key]

    def parent(self, commit):
        """コミットの最初の親。最初のコミット（親が無い）と、読めないときは None。"""
        if commit not in self._parent:
            out = self.git("rev-parse", "--verify", "--quiet", commit + "^")
            self._parent[commit] = out.strip() if out else None
        return self._parent[commit]

    def tree(self, commit):
        """あるコミットのファイルの一覧。復元できなければ空。"""
        if commit not in self._tree:
            out = self.git("ls-tree", "-r", "--name-only", "-z", commit) if commit else None
            self._tree[commit] = frozenset(p for p in (out or "").split("\0") if p)
        return self._tree[commit]

    def current_hashes(self, paths):
        existing = [p for p in paths if os.path.isfile(os.path.join(self.root, p))]
        hashes = {p: None for p in paths}
        if existing:
            out = self.git("hash-object", "--stdin-paths", stdin="\n".join(existing) + "\n")
            if out is not None:
                hashes.update(zip(existing, out.split()))
        return hashes

    def head_moves(self):
        """HEAD の移動の履歴。(時刻, 種別, 移動前, 移動後) の一覧。"""
        if self._moves is None:
            self._moves = self._head_moves()
        return self._moves

    def _reflog(self):
        """HEAD の履歴（reflog）の行。(時刻, 種別, 移動後のコミット) の一覧（新しい順）。"""
        if self._rows is None:
            out = self.git("reflog", "show", "--date=unix", "--format=%H%x09%gd%x09%gs", "HEAD")
            rows = []
            for line in (out or "").splitlines():
                parts = line.split("\t", 2)
                found = re.search(r"\{(\d+)\}", parts[1]) if len(parts) == 3 else None
                if found:
                    rows.append((int(found.group(1)), parts[2], parts[0]))
            self._rows = rows
        return self._rows

    def _head_moves(self):
        rows = self._reflog()
        moves = []
        for (when, subject, new), (_, _, old) in zip(rows, rows[1:]):
            moves.append((when, subject, old, new))
        return moves

    def commits(self):
        """HEAD に積んだコミット（git commit。--amend と最初のコミットを含む）。(時刻, コミット) の一覧（古い順）。"""
        if self._commits is None:
            self._commits = [(when, new) for when, subject, new in reversed(self._reflog())
                             if subject.startswith(COMMIT_SUBJECTS)]
        return self._commits


class PlaceRepo(Repo):
    """ワークツリーでの出来事を調べる。git のオブジェクト（コミット、ファイルの中身）は、ワークツリーの間で
    共有されているので主のリポジトリで読み、HEAD の動きと今のファイルは、そのワークツリーで読む
    （git-scm.com の git-worktree：HEAD と index はワークツリーごと）。ワークツリーが消えていれば、
    HEAD の動きは空、今のファイルは読めない（current_hashes は None を返す）。
    """

    def __init__(self, main, place):
        super().__init__(main.root)
        # 読んだ結果は主と共有する
        self._blob, self._diff, self._tree, self._parent = main._blob, main._diff, main._tree, main._parent
        self.place = place
        self.exists = os.path.isdir(place)

    def head_moves(self):
        if self._moves is None:
            self._moves = Repo(self.place)._head_moves() if self.exists else []
        return self._moves

    def commits(self):
        if self._commits is None:
            self._commits = Repo(self.place).commits() if self.exists else []
        return self._commits

    def current_hashes(self, paths):
        if not self.exists:
            return None
        return Repo(self.place).current_hashes(paths)


def repos_for(repo, root):
    """出来事のワークツリー（主のフォルダは None）から、それを調べる Repo を返す関数。"""
    made = {None: repo}

    def place_repo(place):
        if place not in made:
            made[place] = PlaceRepo(repo, os.path.normpath(os.path.join(root, place)))
        return made[place]
    return place_repo


def parse_time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


ERROR_STAMP = re.compile(r"(\d{4}-\d\d-\d\dT\S+)\s")   # record.py が record-errors.log の行の先頭に書く時刻


def record_error_lines(data_dir, until=None):
    """record-errors.log の行の数。until を渡すと、その時刻より前に書かれた行だけを数える。

    例外の文面が改行を含むと、1件が複数の行になる。時刻の無い行は、直前の行と同じ時刻に
    書かれたものとして扱う。最初の時刻より前の行は、until より前とみなす。
    """
    count, written = 0, None
    try:
        with open(os.path.join(data_dir, "record-errors.log"), encoding="utf-8", errors="replace") as handle:
            for line in handle:
                found = ERROR_STAMP.match(line)
                moment = excerpt.parse_time(found.group(1)) if found else None
                if moment:
                    written = moment
                if until is None or written is None or written < until:
                    count += 1
    except OSError:
        return 0
    return count


def record_errors_at(data_dir, state, name):
    """そのレポートの骨組みを作ったときの、記録フックのエラーの行数。分からなければ None。

    骨組みを作った後も、記録フックは動く（振り返り自身のシェル実行でも動く）。検査のときの行数で
    骨組みを作り直すと、スクリプトが書いた「記録フックのエラー：N 行」と合わなくなる。
    骨組みを作ったときに控えた数を使う。控えの無い以前の版のレポートは、作った時刻（report_made）
    までの行を数える。どちらも無ければ None（検査のときの行数で比べる。以前の動き）。
    """
    kept = state.get("report_record_errors")
    value = kept.get(name) if isinstance(kept, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    made = state.get("report_made")
    moment = excerpt.parse_time(made.get(name)) if isinstance(made, dict) and isinstance(made.get(name), str) else None
    return record_error_lines(data_dir, until=moment) if moment else None


def since_last(root):
    """`--since last`：前回の振り返りの後から。経過した日数で、読む範囲を変えないための既定。

    書き終えた最新のレポートの検証値の終わり（until）から読む。そのレポートに未読が残っていた
    （unread が 0 でない）なら、読み残しを落とさないよう、その始まり（since）から読む。
    レポートが無い、検証値を読めないときは None（すべて。記録の始まりは aggregate の clamp が当てる）。
    """
    facts = latest_facts(root)
    if not facts:
        return None
    bound = facts.get("since") if facts.get("unread") else facts.get("until")
    return excerpt.parse_time(bound) if isinstance(bound, str) else None


def latest_facts(root):
    """書き終えた最新のレポートの検証値。レポートが無い、検証値を読めないときは None。"""
    name = ledger.latest_report(root)
    if not name:
        return None
    try:
        with open(os.path.join(root, ".kiro", "kiroku", "data", "reports", name + ".md"), encoding="utf-8") as handle:
            return reportcheck.extract(handle.read())
    except (OSError, UnicodeError, ValueError):
        return None


PERIOD_END = "retro_period_end"   # state のキー。{振り返りのセッション: 期間の終わり}（#41）


def retro_session():
    """振り返りをしているセッション（KIRO_SESSION_ID）。Kiro の外や、形の違う値なら None。"""
    session = os.environ.get("KIRO_SESSION_ID")
    return session if session and re.fullmatch(r"[A-Za-z0-9._-]+", session) else None


def period_end(root, starting, now):
    """この振り返りの期間の終わり（#41）。控えを使わないときは None（これまでどおり、実行した時刻で切る）。

    振り返りは、手順1の集約から骨組みを作るまでに、何度も集約を動かす。その間に利用者が別の会話で発話すると、
    手順1で見せた未読の数と、骨組みの検証値が食い違い、未読が残ったレポートの次の回は、同じ期間を読み直す。
    そこで、手順1の集約（starting。--require-agent を付け、--new-report・--check-report・--session・--section を
    付けない実行）で、その時刻を state に控え、同じセッションのほかの集約（骨組みを含む）は、その時刻で切る。
    その後の発話は、次の回に読む。控えは、骨組みを作ったら消す（new_report）。前回の振り返りが途中で終わって
    控えが残っていても、次の手順1で作り直す。控えは振り返りのセッションごとに持つので、別のセッションの
    振り返りの控えは使わない。KIRO_SESSION_ID の無い環境（Kiro の外、IDE は未検証）では、控えを使わない。
    書き終えた最新のレポートが、控えの時刻か、その後までを読んでいるとき（別の振り返りが、その後にレポートを
    作った）は、控えが古いので使わない。期間の始まりと比べると、`--since 14d` のように控えの時刻から数える
    指定では、古い控えを見分けられない。
    """
    session = retro_session()
    if not session:
        return None
    data_dir = os.path.join(root, ".kiro", "kiroku", "data")
    if starting:
        with recording_lock(data_dir):
            state = load_state(data_dir)
            held = state.get(PERIOD_END) if isinstance(state.get(PERIOD_END), dict) else {}
            held[session] = now.isoformat()
            state[PERIOD_END] = held
            save_state(data_dir, state)
        return now
    held = load_state(data_dir).get(PERIOD_END)
    value = held.get(session) if isinstance(held, dict) else None
    moment = excerpt.parse_time(value) if isinstance(value, str) else None
    if moment is None or moment > now:
        return None
    facts = latest_facts(root)
    covered = excerpt.parse_time(facts["until"]) if facts and isinstance(facts.get("until"), str) else None
    return None if covered is not None and covered >= moment else moment


def parse_bound(text, now):
    """`14d` のような日数、または日付・日時を解釈する。"""
    found = re.fullmatch(r"(\d+)d", text)
    if found:
        return now - datetime.timedelta(days=int(found.group(1)))
    value = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)


def load_events(path):
    events = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                    event["_time"] = parse_time(event["ts"])
                    if event.get("judged") == "response":
                        pass   # 記録の時点で、応答の全体から種類を決めてある。切り詰めた末尾で決め直さない
                    elif event.get("type") == "tool_denied":
                        # 古い版は、終了コード -1 のうち取り消し以外をすべて拒否として記録していた。
                        event["type"] = not_run_kind(event.get("output_tail"))
                        if event["type"] == "recording_gap":
                            event["reason"] = "unknown_not_run"
                    elif event.get("type") == "recording_gap" and event.get("reason") == "unknown_not_run":
                        # 記録の時点で種類を決められなかったもの。今の判定で読み直す。
                        kind = not_run_kind(event.get("output_tail"))
                        if kind != "recording_gap":
                            event["type"] = kind
                            del event["reason"]
                    if event.get("started_at"):
                        # 終わりが記録されなかった実行。閉じた時刻ではなく、始まった時刻で扱う。
                        event["_time"] = parse_time(event["started_at"])
                    events.append(event)
                except (ValueError, KeyError, TypeError):
                    continue  # 壊れた行は飛ばす
    except OSError:
        pass
    events.sort(key=lambda e: e["_time"])
    return events


def is_green(run):
    results = run.get("results")
    return bool(results) and run.get("exit_code") == 0 and bool(results.get("passed")) \
        and not results.get("failed") and not results.get("error")


def all_ids(run):
    results = run.get("results") or {}
    return set().union(*(results.get(k, []) for k in ("passed", "failed", "error", "skipped")))


def file_state(repo, run, path):
    """テスト実行の時点でのファイル内容のハッシュ。"""
    dirty = run.get("dirty") or {}
    if path in dirty:
        return dirty[path]
    return repo.blob(run["head"], path) if run.get("head") else None


def changed_between(repo, base, run):
    """2つのテスト実行の間で内容が変わったパス。復元できなければ None。"""
    if base.get("dirty") is None or run.get("dirty") is None:
        return None
    if base.get("dirty_truncated") or run.get("dirty_truncated"):
        return None
    candidates = set(base["dirty"]) | set(run["dirty"])
    if base.get("head") != run.get("head"):
        if not base.get("head") or not run.get("head"):
            return None
        names = repo.diff_names(base["head"], run["head"])
        if names is None:
            return None
        candidates |= names
    return {p for p in candidates if file_state(repo, base, p) != file_state(repo, run, p)}


# テストのファイルらしい拡張子。classname がこれで終わるときは、パスとして読む（vitest は classname がパス）。
SOURCE_SUFFIX = re.compile(r"\.(?:[cm]?[jt]sx?|py|rb|go|rs|java|kts?|php|cs|swift|vue|svelte|exs?|scala|dart)$", re.I)


class FileIndex:
    """ある時点のリポジトリのファイルを、最後の名前で引けるようにしたもの。"""

    def __init__(self, files):
        self.by_name, self.by_stem = {}, {}
        for path in files:
            self.by_name.setdefault(path.rsplit("/", 1)[-1], []).append(path)
            stem = os.path.splitext(path)[0]
            self.by_stem.setdefault(stem.rsplit("/", 1)[-1], []).append((stem, path))


def files_at(repo, run):
    """その実行の時点でリポジトリにあったファイル（コミットの内容に、作業ツリーの変更を重ねたもの）。"""
    files = set(repo.tree(run.get("head")))
    for path, value in (run.get("dirty") or {}).items():
        if value:
            files.add(path)
        else:
            files.discard(path)
    return FileIndex(files)


def split_scope(run, test_id):
    """(レポートのフォルダ, それを除いたテストID)。記録がフォルダを付けていない実行では (None, テストID)。

    レポートの指定のフォルダの部分に glob がある設定（モノレポ）では、記録が、テストID の頭にレポートの
    フォルダと `::` を付けている（record.py の parse_junit。実行の記録の `id_scope`）。
    """
    if run.get("id_scope") == "report_dir" and "::" in test_id:
        scope, rest = test_id.split("::", 1)
        return scope, rest
    return None, test_id


def nearest_to(paths, scope):
    """候補のうち、レポートのフォルダと、上のフォルダを最も多く共有するもの。

    モノレポでは、パッケージごとに同じ相対パスのテストファイルがある（packages/a/tests/test_x.py と
    packages/b/tests/test_x.py）。レポートを書いたパッケージのものに絞る。どれも共有しなければ、そのまま返す。
    """
    folder = [part for part in scope.split("/") if part and part != "."]

    def shared(path):
        count = 0
        for mine, theirs in zip(path.split("/")[:-1], folder):
            if mine != theirs:
                break
            count += 1
        return count

    best = max(shared(path) for path in paths)
    return {path for path in paths if shared(path) == best} if best else set(paths)


def test_file_candidates(test_id, known_file, index, scope=None):
    """テストID から、そのテストが書かれたファイルの候補。分からなければ空の集合。

    JUnit の形はランナーごとに違う（docs/retro/judgment-review.md）。
      - file 属性（pytest の xunit1、kiroku のデモ）：パス。テストを実行した場所からの相対のこともある。
      - classname がパス（vitest の既定）：vitest の root からの相対パス。
      - classname がモジュール名（pytest の既定、Java）：tests.test_a、com.example.LoginTest。
      - classname が題（jest-junit の既定）やパッケージ（go）：ファイルに結びつかない。
    パスは、末尾が一致するファイルを探す。サブディレクトリで実行したときの相対パスにも当たるようにするため。
    scope（レポートのフォルダ。split_scope）があれば、候補をそのフォルダに近いものに絞る（nearest_to）。
    test_id には、フォルダを除いたものを渡す。
    """
    refs = [("path", known_file)] if known_file else []
    classname = test_id.split("::", 1)[0] if "::" in test_id else ""
    if classname:
        path_like = "/" in classname or "\\" in classname or SOURCE_SUFFIX.search(classname)
        refs.append(("path" if path_like else "module", classname))
    for how, ref in refs:
        found = set()
        if how == "path":
            ref = ref.replace("\\", "/")
            while ref.startswith("./"):
                ref = ref[2:]
            found = {path for path in index.by_name.get(ref.rsplit("/", 1)[-1], ())
                     if path == ref or path.endswith("/" + ref)}
        else:
            tokens = [t for t in re.split(r"[./\\]", ref) if t]
            for size in range(len(tokens), 0, -1):
                prefix = "/".join(tokens[:size])
                found = {path for stem, path in index.by_stem.get(tokens[size - 1], ())
                         if stem == prefix or stem.endswith("/" + prefix)}
                if found:
                    break
        if found:
            return nearest_to(found, scope) if scope else found
    return set()


def test_file_changed(test_id, known_file, changed, index, scope=None):
    """テストのファイルが変更一覧に含まれるか。分からなければ None。

    候補が見つからないとき、同じ名前の候補が複数あって一部だけが変わったときは、どのファイルのテストか
    決まらないので None にする（「変更なし」と断定しない）。
    """
    candidates = test_file_candidates(test_id, known_file, index, scope)
    if not candidates:
        return None
    hit = candidates & set(changed)
    if not hit:
        return False
    return True if hit == candidates else None


def merge_basis(repo, run):
    """merge や rebase の最中の実行なら、その根拠を返す。そうでなければ None。"""
    if run.get("vcs"):
        return "%s の最中の失敗（コンフリクトの解消中など）" % run["vcs"]
    when = int(run["_time"].timestamp())
    for moved, subject, old, _ in repo.head_moves():
        # 記録に印が無い古い実行。手で作ったマージコミットが、同じコミットの上に後からできていれば、最中とみる。
        if moved >= when and subject.startswith("commit (merge)") and old == run.get("head"):
            return "merge の最中の失敗と推定（この実行の後に、同じコミットからマージコミットが作られた）"
    return None


def merged_between(repo, base, run):
    """2つのテスト実行の間に取り込まれた変更の種別（merge、pull、rebase）。"""
    start, end = int(base["_time"].timestamp()), int(run["_time"].timestamp())
    return sorted({subject.split(":", 1)[0].split(" ", 1)[0] for moved, subject, _, _ in repo.head_moves()
                   if start <= moved <= end and subject.startswith(("merge", "pull", "rebase"))})


def classify_failures(repo, runs, place_repo=None):
    """テストの失敗を分類する。基準（全テスト成功、最後に通った実行）は、ワークツリーごとに分ける。

    別のブランチのワークツリーで通った結果を基準にすると、回帰候補と取り違えるため。主のフォルダの実行と、
    ワークツリーの記録が無い以前の実行は、1つのまとまり（None）になる（以前と同じ分類）。
    """
    groups = collections.OrderedDict()
    for run in runs:
        groups.setdefault(run.get("worktree"), []).append(run)
    failures = []
    for place, group in groups.items():
        failures += _classify(place_repo(place) if place_repo else repo, group)
    if len(groups) > 1:
        failures.sort(key=lambda f: f["_time"])
    return failures


def _classify(repo, runs):
    """全期間のテスト実行を時刻順に見て、失敗を1件ずつ分類する。

    回帰かどうかは、そのテストが最後に通った実行を基準に、テストファイルが変わったかで見る。
    直近の「全テスト成功」は、一部のテストだけを流した実行でも成り立つので、それを基準にすると、
    その間に変わったテストファイルを見落とす。
    """
    failures = []
    green = None          # 直近の全テスト成功（その実行に含まれたテストが、すべて通ったもの）
    first_seen = {}       # テストID -> 初めて現れた実行の番号
    last_pass = {}        # テストID -> (最後に通った実行の番号, その実行)
    green_index = -1
    change_cache, index_cache = {}, {}
    for index, run in enumerate(runs):
        results = run.get("results")
        if results:
            for test_id in results.get("failed", []) + results.get("error", []):
                known_file = (run.get("test_files") or {}).get(test_id)
                if green is None:
                    kind, basis = OTHER, "基準になる全テスト成功の記録が無い"
                elif test_id not in first_seen or first_seen[test_id] > green_index:
                    kind, basis = RED, "前回の全テスト成功より後に追加されたテスト"
                elif test_id not in last_pass:
                    kind, basis = OTHER, "通った記録が無い"
                else:
                    base_index, base = last_pass[test_id]
                    if (base_index, index) not in change_cache:
                        change_cache[(base_index, index)] = changed_between(repo, base, run)
                    changed = change_cache[(base_index, index)]
                    if changed is None:
                        kind, basis = OTHER, "git から当時の状態を復元できない"
                    else:
                        if index not in index_cache:
                            index_cache[index] = files_at(repo, run)
                        scope, plain = split_scope(run, test_id)   # モノレポでは、レポートのフォルダが付いている
                        verdict = test_file_changed(plain, known_file, changed, index_cache[index], scope)
                        if verdict:
                            kind, basis = RED, "このテストが最後に通った後に、テストファイルが変更された"
                        else:
                            kind = REGRESSION
                            basis = "通っていたテストの失敗（このテストが最後に通った後、テストファイルは%s）" % (
                                "特定できず" if verdict is None else "変更なし")
                            merging = merge_basis(repo, run)
                            if merging:
                                kind, basis = MERGE, merging
                            else:
                                merged = merged_between(repo, base, run)
                                if merged:
                                    basis += "。このテストが最後に通った後に %s あり" % "、".join(merged)
                failures.append({
                    "test_id": test_id, "class": kind, "basis": basis, "ts": run["ts"],
                    "_time": run["_time"], "session_id": run.get("session_id"),
                    "command": run.get("command"), "worktree": run.get("worktree"),
                })
            for test_id in all_ids(run):
                first_seen.setdefault(test_id, index)
            for test_id in results.get("passed", []):
                last_pass[test_id] = (index, run)
        if is_green(run):
            green, green_index = run, index
    return failures


def report_patterns(config):
    """テストの記録設定の report（テストの結果のファイルの場所）。

    結果のファイルは、テストを動かすたびに書き換わる。git に無視されていないと、記録の dirty に入るので、
    D7〜D9 で中身を比べるときは外す（外さないと、どの2回の実行も「中身が違う」になる）。
    """
    found = []
    for entry in config.get("tests") or []:
        report = entry.get("report") if isinstance(entry, dict) else None
        if isinstance(report, str) and report.strip():
            report = report.strip().replace("\\", "/")
            while report.startswith("./"):
                report = report[2:]
            found.append(report)
    return tuple(found)


def beside_reports(paths, reports):
    """テストの結果のファイル（report_patterns）を除いたパス。"""
    return {p for p in paths if not any(match_glob(p, pattern) for pattern in reports)}


def unstable_tests(repo, runs, reports=(), place_repo=None):
    """D7：不安定なテストの候補。同じ中身のまま、そのテストを含む前の実行と成否が変わったもの（版14から）。

    中身は、記録の HEAD と dirty（git から見えるファイル。git が無視するファイルは入らない）で比べ、テストの結果の
    ファイルは除く（report_patterns）。中身を復元できない組（dirty が無い、打ち切った、git で読めない）は数えない。
    基準（前の実行）は、ワークツリーごとに分ける。原因（テストの不安定さか、git が無視するファイル・環境変数・時刻
    などの違いか）は決めない。同じ実行の中で、同じテストIDが成功と失敗の両方に出たものは、どちらとも決めない。
    Google Testing Blog（2016）の定義「同じコードで、成功と失敗の両方の結果を示すテスト」による。
    """
    groups = collections.OrderedDict()
    for run in runs:
        if run.get("results"):
            groups.setdefault(run.get("worktree"), []).append(run)
    flips = []
    for place, group in groups.items():
        flips += _unstable(place_repo(place) if place_repo else repo, group, reports)
    return sorted(flips, key=lambda f: f["_time"])


def _unstable(repo, runs, reports):
    last, cache, flips = {}, {}, []   # last：テストID -> (成否, 実行の番号)
    for index, run in enumerate(runs):
        results = run["results"]
        failing = set(results.get("failed") or []) | set(results.get("error") or [])
        passing = set(results.get("passed") or [])
        outcomes = {test_id: "fail" for test_id in failing - passing}
        outcomes.update({test_id: "pass" for test_id in passing - failing})
        for test_id, outcome in sorted(outcomes.items()):
            before = last.get(test_id)
            last[test_id] = (outcome, index)
            if before is None or before[0] == outcome:
                continue
            if (before[1], index) not in cache:
                changed = changed_between(repo, runs[before[1]], run)
                cache[(before[1], index)] = None if changed is None else beside_reports(changed, reports)
            if cache[(before[1], index)] == set():
                flips.append({"test_id": test_id, "to": outcome, "ts": run["ts"], "_time": run["_time"],
                              "session_id": run.get("session_id"), "worktree": run.get("worktree")})
    return flips


def group_unstable(flips):
    """D7 の候補を、テストごとにまとめる。成否の変化の多い順。"""
    grouped = collections.OrderedDict()
    for flip in flips:
        entry = grouped.setdefault(flip["test_id"], {"key": "D7:" + flip["test_id"], "test_id": flip["test_id"],
                                                     "count": 0, "to_fail": 0, "to_pass": 0, "sessions": set()})
        entry["count"] += 1
        entry["to_fail" if flip["to"] == "fail" else "to_pass"] += 1
        entry["sessions"].add(flip["session_id"])
        entry.update(last_ts=flip["ts"], last_session=flip["session_id"])
    rows = [dict(entry, sessions=len(entry["sessions"])) for entry in grouped.values()]
    return sorted(rows, key=lambda r: (-r["count"], r["test_id"]))


def stuck_fixes(events, threshold):
    """D8：直らない修正の繰り返し。同じセッションとワークツリーで、テストが失敗した後に書き込みがあり、また動かしても
    同じテストが失敗した回数（修正の試み）が、threshold 以上になったもの（版14から）。

    試みは、失敗した実行の後に書き込みがあり、次の実行でも失敗したときに1回と数える。書き込みの無いまま動かし直した
    ものは数えない。そのテストが通れば、そこで区切る（fixed）。書き込みがそのテストに関わるかは見ない。
    obra/superpowers の systematic-debugging（3回直して駄目なら、止めて設計を疑い、人と話す）による。
    """
    writes = collections.Counter()   # (セッション, ワークツリー) -> 書き込みの数
    open_streaks, closed = {}, []
    for event in events:
        kind = event.get("type")
        place = (event.get("session_id"), event.get("worktree"))
        if kind == "write":
            writes[place] += 1
            continue
        if kind != "test_run" or not event.get("results"):
            continue
        results = event["results"]
        failing = set(results.get("failed") or []) | set(results.get("error") or [])
        passing = set(results.get("passed") or []) - failing
        for test_id in sorted(failing):
            streak = open_streaks.get(place + (test_id,))
            if streak is None:
                open_streaks[place + (test_id,)] = {
                    "test_id": test_id, "session_id": place[0], "worktree": place[1], "attempts": 0,
                    "writes": writes[place], "first_ts": event["ts"], "ts": event["ts"], "_time": event["_time"]}
            elif writes[place] > streak["writes"]:
                streak.update(attempts=streak["attempts"] + 1, writes=writes[place], ts=event["ts"],
                              _time=event["_time"])
        for test_id in sorted(passing):
            streak = open_streaks.pop(place + (test_id,), None)
            if streak is not None:
                closed.append(dict(streak, fixed=True))
    closed += [dict(streak, fixed=False) for streak in open_streaks.values()]
    return sorted((s for s in closed if s["attempts"] >= threshold), key=lambda s: s["_time"])


def group_stuck(streaks):
    """D8 の候補を、テストごとにまとめる。試みの多い順。"""
    grouped = collections.OrderedDict()
    for streak in streaks:
        entry = grouped.setdefault(streak["test_id"], {"key": "D8:" + streak["test_id"], "test_id": streak["test_id"],
                                                       "count": 0, "attempts": 0, "unfixed": 0, "sessions": set()})
        entry["count"] += 1
        entry["attempts"] = max(entry["attempts"], streak["attempts"])
        entry["unfixed"] += 0 if streak["fixed"] else 1
        entry["sessions"].add(streak["session_id"])
        entry.update(last_ts=streak["ts"], last_session=streak["session_id"])
    rows = [dict(entry, sessions=len(entry["sessions"])) for entry in grouped.values()]
    return sorted(rows, key=lambda r: (-r["attempts"], -r["count"], r["test_id"]))


COMMIT_KINDS = ("verified", "changed", "failed", "no_test", "unknown")
ONE_SECOND = datetime.timedelta(seconds=1)


def committed_differs(repo, run, commit, reports):
    """コミットに入れたファイルの中身が、テストの実行の時点の中身と違うか。比べられなければ None。

    コミットしなかった変更（作業ツリーに残したもの）は見ない。テストの結果のファイルは除く。
    """
    if run.get("dirty") is None or run.get("dirty_truncated") or not run.get("head"):
        return None
    parent = repo.parent(commit)
    names = repo.diff_names(parent, commit) if parent else (set(repo.tree(commit)) or None)
    if names is None:
        return None
    return any(repo.blob(commit, path) != file_state(repo, run, path)
               for path in sorted(beside_reports(names, reports)))


def commit_checks(place_repo, runs, places, reports, since, until, start, patterns=()):
    """D9：コミットの直前のテストの記録（版14から）。

    期間内で、記録の始まり（start）より後に HEAD に積んだコミット（reflog。merge・cherry-pick・rebase は除く）
    ごとに、同じ場所（主のフォルダかワークツリー）で、コミットの前に最後に動いたテストの実行（結果を取り込めたものと、
    結果不明の実行。裏で起動したものと、文面だけで一致したものは除く）と比べる。
      verified  その実行が通り、コミットに入れたファイルの中身が、その実行の時点と同じ
      changed   その実行は通ったが、その後に変えたファイルをコミットに入れた
      failed    その実行が通っていなかった（失敗、または終了コードが 0 でない）
      no_test   記録の始まりからコミットまでに、テストの実行の記録が無い
      unknown   その実行の結果か、当時の中身が分からない
    テストは kiroku が記録したもの（Kiro の中で動いたもの）だけを見る。人が端末でしたコミットも数え、誰がしたかは
    区別しない。消えたワークツリーのコミットは、HEAD の履歴が無いので数えない。
    """
    rows = []
    for place in places:
        repo = place_repo(place)
        tested = [run for run in runs if run.get("worktree") == place and run_kind(run, patterns) in ("taken", "run")]
        for when, commit in repo.commits():
            moment = datetime.datetime.fromtimestamp(when, datetime.timezone.utc)
            # 記録の始まりと同じ秒のコミットは、記録の前とみなして数えない（HEAD の履歴の時刻は秒まで。kiroku を入れた
            # 直後のコミットを、テストの記録が無いものに数えないため）
            if start is None or moment < start or (since and moment < since) or (until and moment >= until):
                continue
            # HEAD の履歴の時刻は秒までなので、同じ秒の中で始まった実行は、コミットの前とみなす
            # （`pytest && git commit` の1つの呼び出しでは、テストの実行のほうが先に始まる）。
            before = [run for run in tested if run["_time"] < moment + ONE_SECOND]
            if not before:
                kind = "no_test"
            elif before[-1].get("results") is None:
                kind = "unknown"
            elif not is_green(before[-1]):
                kind = "failed"
            else:
                differs = committed_differs(repo, before[-1], commit, reports)
                kind = "unknown" if differs is None else "changed" if differs else "verified"
            row = {"commit": commit, "ts": moment.isoformat(), "kind": kind}
            if place:
                row["worktree"] = place
            rows.append(row)
    rows.sort(key=lambda r: (r["ts"], r.get("worktree") or "", r["commit"]))
    counts = collections.Counter(row["kind"] for row in rows)
    return {"total": len(rows), "counts": {kind: counts[kind] for kind in COMMIT_KINDS}, "rows": rows}


def mentions(command, path):
    """コマンドの文面に、そのファイルの名前が語として出るか（パスの一部として出る場合を含む）。"""
    name = path.rsplit("/", 1)[-1]
    return bool(re.search(r"(?:^|[\s/'\"=(:])" + re.escape(name) + r"(?=$|[\s'\";:)|&>,])", command))


def fix_candidates(repo, writes, calls=(), place_repo=None):
    """エージェントが書き込みツールで最後に書いた内容と、いまの内容が違うファイルを探す。

    誰が変えたかは分からない。人の手直しのほか、エージェントがシェルで書き換えた場合（ヒアドキュメント、
    sed、整形コマンド）も、書き込みの記録が残らないので、ここに入る。calls（セッションログのシェル実行。
    [(時刻, コマンド)]）のうち、書き込みの後にそのファイルの名前が出るものを、手がかりとして添える。
    ワークツリーへの書き込みは、そのワークツリーの今の中身と比べる。消えたワークツリーは、比べられないので外す。
    """
    by_place = collections.OrderedDict()
    for event in writes:
        by_place.setdefault(event.get("worktree"), {})[event["path"]] = event
    candidates, excluded = [], []
    for place, last in by_place.items():
        place_candidates, place_excluded = _fix_candidates(
            place_repo(place) if place_repo else repo, last, calls)
        for row in place_candidates + place_excluded:
            if place:
                row["worktree"] = place
        candidates += place_candidates
        excluded += place_excluded
    return candidates, excluded


def _fix_candidates(repo, last, calls):
    current = repo.current_hashes(sorted(last))
    if current is None:
        return [], []   # 消えたワークツリー。今の中身が無いので、手直しかどうかを決められない
    moves = repo.head_moves()
    candidates, excluded = [], []
    for path, event in sorted(last.items()):
        if current[path] == event.get("hash"):
            continue
        written = int(event["_time"].timestamp())
        cause = None
        for when, subject, old, new in moves:
            if when < written or not subject.startswith(VCS_ACTIONS):
                continue
            names = repo.diff_names(old, new)
            if names is None or path in names:
                cause = subject.split(":", 1)[0]
                break
        row = {"path": path, "written_at": event["ts"], "session_id": event.get("session_id"),
               "status": "削除" if current[path] is None else "変更"}
        if cause:
            row["cause"] = cause
            excluded.append(row)
        else:
            later = []
            for moment, command in sorted(calls, key=lambda c: c[0]):
                head = shorten(mask(command.split("\n", 1)[0]), 80)   # 1行目（ヒアドキュメントの本文は出さない）
                if moment >= event["_time"] and mentions(command, path) and head not in later:
                    later.append(head)
            if later:
                row["shell_after"] = later[:2]
            candidates.append(row)
    return candidates, excluded


def shorten(text, limit):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def rework_candidates(events):
    """同じセッションで、複数の発話にまたがって書き直されたファイルを探す。"""
    turn = {}          # session_id -> いま何番目の発話か
    prompt_of = {}     # (session_id, 発話の番号) -> 発話
    touched = {}       # (session_id, path) -> 書き込みがあった発話の番号
    for event in events:
        session = event.get("session_id")
        if event.get("type") == "prompt":
            turn[session] = turn.get(session, 0) + 1
            prompt_of[(session, turn[session])] = event
        elif event.get("type") == "write" and turn.get(session):
            turns = touched.setdefault((session, event.get("worktree"), event["path"]), [])
            if turn[session] not in turns:
                turns.append(turn[session])
    rows = []
    for (session, place, path), turns in touched.items():
        if len(turns) < 2:
            continue
        row = {
            "path": path, "session_id": session, "turns": len(turns),
            "prompts": [{"ts": prompt_of[(session, n)]["ts"]}
                        for n in turns[1:]],
        }
        if place:
            row["worktree"] = place
        rows.append(row)
    return sorted(rows, key=lambda r: (-r["turns"], r.get("worktree") or "", r["path"]))


OVERLAP_KINDS = (("background", "裏で起動した実行"), ("missing", "実行後のフックが来なかった実行"),
                 ("run", "同時に動いた実行"),
                 ("unknown", "記録に見当たらない実行（期限で捨てた控え、まだ動いている実行など）"))


def overlap_note(found):
    """重なりで保留した実行の、相手の内訳（#39 の8）。相手の記録が無ければ空。"""
    counted = collections.Counter(found or [])
    shown = ["%s %d 件" % (label, counted[kind]) for kind, label in OVERLAP_KINDS if counted[kind]]
    return "（重なった相手：%s）" % "、".join(shown) if shown else ""


def counted_run_v12(event):
    """版12までの、回数に数えるテスト実行か。文面だけで一致して結果も取り込めなかったもの（実行か言及か分からない）と、
    バックグラウンドで起動しただけのもの（終わったか分からない）は数えない。版12までのレポートの検査（as_version）に使う。"""
    return event.get("type") == "test_run" and not (event.get("results") is None and (
        event.get("matched") == "text" or event.get("background")))


def test_patterns(config):
    """テストの記録設定の match の一覧（runs_test などに渡す）。"""
    return tuple(t["match"] for t in config["tests"] if isinstance(t, dict) and isinstance(t.get("match"), str))


@functools.lru_cache(maxsize=8192)
def runs_test(command, patterns):
    return commands.runs_test(mask(command or ""), patterns)


@functools.lru_cache(maxsize=8192)
def background_test(command, patterns):
    return commands.background_test(mask(command or ""), patterns)


def run_kind(event, patterns):
    """テストの記録設定に当たった実行（test_run）の種類（版13から。#39 の2・7）。

    taken：結果を取り込めた。background：裏で起動した（run_in_background か、末尾の `&`。終わったか分からない）。
    run：テストの実行で、結果は不明。起動先（前置きとランナーを外したもの。commands.runs_test）が設定の match に
    当たるもの。記録の照合が文面だけの一致（matched: text）でも、ここで実行と決め直す。
    mention：文面だけで一致し、起動先は当たらない（テストの名前に触れただけのコマンドか、kiroku が読めない書き方の実行）。
    記録の形は変えないので、更新の前の記録も同じ決まりで分ける。
    """
    if event.get("results") is not None:
        return "taken"
    command = event.get("command")
    if event.get("background") or (event.get("matched") == "text" and background_test(command, patterns)):
        return "background"
    if event.get("matched") != "text" or runs_test(command, patterns):
        return "run"
    return "mention"


def counted_run(event, patterns=()):
    """回数に数えるテスト実行か（版13から）。結果を取り込めたものと、結果は不明でも起動先がテストに当たる実行。"""
    return event.get("type") == "test_run" and run_kind(event, patterns) in ("taken", "run")


def after_writes(events, counted=counted_run_v12):
    """書き込みのあったターンの数と、そのうち最後の書き込みの後に、同じターンでテストを実行したものの数。

    ターンは、同じセッションの発話の記録（prompt）から次の発話の記録まで。発話の記録が無い部分は、
    1つのターンとみなす。確かめる手段（V3）と早く知らせる仕組み（V4）の手がかりにする。
    テストで確かめる必要の無い書き込み（文書など）も含むので、割合の良し悪しは、読む側が決める。
    """
    turns, state = collections.Counter(), {}
    for event in events:
        session, kind = event.get("session_id"), event.get("type")
        if kind == "prompt":
            turns[session] += 1
        elif kind == "write":
            state[(session, turns[session])] = False
        elif counted(event) and (session, turns[session]) in state:
            state[(session, turns[session])] = True
    return {"turns": len(state), "tested": sum(1 for tested in state.values() if tested)}


@functools.lru_cache(maxsize=8192)   # 同じコマンドの文字列は、案ごと・記録ごとに何度も見出しにする
def command_key(command):
    """版10までの失敗の見出し。作業場所の指定、リダイレクト、パイプ以降を除いた実コマンド。解釈できなければ先頭の3語。

    版10までのレポートの検査（as_version）と、その対象の型の追跡に使う。
    """
    return commands.key(mask(command or ""))


@functools.lru_cache(maxsize=8192)
def failure_key(command):
    """版13からの失敗の見出し（commands.failure_key）。前置き、作業場所の指定、代入の値を除き、heredoc や
    改行を含む -c・-e で渡したスクリプトは中身の識別値で分ける（#41）。"""
    return commands.failure_key(mask(command or ""))


@functools.lru_cache(maxsize=8192)
def failure_key_v12(command):
    """版11〜版12の失敗の見出し（commands_v12.failure_key）。そのころのレポートの検査（as_version）と、
    その対象の型の追跡に使う。"""
    return commands_v12.failure_key(mask(command or ""))


def no_match(event):
    """grep の一致なしなど、終了コードが失敗を表さないシェル実行か（版11から、失敗に数えない）。"""
    return event.get("type") == "tool_failure" and _no_match(event.get("command"), event.get("exit_code"))


@functools.lru_cache(maxsize=8192)
def _no_match(command, exit_code):
    return commands.no_match(command, exit_code)


def group_tools(events, keyed, skip=None):
    """シェル実行の失敗・取り消し・タイムアウト・拒否を、種類と見出しでまとめる。"""
    grouped = {}
    for event in events:
        if event.get("type") not in [name for name, _, _ in TOOL_KINDS] or (skip and skip(event)):
            continue
        name = keyed(event.get("command"))
        entry = grouped.setdefault((event["type"], name), {
            "type": event["type"], "command_key": name, "count": 0, "sessions": set(), "exit_codes": set()})
        entry["count"] += 1
        entry["sessions"].add(event.get("session_id"))
        if event.get("exit_code") is not None:
            entry["exit_codes"].add(event["exit_code"])
        entry.update(last_ts=event["ts"], last_session=event.get("session_id"),
                     last_command=event.get("command"),
                     last_output_tail=(event.get("output_tail") or "")[-400:])
    return grouped


def group_unrecorded(calls, keyed):
    """セッションログから拾った、止められた・中断された呼び出しを、種類と見出しでまとめる。"""
    grouped = {}
    for call in calls:
        name = keyed(call["command"])
        entry = grouped.setdefault((call["kind"], name), {
            "kind": call["kind"], "command_key": name, "count": 0, "sessions": set(), "hooks": []})
        entry["count"] += 1
        entry["sessions"].add(call["session_id"])
        entry["hooks"] += [hook for hook in call["hooks"] if hook not in entry["hooks"]]
        if entry.get("last_ts") is None or call["ts"] >= entry["last_ts"]:
            entry.update(last_ts=call["ts"], last_session=call["session_id"], last_command=call["command"])
    return grouped


def temp_roots(root):
    """一時フォルダの場所（実パス）。tempfile.gettempdir() と、そこが探す場所（docs.python.org の tempfile。2026-12 に確認）。

    gettempdir は、環境変数 TMPDIR・TEMP・TMP、Windows では %USERPROFILE%\\AppData\\Local\\Temp、%SYSTEMROOT%\\Temp、
    C:\\TEMP、C:\\TMP、\\TEMP、\\TMP、ほかの OS では /tmp、/var/tmp、/usr/tmp の順に探す。
    リポジトリがその中にある場所は除く（リポジトリの隣のフォルダは、一時のファイルとは限らない）。
    """
    found = [tempfile.gettempdir()] + [os.environ.get(name) for name in ("TMPDIR", "TEMP", "TMP")]
    if os.name == "nt":
        profile, system = os.environ.get("USERPROFILE"), os.environ.get("SYSTEMROOT")
        found += [os.path.join(profile, "AppData", "Local", "Temp") if profile else None,
                  os.path.join(system, "Temp") if system else None, r"C:\TEMP", r"C:\TMP", r"\TEMP", r"\TMP"]
    else:
        found += ["/tmp", "/var/tmp", "/usr/tmp"]
    home = os.path.normcase(os.path.realpath(root))
    places = []
    for place in found:
        if not place:
            continue
        place = os.path.normcase(os.path.realpath(place))
        if place not in places and not (home == place or home.startswith(place.rstrip(os.sep) + os.sep)):
            places.append(place)
    return places


def in_temp(root, path, places):
    """リポジトリの外への書き込みのパス（ルートからの相対）が、一時フォルダの中か。"""
    target = os.path.normcase(os.path.realpath(os.path.join(root, path)))
    return any(target.startswith(place.rstrip(os.sep) + os.sep) for place in places)


def recording_health(events, test_gaps, configured, patterns=(), root=None, places=None):
    """記録の健康診断。記録から、記録が欠けているところを数える（版11から）。

    tests：テストの記録設定に当たる実行のうち、結果を取り込めたものと、結果不明のもの。
      取り込めたものが0件で、結果不明が1件以上あれば blind（この期間のテストの記録は使えない）。
      しきい値は置かない（0件かどうかだけで決める）。
      版13から、結果不明を、テストの実行（runs）、裏で起動したもの（background）、文面だけで一致したもの（mentions）
      に分け（run_kind）、テストの実行の多い理由（run_reasons）を数える（#39 の1・7）。
    outside：リポジトリの外（ワークツリーなど）への書き込み。kiroku は中身を記録しない。
      同じファイルへの書き込みは1つに数える。ワークツリーかどうかは、記録したときに決めた値を使う。
      版13から、一時フォルダの中への書き込み（temp_files）は、欠けに数えない（#39 の6）。一時フォルダの場所は
      環境変数（TMPDIR など）で変わるので、レポートの検査は、骨組みを作った時点の場所（places。state の
      report_temp）で数える。places が None なら、今の環境の場所（temp_roots）。
    kits：記録した kiroku の版（記録の行の kit。版13から。#39 の5）。版の印の無い行は、印を入れる前の版が書いたもの。
    同じ記録と同じ一時フォルダの場所からは、いつも同じ結果になる（骨組みの行の照合に使うため）。
    """
    found = recording_health_v12(events, test_gaps, configured)
    kinds = [(run_kind(e, patterns), e) for e in events if e.get("type") == "test_run" and e.get("results") is None]
    reasons = collections.Counter(str(e.get("note") or "unknown") for kind, e in kinds if kind == "run")
    found["tests"].update(
        runs=sum(1 for kind, _ in kinds if kind == "run"),
        background=sum(1 for kind, _ in kinds if kind == "background"),
        mentions=sum(1 for kind, _ in kinds if kind == "mention"),
        run_reasons=[[reason, count] for reason, count in sorted(reasons.items(), key=lambda i: (-i[1], i[0]))])
    if places is None:
        places = temp_roots(root) if root else []
    written, temp = {}, set()
    for event in events:
        if event.get("type") == "write_outside" and isinstance(event.get("path"), str):
            if in_temp(root, event["path"], places):
                temp.add(event["path"])
                continue
            written.setdefault(event["path"], {"sessions": set(), "worktree": None})
            written[event["path"]]["sessions"].add(event.get("session_id"))
            written[event["path"]]["worktree"] = written[event["path"]]["worktree"] or event.get("worktree")
    trees = {row["worktree"] for row in written.values() if row["worktree"]}
    found["outside"] = {"files": len(written),
                        "sessions": len(set().union(*(row["sessions"] for row in written.values()))) if written else 0,
                        "worktree_files": sum(1 for row in written.values() if row["worktree"]),
                        "worktrees": len(trees), "temp_files": len(temp)}
    first = collections.OrderedDict()
    for event in sorted(events, key=lambda e: e["_time"]):
        first.setdefault(event.get("kit") or None, event["ts"])
    newest = list(first)[-1] if first else None
    found["kits"] = {"versions": len(first), "unmarked": sum(1 for e in events if not e.get("kit")),
                     "newest": newest, "since": first[newest] if first else None}
    return found


def recording_health_v12(events, test_gaps, configured):
    """版11〜版12の記録の健康診断。版12までのレポートの検査（as_version）に使う。

    tests：テストの記録設定に当たる実行のうち、結果を取り込めたものと、結果不明のもの。
      取り込めたものが0件で、結果不明が1件以上あれば blind（この期間のテストの記録は使えない）。
      しきい値は置かない（0件かどうかだけで決める）。
    outside：リポジトリの外（ワークツリーなど）への書き込み。kiroku は中身を記録しない。
      同じファイルへの書き込みは1つに数える。ワークツリーかどうかは、記録したときに決めた値を使う。
    同じ記録からは、いつも同じ結果になる（骨組みの行の照合に使うため）。
    """
    taken = sum(1 for e in events if e.get("type") == "test_run" and e.get("results") is not None)
    # ワークツリーで動いたテストと、ワークツリーの中の書き込み（記録したもの）。ワークツリーでの作業を
    # 記録できているかを、ふだんの振り返りで確かめるために出す（worktree-design.md の7節）。
    taken_in_trees = sum(1 for e in events if e.get("type") == "test_run" and e.get("results") is not None
                         and e.get("worktree"))
    tree_writes = {(e["worktree"], e.get("path")) for e in events if e.get("type") == "write" and e.get("worktree")}
    reasons = collections.Counter(str(g["reason"]) for g in test_gaps)
    written = {}
    for event in events:
        if event.get("type") == "write_outside" and isinstance(event.get("path"), str):
            written.setdefault(event["path"], {"sessions": set(), "worktree": None})
            written[event["path"]]["sessions"].add(event.get("session_id"))
            written[event["path"]]["worktree"] = written[event["path"]]["worktree"] or event.get("worktree")
    trees = {row["worktree"] for row in written.values() if row["worktree"]}
    return {
        "tests": {"configured": configured, "taken": taken, "unknown": len(test_gaps),
                  "taken_in_worktrees": taken_in_trees,
                  "reasons": [[reason, count] for reason, count in
                              sorted(reasons.items(), key=lambda item: (-item[1], item[0]))],
                  "blind": bool(configured and test_gaps and not taken)},
        "worktrees": {"files": len(tree_writes), "worktrees": len({place for place, _ in tree_writes})},
        "outside": {"files": len(written),
                    "sessions": len(set().union(*(row["sessions"] for row in written.values()))) if written else 0,
                    "worktree_files": sum(1 for row in written.values() if row["worktree"]),
                    "worktrees": len(trees)},
    }


def period_key(moment, by):
    local = moment.astimezone()
    if by == "day":
        return local.strftime("%Y-%m-%d")
    if by == "week":
        monday = local.date() - datetime.timedelta(days=local.weekday())
        return "%s の週" % monday.isoformat()
    return "全期間"


def clamp(root, since):
    """reset.py で記録をやり直したなら、その時刻より前は数えない（Kiro のセッションログは残るため）。"""
    start = recording_start(os.path.join(root, ".kiro", "kiroku", "data"))
    return start if start and (since is None or since < start) else since


def aggregate(root, since=None, until=None, by="week", with_prompts=False,
              prompt_offset=0, prompt_limit=20, before_report=None, temp_places=None):
    repo = Repo(root)
    data_dir = os.path.join(root, ".kiro", "kiroku", "data")
    since = clamp(root, since)
    events = load_events(os.path.join(data_dir, "events.jsonl"))
    # 振り返りを始めた後の記録は、振り返りの会話そのものなので、開発の記録から除く。
    retro = prompts.retro_starts(root, sorted({e["session_id"] for e in events if e.get("session_id")}))
    recorded_total = len(events)
    events = [e for e in events if not (e.get("session_id") in retro and e["_time"] >= retro[e["session_id"]])]
    retro_excluded = recorded_total - len(events)
    runs = [e for e in events if e.get("type") == "test_run"]
    place_repo = repos_for(repo, root)   # ワークツリーでの出来事は、そのワークツリーの HEAD の動きと中身で調べる
    failures = classify_failures(repo, runs, place_repo)  # 基準が要るので、分類は全期間で行う

    def inside(item):
        return (since is None or item["_time"] >= since) and (until is None or item["_time"] < until)

    all_events, all_failures = events, failures
    findings, note_problems = notes.verify(root)
    # 承認画面に人が答えた呼び出し（全期間）。許可の候補と、採用した案の追跡に使う。
    approval_sessions = sorted({e["session_id"] for e in all_events if e.get("session_id")}
                               | set(prompts.discover(root, prompts.sessions_dir(root))))
    approval_answers, approval_logs, approval_hashes, approval_pairing = approvals.collect(
        root, approval_sessions, load_config(root))

    versions = {}

    def report_version(report):
        if report not in versions:
            versions[report] = ledger.report_version(root, report)
        return versions[report]

    def occurrences(target, report=None):
        """台帳の「対象の型」から、発生時刻の一覧を返す。数えられない型は None。

        report は、その案が書かれたレポート名。失敗の見出しの形式を見分けるのに使う。
        """
        kind, _, name = (target or "").partition(":")
        if kind == "topic":
            return [f["_time"] for f in findings
                    if f["status"] == "verified" and f["topic"] == name and f["_time"]]
        if kind in ("tool", "denied", "cancelled", "timeout"):
            wanted = {short: name for name, short, _ in TOOL_KINDS}[kind]
            matching = [e for e in all_events if e.get("type") == wanted]
            version = report_version(report)
            if version >= 11:
                # 版11からの見出し。失敗でない終了（grep の一致なしなど）は数えない。版13で見出しの作り方を変えた
                # （#41）ので、版12までのレポートの対象の型は、そのころの見出しで数える。引き継いだ案（利用者が
                # 引き継ぐと答えた案）は、元のレポートの見出しのままなので、新しい見出しに当たらなければ、
                # 以前の見出しで探す。
                for keyed in ((failure_key, failure_key_v12) if version >= 13 else (failure_key_v12,)):
                    styled = [e for e in matching if keyed(e.get("command")) == name]
                    if styled:
                        return [e["_time"] for e in styled if not no_match(e)]
                # 版10までの見出しのまま引き継いだ案。そのころの数え方で数える。
                return [e["_time"] for e in matching if command_key(e.get("command")) == name]
            exact = [e['_time'] for e in matching if command_key(e.get('command')) == name]
            if ledger.current_keys(root, report):
                return exact
            # 旧版のレポートの対象は「先頭3語が同じ失敗すべて」を指す。その失敗がすべて
            # 今の同じ見出しに入るときだけ引き継ぐ。完全に一致する実行があっても、
            # ほかの見出しに分かれる実行が含まれるなら、対象が狭まるので数えない。
            legacy = {command_key(e.get('command')) for e in matching
                      if ' '.join((e.get('command') or '').split()[:3])[:60] == name}
            if len(legacy) > 1:
                return None
            if legacy and legacy != {name}:
                return [e['_time'] for e in matching if command_key(e.get('command')) in legacy]
            return exact
        if kind == "test":
            return [f["_time"] for f in all_failures if f["class"] == REGRESSION and f["test_id"] == name]
        if kind == "approval":
            # 版13で、承認の区分と見出しの作り方を変えた（#40）。版12までのレポートの対象の型は、そのころの見出しで数える。
            return approvals.occurrences(approval_answers, target, legacy=report_version(report) < 13)
        return None

    read_after = {}

    def exposure(target, start):
        """境目の後に、その型が起こりうる作業をどれだけ観測できたか。発生しなかったことと、
        作業が無かったことを分けるために使う。数えられない型は None。"""
        kind, _, name = (target or "").partition(":")
        if kind == "test":
            # そのテストを含む、結果を取り込めたテスト実行。成功も数える。
            count = sum(1 for e in all_events if e.get("type") == "test_run" and e["_time"] >= start
                        and name in all_ids(e))
            return {"unit": "そのテストを含むテスト実行", "count": count, "note": None}
        if kind in ("tool", "denied", "cancelled", "timeout"):
            # 成功したコマンドは記録しないので、実行の総数は分からない。記録のあるセッションを数える。
            count = len({e.get("session_id") for e in all_events if e["_time"] >= start})
            return {"unit": "フックの記録があるセッション", "count": count, "note": "実行総数は不明"}
        if kind == "topic":
            # 発話があり、ノートで読み終えたセッション。読んでいないセッションでは、起きたかが分からない。
            key = start.isoformat()
            if key not in read_after:
                read_after[key] = sum(1 for s in prompts.sessions(root, all_events, start, None)
                                      if s["prompts"] and s["note"] == "fresh")
            return {"unit": "発話を読み終えたセッション", "count": read_after[key], "note": None}
        if kind == "approval":
            # 承認画面が出うるのは、発話があり、ログを読めるセッション。
            count = sum(1 for s in prompts.sessions(root, all_events, start, None)
                        if s["prompts"] and s["log"] in ("ok", "partial_log"))
            return {"unit": "ログを読めたセッション（発話あり）", "count": count, "note": None}
        return None

    starts = [e["_time"] for e in all_events[:1]] + [f["_time"] for f in findings if f["_time"]] \
        + ([min(a["ts"] for a in approval_answers)] if approval_answers else [])   # 承認はログから読む

    def renamed(target, report):
        """版12までの見出しで書かれた対象の型が、今の見出しでは何になるか（表示だけに使う）。"""
        kind, _, name = (target or "").partition(":")
        version = report_version(report)
        if kind not in ("tool", "denied", "cancelled", "timeout") or version >= 13:
            return []
        wanted = {short: name for name, short, _ in TOOL_KINDS}[kind]
        old = failure_key_v12 if version >= 11 else command_key
        now = sorted({failure_key(e.get("command")) for e in all_events
                      if e.get("type") == wanted and old(e.get("command")) == name and not no_match(e)})
        return [] if now == [name] else ["%s:%s" % (kind, key) for key in now]

    adopted, rejected = ledger.tracking(root, occurrences, min(starts) if starts else None,
                                        datetime.datetime.now(datetime.timezone.utc), exposure)
    for row in adopted + rejected:
        row["now"] = renamed(row.get("target"), str(row.get("id") or "").partition("#")[0])
    pending = []
    for proposal in ledger.pending(root, before_report):
        times = occurrences(proposal["target"], proposal["report"]) if proposal["target"] else None
        recent = None if times is None else sum(
            1 for t in times if (since is None or t >= since) and (until is None or t < until))
        pending.append(dict(proposal, recent=recent, now=renamed(proposal["target"], proposal["report"])))

    events = [e for e in events if inside(e)]
    failures = [f for f in failures if inside(f)]

    periods = collections.OrderedDict()
    patterns = test_patterns(load_config(root))
    runs_v12 = collections.Counter()
    columns = ("sessions", "test_runs", RED, REGRESSION, MERGE, OTHER, "tool_failures", "cancelled",
               "timeouts", "denied", "writes", "prompts", "no_match")
    last_writes, turns = {}, collections.Counter()

    def bucket(moment):
        return periods.setdefault(period_key(moment, by), {c: 0 for c in columns} | {"_s": set()})

    for event in events:
        row = bucket(event["_time"])
        row["_s"].add(event.get("session_id"))
        kind = event.get("type")
        if kind == "test_run":
            if counted_run(event, patterns):
                row["test_runs"] += 1
            if counted_run_v12(event):
                runs_v12[period_key(event["_time"], by)] += 1   # 版12までのレポートの検査に使う（as_version）
        elif kind == "prompt":
            row["prompts"] += 1
            turns[event.get("session_id")] += 1
        elif kind == "tool_failure":
            if no_match(event):
                row["no_match"] += 1   # grep の一致なしなど。失敗には数えない（版11から）
            else:
                row["tool_failures"] += 1
        elif kind == "tool_cancelled":
            row["cancelled"] += 1
        elif kind == "tool_timeout":
            row["timeouts"] += 1
        elif kind == "tool_denied":
            row["denied"] += 1
        elif kind == "write":
            # 1回の書き込みは PostFileSave と PostToolUse の両方で記録されるので、まとめて数える。
            session = event.get("session_id")
            key = (session, event.get("worktree"), event.get("path"))
            version = (event.get("hash"), turns[session], period_key(event["_time"], by))
            if key not in last_writes or last_writes[key] != version:
                last_writes[key] = version
                row["writes"] += 1
    for failure in failures:
        bucket(failure["_time"])[failure["class"]] += 1
    for row in periods.values():
        row["sessions"] = len(row.pop("_s"))

    grouped_tests = {}
    for failure in failures:
        entry = grouped_tests.setdefault((failure["class"], failure["test_id"]), {
            "class": failure["class"], "test_id": failure["test_id"], "count": 0,
            "sessions": set(), "basis": failure["basis"]})
        entry["count"] += 1
        entry["sessions"].add(failure["session_id"])
        entry.update(last_ts=failure["ts"], last_session=failure["session_id"],
                     command=failure["command"])

    # 版11からの見出しで、失敗でない終了（grep の一致なしなど）を除いてまとめる。
    # 版10までのレポートの検査には、そのころの見出しで、除かずにまとめたもの（_v10）を使う（as_version）。
    grouped_tools = group_tools(events, failure_key, skip=no_match)
    grouped_tools_v12 = group_tools(events, failure_key_v12, skip=no_match)   # 版11〜版12のレポートの検査に使う
    grouped_tools_v10 = group_tools(events, command_key)

    def finish(entries):
        rows = []
        for entry in entries:
            entry["sessions"] = len(entry["sessions"])
            if "exit_codes" in entry:
                entry["exit_codes"] = sorted(entry["exit_codes"])
            rows.append(entry)
        return sorted(rows, key=lambda r: (-r["count"], r.get("test_id") or r.get("command_key")))

    session_rows = prompts.sessions(root, events, since, until)
    # 発話が期間の外でも、呼び出しが期間内なら拾う。対象は、このリポジトリのセッションすべて。
    known = [s["session_id"] for s in session_rows]
    known += [s for s in {e.get("session_id") for e in all_events if e.get("session_id")} if s not in known]
    known += [s for s in prompts.discover(root, prompts.sessions_dir(root)) if s not in known]
    calls, undetermined = prompts.unrecorded_calls(root, known, since, until)
    writes = [e for e in events if e.get("type") == "write"]
    candidates, excluded = fix_candidates(repo, writes, prompts.shell_calls(
        root, known, min(e["_time"] for e in writes)) if writes else [], place_repo)
    grouped_unrecorded = group_unrecorded(calls, failure_key)
    grouped_unrecorded_v12 = group_unrecorded(calls, failure_key_v12)   # 版11〜版12のレポートの骨組みの行に使う
    grouped_unrecorded_v10 = group_unrecorded(calls, command_key)   # 版10までのレポートの骨組みの行に使う
    first = all_events[0]["_time"] if all_events else None
    log_only = [s for s in session_rows if not s["recorded"]]
    before = sum(1 for s in log_only if first and s["last_activity"]
                 and parse_time(s["last_activity"]) < first)
    record_errors = record_error_lines(data_dir)
    coverage = {"sessions": len(session_rows), "recorded": len(session_rows) - len(log_only),
                "log_only": len(log_only), "first_event": first.isoformat() if first else None,
                "before_first": before, "after_first": len(log_only) - before if first else None,
                "record_errors": record_errors, "retro_sessions": len(retro),
                "retro_excluded": retro_excluded}
    diagnostics = diagnose.diagnose(root, load_config(root), prompts.hook_triggers(root))
    if diagnostics["sensors"]["test_configs"]:
        # 版13から、前置きやランナーを外した起動先がテストに当たる実行も数える（#39 の2）。
        diagnostics["sensors"]["after_writes"] = after_writes(events, lambda e: counted_run(e, patterns))
        diagnostics["sensors"]["after_writes_v12"] = after_writes(events)   # 版12までのレポートの検査に使う
        # 版14から、テストの記録からの診断（D7〜D9）。前の実行やコミットの前の実行が期間の外にあっても使うので、
        # 全期間の記録で求めてから、期間内のものに絞る。
        reports = report_patterns(load_config(root))
        threshold = positive_setting(load_config(root), "stuck_fix_attempts")
        diagnostics["unstable"] = group_unstable(
            [f for f in unstable_tests(repo, runs, reports, place_repo) if inside(f)])
        diagnostics["stuck"] = group_stuck([s for s in stuck_fixes(all_events, threshold) if inside(s)])
        diagnostics["stuck_min"] = threshold
        places = [None] + sorted({e["worktree"] for e in all_events if isinstance(e.get("worktree"), str)})
        diagnostics["commits"] = commit_checks(place_repo, runs, places, reports, since, until,
                                               all_events[0]["_time"] if all_events else None, patterns)
    # 重なった実行の相手（overlap_with。始まった時刻）が、どんな実行だったか。記録の全体から引く（#39 の8）。
    began = {}
    for e in all_events:
        if e.get("type") == "recording_gap" and e.get("reason") == "test_end_missing" and e.get("started_at"):
            began.setdefault(e["started_at"], "missing")
        elif e.get("type") == "test_run" and e.get("started_at"):
            began[e["started_at"]] = "background" if run_kind(e, patterns) == "background" else "run"
    test_gaps = [{"session_id": e.get("session_id"), "ts": e["ts"],
                  "command": e.get("command"), "reason": e.get("note") or 'unknown',
                  "matched": e.get("matched") or 'invocation',
                  "background": bool(e.get("background")), "kind": run_kind(e, patterns),
                  "overlap": [began.get(moment, "unknown") for moment in e.get("overlap_with") or []
                              if isinstance(moment, str)]}
                 for e in events if e.get("type") == "test_run" and e.get("results") is None]
    result = {
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "event_count": len(events),
        "periods": periods,
        "test_failures": finish(grouped_tests.values()),
        "tool_failures": finish(grouped_tools.values()),
        "tool_failures_v12": finish(grouped_tools_v12.values()),   # 版11〜版12のレポートの検査だけに使う（as_version）
        "tool_failures_v10": finish(grouped_tools_v10.values()),   # 版10までのレポートの検査だけに使う（as_version）
        "no_match_exits": sum(row["no_match"] for row in periods.values()),
        "health": recording_health(events, test_gaps, len(load_config(root)["tests"]), patterns, root, temp_places),
        # 版11〜版12の健康診断と、テストの実行の数。版12までのレポートの検査だけに使う（as_version）。
        "health_v12": recording_health_v12(events, test_gaps, len(load_config(root)["tests"])),
        "test_runs_v12": dict(runs_v12),
        "coverage": coverage,
        "recording_gaps": [{"session_id": e.get("session_id"), "ts": e.get("started_at") or e["ts"],
                            "reason": e.get("reason"), "tool": e.get("tool"),
                            "count": e["count"] if isinstance(e.get("count"), int) and e["count"] > 0 else 1}
                           for e in events if e.get("type") == "recording_gap"]
        + [{"session_id": u["session_id"], "ts": u["ts"], "reason": "unreadable_tool_call",
            "tool": u["tool"], "count": 1} for u in undetermined],
        "test_result_gaps": test_gaps,
        "test_configuration": [{k: mask(t.get(k)) for k in ('match', 'report', 'format')}
                               for t in load_config(root)['tests']],
        "execution_context": prompts.execution_context(root),
        "rework_candidates": rework_candidates(events),
        "prompt_page": prompts.page(root, events, since, until, prompt_offset, prompt_limit,
                                    session_ids=[s["session_id"] for s in session_rows])
        if with_prompts else None,
        "harness": harness.inventory(root),
        "steering": dict(harness.steering_weight(root),
                         guide=positive_setting(load_config(root), "steering_always_chars")),
        # kiroku 以外の skill、エージェント、hook の説明文。文章を足す前に、既存の仕組みを使えないかを見る。
        "mechanisms": harness.mechanisms(root),
        "diagnostics": diagnostics,
        "recording_start": (lambda m: m.isoformat() if m else None)(recording_start(data_dir)),
        "approvals": approvals.summarize(approval_answers, approval_logs, approval_hashes, since, until,
                                         approval_pairing,
                                         positive_setting(load_config(root), "approval_min_sessions")),
        # 版12までの区分と見出しでまとめたもの。版12までのレポートの検査だけに使う（as_version）。
        "approvals_v12": approvals.summarize(approvals.as_v12(approval_answers), approval_logs, approval_hashes,
                                             since, until, approval_pairing,
                                             positive_setting(load_config(root), "approval_min_sessions"), v12=True),
        "topics": notes.topics(findings, since, until),
        # 版5までの判定（手作業の確認を数えない）。以前の版のレポートの検査だけに使う（as_version）。
        "topics_v5": notes.topics([f for f in findings if f["kind"] != notes.MANUAL_CHECK], since, until),
        "note_problems": note_problems,
        "adopted": adopted,
        "ambiguous_decisions": ledger.ambiguous_decisions(root),
        "pending": pending,
        "rejected": rejected,
        "sessions": session_rows,
        "unrecorded_calls": finish(grouped_unrecorded.values()),
        "unrecorded_calls_v12": finish(grouped_unrecorded_v12.values()),   # 版11〜版12のレポートの検査だけに使う
        "unrecorded_calls_v10": finish(grouped_unrecorded_v10.values()),   # 版10までのレポートの検査だけに使う
        "reading_plan": reading_plan(session_rows, load_config(root)["retro_read_chars"]),
        "fix_candidates": candidates,
        "fix_excluded": excluded,
    }
    result['report_facts'] = reportcheck.facts(result)
    result['burden'] = diagnose.burden(result)
    # ベストプラクティス集との照らし合わせ。毎回すべての項目を決める（検証値には入れない。骨組みは控えから作る）。
    result['practices'] = practices.evaluate(root, result, load_config(root))
    result['one_step_max'] = count_setting(load_config(root), 'one_step_max')
    result['question_max'] = count_setting(load_config(root), 'question_max')
    # 以前のレポートで利用者に確かめたこと。同じことを聞き直さないために出す（検証値には入れない）。
    # 答えの無かった質問は分けて出し、今回も当てはまるなら聞き直す（#41。設定の question_reask_max まで）。
    result['answers'] = answers.previous(root, before_report)
    result['question_reask_max'] = count_setting(load_config(root), 'question_reask_max')
    result['unanswered'] = answers.unanswered(result['answers'], result['question_reask_max'])
    return result


def capped(rows, cap, section):
    """一覧を上位 cap 件に絞る。省いた件数の注記を添えて返す。"""
    if cap is None or len(rows) <= cap:
        return rows, []
    return rows[:cap], ["- ほか %d 件。全件は `--section %s` で出します。" % (len(rows) - cap, section)]


def render(data, show_prompts=False, section=None, cap=None):
    """集約をテキストにする。section を指定すると、その節だけを全件出す。"""
    if section == 'facts':
        return '# レポート用の検証値\n\n```kiroku-facts\n' + json.dumps(
            data['report_facts'], ensure_ascii=False, indent=2) + '\n```\n'
    def want(name):
        return section in (None, name)

    lines = ["# kiroku 集約", ""]
    lines.append("- 期間：%s 〜 %s" % (data["since"] or "最初", data["until"] or "現在"))
    if data.get("held") == "start":
        lines.append("- 期間の終わりを、この時刻に決めました。この振り返りのほかの集約と骨組みも、この時刻で切ります"
                     "（その後の発話は、次の振り返りで読みます）。")
    elif data.get("held"):
        lines.append("- 期間の終わりは、この振り返りの最初の集約の時刻です。その後の発話は、次の振り返りで読みます。")
    if data.get("recording_start"):
        lines.append("- 記録の始まり：%s（reset.py でやり直した。これより前の記録と会話は数えない）"
                     % data["recording_start"])
    lines.append("- イベント数：%d" % data["event_count"])
    context = data['execution_context']
    lines.append('- 実行エージェント：%s（%s）' % (context['agent'] or '未確認', context['status']))
    lines.append('- レポートの検証値は `--section facts`、保存後の照合は `--check-report <パス>` で確認します。')
    lines.append("- レポートの保存先：.kiro/kiroku/data/reports/%s.md"
                 % datetime.datetime.now().strftime("%Y-%m-%d-%H%M"))
    if "question_max" in data:
        asked = data["question_max"]
        lines.append("- 利用者に聞く質問の上限：%s（設定の question_max。0 なら聞かない）" % (
            "なし。答えで変わる案が大きい順に並べる" if asked is None else "%d 問" % asked))
    if section is None and cap is not None:
        lines.append("- 各一覧は上位だけを出しています。節ごとの全件は `--section <%s>` で出します。"
                     % "|".join(SECTIONS))
    if want("summary") and data.get("health"):   # 版10までの形にそろえた集約（as_version）には無い
        lines += ["", diagnose.HEALTH_HEADING, "", diagnose.HEALTH_INTRO, ""] + diagnose.health_lines(data["health"])
    if want("plan"):
        lines += render_plan(data["reading_plan"])
    if want("review"):
        lines += render_review(data, cap)
    if want("summary"):
        lines += render_summary(data, cap)
    recorded = bool(data["event_count"])
    if want("tests") and recorded:
        lines += render_tests(data, cap)
    if want("tools"):
        if recorded:
            lines += render_tools(data, cap)
        # フックの記録が1件も無いセッションでも、止められた呼び出しはログから出す。
        if recorded or data["unrecorded_calls"]:
            lines += render_unrecorded(data, cap)
    if want("files") and recorded:
        lines += render_files(data, cap)
    if want("harness"):
        lines += render_harness(data, cap)
    if want("practices"):
        lines += render_practices(data["practices"])
    if want("approvals") and data.get("approvals"):   # 版7までの形にそろえた集約（as_version）には無い
        lines += render_approvals(data["approvals"], cap)
    if want("sessions"):
        lines += render_sessions(data["sessions"], None if cap is None else cap * 3)
    page = data.get("prompt_page")
    if page is not None:
        lines += ["", "## ユーザー発話（ログから取得・本文の保存なし）", ""]
        for entry in page["coverage"]:
            lines.append("- session `%s`: %s、対象発話 %d 件" % (
                entry["session_id"], entry["status"], entry["prompts"]))
            if entry["status"] != "ok":
                lines.append("  - 会話に基づく判断を保留：%s" % ", ".join(entry["issues"]))
        lines.append("- 分割数 %d、今回の開始位置 %d" % (page["total_chunks"], page["offset"]))
        for chunk in page["chunks"]:
            lines += ["", "### session `%s` index=%d [%s] 部分 %d/%d" % (
                chunk["session_id"], chunk["index"], chunk["ts"], chunk["part"], chunk["parts"]),
                "", chunk["text"]]
        if page["next_offset"] is not None:
            lines += ["", "続きあり：同じ期間で --prompts --prompt-offset %d を指定してください。"
                      % page["next_offset"]]
        else:
            lines += ["", "ユーザー発話の最終ページです。"]
    return "\n".join(lines) + "\n"


def render_summary(data, cap):
    lines = []
    if not data["event_count"]:
        lines += ["", "この期間の記録はありません。"]
    else:
        lines += ["", "## 期間ごとの要約", "",
                  "| 期間 | セッション | 発話 | テスト実行 | Red 候補 | 回帰候補 | マージ中 | その他 | ツール失敗 "
                  "| 取り消し | タイムアウト | 拒否 | 書き込み |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for name, row in data["periods"].items():
            lines.append("| %s | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d |" % (
                name, row["sessions"], row["prompts"], row["test_runs"], row[RED], row[REGRESSION],
                row[MERGE], row[OTHER], row["tool_failures"], row["cancelled"], row["timeouts"],
                row["denied"], row["writes"]))

    cover = data["coverage"]
    lines += ["", "## 記録の範囲", ""]
    lines.append("- セッション %d 件のうち、記録（フックによるイベント）があるもの %d 件、ログのみ %d 件。" % (
        cover["sessions"], cover["recorded"], cover["log_only"]))
    if cover["log_only"]:
        lines.append("  - テスト失敗、ツール失敗、書き込みの数は、記録がある %d 件だけが対象です。"
                     "ログのみのセッションで何も起きなかったという意味ではありません。" % cover["recorded"])
        if cover["first_event"]:
            lines.append("  - 現在残っている最古の記録は %s。ログのみのうち、それより前のもの %d 件（記録が無い原因は未確認）、"
                         "後のもの %d 件（フックが動かなかった可能性。原因は未確認）。" % (
                             cover["first_event"], cover["before_first"], cover["after_first"]))
        else:
            lines.append("  - 記録が1件もありません。フックが読み込まれているかを確かめてください。")
    if cover["record_errors"]:
        lines.append("- 記録処理のエラー（data/record-errors.log）：%d 行" % cover["record_errors"])
    if cover["retro_sessions"]:
        lines.append("- 振り返りを始めた後の発話と記録は除いています（%d セッション、イベント %d 件）。" % (
            cover["retro_sessions"], cover["retro_excluded"]))

    if not any(p['test_runs'] for p in data['periods'].values()):
        lines.append('- テスト実行の記録が0件です。テストが成功した証拠ではありません。実行コマンド・検出設定・JUnit 出力を照合してください。')
    if data['test_result_gaps']:
        lines += ['', '## テスト結果の記録不足（%d 件）' % len(data['test_result_gaps']), '']
        rows, more = capped(data['test_result_gaps'], cap, 'summary')
        for row in rows:
            kind = row.get('kind') or ('background' if row['background'] else
                                       'mention' if row['matched'] == 'text' else 'run')
            lines.append('- %s session `%s`: %s%s%s。コマンド `%s`' % (
                row['ts'], row['session_id'], row['reason'],
                '（バックグラウンドで起動。終わる前に記録されたので、成否は未確認）' if kind == 'background'
                else '（文面で一致。テストの実行か、名前への言及かは未確認）' if kind == 'mention'
                else '（前置きやランナーを外した起動先がテストに当たるので、テストの実行に数える）'
                if row['matched'] == 'text' else '',
                overlap_note(row.get('overlap')), shorten(row['command'], 200)))
        lines += more

    if data["recording_gaps"]:
        lines += ["", "## 記録の不足（成功・失敗を判定できない実行：%d 件）"
                  % sum(g["count"] for g in data["recording_gaps"]), ""]
        rows, more = capped(data["recording_gaps"], cap, "summary")
        for gap in rows:
            lines.append("- %s session `%s` tool `%s`: %s%s%s" % (
                gap["ts"], gap["session_id"], gap["tool"], gap["reason"],
                "（%s）" % GAP_REASONS[gap["reason"]] if gap["reason"] in GAP_REASONS else "",
                "、%d 回" % gap["count"] if gap["count"] > 1 else ""))
        lines += more
    return lines


def render_tests(data, cap):
    lines = []
    for kind in (REGRESSION, MERGE, OTHER, RED):
        found = [r for r in data["test_failures"] if r["class"] == kind]
        if kind == MERGE and not found:
            continue
        lines += ["", "## テスト失敗：%s（%d 種類）" % (LABELS[kind], len(found)), ""]
        if kind == MERGE:
            lines += ["取り込んだ変更の影響を含みます。回帰候補には数えません。", ""]
        if not found:
            lines.append("なし")
        rows, more = capped(found, cap, "tests")
        for row in rows:
            lines.append("- `%s`：%d 回、%d セッション。%s。最後は %s（session `%s`）" % (
                row["test_id"], row["count"], row["sessions"], row["basis"],
                row["last_ts"], row["last_session"]))
            if kind == REGRESSION:
                lines.append("  - 対象の型：`test:%s`" % row["test_id"])
        lines += more
    return lines


def render_tools(data, cap):
    lines = []
    tail_lines = 8 if cap is None else 4
    for kind, short, title in TOOL_KINDS:
        found = [r for r in data["tool_failures"] if r["type"] == kind]
        lines += ["", "## %s（%d 種類）" % (title, len(found)), ""]
        if kind == "tool_failure" and data.get("no_match_exits"):
            lines += ["grep の一致なしなど、終了コードが失敗を表さない実行 %d 回は、失敗に数えていません。"
                      % data["no_match_exits"], ""]
        if not found:
            lines.append("なし")
        rows, more = capped(found, cap, "tools")
        for row in rows:
            codes = "、終了コード %s" % ",".join(map(str, row["exit_codes"])) if row["exit_codes"] else ""
            lines.append("- `%s`：%d 回、%d セッション%s。最後は %s（session `%s`）" % (
                row["command_key"], row["count"], row["sessions"], codes,
                row["last_ts"], row["last_session"]))
            lines.append("  - 対象の型：`%s:%s`" % (short, row["command_key"]))
            lines.append("  - コマンド：`%s`" % shorten(row["last_command"], 300))
            if row["last_output_tail"]:
                lines.append("  - 出力の末尾：")
                lines += ["    > " + text[:200] for text in row["last_output_tail"].splitlines()[-tail_lines:]]
        lines += more
    return lines


def render_unrecorded(data, cap):
    lines = []
    for kind, title, note in UNRECORDED_KINDS:
        found = [r for r in data["unrecorded_calls"] if r["kind"] == kind]
        lines += ["", "## %s（%d 種類）" % (title, len(found)), "", note, ""]
        if not found:
            lines.append("なし")
        rows, more = capped(found, cap, "tools")
        for row in rows:
            lines.append("- `%s`：%d 回、%d セッション。最後は %s（session `%s`）" % (
                row["command_key"], row["count"], row["sessions"], row["last_ts"], row["last_session"]))
            lines.append("  - コマンド：`%s`" % shorten(row["last_command"], 300))
            if kind == "blocked":
                lines.append("  - 同じターンでそれまでに動いた実行前のフック（候補。止めたフックとは限らない）：%s" % (
                    "、".join("`%s`" % name for name in row["hooks"]) or "記録なし"))
        lines += more
    return lines


def shown_path(row):
    """書き込みのパス。ワークツリーの中のものは、主のフォルダからのパス（`../wt/src/app.py`）で出す。"""
    return "%s/%s" % (row["worktree"], row["path"]) if row.get("worktree") else row["path"]


def render_files(data, cap):
    rework = data["rework_candidates"]
    lines = ["", "## 書き直し候補（%d 件）" % len(rework), "",
             "同じセッションの中で、複数の発話にまたがって書き直されたファイルです。"
             "発話の時刻からセッションログを確認してください。", ""]
    if not rework:
        lines.append("なし")
    rows, more = capped(rework, cap, "files")
    for row in rows:
        lines.append("- `%s`：%d 回の発話で書き込み（session `%s`）" % (
            shown_path(row), row["turns"], row["session_id"]))
        for prompt in row["prompts"][:3 if cap is not None else 5]:
            lines.append("  - 発話の時刻：%s" % prompt["ts"])
    lines += more

    lines += ["", "## 手直し候補（%d 件）" % len(data["fix_candidates"]), "",
              "エージェントが書き込みツールで最後に書いた後に、内容が変わったファイルです。人の手直しのほか、"
              "エージェントがシェルで書き換えた場合（ヒアドキュメント、sed、整形コマンド）も入ります。"
              "誰が変えたかは証明しません。案にするときは、抜粋で確かめます。", ""]
    if not data["fix_candidates"]:
        lines.append("なし")
    rows, more = capped(data["fix_candidates"], cap, "files")
    for row in rows:
        hint = "。その後のシェル実行に、このファイルの名前が出る：%s（エージェントのシェルでの変更の可能性）" % (
            "、".join("`%s`" % key for key in row["shell_after"])) if row.get("shell_after") else ""
        lines.append("- `%s`：%s。エージェントの最後の書き込みは %s（session `%s`）%s" % (
            shown_path(row), row["status"], row["written_at"], row["session_id"], hint))
    lines += more
    if data["fix_excluded"]:
        lines += ["", "merge などによる変更として除いたもの：%d 件" % len(data["fix_excluded"])]
    return lines


def render_harness(data, cap):
    lines = ["", "## ハーネスの診断（ファイルから決まる値。一歩先の改善案の手がかり）", ""]
    lines += diagnose.lines(data["diagnostics"], data["burden"], cap, health=data.get("health"),
                            fold=cap is not None)
    lines += ["", "## 比較対象の所在（本文は未確認）", ""]
    for entry in data["harness"]:
        since = "（%sが読む）" % entry["since"] if entry.get("since") else ""
        lines.append("- %s `%s`: %s%s" % (entry["scope"], entry["path"], entry["status"], since))
        rows, _ = capped(entry["files"], cap, "harness")
        lines.extend("  - `%s`" % path for path in rows)
        if len(rows) < len(entry["files"]):
            lines.append("  - ほか %d 個。全件は `--section harness` で出します。" % (len(entry["files"]) - len(rows)))
    return lines + render_mechanisms(data.get("mechanisms") or [], cap) + render_steering(data["steering"])


MECHANISM_KINDS = (("skill", "skill"), ("agent", "エージェント"), ("hook", "hook"), ("unread", "読めない定義"))


def render_mechanisms(rows, cap):
    """kiroku 以外の skill、エージェント、hook の説明文。案を作る前に、既存の仕組みを使えないかを見る。"""
    lines = ["", "## 既存の仕組み（kiroku 以外の skill、エージェント、hook の説明文）", "",
             "決まりの文章を足す前に、型に関わる仕組みが既にないかを見ます。関わりそうなものは、本文を開いて確かめます。", ""]
    if not rows:
        return lines + ["なし"]
    shown, more = capped(rows, None if cap is None else cap * 2, "harness")
    for row in shown:
        label = dict(MECHANISM_KINDS)[row["kind"]]
        trigger = "、トリガー %s" % row["trigger"] if row["kind"] == "hook" else ""
        since = "、%sが読む" % row["since"] if row.get("since") else ""
        # 同じ名前の skill は1つだけが読まれる（harness.shadow_skills）。読まれない側には、優先される側を添える
        shadowed = "（読まれない。同じ名前の `%s` が優先される）" % row["shadowed_by"] if row.get("shadowed_by") else ""
        lines.append("- %s `%s`（`%s`%s%s）：%s%s" % (label, row["name"], row["path"], trigger, since,
                                                   row["description"] or "説明文なし", shadowed))
    return lines + more


def render_approvals(found, cap=None):
    """承認の記録：承認画面に人が答えた呼び出し。許可の候補と、deny の案の候補。"""
    lines = ["", "## 承認の記録（承認画面に人が答えた呼び出し）", "",
             "開発のセッションのログ %d 件から、承認画面に答えた呼び出しを数えました（振り返りの会話と、kiroku 自身の"
             "コマンドは除く）。回数は聞くきっかけで、許可にするかは利用者に聞きます。許可の候補は、別々の %d つ以上の"
             "セッションで承認し、一度も拒否が無く、危険の区分が「外に出る」「任意のコードの実行」「取り返しがつかない」"
             "でないものです。規則の当たり方は Kiro の資料からの近似で、実機では確かめていません。"
             % (found["logs"], found["min_sessions"]), ""]
    return lines + approvals.lines(found, cap)


def render_practices(found):
    """ベストプラクティス集との照らし合わせ。候補（兆しのあるものが先）、未確認、ほかの順に、全項目を出す。"""
    if found["version"] is None:
        return ["", "## ベストプラクティス集との照らし合わせ", ""] + practices.lines(found)
    oldest = found["oldest_checked"]
    months = None
    if oldest:
        then = datetime.date.fromisoformat(oldest)
        today = datetime.date.today()
        months = (today.year - then.year) * 12 + today.month - then.month - (today.day < then.day)
    lines = ["", "## ベストプラクティス集との照らし合わせ（集の版 %s、いちばん古い確認日 %s%s）" % (
        found["version"], oldest or "なし", "（%d か月前）" % max(months, 0) if months is not None else ""), "",
        "集（`%s`）の項目ごとに、スクリプトがファイルと記録から決めた状態です。"
        "「候補」と「未確認」の `practice:<ID>` は、一歩先の改善案の手がかりと対象の型に使えます。"
        "「未確認」は、会話と文書から判断し、要るときだけ利用者に聞きます。項目の意味と聞き方は、集を読みます。"
        "集の文面は引用しません。" % practices.SHOWN_PATH, ""]
    return lines + practices.lines(found)


NOTE_LABELS = {"none": "未読", "fresh": "ノートあり", "stale": "ノートの後に発話あり",
               "uncovered": "読んだ範囲の外に発話あり", "broken": "ノートを読めない"}
# 発話が無く、読む対象にならないセッション。「未読」と書くと、未読の合計と食い違って見える。
NO_PROMPT_LABELS = {True: "対象外（期間内の発話なし）", False: "対象外（ログが無い・読めない）"}


def note_label(row):
    if row["note"] not in ("fresh", "broken") and not row["prompts"]:
        return NO_PROMPT_LABELS[row["log"] in ("ok", "partial_log")]
    return NOTE_LABELS[row["note"]]


STEERING_GUIDE_CHARS = harness.STEERING_GUIDE_CHARS  # 常時読み込みの目安（ベストプラクティス集の BP-G3 と同じ）


def render_steering(weight):
    lines = ["", "## steering の重さ", ""]
    if not weight["files"]:
        lines.append("steering と AGENTS.md はありません。")
        return lines
    lines += ["| 範囲 | パス | 読み込みの条件 | 文字数 |", "|---|---|---|---|"]
    for row in weight["files"]:
        lines.append("| %s | `%s` | %s | %d |" % (row["scope"], row["display"], row["inclusion"], row["chars"]))
    guide = weight.get("guide") or STEERING_GUIDE_CHARS
    note = "。目安の %d 文字を超えています（設定の steering_always_chars）" % guide \
        if weight["always_total"] > guide else ""
    lines += ["", "常時読み込みの合計：%d 文字（プロジェクト内 %d、ユーザー共通 %d）%s" % (
        weight["always_total"], weight["always_chars"]["project"], weight["always_chars"]["user"], note)]
    if any(row["display"].endswith("/AGENTS.md") and not row["display"].startswith(("~", ".kiro/"))
           for row in weight["files"]):
        lines.append("サブディレクトリの AGENTS.md は、公式資料で常に読み込むとされているものです。"
                     "そのセッションで実際に読み込まれたかは、ここでは確かめていません。")
    return lines


REPLY_ESTIMATE_CHARS = 350  # 要約表示で、発話1件に添えられる応答とツール実行の行の見積もり


def reading_plan(sessions, budget):
    """今回の振り返りで読むセッションを決める。

    件数ではなく、読む量（文字数の見積もり）で区切る。短いセッションは多く、長いセッションは少なく読む。
    未読が残っても、もう一度振り返れば続きから読める。
    """
    unread = [s for s in sessions if s["note"] != "fresh" and s["prompts"] and s["log"] in ("ok", "partial_log")]
    for row in unread:
        row["estimate"] = row["prompt_chars"] + REPLY_ESTIMATE_CHARS * row["prompts"]
    chosen, total = [], 0
    for row in unread:  # 新しい順
        if chosen and total + row["estimate"] > budget:
            break
        chosen.append(row)
        total += row["estimate"]
    rest = unread[len(chosen):]
    return {"budget": budget, "read": [r["session_id"] for r in chosen], "read_chars": total,
            "rest": len(rest), "rest_chars": sum(r["estimate"] for r in rest),
            "unreadable": sum(1 for s in sessions if s["note"] != "fresh" and s["prompts"] == 0
                              and s["log"] not in ("ok", "partial_log"))}


def render_plan(plan):
    total = len(plan["read"]) + plan["rest"]
    lines = ["", "## 未読のセッション（合計 %d 件）" % total, ""]
    if not total:
        lines.append("未読のセッションはありません。")
    else:
        lines.append("- 未読の合計：%d 件。レポートの「未読」には、ノートを書き終えた後の集約に出るこの数を書きます。" % total)
        lines.append("- 1回の振り返りで読む分：次の %d 件（見積もり %d 文字）。" % (
            len(plan["read"]), plan["read_chars"]))
    for session in plan["read"]:
        lines.append("  - `%s`" % session)
    if plan["rest"]:
        lines.append("- その後に残る分：%d 件（見積もり %d 文字）。1回に読む量の上限（%d 文字）を超えるためです。"
                     "もう一度 /kiroku-retro を実行すると続きを読みます。" % (
                         plan["rest"], plan["rest_chars"], plan["budget"]))
    if plan["unreadable"]:
        lines += ["", "ログが無い、または読めないセッションが %d 件あります。会話に基づく判断はできません。"
                  % plan["unreadable"]]
    return lines


def render_checks(topics, cap=None):
    """手作業の確認：ノートで manual_check としたトピック。合格条件を聞く手がかり（SKILL.md の手順5）。"""
    checked = sorted((t for t in topics if t["checks"]["count"]),
                     key=lambda t: (-t["checks"]["sessions"], -t["checks"]["count"], t["topic"]))
    lines = ["", "## 手作業の確認（%d 件）" % len(checked), "",
             "振り返りノートで「手作業の確認」とした発話のトピックです。セッションの数にかかわらず、"
             "対象の型にします。何が一致すれば確認済みにできるか（合格条件）を、利用者に聞く手がかりです。", ""]
    if not checked:
        return lines + ["なし"]
    rows, more = capped(checked, cap, "review")
    for topic in rows:
        lines.append("- `topic:%s`：手作業の確認 %d セッション、%d 回。%s" % (
            topic["topic"], topic["checks"]["sessions"], topic["checks"]["count"], topic["summary"]))
        for example in topic["checks"]["examples"]:
            lines.append("  - session `%s` index=%s 「%s」" % (
                example["session_id"], example["index"], shorten(example["quote"], 120)))
    return lines + more


def render_review(data, cap=None):
    """ノートと台帳から求めたもの。会話からの型の候補、ノートの検査、案の追跡。"""
    topics = data["topics"]
    candidates = [t for t in topics if t["candidate"]]
    lines = ["", "## 会話からの型の候補（%d 件）" % len(candidates), "",
             "振り返りノートの引用をログと照合し、%d つ以上の別のセッションに出たトピックです。"
             "期間内に述べた継続的な方針と、手作業の確認は、1回でも候補にします。" % notes.PATTERN_SESSIONS, ""]
    if not candidates:
        lines.append("なし")
    for topic in candidates:
        unsure = "、うち確認事項だけのセッション %d 件" % topic["unsure_only_sessions"] \
            if topic["unsure_only_sessions"] else ""
        lines.append("- `topic:%s`：%d セッション%s、%d 回（%s）。%s" % (
            topic["topic"], topic["sessions"], unsure, topic["count"],
            "、".join(notes.KINDS[k] for k in topic["period_kinds"]), topic["summary"]))
        for example in topic["examples"]:
            lines.append("  - session `%s` index=%s 「%s」" % (
                example["session_id"], example["index"], shorten(example["quote"], 120)))
            if example.get("context"):
                lines.append("    - ノートに書かれた経緯：%s" % shorten(example["context"], 120))
    lines += render_checks(topics, cap)
    others = [t for t in topics if not t["candidate"]]
    if others:
        lines += ["", "### まだ型ではないトピック（同じ話題には、この名前を使う）", ""]
        rows, more = capped(others, None if cap is None else cap * 2, "review")
        for topic in rows:
            lines.append("- `topic:%s`：期間内 %d セッション、全期間 %d セッション。%s" % (
                topic["topic"], topic["sessions"], topic["all_sessions"], topic["summary"]))
        lines += more
    if data["note_problems"]:
        lines += ["", "## ノートの検査で外したもの（%d 件）" % len(data["note_problems"]), ""]
        rows, more = capped(data["note_problems"], cap, "review")
        for problem in rows:
            lines.append("- session `%s`：%s" % (problem["session_id"], problem["problem"]))
        lines += more

    lines += ["", "## 採用した案の追跡（%d 件）" % len(data["adopted"]), ""]
    if not data["adopted"]:
        lines.append("なし")
    adopted, more_adopted = capped(data["adopted"], cap, "review")
    # ベストプラクティス集の項目は、回数ではなく、今の状態で追う（満たしたかどうか）。
    states = {practices.PREFIX + r["id"]: r["status"] for r in (data.get("practices") or {}).get("items") or []}
    for row in adopted:
        split = row.get("split", "採用")
        if row["before"] is None and row.get("target") in states:
            counts = "ベストプラクティス集との照らし合わせの今の状態：%s" % states[row["target"]]
        elif row["before"] is None:
            counts = row["verdict"]
        elif row["verdict"] == "まだ日が浅い":
            counts = "%sから %s 日。まだ日が浅い（%d 日後から判定）" % (split, row["after_days"], ledger.YOUNG_DAYS)
        else:
            counts = "%s前 %d 回／%s 日、%s後 %d 回／%s 日。%s" % (
                split, row["before"], row["before_days"], split, row["after"], row["after_days"], row["verdict"])
        if row.get("observed"):
            counts += "。%s後の観測：%s %d%s" % (split, row["observed"]["unit"], row["observed"]["count"],
                                            "（%s）" % row["observed"]["note"] if row["observed"]["note"] else "")
        if row.get("applied_at"):
            applied = "、反映 %s（%s）" % (row["applied_at"], row["applied_basis"])
        elif row.get("files") and row.get("applied_basis"):
            applied = "、反映は判別できない（%s）" % row["applied_basis"]
        elif row.get("files"):
            applied = "、反映は未確認（対象のファイルに、レポートの後の変更なし）"
        else:
            applied = "、反映日は不明（対象のファイルの記載なし。採用の時刻で比べる）"
        lines.append("- `%s` %s（対象の型 `%s`、採用 %s%s）：%s" % (
            row["id"], row["title"], row["target"], row["decided_at"], applied, counts))
        lines += renamed_note(row)
    lines += more_adopted
    if data.get("ambiguous_decisions"):
        lines += ["", "番号が重複した案への判断（%s）は、どの案のものか決まらないので、追跡から外しています。"
                  "レポートの番号を通し番号に直してから、判断を記録し直してください。"
                  % "、".join("`%s`" % key for key in data["ambiguous_decisions"])]
    if data["pending"]:
        lines += ["", "## 前回のレポートの未判断の案（%d 件）" % len(data["pending"]), "",
                  "最新のレポートにあり、採用も見送りも記録されていない案です。"
                  "今回のレポートに引き継ぐか、外すかを決めます。", ""]
        for row in data["pending"]:
            recent = "数えられない" if row["recent"] is None else "%d 回" % row["recent"]
            lines.append("- `%s` %s（対象の型 `%s`）：期間内の発生 %s" % (
                row["id"], row["title"], row["target"] or "記載なし", recent))
            lines += renamed_note(row)
    replied = [row for row in data.get("answers") or [] if not row.get("unanswered")]
    if replied:
        lines += ["", "## 前回までの回答（%d 件）" % len(replied), "",
                  "以前のレポートで、利用者が答えたことです。新しい観測が無ければ、同じことを聞き直しません。"
                  "使うときは「前回の回答（<レポート名>#Q1）による」と書きます。", ""]
        answered, more = capped(replied, cap, "review")
        for row in answered:
            lines.append("- `%s` %s：%s（反映：%s）" % (row["id"], row["title"], row["answer"], row["reflected"]))
        lines += more
    if data.get("unanswered"):
        limit = data.get("question_reask_max")
        rule = ("聞き直す回数の上限はありません（設定の question_reask_max）。" if limit is None else
                "設定（question_reask_max）が 0 なので、聞き直しません。見立てのまま進めます（許可の候補は様子見）。"
                if limit == 0 else
                "同じ手がかりの質問に、続けて %d 回答えが無かったものは、聞き直さず、見立てのまま進めます"
                "（許可の候補は様子見。設定の question_reask_max）。" % limit)
        lines += ["", "## 答えの無かった質問（%d 件）" % len(data["unanswered"]), "",
                  "以前のレポートで聞いて、答えが無かった（回答が「未回答」の）質問です。今回も当てはまるなら、"
                  "もう一度聞きます。" + rule, ""]
        waiting, more = capped(data["unanswered"], cap, "review")
        for row in waiting:
            lines.append("- `%s` %s：答えの無かった回 %d（%s。反映：%s）" % (
                row["id"], row["title"], row["asked"], "聞き直す" if row["reask"] else "聞き直さない",
                row["reflected"]))
        lines += more
    if data["rejected"]:
        lines += ["", "## 見送った案（%d 件）" % len(data["rejected"]), "",
                  "同じ対象の型への案は、見送りの後に新しい発生がある場合だけ出します。", ""]
        # 見送りの理由の区分（ledger.py reject --why。利用者が選んだもの）。区分の無い見送りは、分類しない。
        labels = dict(ledger.WHY)
        whys = collections.Counter(row.get("why") for row in data["rejected"])
        if any(whys[key] for key in labels):
            lines += ["理由の区分（利用者が選んだもの）：%s。" % "、".join(
                ["%s %d 件" % (labels[key], whys[key]) for key, _ in ledger.WHY if whys[key]]
                + (["区分なし %d 件" % whys[None]] if whys[None] else [])), ""]
        rejected, more = capped(data["rejected"], cap, "review")
        for row in rejected:
            after = "数えられない" if row["after"] is None else "%d 回" % row["after"]
            lines.append("- `%s` %s（対象の型 `%s`、見送り %s%s）：その後の発生 %s。理由：%s" % (
                row["id"], row["title"], row["target"], row["decided_at"],
                "、区分：%s" % labels[row["why"]] if row.get("why") in labels else "", after,
                row["reason"] or "記載なし"))
            lines += renamed_note(row)
        lines += more
    return lines


def renamed_note(row):
    """版10までの見出しで書かれた対象の型が、今の見出しで何になるかの注記（表示だけ）。"""
    if not row.get("now"):
        return []
    return ["  - 今の見出しでは %s（版10までの見出しで書かれた案。発生の数は、そのころの見出しで数えている）"
            % "、".join("`%s`" % name for name in row["now"])]


def render_sessions(sessions, cap=None):
    rows, more = capped(sessions, cap, "sessions")
    lines = ["", "## セッション一覧（%d 件、新しい順）" % len(sessions), "",
             "会話は `--session <session_id>` で1件ずつ読みます。", "",
             "| session | 最後の活動 | 記録 | ログ | 発話 | 発話の文字数 | 振り返りノート | 記録されたエージェント |",
             "|---|---|---|---|---|---|---|---|"]
    for row in rows:
        lines.append("| `%s` | %s | %s | %s | %d | %d | %s | %s |" % (
            row["session_id"], row["last_activity"], "あり" if row["recorded"] else "ログのみ",
            row["log"], row["prompts"], row["prompt_chars"], note_label(row),
            mask(row.get('agent') or '未確認')))
    if more:
        lines += [""] + more
    return lines


def render_session(view):
    lines = ["# セッションの要約表示 `%s`" % view["session_id"], "",
             "- ログの状態：%s" % view["status"],
             "- 記録されたエージェント：`%s`（session.json、取れない場合は未確認。途中の切り替えは未復元）" % mask(view.get('agent') or '未確認'),
             "- ユーザー発話：%d 件" % len(view["turns"]),
             "- ユーザー発話は原文、ツール実行は件数、応答は最後の1件の冒頭だけです。"
             "シェル実行は、終了コードが 0 以外のコマンドと、テストの記録設定に一致した実行の終了コードを添えます。",
             "- 応答やその後の作業を根拠に書くときは、抜粋で本文を確かめます。",
             "- 全文は `excerpt.py --session %s --index <index> --context 3` で読みます。" % view["session_id"]]
    if view["status"] != "ok":
        lines.append("- 会話に基づく判断を保留：%s" % (", ".join(view["issues"]) or view["status"]))
    for turn in view["turns"]:
        lines += ["", "## index=%d [%s] ユーザー（%d 文字）" % (turn["index"], turn["ts"], turn["chars"]),
                  "", turn["text"], ""]
        if turn.get("duplicates"):
            lines.append("- 同じ発話がログの index=%s にも記録されています。1件として数えます。"
                         % "、".join(map(str, turn["duplicates"])))
        if turn["tools"]:
            tools = "、".join("%s×%d" % item for item in sorted(turn["tools"].items()))
            failed = "、失敗 %d 件" % turn["tool_failures"] if turn["tool_failures"] else ""
            lines.append("- ツール実行：%s%s" % (tools, failed))
        commands_failed = list((turn.get("failed_commands") or {}).items())
        if commands_failed:
            lines.append("- 終了コードが 0 以外のシェル実行：%s%s" % (
                "、".join("`%s`×%d" % item for item in commands_failed[:3]),
                "、ほか %d 種類" % (len(commands_failed) - 3) if len(commands_failed) > 3 else ""))
        tests = turn.get("tests") or []
        if turn.get("tests_not_run"):
            lines.append("- テストの記録設定に一致したが、実行が完了しなかった呼び出し（終了コード -1。"
                         "承認されなかった、止められた、など）：%d 回。実行には数えない" % turn["tests_not_run"])
        if tests:
            text_only = sum(1 for t in tests if t["matched"] == "text")
            piped = sum(1 for t in tests if t["matched"] == "pipe")
            lines.append("- テストの記録設定に一致したシェル実行：%d 回（終了コード %s%s）%s%s" % (
                len(tests), "…→" if len(tests) > 5 else "", "→".join(str(t["exit_code"]) for t in tests[-5:]),
                "。うちパイプの後ろの終了コード %d 回（テストの成否ではない。集約の結果は JUnit から取る）" % piped
                if piped else "",
                "。うち文面だけで一致 %d 回（実行か言及かは未確認）" % text_only if text_only else ""))
        if turn["reply"]:
            lines.append("- 応答（index=%d、%d 文字）：%s" % (
                turn["reply"]["index"], turn["reply"]["chars"], turn["reply"]["text"]))
        else:
            lines.append("- 応答：なし")
    return "\n".join(lines) + "\n"


MAX_REPORT_SUFFIX = 9   # 同じ秒に作る骨組みの数の上限（名前の並びを崩さないため、1桁まで）
TEST_DIAGNOSTICS = ("unstable", "stuck", "stuck_min", "commits")   # 版14で足した診断（D7〜D9）のキー


def report_names(moment):
    """骨組みの名前の候補。分、秒、秒＋番号の順。どれも文字列の大小で時刻の順に並ぶ。"""
    minute = moment.strftime("%Y-%m-%d-%H%M")
    second = minute + moment.strftime("%S")
    return [minute, second] + ["%s-%d" % (second, n) for n in range(2, MAX_REPORT_SUFFIX + 1)]


def as_version(data, version):
    """集約を、以前の版のレポートが作られたときの形にそろえる。検証値と骨組みの再現に使う。

    目印の無いレポート（0）と版1・版2のときは、検証値と骨組みに効く次の3つを、その版のときの形に戻す。
      - 版3で足した所在（サブディレクトリを含む AGENTS.md）を除く。
      - 未読の数を、版2までの既読の判定（ノートを書いた後に発話が無ければ既読）で数え直す。
      - 会話からの型の候補を、版2までの判定（期間の外の継続方針も例外にする）で決め直す。
    更新しただけで、以前に検査を通ったレポートが不一致にならないようにするため。
    振り返りで読むセッションは、これまでどおり今の判定で決める（この関数は検査だけに使う）。
    版5は節を1つ足しただけで、検証値は版4と同じ。
    版6で、手作業の確認（ノートの種類 manual_check）のあるトピックを、セッションの数にかかわらず
    対象の型にした。版5までのレポートは、手作業の確認を数えないトピックで比べる（そのころの
    ノートに、この種類は無かった。更新の後にノートを書き直しても、以前のレポートの検証値を変えない）。
    版11で、失敗の見出しを commands.failure_key に変え、grep の一致なしなど（失敗でない終了）を
    失敗に数えないようにし、記録の健康診断を足した。版10までは、そのころの見出しで、除かずにまとめた
    もの（tool_failures_v10、unrecorded_calls_v10）で比べ、健康診断を無しにする。
    版12で、集約の出力に既存の仕組み（skill、エージェント、hook）の一覧を足した。そこに出たパスは
    質問の手がかりになるので、版11までは一覧を無しにして、手がかりの照合を作ったときのままにする。
    版13で、承認の区分と見出しの作り方を変えた（前置きとシェルの -c を外す、改行・heredoc・リダイレクトを
    読む。#40）。許可の候補は検証値の対象の型に入るので、版12までは、そのころの区分と見出しでまとめたもの
    （approvals_v12）で比べる。同じ版13で、失敗の見出しの作り方も変えた（heredoc や改行を含む -c・-e の
    スクリプトを中身の識別値で分ける。#41）。版11〜版12は、そのころの見出しでまとめたもの（tool_failures_v12、
    unrecorded_calls_v12）で比べる。D2 の候補（ツリー図をパスにして確かめる。#41）も、版12までは
    そのころの候補（broken_v12）で比べる。
    同じ版13で、テストの実行の数え方（前置きやランナーを外した起動先で決め直す）と、記録の健康診断（結果不明の
    内訳、一時フォルダへの書き込み、記録した kiroku の版）を変えた（#39）。テストの実行の数は検証値に、健康診断と
    D5 の行は骨組みに入るので、版12までは、そのころの数え方（test_runs_v12、health_v12、after_writes_v12）で比べる。
    同じ版13で、Kiro CLI 3.7.1 からの skill の置き場（.agents/skills/、~/.agents/skills/）を、所在、既存の仕組みの
    一覧、診断（D2、D3）に足した（#42）。所在と一覧の行は added_in で除き、診断は、そのころの範囲で決めたもの
    （broken_v12、duplicates_v12）で比べる。
    版14で、テストの記録からの診断（D7 不安定なテストの候補、D8 直らない修正の繰り返し、D9 コミットの前のテスト）を
    足した。診断値の名前（検証値）と骨組みの行に入るので、版13までは除く。
    """
    if version >= 14:
        return data
    found = data.get("diagnostics")
    if found and any(key in found for key in TEST_DIAGNOSTICS):
        # 版14で足したテストの記録からの診断（D7〜D9）を除く。検証値（診断値の名前）と骨組みの行に効く。
        data = dict(data, diagnostics={k: v for k, v in found.items() if k not in TEST_DIAGNOSTICS})
        data["report_facts"] = reportcheck.facts(data)
    if version >= 13:
        return data
    data = dict(data, tool_failures=data.get("tool_failures_v12", data["tool_failures"]),
                unrecorded_calls=data.get("unrecorded_calls_v12", data["unrecorded_calls"]))
    # 版13で足した skill の置き場（.agents/skills/、~/.agents/skills/。#42）を、所在と既存の仕組みの一覧から除く
    data["harness"] = [row for row in data["harness"] if row.get("added_in", 0) <= max(version, 2)]
    data["mechanisms"] = [row for row in data.get("mechanisms") or [] if row.get("added_in", 0) <= version]
    if data.get("approvals_v12") is not None:
        data["approvals"] = data["approvals_v12"]
    if data.get("health_v12") is not None:
        data["health"] = data["health_v12"]
    if data.get("test_runs_v12") is not None:
        data["periods"] = collections.OrderedDict(
            (name, dict(row, test_runs=data["test_runs_v12"].get(name, 0))) for name, row in data["periods"].items())
    found = data.get("diagnostics")
    if found and found.get("broken_v12") is not None:
        found = dict(found, broken=found["broken_v12"])
    if found and found.get("duplicates_v12") is not None:
        found = dict(found, duplicates=found["duplicates_v12"])
    if found and "after_writes_v12" in (found.get("sensors") or {}):
        found = dict(found, sensors=dict(found["sensors"], after_writes=found["sensors"]["after_writes_v12"]))
    if found:
        data["diagnostics"] = found
    data["report_facts"] = reportcheck.facts(data)
    data["burden"] = diagnose.burden(data)   # 対象の型から作るので、作り直す
    if version >= 12:
        return data
    data = dict(data, mechanisms=[])
    if version >= 11:
        return data
    shaped = dict(data, tool_failures=data.get("tool_failures_v10", data["tool_failures"]),
                  unrecorded_calls=data.get("unrecorded_calls_v10", data["unrecorded_calls"]), health=None)
    if version >= 8:
        shaped["report_facts"] = reportcheck.facts(shaped)
        shaped["burden"] = diagnose.burden(shaped)   # 対象の型から作るので、作り直す
        return shaped
    # 版8で、承認の繰り返しの候補（approval:<見出し>）を対象の型に足した。版7までの検証値には無い。
    shaped["approvals"] = None
    if version < 6:
        shaped["topics"] = data.get("topics_v5", data["topics"])
    if version >= 4:
        shaped["report_facts"] = reportcheck.facts(shaped)
        shaped["burden"] = diagnose.burden(shaped)   # 対象の型から作るので、作り直す
        return shaped
    shaped["diagnostics"] = None   # 版4で足した診断値は、版3までの検証値に無い
    if version < 3:
        harness_rows = [row for row in data["harness"] if row.get("added_in", 0) <= max(version, 2)]
        sessions = [dict(row, note=row.get("note_v2", row["note"])) for row in data["sessions"]]
        plan = reading_plan([dict(row) for row in sessions], data["reading_plan"]["budget"])
        topics = sorted((dict(row, candidate=row.get("candidate_v2", row["candidate"])) for row in shaped["topics"]),
                        key=notes.order)   # 骨組みの検証値の行は、版2のときの並びで書かれている
        shaped.update(harness=harness_rows, sessions=sessions, reading_plan=plan, topics=topics)
    shaped["report_facts"] = reportcheck.facts(shaped)
    return shaped


def kept_practices(state, name):
    """骨組みを作った時点の、ベストプラクティス集との照らし合わせの控え。無い、形が違うときは None。"""
    compared = state.get("report_practices") if isinstance(state.get("report_practices"), dict) else {}
    kept = compared.get(name)
    if not isinstance(kept, dict) or not all(isinstance(kept.get(k), list) for k in ("candidates", "ids", "lines")) \
            or not all(isinstance(line, str) for line in kept["lines"]):
        return None
    return kept


def clues(data):
    """利用者への質問の手がかりに書ける名前。

    集約に出た型、診断値、トピック、テスト失敗と、集約の出力に `…` で出たもの（コマンド、パスなど）。
    手がかりの無い一般的な質問をさせないために使う。名前が集約にあることだけを確かめ、
    その手がかりが質問に合っているかは判定しない。
    """
    facts = data["report_facts"]
    known = set(facts.get("targets", {})) | set(facts.get("diagnostics") or [])
    known |= {"topic:" + row["topic"] for row in data["topics"]}
    known |= {"test:" + row["test_id"] for row in data["test_failures"]}
    known |= set(re.findall(r"`([^`]+)`", render(data)))
    return known


def budget_snapshot(data):
    """常時読み込みの決まり（steering と AGENTS.md）の控え。

    {"files": 常時読み込みのファイル, "other": それ以外の steering, "total": 合計, "guide": 目安}。パスは表示の形。
    other は、新しく作るファイル（既定で常時読み込みになる）と、既にある条件付きのファイルを分けるのに使う。
    """
    weight = data.get("steering") or {}
    rows = weight.get("files") or []
    return {"files": [row["display"] for row in rows if row.get("inclusion") == "always"],
            "other": [row["display"] for row in rows if row.get("inclusion") != "always"],
            "total": weight.get("always_total") or 0,
            "guide": weight.get("guide") or STEERING_GUIDE_CHARS}


def kept_temp_places(state, name):
    """骨組みを作った時点の、一時フォルダの場所（temp_roots）の控え。無い、形が違うときは None（今の環境で数える）。"""
    places = state.get("report_temp") if isinstance(state.get("report_temp"), dict) else {}
    kept = places.get(name)
    if not isinstance(kept, list) or not all(isinstance(place, str) for place in kept):
        return None
    return kept


def kept_budget(state, name):
    """骨組みを作った時点の、常時読み込みの決まりの控え。無い、形が違うときは None。"""
    budgets = state.get("report_budget") if isinstance(state.get("report_budget"), dict) else {}
    kept = budgets.get(name)
    if not isinstance(kept, dict) or not all(isinstance(kept.get(k, []), list) for k in ("files", "other")) \
            or not all(isinstance(path, str) for k in ("files", "other") for path in kept.get(k, [])) \
            or not all(isinstance(kept.get(k), int) for k in ("total", "guide")):
        return None
    return kept


def new_report(root, data, with_debug=False):
    """レポートの骨組みを保存先に作る。

    同じ名前のファイルがあるとき、作り直すのは、このセッションが作ったまま手を付けていない骨組み
    （作った時点の内容と一致するもの）だけ。それ以外は上書きせず、別の名前で作る。
    作成は排他的に行い、同時に始めた2回の振り返りが同じファイルを使わないようにする。
    with_debug は /kiroku-retro --debug。デバッグの節に書く値を、骨組みを作った時点で控える。
    """
    directory = os.path.join(root, ".kiro", "kiroku", "data", "reports")
    data_dir = os.path.join(root, ".kiro", "kiroku", "data")
    session = os.environ.get("KIRO_SESSION_ID")
    if session and not re.fullmatch(r"[A-Za-z0-9._-]+", session):
        session = None
    found = debug.facts(root, skeleton.VERSION, session) if with_debug else None
    if found is not None and data.get("health"):
        # 記録の健康診断の欠けは、kiroku の不具合か使い方による。エージェントに任せず、スクリプトが書く（版11から）。
        found["health"] = diagnose.health_problems(data["health"])
    compared_now = practices.snapshot(data["practices"])   # 集を更新しても、このレポートの照合が崩れないよう控える
    budget_now = budget_snapshot(data)   # 常時読み込みの決まりの控え。ファイルを直した後も、このレポートの検査を変えない
    text = skeleton.build(root, data, GAP_REASONS, session, debug=found, practices=compared_now, budget=budget_now)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    os.makedirs(directory, exist_ok=True)
    chosen, skipped = None, []
    with recording_lock(data_dir):
        state = load_state(data_dir)
        made = state.get("report_sessions") if isinstance(state.get("report_sessions"), dict) else {}
        drafts = state.get("report_drafts") if isinstance(state.get("report_drafts"), dict) else {}
        for name in report_names(datetime.datetime.now()):
            path = os.path.join(directory, name + ".md")
            try:
                with open(path, "x", encoding="utf-8") as handle:
                    handle.write(text)
                chosen = name
                break
            except FileExistsError:
                pass
            try:
                with open(path, encoding="utf-8") as handle:
                    existing = handle.read()
            except OSError:
                existing = None
            untouched = existing is not None and drafts.get(name) == hashlib.sha256(
                existing.encode("utf-8")).hexdigest() and made.get(name) == session
            if untouched:
                with open(path + ".tmp", "w", encoding="utf-8") as handle:
                    handle.write(text)
                os.replace(path + ".tmp", path)
                chosen = name
                break
            skipped.append(name)
        if chosen is None:
            print("骨組みを作れませんでした。同じ時刻のレポートが多すぎます。1分待って実行してください。")
            return 1
        drafts[chosen] = digest
        state["report_drafts"] = drafts
        # 作った正確な時刻。名前は分（または秒）までなので、反映の判定の基準にはこちらを使う。
        made_at = state.get("report_made") if isinstance(state.get("report_made"), dict) else {}
        made_at[chosen] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        state["report_made"] = made_at
        # そのときの HEAD。反映の判定で、同じ秒のコミットの前後を時刻に頼らず決めるのに使う。
        head = Repo(root).git("rev-parse", "--verify", "--quiet", "HEAD")
        heads = state.get("report_heads") if isinstance(state.get("report_heads"), dict) else {}
        if head and head.strip():
            heads[chosen] = head.strip()
        else:
            heads.pop(chosen, None)
        state["report_heads"] = heads
        # 骨組みに書いた、記録フックのエラーの行数。検査は、この数で骨組みを作り直す（record_errors_at）。
        kept = state.get("report_record_errors") if isinstance(state.get("report_record_errors"), dict) else {}
        kept[chosen] = data["coverage"]["record_errors"]
        state["report_record_errors"] = kept
        # デバッグの節に書いた値。検査は、この控えで節を作り直す。指定が無ければ控えを消す。
        debugged = state.get("report_debug") if isinstance(state.get("report_debug"), dict) else {}
        if found is not None:
            debugged[chosen] = found
        else:
            debugged.pop(chosen, None)
        state["report_debug"] = debugged
        # ベストプラクティス集との照らし合わせ。検査は、この控えで節を作り直し、候補を対象の型に認める。
        compared = state.get("report_practices") if isinstance(state.get("report_practices"), dict) else {}
        compared[chosen] = compared_now
        state["report_practices"] = compared
        # 常時読み込みの決まりの控え（版12から）。検査は、この控えで「削る・移すもの」を求めるかを決める。
        budgets = state.get("report_budget") if isinstance(state.get("report_budget"), dict) else {}
        budgets[chosen] = budget_now
        state["report_budget"] = budgets
        # 一時フォルダの場所（版13から）。環境変数で変わるので、検査は、この控えで記録の健康診断を数え直す。
        temps = state.get("report_temp") if isinstance(state.get("report_temp"), dict) else {}
        temps[chosen] = temp_roots(root)
        state["report_temp"] = temps
        if session:
            made[chosen] = session
            state["report_sessions"] = made
            # この振り返りの期間の終わりの控え（period_end）は、骨組みを作ったら使い終わり。次の回は作り直す。
            held = state.get(PERIOD_END)
            if isinstance(held, dict) and held.pop(session, None) is not None:
                state[PERIOD_END] = held
        else:
            made.pop(chosen, None)
        save_state(data_dir, state)
    shown = os.path.relpath(os.path.join(directory, chosen + ".md"), root).replace(os.sep, "/")
    if skipped:
        print("%s は書き始められているか、別の振り返りが作ったものです。上書きせず、別の名前で作りました。"
              % "、".join("%s.md" % name for name in skipped))
    print("レポートの骨組みを作りました：%s" % shown)
    print("- 書くのは「【ここに書く…】」の欄だけです。欄を、内容で置き換えます。該当が無ければ「なし」と書きます。")
    print("- それ以外の行は、スクリプトが記録から書いたものです。消したり、言い換えたり、まとめ直したりしません。")
    print("- 欄は %d 個あります。書き終えたら、次で検査します。" % len(skeleton.SLOT.findall(text)))
    print("  aggregate.py --check-report %s" % shown)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="kiroku の記録を集約する")
    parser.add_argument("--root", default=None, help="リポジトリのルート（既定は現在の git リポジトリ）")
    parser.add_argument("--since", default="last",
                        help="開始。last（前回の振り返りの後から。書き終えたレポートが無ければすべて）、"
                             "14d のような日数、日付、または all（指定が無ければ last）")
    parser.add_argument("--until", default=None, help="終了。日数または日付")
    parser.add_argument("--by", choices=("day", "week", "all"), default="week", help="要約の単位")
    parser.add_argument("--json", action="store_true", help="JSON で出力する")
    parser.add_argument("--require-agent", action="store_true", help="専用エージェントの起動を確認してから進む")
    parser.add_argument("--check-report", help="レポートの検証値と対象の型を記録と照合する")
    parser.add_argument("--new-report", action="store_true",
                        help="レポートの骨組みを保存先に作る。事実の部分はスクリプトが書く")
    parser.add_argument("--debug", action="store_true",
                        help="--new-report と一緒に使う。骨組みに、kiroku の不具合の候補（デバッグ）の節を足す")
    parser.add_argument("--section", choices=SECTIONS, help="この節だけを、件数を絞らずに出す")
    parser.add_argument("--session", help="このセッションだけを要約表示する")
    parser.add_argument("--user-chars", type=int, default=1500, help="要約表示で、発話1件の最大文字数（既定 1500）")
    parser.add_argument("--reply-chars", type=int, default=300, help="要約表示で、応答の冒頭の文字数（既定 300）")
    parser.add_argument("--prompts", action="store_true", help="全発話を全文でページ表示する（予備）")
    parser.add_argument("--prompt-offset", type=int, default=0, help="発話の開始位置（既定 0）")
    parser.add_argument("--prompt-limit", type=int, default=20, help="1ページの発話分割数（既定 20）")
    args = parser.parse_args(argv)

    if args.prompt_offset < 0 or args.prompt_limit < 1:
        parser.error("prompt-offset は0以上、prompt-limit は1以上にしてください")

    root, refused = script_root(args.root)
    if refused:
        print(refused)
        return 1
    if args.require_agent:
        context = prompts.execution_context(root)
        if context['status'] != 'verified':
            print('専用エージェントを確認できません。kiro-cli --agent kiroku-retro で起動し、/kiroku-retro を実行してください。')
            if context['status'] == 'wrong_agent':
                print('- 確認できたエージェント：%s' % mask(context['agent']))
            elif context['reason']:
                print('- 確認できなかった理由：%s' % mask(context['reason']))
            return 1
    now = datetime.datetime.now(datetime.timezone.utc)
    if args.check_report:
        notices = []
        try:
            with open(args.check_report, encoding='utf-8') as handle:
                body = handle.read()
            declared = reportcheck.extract(body)
            start = parse_bound(declared['since'], now) if declared['since'] else None
            end = parse_bound(declared['until'], now) if declared['until'] else None
            name = os.path.basename(args.check_report)
            name = name[:-3] if name.endswith('.md') else name
            data_dir = os.path.join(root, ".kiro", "kiroku", "data")
            # 一時フォルダの場所は、骨組みを作った時点の控えで数える（環境変数で変わるため。版13から）
            places = kept_temp_places(load_state(data_dir), name)
            data = aggregate(root, start, end, before_report=name, temp_places=places)
            form = skeleton.version(body)
            data = as_version(data, form)   # 以前の版のレポートは、その版の検証値と骨組みで比べる
            state = load_state(data_dir)
            kept = record_errors_at(data_dir, state, name)
            if kept is not None:   # 骨組みを作った後に増えた記録フックのエラーで、不一致にしない
                data = dict(data, coverage=dict(data["coverage"], record_errors=kept))
            # 版ごとの規則は、版の番号で固定する（版を上げても、以前の版のレポートの扱いを変えないため）。
            # 案の番号の重複の検査は版4から、今の探し方での「確認済み」の照合も版4から当てはめる。
            # 版7から、ベストプラクティス集との照らし合わせ。骨組みを作った時点の控えで節を作り直し、
            # 控えの候補と未確認の項目（practice:<ID>）を、対象の型と手がかりに認める。
            # 控えが無ければ、今の照らし合わせで見る。
            compared = kept_practices(state, name) if form >= 7 else None
            judged = compared or (practices.snapshot(data["practices"]) if form >= 7 else None)
            practice_targets = set(judged.get("targets") or judged["candidates"]) if judged else set()
            # 以前のレポートの案の対象の型も認める。型が今回出なくても、利用者が引き継ぐと答えた案は、
            # 元の対象の型のまま引き継ぎ、採用した後も追えるようにする（2026-11-25 の報告）。
            carried = {p["target"] for p in ledger.proposals(root)
                       if p.get("target") and str(p.get("report") or "") < name}
            practice_targets |= carried
            errors = reportcheck.validate(body, data['report_facts'], numbers=form >= 4, extra=practice_targets)
            if form >= 9:   # 版9から。以前のレポートは、作ったときの規則のまま
                errors += reportcheck.untracked(body, set(data['report_facts']['targets']) | practice_targets)
            budget = kept_budget(state, name) if form >= 12 else None
            if form >= 12:   # 版12から。案の形の検査（仕組みにしない理由、効かなかった理由、削る・移すもの）
                shaped, told = reportcheck.form_rules(body, budget)
                errors += shaped
                notices += told
                if budget is None:
                    notices.append("常時読み込みの決まりの控えが無いので、「削る・移すもの」の検査はしていません。")
            if form >= 7 and compared is None:
                notices.append("ベストプラクティス集との照らし合わせの節は、控えが無いので、スクリプトが書いた行を照合していません。")
            if form:
                # 骨組みを作ったセッションは、エージェントが書き込めない state に控えてある。
                # レポートの中の記載ではなく、控えのほうで作り直して比べる。
                made_by = (state.get("report_sessions") or {}).get(name, reads.session_of(body))
                # デバッグの節も、エージェントが書き込めない state の控えから作り直して比べる。
                debugged = state.get("report_debug") if isinstance(state.get("report_debug"), dict) else {}
                found = debugged.get(name) if form >= 5 and isinstance(debugged.get(name), dict) else None
                # 版1は表記が違うので、行は照合しない（欄の残りだけを見る）。
                try:
                    expected = skeleton.build(root, data, GAP_REASONS, made_by, version=min(form, skeleton.VERSION),
                                              debug=found, practices=compared, budget=budget) if form >= 2 else ""
                except (KeyError, TypeError, ValueError):   # 控えの形が読めない
                    found = None
                    expected = skeleton.build(root, data, GAP_REASONS, made_by, version=min(form, skeleton.VERSION),
                                              practices=compared, budget=budget)
                errors += skeleton.validate(body, expected)
                if debug.HEADING in body.splitlines():
                    if found is None:
                        notices.append("kiroku の不具合の候補の節は、控えが無いので、スクリプトが書いた行を照合していません。")
                    # 版13から、健康診断の欠けがあるのに「なし」だけの節を通さない（#41）。
                    bugs, unverified = debug.validate(root, body, {l.rstrip() for l in expected.splitlines()},
                                                      skeleton.FACTS_INTRO, explain_health=form >= 13)
                    errors += bugs
                    notices += unverified
            # 版6から、比べたハーネスの表のファイルも、一歩先の案と質問の手がかりに書ける。
            paths = skeleton.table_paths(root, data) if form >= 6 else None
            if form >= 4:
                errors += reportcheck.one_step(body, data['report_facts'], data['one_step_max'], paths,
                                               targets=practice_targets)
            if skeleton.version(body) >= 2:
                errors += citations.validate(root, body)
                unread, unchecked = reads.validate(root, body, legacy=form < 4)
                errors += unread
                notices = list(notices) + unchecked
            if form >= 5:
                known = clues(data) | set(paths or ()) | set(judged["ids"] if judged else ())
                asked, unverified = answers.validate(root, body, known, data['question_max'])
                errors += asked
                notices = list(notices) + unverified
            if form >= 13:   # 版13から。許可の案には、利用者が答えた質問が要る（未回答のまま案にしない）
                errors += answers.consent(body)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors, notices = ['レポートを検査できません：' + str(exc)], []
        for line in errors + notices:
            print(mask(line))
        if not errors:
            print('検証値、対象の型、スクリプトが書いた部分は記録と一致し、引用は元の会話・ファイルに実在します。'
                  '引用の解釈、本文の意味、提案の妥当性は別に確認してください。')
        return 1 if errors else 0
    # 期間の終わり。--until が無ければ、この振り返りの最初の集約で控えた時刻で切る（#41。period_end）。
    starting = args.require_agent and not (args.new_report or args.session or args.section)
    held = None if args.until else period_end(root, starting, now)
    for moment in ((held, now) if held else (now,)):
        if args.since == "last":
            since = since_last(root)
        else:
            since = parse_bound(args.since, moment) if args.since not in ("all", "") else None
        if since is None or moment is None or since < moment:
            break   # 期間の始まりが控えの時刻より後（日時を直接指定した、など）なら、控えを使わない
    held = held if moment is held else None
    until = parse_bound(args.until, now) if args.until else moment
    if args.session:
        since = clamp(root, since)
        if args.user_chars < 1 or args.reply_chars < 1:
            parser.error("user-chars と reply-chars は1以上にしてください")
        view = prompts.distill(root, args.session, since, until, args.user_chars, args.reply_chars)
        if view["status"] in ("ok", "partial_log"):
            prompts.record_shown(root, args.session, since, until)
        if args.json:
            json.dump(view, sys.stdout, ensure_ascii=False, indent=2, default=str)
            sys.stdout.write("\n")
        else:
            sys.stdout.write(render_session(view))
        return
    data = aggregate(root, since, until, args.by, args.prompts,
                     args.prompt_offset, args.prompt_limit)
    # 期間の終わりを、この回で控えたか（start）、控えから決めたか（held）。表示だけに使う。
    data["held"] = None if held is None else "start" if starting else "held"
    if args.new_report:
        return new_report(root, data, with_debug=args.debug)
    if args.json:
        json.dump(data, sys.stdout, ensure_ascii=False, indent=2, default=str)
        sys.stdout.write("\n")
    elif args.section:
        sys.stdout.write(render(data, args.prompts, section=args.section))
    else:
        budget = load_config(root)["retro_output_chars"]
        for cap in OUTPUT_CAPS:
            text = render(data, args.prompts, cap=cap)
            if len(text) <= budget:
                break
        sys.stdout.write(text)


if __name__ == "__main__":
    sys.exit(main())
