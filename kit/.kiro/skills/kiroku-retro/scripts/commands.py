"""実行せずに、単純なシェル入力から実コマンドを取り出す。

parse の対応は単一コマンド、先頭の cd DIR &&、末尾のリダイレクト。
heredoc・展開・パイプ・複合構文は推測せず None を返す。

解釈できない入力は捨てない。集約の見出し（key）は最初の区切りまで、
テストの検出（test_match）はコマンドの文面での照合に落とす。
"""
import hashlib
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


# 実行される1つずつのコマンドへの分け方（split）。承認の区分（approvals）に使う。実行はしない。
# 決まりは bash(1)（man7.org、2026-12 に確認）と、手元の bash 5.2 で確かめた：
#   - 改行は `;` と同じくコマンドを区切る。引用の外の `\` と改行は、行の続き（一重引用符の中では続きにならない）。
#   - 語の頭の `#` から行末までは注釈。語の途中の `#`（`a#b`）は注釈ではない。
#   - `<<WORD`・`<<-WORD` の中身は、その行の次の行から、WORD だけの行まで。`<<-` は行頭のタブを除いて比べる。
#     WORD は引用を外して比べる（`<<'EOF'`、`<<"E"F`）。1行に2つあれば、順に読む。中身はコマンドとして読まない。
#   - `<<<WORD` と `< FILE` は標準入力に渡す。`>`、`>>`、`>|`、`&>`、`&>>`、`<>`、`>&FILE` はファイルに書く。
#     数字や `-` に向けた `>&`（`2>&1`）は、ファイル記述子の付け替えで、ファイルには書かない。
#   - `$(…)`、`` `…` ``、`<(…)`、`>(…)` の中は、別のコマンドとして実行される。
# Kiro の資料（Permissions）は、つないだコマンドを `;`、`&&`、`||`、`|` で分けると書く。改行、リダイレクト、
# heredoc、置換を Kiro がどう扱うかは書かれていない（未検証）。
SPLIT_OPERATORS = ('&>>', '<<<', '<<-', ';;&', '&&', '||', ';;', ';&', '|&', '<<', '>>', '&>', '>&', '<&', '>|',
                   '<>', ';', '&', '|', '<', '>', '(', ')')
REDIRECTS = {'&>>', '<<<', '<<-', '<<', '>>', '&>', '>&', '<&', '>|', '<>', '<', '>'}
DEVICES = re.compile(r'/dev/(?:null|stdout|stderr|tty|fd/\d+)\Z')
FD = re.compile(r'\d+|\{[A-Za-z_][A-Za-z0-9_]*\}')
RESERVED = {'!', '{', '}', 'if', 'then', 'else', 'elif', 'fi', 'do', 'done', 'while', 'until', 'esac'}
HEADERS = {'for', 'select', 'case', 'function'}   # コマンドを動かさない、構文の頭
MAX_DEPTH = 8   # 置換の入れ子を読む深さ。これより深い置換は、中を読まずに「解釈できない」とする


def split(text):
    """シェル入力を、実行される1つずつのコマンドに分ける。

    戻り値は、部分の一覧。部分は {"words": [(語, 確かな語か)], "writes": [書き込む先], "stdin": 標準入力に
    何かを渡すか（heredoc、here-string、`<`）, "before": 直前の区切り（最初は None、改行は "\\n"）,
    "nested": 置換（`$(…)` など）の中か, "header": for・case などの頭か, "opaque": 中を読めなかったか,
    "heredoc": heredoc で中身を渡すか, "bodies": heredoc の中身（文字列の一覧。コマンドとしては読まない）,
    "after": 部分を閉じた区切り（最後は None。版13から）}。
    リダイレクトとその先は、語に入れない。予約語（if、then、do、! など）は外す。
    閉じない引用や heredoc は、入力の終わりまでを読む（捨てない）。置換の中の部分は、最後に並べる。
    """
    lexer = _Lexer(text or '', 0)
    lexer.run(None)
    return lexer.parts + lexer.nested


