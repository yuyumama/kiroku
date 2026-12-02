"""実行せずに、単純なシェル入力から実コマンドを取り出す。

parse の対応は単一コマンド、先頭の cd DIR &&、末尾のリダイレクト。
heredoc・展開・パイプ・複合構文は推測せず None を返す。

解釈できない入力は捨てない。集約の見出し（key）は最初の区切りまで、
テストの検出（test_match）はコマンドの文面での照合に落とす。
"""
import os
import re
import shlex

TOKEN = re.compile(r'''\s*(?:(?P<op>&&|\|\||>>|>&|<&|[;&|<>()])|(?P<word>(?:[^\s'"\\;&|<>()]+|\\.|'[^']*'|"(?:\\.|[^"\\])*")+))''')


QUOTED = re.compile(r'''\\.|'[^']*'|"(?:\\.|[^"\\])*"''')
UNQUOTED_GLOB = re.compile(r'[*?\[{]')


def parse(command):
    if not isinstance(command, str) or any(c in command for c in ('\n', '\r', '$', '`')):
        return None
    parts, position, last_raw, last_end = [], 0, '', -1
    try:
        while position < len(command.rstrip()):
            match = TOKEN.match(command, position)
            if not match:
                return None
            position = match.end()
            if match.group('op'):
                if match.group('op') in ('>', '>>', '<', '>&', '<&') \
                        and last_raw.isdigit() and last_end == match.start('op'):
                    parts.pop()  # 空白なしの 2> だけがファイル記述子。echo 2 > は引数。
                parts.append(('op', match.group('op')))
                last_raw = ''
            else:
                raw = match.group('word')
                words = shlex.split(raw, comments=False)
                if len(words) != 1 or raw.startswith('#') or raw.startswith('~') \
                        or UNQUOTED_GLOB.search(QUOTED.sub('', raw)):
                    return None   # ファイル名の展開（*.txt、~/x、{a,b}）は、引用した文字列と意味が違う
                parts.append(('word', words[0]))
                last_raw, last_end = raw, match.end()
    except ValueError:
        return None
    directory = None
    if parts and parts[0] == ('word', 'cd'):
        count = 3 if len(parts) > 1 and parts[1] == ('word', '--') else 2
        if len(parts) <= count or parts[count] != ('op', '&&') or parts[count - 1][0] != 'word':
            return None
        directory = parts[count - 1][1]
        parts = parts[count + 1:]
    argv, index, redirected = [], 0, False
    while index < len(parts):
        kind, value = parts[index]
        if kind == 'word' and not redirected:
            argv.append(value)
            index += 1
            continue
        if kind != 'op' or value not in ('>', '>>', '<', '>&', '<&'):
            return None
        if index + 1 >= len(parts) or parts[index + 1][0] != 'word':
            return None
        redirected = True
        index += 2
    if not argv or '=' in argv[0]:
        return None
    return {'argv': argv, 'directory': directory}


CUTS = ('|', '||', ';', '&&', '&')


def first_command(command):
    """パイプや連結の手前までを解釈する。`npm run build 2>&1 | tail -20` は npm run build。"""
    line = (command or '').split('\n', 1)[0]
    position = 0
    while position < len(line.rstrip()):
        match = TOKEN.match(line, position)
        if not match:
            return None
        if match.group('op') in CUTS:
            parsed = parse(line[:match.start('op')])
            if parsed:
                return parsed
        position = match.end()
    return None


def key(command):
    """版10までの、失敗をまとめる見出し。作業場所の指定、リダイレクト、パイプ以降を除いた実コマンド。

    それでも解釈できない入力（展開を含むものなど）は、先頭の3語でまとめる。
    版11からの失敗の見出しは failure_key。この関数は、承認の見出しと、版10までのレポートの
    検査・追跡のために残す（見出しを変えると、以前のレポートの対象の型が数えられなくなる）。
    """
    parsed = parse(command) or first_command(command)
    if parsed:
        return shlex.join(parsed['argv'])
    return ' '.join((command or '').split()[:3])[:60]


