"""版11〜版12の失敗の見出し（failure_key）。このファイルは変えない。

版13で、失敗の見出しの作り方を変えた（commands.failure_key。#41）。heredoc や改行を含む -c・-e で
中身を渡すスクリプトを、中身の識別値で分け、代入だけの部分（`COUNT=$(…)`）と for の頭を飛ばす。
台帳の対象の型（tool:… など）は見出しの文字列なので、版11〜版12のレポートの検査と、その対象の型の
追跡には、そのころの見出しが要る。そのころの commands.py の関数を、ここにそのまま写した
（commands.py の関数を後で直しても、ここは変わらない）。
"""
import os
import re
import shlex

TOKEN = re.compile(r'''\s*(?:(?P<op>&&|\|\||>>|>&|<&|[;&|<>()])|(?P<word>(?:[^\s'"\\;&|<>()]+|\\.|'[^']*'|"(?:\\.|[^"\\])*")+))''')

QUOTED = re.compile(r'''\\.|'[^']*'|"(?:\\.|[^"\\])*"''')
UNQUOTED_GLOB = re.compile(r'[*?\[{]')

CUTS = ('|', '||', ';', '&&', '&')
ASSIGNMENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*=')
SETUP = {'cd', 'pushd', 'popd', 'export', 'set', 'unset', 'source', '.', 'true', ':', 'sleep', 'echo', 'printf',
         'wait'}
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