class _Lexer:
    def __init__(self, text, depth, heredocs=None):
        self.text, self.i, self.depth = text, 0, depth
        self.parts, self.nested, self.closing, self.current = [], [], None, None
        self.heredocs = [] if heredocs is None else heredocs   # [(区切りの語, 行頭のタブを除くか, 書いた部分)]

    @staticmethod
    def _part(before):
        return {'words': [], 'raw': [], 'writes': [], 'stdin': False, 'before': before, 'nested': False,
                'header': False, 'opaque': False, 'heredoc': False, 'bodies': [], 'in_header': False}

    def run(self, closing):
        """入力の終わりか、閉じる文字（closing）まで読む。"""
        part, paren, self.closing = self._part(None), 0, closing
        text = self.text
        while True:
            self.current = part   # 置換の中の部分が、どの部分の語に書かれたか（for の頭か）を見るのに使う
            while self.i < len(text) and (text[self.i] in ' \t\r' or text.startswith('\\\n', self.i)):
                self.i += 2 if text[self.i] == '\\' else 1
            if self.i >= len(text):
                break
            char = text[self.i]
            if char == '\n':
                self.i += 1
                self._bodies()
                part = self._cut(part, '\n')
                continue
            if char == '#':   # 語の頭の # から行末までは注釈
                end = text.find('\n', self.i)
                self.i = len(text) if end < 0 else end
                continue
            if (closing == '`' and char == '`') or (closing == ')' and char == ')' and not paren):
                self.i += 1
                break
            if char in '<>' and text.startswith('(', self.i + 1):   # プロセス置換 <(…)。語として読む
                self._add(part, *self._word())
                continue
            operator = next((op for op in SPLIT_OPERATORS if text.startswith(op, self.i)), None)
            if operator in REDIRECTS:
                self.i += len(operator)
                self._redirect(part, operator)
                continue
            if operator:
                self.i += len(operator)
                if operator == '(':
                    paren += 1
                elif operator == ')' and paren:
                    paren -= 1
                part = self._cut(part, operator)
                continue
            start = self.i
            word = self._word()
            if self.i == start:
                self.i += 1   # 読めない文字（念のため。先に進まずに止まらないように）
                continue
            if self.i < len(text) and text[self.i] in '<>' and FD.fullmatch(text[start:self.i]):
                continue   # 空白なしの 2> の 2 はファイル記述子（次の回で、リダイレクトとして読む）
            self._add(part, *word)
        self._cut(part, None)

    @staticmethod
    def _add(part, literal, certain, raw):
        part['words'].append((literal if certain else raw, certain))
        part['raw'].append(raw)

    def _cut(self, part, operator):
        """部分を閉じ、次の部分を始める。"""
        while part['words'] and part['raw'][0] in RESERVED:
            part['words'].pop(0)
            part['raw'].pop(0)
        if part['raw'] and part['raw'][0] in HEADERS:
            part['header'] = True
        if part['words'] or part['writes'] or part['stdin'] or part['opaque']:
            del part['raw']
            part['after'] = operator   # 部分を閉じた区切り。`&` なら裏に回した（background_test。#39）
            self.parts.append(part)
        return self._part(operator)

    def _bodies(self):
        """改行の後に、その行で始めた heredoc の中身を読む。コマンドとしては読まず、heredoc を書いた部分の
        bodies に足す（失敗の見出しが、中身の識別値を作るのに使う）。"""
        while self.heredocs:
            delimiter, tabs, owner = self.heredocs.pop(0)
            body = []
            while self.i < len(self.text):
                end = self.text.find('\n', self.i)
                line = (self.text[self.i:] if end < 0 else self.text[self.i:end]).rstrip('\r')
                self.i = len(self.text) if end < 0 else end + 1
                if (line.lstrip('\t') if tabs else line) == delimiter:
                    break
                body.append(line.lstrip('\t') if tabs else line)
            owner['bodies'].append('\n'.join(body))

    def _redirect(self, part, operator):
        while self.i < len(self.text) and self.text[self.i] in ' \t':
            self.i += 1
        if self.i >= len(self.text) or self.text[self.i] in '\n;&|()' or \
                (self.text[self.i] in '<>' and not self.text.startswith('(', self.i + 1)):
            return   # 先の無いリダイレクト（解釈できない入力）。何も書かないとみなす
        literal, certain, raw = self._word()
        if operator in ('<<', '<<-'):
            self.heredocs.append((literal, operator == '<<-', part))
            part['stdin'] = part['heredoc'] = True
        elif operator in ('<<<', '<'):
            part['stdin'] = True
        elif operator == '<&' or (operator == '>&' and re.fullmatch(r'\d+-?|-', literal)):
            pass   # ファイル記述子の付け替え・閉じ（2>&1、<&3、>&-）
        elif not (certain and DEVICES.match(literal)):
            part['writes'].append(literal if certain else raw)

    def _word(self):
        """1語を読む。(引用を外した文字列, 確かな語か, 書かれたままの文字列)。

        展開（$、`、ファイル名の展開、~）を含む語は、実行するまで中身が決まらないので、確かな語にしない。
        置換の中のコマンドは、別の部分として nested に足す。
        """
        text, start, out, certain = self.text, self.i, [], True
        while self.i < len(text):
            char = text[self.i]
            if char in ' \t\r\n;&|()' or (char == '`' and self.closing == '`'):
                break
            if char in '<>':
                if not text.startswith('(', self.i + 1):
                    break
                self.i += 2
                self._substitute(')')
                certain = False
                continue
            if char == '\\':
                if text.startswith('\n', self.i + 1):
                    self.i += 2   # 行の続き
                    continue
                out.append(text[self.i + 1:self.i + 2])
                self.i += 2
                continue
            if char == "'":
                end = text.find("'", self.i + 1)
                end = len(text) if end < 0 else end
                out.append(text[self.i + 1:end])
                self.i = end + 1
                continue
            if char == '"':
                self.i += 1
                while self.i < len(text) and text[self.i] != '"':
                    inner = text[self.i]
                    if inner == '\\' and self.i + 1 < len(text):
                        following = text[self.i + 1]
                        if following != '\n':
                            out.append(following if following in '$`"\\' else inner + following)
                        self.i += 2
                    elif inner in '$`':
                        certain = False
                        out.append(self._expansion())
                    else:
                        out.append(inner)
                        self.i += 1
                self.i += 1
                continue
            if char in '$`':
                if char == '$' and text.startswith("$'", self.i):   # $'…'（ANSI-C の引用）
                    end = self.i + 2
                    while end < len(text) and text[end] != "'":
                        end += 2 if text[end] == '\\' else 1
                    out.append(text[self.i:end + 1])
                    self.i = end + 1
                    certain = False
                    continue
                out.append(self._expansion())
                certain = False
                continue
            if char in '*?[{' or (char == '~' and self.i == start):
                certain = False
            out.append(char)
            self.i += 1
        raw = text[start:self.i]
        if raw in ('[', '[[', ']]', '{', '}'):
            certain = True   # 単独の [ は test コマンド。{ } は予約語
        return ''.join(out), certain, raw

    def _expansion(self):
        """$ か ` で始まる展開を読み、書かれたままの文字列を返す。コマンドの置換は、中を別の部分として読む。"""
        text, start = self.text, self.i
        if text[self.i] == '`':
            self.i += 1
            self._substitute('`')
        elif text.startswith('$((', self.i):   # 算術式。コマンドではない
            depth, self.i = 0, self.i + 1
            while self.i < len(text):
                depth += {'(': 1, ')': -1}.get(text[self.i], 0)
                self.i += 1
                if depth == 0:
                    break
        elif text.startswith('$(', self.i):
            self.i += 2
            self._substitute(')')
        elif text.startswith('${', self.i):
            depth = 0
            while self.i < len(text):
                depth += {'{': 1, '}': -1}.get(text[self.i], 0)
                self.i += 1
                if depth == 0:
                    break
        else:
            match = re.compile(r'\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])?').match(text, self.i)
            self.i = match.end()
        return text[start:self.i]

    def _substitute(self, closing):
        """置換の中を、別のコマンドとして読む。深すぎるときは、中を読まずに「解釈できない」部分にする。

        for・case などの頭に書いた置換（`for x in $(seq 3)`）の中の部分には、in_header を付ける。
        """
        owner = self.current
        header = owner is not None and next((r for r in owner.get('raw', ()) if r not in RESERVED), None) in HEADERS
        inner = _Lexer(self.text, self.depth + 1, self.heredocs)
        inner.i = self.i
        if self.depth + 1 > MAX_DEPTH:
            depth = 1
            while inner.i < len(self.text) and depth:
                char = self.text[inner.i]
                if closing == ')':
                    depth += {'(': 1, ')': -1}.get(char, 0)
                elif char == '`':
                    depth = 0
                inner.i += 1
            part = self._part(None)
            part.update(opaque=True, nested=True, in_header=header)
            del part['raw']
            self.nested.append(part)
        else:
            inner.run(closing)
            for part in inner.parts + inner.nested:
                part['nested'] = True
                part['in_header'] = part['in_header'] or header
                self.nested.append(part)
        self.i = inner.i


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