# 版11からの失敗の見出し（failure_key）と、失敗でない終了（no_match）。
#
# 版10までの見出しは、解釈できない入力を「先頭の3語」でまとめていた。`cd <ワークツリー> && …` は
# フォルダの名前が見出しになり、ワークツリーごとに別の型に割れた。`export A=… && …` は代入が
# 見出しになり、値がレポートに出た。つないだコマンドは最初の部分で見出しを作るので、`sleep 90 && …`
# は「sleep 90」になった（2026-12 の利用者の報告）。
# 似た実装の Dippy（github.com/ldayton/Dippy。Claude Code の hook）は、つないだコマンドを部分ごとに
# 判定し、time や timeout などの前置きを外して中のコマンドを見る。ここでも、部分に分け、前置きを
# 外し、作業場所や環境を整えるだけの部分（cd、export など）を飛ばして、最初の意味のある部分で
# 見出しを作る。シェルを実行するわけではないので、解釈できない入力は推測しない。
ASSIGNMENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*=')
# 作業場所や環境を整えるだけの部分。見出しには使わない（これしか無いときだけ使う）。
SETUP = {'cd', 'pushd', 'popd', 'export', 'set', 'unset', 'source', '.', 'true', ':', 'sleep', 'echo', 'printf',
         'wait'}
# 終了コード1を返さないもの（`&&` の前にあっても、後ろの部分が実行されたと分かる）。
# cd と source は失敗して1を返すことがあるので、ここに入れない。
NEVER_FAIL = {'export', 'set', 'unset', 'true', ':', 'echo', 'printf', 'sleep'}
# 終了コード1が「一致なし」「違いあり」「偽」を表すもの。資料（2026-12 に確認）：
#   grep「0 if a line is selected, 1 if no lines were selected, and 2 if an error occurred」
#   （GNU grep の manual、Exit Status）。diff と cmp「0 if inputs are the same, 1 if different, 2 if trouble」、
#   test「EXPRESSION is true or false and sets exit status」（man7.org の diff(1)、cmp(1)、test(1)）。
#   rg（ripgrep）も、一致なしは1を返す（kiroku の判断。資料は読んでいない）。
NO_MATCH = {'grep', 'egrep', 'fgrep', 'zgrep', 'rg', 'diff', 'cmp', 'test', '['}
SHELLS = {'sh', 'bash', 'zsh', 'dash'}


def _word(raw):
    """(語, 確かな語か)。展開（$、`）やファイル名の展開を含む語は、実行するまで中身が決まらない。"""
    if raw == '[':
        return raw, True   # 単独の [ は test コマンド（閉じる ] の無い [ は、ファイル名の展開にならない）
    try:
        words = shlex.split(raw, comments=False)
    except ValueError:
        return raw, False
    unquoted = re.sub(r"'[^']*'", '', raw)   # 一重引用符の中の $ は展開されない
    if len(words) != 1 or raw.startswith('~') or '$' in unquoted or '`' in unquoted \
            or UNQUOTED_GLOB.search(QUOTED.sub('', raw)):
        return raw, False
    return words[0], True


def _segments(line):
    """1行のシェル入力を、[(直前の区切り, 語の並び)] に分ける。解釈できなければ None。

    リダイレクトとその先（`2>&1`、`> out.log`）は除く。括弧（サブシェル）は無視する。
    """
    segments, words, before, position = [], [], None, 0
    text, redirected, last_raw, last_end = line.rstrip(), False, '', -1
    while position < len(text):
        match = TOKEN.match(text, position)
        if not match:
            return None
        position = match.end()
        op = match.group('op')
        if op:
            if op in CUTS:
                segments.append((before, words))
                words, before, redirected = [], op, False
            elif op in ('>', '>>', '<', '>&', '<&'):
                if words and last_raw.isdigit() and last_end == match.start('op'):
                    words.pop()   # 空白なしの 2> の 2 はファイル記述子
                redirected = True
            last_raw = ''
            continue
        raw = match.group('word')
        last_raw, last_end = raw, match.end()
        if redirected:
            redirected = False   # リダイレクトの先
            continue
        words.append(_word(raw))
    segments.append((before, words))
    return segments


def _options(words, index, with_value):
    """index から続く `-` で始まる語を飛ばす。with_value の語は、次の語も飛ばす。"""
    while index < len(words) and words[index][0].startswith('-') and words[index][0] != '-':
        index += 2 if words[index][0] in with_value else 1
    return index


def _unwrap(words):
    """先頭の代入（NAME=値）と、ほかのコマンドを動かすだけの前置きを外した語の並び。

    前置きの書式（man7.org で確認）：`env [OPTION]... [-] [NAME=VALUE]... [COMMAND]`（引数を取るのは
    -u、-C、-a。-S は中の文字列を分けるので、外さない）、`timeout [OPTION]... DURATION COMMAND`
    （引数を取るのは -k、-s）、`nice [OPTION] [COMMAND]`（-n）、`setsid [options] program`（-c、-f、-w）。
    nohup と time（-p。/usr/bin/time の -f、-o）は、kiroku の判断で同じように外す。
    """
    index = 0
    while index < len(words):
        text, certain = words[index]
        if not certain:
            break
        if ASSIGNMENT.match(text):
            index += 1
            continue
        name = os.path.basename(text)
        if name == 'env':
            start = index
            index = _options(words, index + 1, ('-u', '--unset', '-C', '--chdir', '-a', '--argv0'))
            if any(w.startswith(('-S', '--split-string')) for w, _ in words[start + 1:index]):
                return words[start:]   # -S は、中の文字列を分けて動かす。外さずに env のまま見出しにする
            if index < len(words) and words[index][0] == '-':
                index += 1   # `env - COMMAND`（空の環境で動かす）
            continue
        if name == 'timeout':
            index = _options(words, index + 1, ('-k', '--kill-after', '-s', '--signal')) + 1   # DURATION
            continue
        if name == 'nice':
            index = _options(words, index + 1, ('-n', '--adjustment'))
            continue
        if name == 'setsid':
            index = _options(words, index + 1, ())
            continue
        if name == 'time':
            index = _options(words, index + 1, ('-f', '--format', '-o', '--output'))
            continue
        if name == 'nohup':
            index += 1
            continue
        break
    return words[index:]


def _program(words):
    return os.path.basename(words[0][0]) if words and words[0][1] else None


def _hide(text):
    """`名前=値` の値を `…` にする。見出しに、環境の値（アカウント番号など）を出さない。"""
    return text.split('=', 1)[0] + '=…' if ASSIGNMENT.match(text) else text


def _heading(words):
    """語の並びを見出しにする。`名前=値` の値は出さない。

    展開（`$X`、`*.txt`）を含む語は、書かれたままにする。`ls $A` と `ls $B`、`*.txt` と `'*.txt'` は、
    意味の違う実行なので、同じ見出しにしない。
    """
    return ' '.join(_hide(text) if ASSIGNMENT.match(text) else shlex.quote(text) if certain else text
                    for text, certain in words)


def failure_key(command, _depth=0):
    """版11からの、失敗をまとめる見出し。

    つないだコマンドは部分に分け、先頭の代入と前置き（env、timeout、nohup、setsid、time、nice）を外し、
    作業場所や環境を整えるだけの部分（cd、export、sleep など）を飛ばした、最初の部分の語の並び。
    リダイレクトは除く。`sh -c '…'` は中のコマンドで作る。代入の値は見出しに入れない。
    解釈できない入力は、先頭の作業場所の指定と代入を外した、先頭の3語でまとめる。
    """
    text = (command or '').replace('\\\n', ' ')
    line = text.split('\n', 1)[0]
    segments = _segments(line)
    if segments is None:
        rest = re.sub(r'^\s*(?:(?:cd\s+\S+|export\s+[^;&|]*)\s*(?:&&|;)\s*)+', '', line)
        words = rest.split()
        while words and ASSIGNMENT.match(words[0]):
            words.pop(0)
        return ' '.join(_hide(word) for word in words[:3])[:60]
    setup = None
    for _, words in segments:
        rest = _unwrap(words)
        if not rest:
            continue
        program = _program(rest)
        if program in SHELLS and _depth < 2 and len(rest) >= 3 and rest[1][0] in ('-c', '-lc', '-ec') \
                and rest[2][1]:
            return failure_key(rest[2][0], _depth + 1)
        if program in SETUP:
            setup = setup or rest
            continue
        return _heading(rest)
    return _heading(setup) if setup else ' '.join(line.split()[:3])[:60]