# 版13からの失敗の見出し（#41）。版11〜版12の見出しは commands_v12.py に残してある（台帳の対象の型を、
# そのころの見出しで数えるため）。split で読むので、改行・heredoc・置換の中を読める。
# heredoc や改行を含む -c・-e でスクリプトを渡す実行は、版12まで、中身が違ってもプログラム名だけの見出し
# （`python3 -`、`node -e 'const`）にまとまり、回数の多い1つの型に見えた。似た実装の Sentry
# （docs.sentry.io の Event grouping と Fingerprint rules。2026-12 に確認）は、同じ指紋（fingerprint）の
# イベントだけを1つの問題にまとめる。ここでも、インタープリターに渡したスクリプトの中身は、中身の識別値で
# 分け、同じ中身の失敗だけを1つの型にする。コードではない引数（git commit -m のメッセージなど）の改行を含む
# 値は、識別値を付けずに … にする（同じコマンドの失敗として、まとめたままにする）。
INTERPRETER = re.compile(r'(?:python|pypy)(?:\d+(?:\.\d+)*)?(?:\.exe)?|node(?:js)?|ruby|perl|php|bun|deno|R|Rscript'
                         r'|lua(?:jit)?|osascript|pwsh|powershell|g?awk|mawk|nawk|jq|psql|mysql|sqlite3|duckdb')