def no_match(command, exit_code):
    """終了コードが「一致なし」「違いあり」「偽」を表すだけで、失敗ではないか。

    bash の決まり（man7.org の bash(1)、2026-12 に確認）：`;` でつないだときと、AND・OR のつながりの
    終了コードは「the exit status of the last command executed」。`&&` の後ろは、前が0のときだけ実行される。
    パイプの終了コードは最後のコマンドのものだが、pipefail が有効だと、右端の0でないものになる。
    Kiro のシェルで pipefail が有効かは確かめていないので、パイプの中の grep は判定しない。
    `cd X && grep …` も、cd の失敗（1）と見分けられないので判定しない。どちらも、これまでどおり失敗に数える。
    """
    if exit_code != 1:
        return False
    text = (command or '').replace('\\\n', ' ').strip()
    if not text or '\n' in text:
        return False
    segments = [(before, words) for before, words in _segments(text) or () if words]   # 末尾の `;` などを除く
    if not segments:
        return False
    pipelines = []   # [(直前の区切り, [語の並び, …])]。パイプでつながった部分を1つにまとめる
    for before, words in segments:
        if before == '|' and pipelines:
            pipelines[-1][1].append(words)
        else:
            pipelines.append((before, [words]))
    before, last = pipelines[-1]
    if len(last) != 1:
        return False
    rest = _unwrap(last[0])
    program = _program(rest)
    if program == 'git':
        sub = next((w for w, _ in rest[1:] if not w.startswith('-')), None)
        if sub != 'grep':
            return False
    elif program not in NO_MATCH:
        return False
    if before in (None, ';', '&', '||'):
        return True   # 最後の部分は実行され、その終了コードが全体の終了コード
    index = len(pipelines) - 2   # before は '&&'。前の部分がすべて失敗しないものなら、最後の部分も実行された
    while index >= 0:
        prior_before, prior = pipelines[index]
        if len(prior) != 1 or _program(_unwrap(prior[0])) not in NEVER_FAIL:
            return False
        if prior_before != '&&':
            return True
        index -= 1
    return True


def invocation(command, through_pipes=False):
    """テスト検出に使う起動先。echo や検索の引数をランナーと誤認しない。

    through_pipes は、パイプや連結の手前のコマンドを起動先とみなす（`pytest | tail -20` は pytest）。
    要約表示だけで使う。記録の照合（test_match）は、これまでどおり使わない。
    """
    parsed = parse(command) or (first_command(command) if through_pipes else None)
    if not parsed:
        return None
    argv = parsed['argv']
    name = os.path.basename(argv[0].replace('\\', '/'))
    count = 1
    if re.fullmatch(r'(?:python(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?', name):
        index = 1
        while index < len(argv) and argv[index] in ('-3', '-B', '-u', '-I', '-E', '-s', '-S'):
            index += 1
        if index >= len(argv) or argv[index] in ('-c', '-'):
            return None
        count = index + (2 if argv[index] == '-m' else 1)
        if count > len(argv) or (argv[index].startswith('-') and argv[index] != '-m'):
            return None
    elif name in ('make', 'npm', 'pnpm', 'yarn', 'npx', 'cargo', 'go'):
        count = min(len(argv), 3 if len(argv) > 1 and argv[1] == 'run' else 2)
    return shlex.join(argv[:count])


def test_match(command, config):
    """テストの検出設定と照合する。(設定, 照合のしかた) を返す。

    'invocation'：起動先（プログラム、スクリプト、タスク名）で一致した。
    'text'：起動先では照合できず、コマンドの文面で一致した。パイプ、uv run などの前置き、
            展開を含む実行のほか、テスト名への言及もここに入る。結果を取り込むのは、
            実行の前後でレポートが変わったときだけ。
    """
    if not isinstance(command, str):
        return None, None
    target = invocation(command)
    for how, text in (('invocation', target), ('text', command)):
        if text is None:
            continue
        for entry in config['tests']:
            if re.search(entry.get('match', '(?!)'), text):
                return entry, how
    return None, None


def test_entry(command, config):
    return test_match(command, config)[0]


def own_script(command):
    target = invocation(command)
    parsed = parse(target) if target else None
    if not parsed:
        return None
    argv = parsed['argv']
    if len(argv) < 2 or not re.fullmatch(r'python(?:\d+(?:\.\d+)*)?|py', os.path.basename(argv[0])):
        return None
    path = argv[-1].replace('\\', '/')
    prefix = '.kiro/skills/kiroku-retro/scripts/'
    if path.startswith(prefix) and '/' not in path[len(prefix):]:
        return path[len(prefix):]
    return None