CONDITIONS = {'[', '[[', 'test'}   # if の条件など。偽で終わることは失敗ではないので、ほかに無いときだけ見出しにする
# 中身の識別値（SHA-256 の16進）の桁数。見出しは台帳の対象の型になるので、設定では変えない
# （変えると、採用した案の対象の型が数えられなくなる）。
DIGEST_CHARS = 8


def _digest(text):
    return hashlib.sha256(text.replace('\r\n', '\n').encode('utf-8', 'replace')).hexdigest()[:DIGEST_CHARS]


def _shown(rest, part):
    """部分の語の並びを、失敗の見出しにする（版13から）。

    改行を含む引数と heredoc の中身は、本文を見出しに出さない。インタープリター（python、node など）に
    渡したものは、中身の識別値を付けて分ける（`node -e …（中身 1a2b3c4d）`、`python3 - <<…（中身 …）`）。
    """
    code = INTERPRETER.fullmatch(_program(rest) or '') is not None
    words = [(('…（中身 %s）' % _digest(text) if code else '…'), False) if '\n' in text else (text, certain)
             for text, certain in rest]
    heading = _heading(words)
    if part['heredoc']:
        heading += ' <<…（中身 %s）' % _digest('\n'.join(part['bodies'])) if code else ' <<…'
    return heading


def _shell_input(rest, part):
    """シェルに渡したコマンドの文字列。`sh -c '…'`（-c、-lc、-ec）か、heredoc で渡した中身。無ければ None。"""
    if len(rest) >= 3 and rest[1][0] in ('-c', '-lc', '-ec') and rest[2][1]:
        return rest[2][0]
    if part['heredoc'] and all(text.startswith('-') for text, _ in rest[1:]):
        return '\n'.join(part['bodies'])   # `bash <<'EOF'`、`sh -s <<EOF`：中身をシェルが読んで実行する
    return None


def failure_key(command, _depth=0):
    """版13からの、失敗をまとめる見出し（#41）。

    split で部分に分ける。部分の先頭の代入（展開を含む値も）と前置き（env、timeout、nohup、setsid、time、nice）を
    外し、作業場所や環境を整えるだけの部分（cd、export、sleep など）、条件（[、test）、for・case などの頭を飛ばした、
    最初の部分の語の並び。置換の外の部分を先に見て、無ければ置換の中（for の頭の中は除く）、それも無ければ
    作業場所や条件の部分を使う。`COUNT=$(ls | wc -l); node …` は node、`V=$(git rev-parse HEAD)` は git、
    `for x in $(seq 3); do make $x; done` は make になる。リダイレクトは除く。`sh -c '…'` と、heredoc で中身を
    渡したシェルは、中のコマンドで作る。代入の値は見出しに入れない。heredoc と、改行を含む引数は、本文を出さない。
    """
    parts = split(command)
    later = []
    for inside in (False, True):
        for part in parts:
            if part['nested'] != inside or part['header'] or part['opaque'] or part['in_header']:
                continue
            words = part['words']
            index = 0
            while index < len(words) and ASSIGNMENT.match(words[index][0]):
                index += 1
            rest = _unwrap(words[index:])
            if not rest:
                continue
            program = _program(rest)
            if program in SHELLS and _depth < 2:
                inner = _shell_input(rest, part)
                if inner is not None:
                    return failure_key(inner, _depth + 1)
            if program in SETUP or program in CONDITIONS:
                later.append((rest, part))
                continue
            return _shown(rest, part)
    if later:
        return _shown(*later[0])
    words = (command or '').split()
    return ' '.join(_hide(word) for word in words[:3])[:60]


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
    count = _target_size(parsed['argv'])
    return shlex.join(parsed['argv'][:count]) if count else None


def _target_size(argv):
    """起動先に使う、先頭の語の数。プログラム名、`python -m モジュール`、npm などはタスク名まで。決められなければ 0。"""
    name = os.path.basename(argv[0].replace('\\', '/'))
    count = 1
    if re.fullmatch(r'(?:python(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?', name):
        index = 1
        while index < len(argv) and argv[index] in ('-3', '-B', '-u', '-I', '-E', '-s', '-S'):
            index += 1
        if index >= len(argv) or argv[index] in ('-c', '-'):
            return 0
        count = index + (2 if argv[index] == '-m' else 1)
        if count > len(argv) or (argv[index].startswith('-') and argv[index] != '-m'):
            return 0
    elif name in ('make', 'npm', 'pnpm', 'yarn', 'npx', 'cargo', 'go'):
        count = min(len(argv), 3 if len(argv) > 1 and argv[1] == 'run' else 2)
    return count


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


# 版13から（#39）。テストの実行かを見分けるための起動先（runs_test）と、裏に回した実行（background_test）。
#
# 記録の照合（test_match）は、起動先で一致しないと、コマンドの文面で照合する（matched: text）。`echo pytest`
# のような言及を実行と取り違えないためだが、`poetry run pytest`、`timeout 600 pytest`、`pytest | tail`、
# `cd a && pnpm exec vitest run` のような、よくある実行も文面だけの一致になり、結果を取り込めないと、
# テストの実行に数えなかった。集約は、ここで決めた起動先が設定の match に当たる実行を、テストの実行に数える。
# 記録の形は変えないので、更新の前の記録も、同じ決まりで読み直せる。読み方：
#   - コマンドを、シェルと同じく部分に分け（split）、つないだコマンド（`&&`、`;`、改行）とパイプの各部分を見る。
#     置換（`$(…)`）の中と、for・case などの頭は見ない。
#   - 各部分の前置き（_unwrap の前置きと stdbuf）と、ほかのコマンドを動かすだけのランナーを外して、起動先を決める。
#     外す前の起動先（記録の照合と同じもの）と、ランナーの名前と起動先をつないだもの（`uv run pytest`）でも照合する。
#     ランナーのオプションの値（`--with pytest-cov`）は、照合に使わない。
#   - 書式は、それぞれの資料で確かめた（2026-12）。
#       uv run：「uv run [OPTIONS] [COMMAND]」「All options to uv must be provided before the command」
#         （docs.astral.sh/uv/reference/cli/#uv-run）。uvx：「uvx is provided as a convenient alias for uv tool run」。
#         `--from`、`--with`（`-w`）、`--python`（`-p`）、`--with-requirements`、`--with-editable` が値を取る（同 #uv-tool-run）。
#         値を取るオプションの一覧は、資料の一覧から写した（逐語で確かめたのは一部）。
#       poetry run：全体のオプションの `-C`（`--directory`）と `-P`（`--project`）が値を取る（python-poetry.org/docs/cli/）。
#       pdm run：`--venv`、`--env`、`--env-file`、`--working-dir`、`-p`（`--project`）、`-k`（`--skip`）が値を取る
#         （pdm-project.org/latest/reference/cli/）。
#       pnpm exec：オプションは exec の前にも後にも置ける。`--filter`（`-F`）と `--resume-from` が値を取る。`-c`
#         （`--shell-mode`）は中をシェルで動かすので、外さない（pnpm.io/cli/exec）。
#       bunx：「bunx [flags] <package>[@version] [args]」。`-p`（`--package`）と `--cwd` が値を取る（bun.sh/docs/cli/bunx）。
#       npx、npm exec：`--package`（`-p`）、`-c`（`--call`）、npm exec の `-w`（`--workspace`）が値を取る。`-c` の値は
#         シェルで動かす文字列なので、照合に使わない（docs.npmjs.com/cli/v10/commands/npx、npm-exec）。
#       stdbuf：「stdbuf OPTION... COMMAND」。`-i`、`-o`、`-e` が MODE を取る（man7.org の stdbuf(1)）。
#     値を取ることを知らないオプション（`--exclude-newer 2026-01-01` など）は、値を起動先と読む。起動先が当たらず、
#     数え漏れになるだけで、言及を実行と取り違えることはない。`command`、`noglob`、オプションの無い `xargs`
#     （Claude Code の権限の資料は外す）は、書式を資料で確かめられなかったので外さない（bash の説明書の頁を読めなかった）。
#   - 似た実装：rtk（github.com/rtk-ai/rtk）のイシュー 1205 は、`uv run` と `uvx` を外して中のコマンドを見る案で、
#     `--`、`--with`、`uvx --from`、入れ子（`uv run uv run`）を考える場合に挙げる。ここでも入れ子は外す（MAX_DEPTH まで）。
#     Claude Code の権限の規則（code.claude.com/docs/en/permissions）は、`npx` や `devbox run` などのランナーを外さない。
#     外すと、許可が中のコマンドすべてに広がるため。ここは許可を出さず、実行を数えるだけなので外す。承認の区分
#     （approvals）は、これまでどおりランナーを外さない。
UV_VALUES = ('--with', '-w', '--with-editable', '--with-requirements', '--python', '-p', '--directory', '--project',
             '--package', '--extra', '--no-extra', '--group', '--no-group', '--only-group', '--env-file', '--index',
             '--index-url', '-i', '--default-index', '--extra-index-url', '--find-links', '-f', '--cache-dir',
             '--config-file', '--color', '--exclude-newer', '--prerelease', '--resolution', '--upgrade-package', '-P',
             '--reinstall-package', '--refresh-package', '--config-setting', '-C', '--python-platform', '--link-mode',
             '--keyring-provider', '--index-strategy', '--allow-insecure-host', '--from', '--constraints', '-c',
             '--overrides', '--build-constraints', '-b')
# 名前：(動かすサブコマンド（無ければ空）, サブコマンドの前で値を取るオプション, 後で値を取るオプション,
#        中をシェルで動かすので外さないオプション)
RUNNERS = {
    'uv': ((('run',), ('tool', 'run')), UV_VALUES, UV_VALUES, ()),
    'uvx': ((), (), UV_VALUES, ()),
    'poetry': ((('run',),), ('-C', '--directory', '-P', '--project'), ('-C', '--directory', '-P', '--project'), ()),
    'pdm': ((('run',),), ('-p', '--project'),
            ('--venv', '--env', '--env-file', '--working-dir', '-p', '--project', '-k', '--skip'), ()),
    'pnpm': ((('exec',),), ('--filter', '-F', '--resume-from'), ('--filter', '-F', '--resume-from'),
             ('-c', '--shell-mode')),
    'bunx': ((), (), ('-p', '--package', '--cwd'), ()),
    'npx': ((), (), ('--package', '-p', '-c', '--call'), ()),
    'npm': ((('exec',),), (), ('--package', '-p', '-c', '--call', '-w', '--workspace'), ()),
}
STDBUF_VALUES = ('-i', '--input', '-o', '--output', '-e', '--error')


def _runner(words):
    """ほかのコマンドを動かすだけのランナー（と stdbuf）を1つ外した語の並びと、ランナーの名前。外せなければ None。"""
    name = _program(words)
    if name == 'stdbuf':
        return words[_options(words, 1, STDBUF_VALUES):], None
    if name not in RUNNERS:
        return None
    subcommands, before, after, shell = RUNNERS[name]
    index, label = (_options(words, 1, before) if subcommands else 1), [name]
    if subcommands:
        for subcommand in subcommands:
            here = words[index:index + len(subcommand)]
            if [word for word, _ in here] == list(subcommand) and all(certain for _, certain in here):
                index += len(subcommand)
                label += list(subcommand)
                break
        else:
            return None   # ほかのサブコマンド（uv add、npm install など）は、コマンドを動かさない
    start = index
    index = _options(words, index, after)
    if any(word.split('=', 1)[0] in shell for word, _ in words[1:index]):
        return None
    if any(word == '--' for word, _ in words[start:index]):
        # `--` の後ろはコマンド。`--` より後ろの `-` で始まる語は、コマンドのもの
        index = start + [word for word, _ in words[start:]].index('--') + 1
    return words[index:], ' '.join(label)


def _part_targets(words):
    """部分の語の並びから、照合に使う起動先の候補。"""
    found, chain = [], []
    for _ in range(MAX_DEPTH):
        words = _unwrap(words)
        if not words or not words[0][1]:
            break
        size = _target_size([word for word, _ in words])
        if not size:
            break
        target = shlex.join(word for word, _ in words[:size])
        found.append(target)
        inner = _runner(words)
        if inner is None:
            if chain:
                found.append(' '.join(chain + [target]))
            break
        words, label = inner
        if label:
            chain.append(label)
    return found


def _search(pattern, text):
    try:
        return re.search(pattern, text) is not None
    except (re.error, TypeError):
        return False


def _runs(part, patterns):
    return any(_search(pattern, target) for target in _part_targets(part['words']) for pattern in patterns)


def runs_test(command, patterns):
    """コマンドに、設定の match（patterns）に当たるテストの実行があるか。前置きとランナーを外した起動先で照合する。"""
    if not isinstance(command, str):
        return False
    return any(_runs(part, patterns) for part in split(command) if not (part['nested'] or part['header']))


def background_test(command, patterns):
    """末尾の `&` で裏に回した部分（パイプでつないだ全体）に、テストの実行があるか。

    後ろに wait があれば、シェルは終わりを待つので、裏とはみなさない。`( … ) &` のように括弧で囲んで裏に回したものは
    見分けない（未対応）。
    """
    if not isinstance(command, str) or '&' not in command:
        return False
    pending, pipeline = False, []
    for part in split(command):
        if part['nested']:
            continue
        pipeline.append(part)
        if part['after'] in ('|', '|&'):
            continue
        if part['after'] == '&' and any(_runs(member, patterns) for member in pipeline):
            pending = True
        elif _program(_unwrap(part['words'])) == 'wait':
            pending = False
        pipeline = []
    return pending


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
