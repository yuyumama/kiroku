"""承認の記録：開発のセッションで、人が承認画面に答えた呼び出しを数え、許可の規則の候補を出す。

ログの形（Kiro CLI 3.3.0 と 3.5.0 で実測。docs/retro/verification.md）：
  承認画面に答えると、interaction_resolved が残る。
    承認（Allow）            outcome=selected、selectedOption=accept
    規則にして承認（Always allow）  outcome=selected、selectedOption=always-accept（3.5.0。
                             _meta.kiro.consentOutcome に scope と applied）
    拒否（Deny）             outcome=selected、selectedOption=reject
    取り消し（Escape など）   outcome=cancelled（selectedOption のキーが無い）
  3.3.0 では呼び出し（tool_call）と toolCallId が同じだったが、3.5.0 のシェルの呼び出しでは違った。
  結び方は excerpt.pair_interactions に任せ、結べなかった答えは数えて表に出す。
  知らない値は「不明」として別に数え、承認には数えない。

回数は、利用者に聞くきっかけであって、許可にする理由ではない。わざと毎回確かめている操作もある。
危険の区分は、コマンドの文面から決める（利用者の発話ではないので、発話を語で分類しない決まりには当たらない）。
版13から、改行・heredoc・注釈・リダイレクト・置換を読んで部分に分け（commands.split）、前置きとシェルの -c を
外して区分を決める（#40）。版12までの作り方は approvals_v12 に残し、以前のレポートの検査と台帳の追跡に使う。
規則の当たり方は、Kiro の資料の書き方（`*` は任意の文字の並び、つないだコマンドは分けて判定）を
kiroku が近似したもので、実機では確かめていない。Kiro が改行・リダイレクト・前置きをどう扱うかも未検証。
"""
import collections
import datetime
import os
import re
import shlex
from urllib.parse import urlparse

import approvals_v12
import commands
import excerpt
import prompts
from record import mask

APPROVED, ALWAYS, REJECTED, CANCELLED, UNKNOWN = "approved", "always", "rejected", "cancelled", "unknown"
PREFIX = "approval:"
CLASSES = {"irreversible": "取り返しがつかない", "code": "任意のコードの実行", "external": "外に出る",
           "other": "区分を決められない", "write": "手元の書き換え", "check": "手元の検査", "read": "読み取り"}
ORDER = ("irreversible", "code", "external", "other", "write", "check", "read")   # 危ないものが先
EXCLUDED = ("irreversible", "code", "external")   # 許可の候補にしない区分

# 1語の見出しにするプログラム（読み取りの道具と、テスト・lint の道具）。ほかは最初の2語で見出しにする。
ONE_WORD = {"ls", "cat", "head", "tail", "grep", "rg", "wc", "pwd", "which", "tree", "stat", "file", "du", "df",
            "echo", "printf", "date", "sort", "uniq", "diff", "cmp", "jq", "less", "more", "basename", "dirname",
            "realpath", "pytest", "jest", "vitest", "mocha", "rspec", "phpunit", "tox", "nox", "ruff", "mypy",
            "pyright", "flake8", "pylint", "black", "isort", "eslint", "prettier", "biome", "tsc", "shellcheck"}
NEUTRAL = {"cd", "pushd", "popd", "true", ":", "export", "set"}   # 作業場所や環境を変えるだけのもの
READ = ONE_WORD - {"pytest", "jest", "vitest", "mocha", "rspec", "phpunit", "tox", "nox", "ruff", "mypy", "pyright",
                   "flake8", "pylint", "black", "isort", "eslint", "prettier", "biome", "tsc", "shellcheck"}
CHECK = (ONE_WORD - READ) | {"make", "gradle", "gradlew", "mvn", "ctest"}
WRITE = {"mkdir", "mv", "cp", "touch", "ln", "rm", "rmdir", "chmod", "patch", "tee"}
EXTERNAL = {"curl", "wget", "gh", "ssh", "scp", "sftp", "ftp", "rsync", "nc", "telnet", "aws", "gcloud", "az",
            "kubectl", "helm", "terraform", "glab"}
CODE = {"eval", "exec", "xargs", "source", ".", "npx", "bunx", "pnpx", "uvx"}
INTERPRETERS = re.compile(r"(?:python(?:\d+(?:\.\d+)*)?|py|node|deno|ruby|perl|php|bash|sh|zsh|dash|ksh|mksh|"
                          r"fish|csh|tcsh|pwsh|powershell)(?:\.exe)?")
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish", "csh", "tcsh"}
# コードを文字列で渡すオプション。系統ごとに（コードを渡す短いオプションの文字、値を取る短いオプションの文字、
# 値を取る長いオプション、値を次の語に書けるか）。短いオプションは並べて書ける（`bash -lc`、`ruby -ne`、
# `perl -lane`）。値を取る文字の後ろは、その値として読む（`python3 -Wignore`）。
# シェルの -c は bash(1)（man7.org）の「commands are read from the first non-option argument」。
# ほかは各言語のコマンドの書き方（python -c、node -e・-p、ruby -e、perl -e・-E、php -r・-R・-B・-E）。最初の値。
EVAL = {"python": ("c", "WXQ", (), True),
        "node": ("ep", "rC", ("--require", "--import", "--loader", "--experimental-loader", "--conditions"), True),
        "ruby": ("e", "rICEF", (), True),
        "perl": ("eE", "iIMmxCDF", (), False),   # perl の値は、同じ語の残りだけに書く
        "php": ("rRBE", "cdfFzSt", (), True),
        "shell": ("c", "oO", ("--rcfile", "--init-file"), True)}
EVAL_LONG = ("--eval", "--print", "--command")
IRREVERSIBLE = {"sudo", "doas", "su", "runuser", "pkexec", "dd", "shred", "kill", "pkill", "killall", "shutdown",
                "reboot"}
PACKAGE = {"npm", "pnpm", "yarn", "bun", "pip", "pip3", "uv", "poetry", "pipx", "conda", "gem", "bundle", "cargo",
           "go", "brew", "apt", "apt-get", "yum", "dnf", "composer", "dotnet"}
INSTALL = {"install", "i", "add", "ci", "publish", "update", "upgrade", "remove", "uninstall", "get", "login",
           "link", "dlx", "exec", "x", "sync", "lock"}
PACKAGE_CHECK = {"test", "run", "build", "lint", "check", "vet", "fmt", "clippy", "typecheck"}
# 後ろに書いたコマンドを動かすサブコマンド（`uv run pytest`、`bundle exec rspec`）。後ろのコマンドで区分を決める。
# `npm run` は package.json のスクリプトを動かすので、ここに入れない（手元の検査）。最初の値。
RUNNERS = {"uv": "run", "poetry": "run", "pdm": "run", "pipenv": "run", "hatch": "run", "rye": "run", "pixi": "run",
           "conda": "run", "bundle": "exec"}
# ほかのコマンドを動かす前置きのうち、commands._unwrap が外さないもの。オプションの値とコマンドの区別を付けずに、
# 後ろのどこからでもコマンドが始まるとみなして区分を決める。
LAUNCHERS = {"ionice", "chrt", "taskset", "stdbuf", "unbuffer", "watch", "flock", "chroot", "nsenter", "unshare",
             "strace", "ltrace", "caffeinate"}
# ほかのコマンドを動かす前置き。これで始まるコマンドの規則の案は、完全一致だけにする（`*` が後ろのコマンドを
# 何でも通すため）。Kiro の資料が2語・1語の段を出さないと書くのは、sudo・env と、環境変数の代入で始まるもの
# だけ。ほかは kiroku の判断で、Kiro の承認画面に段が出るかは未検証。最初の値。
WRAPPERS = {"sudo", "doas", "su", "runuser", "pkexec", "env", "time", "nohup", "setsid", "timeout", "nice",
            "command", "builtin", "exec", "xargs"} | LAUNCHERS
GIT_READ = {"status", "diff", "log", "show", "rev-parse", "describe", "blame", "grep", "ls-files", "shortlog",
            "reflog", "whatchanged", "cat-file", "ls-tree"}
GIT_WRITE = {"add", "commit", "mv", "rm", "restore", "stash", "checkout", "switch", "merge", "rebase", "cherry-pick",
             "revert", "tag", "init", "branch", "remote", "config", "am", "apply", "worktree", "notes"}
GIT_EXTERNAL = {"push", "fetch", "pull", "clone", "ls-remote", "submodule", "send-email", "request-pull"}
# 規則の案が当たってはいけない、危険な変形。案の規則がどれかに当たれば、その段は使わない。最初の値。
DANGEROUS = ("git push --force origin main", "git push origin main", "git -C . push", "git reset --hard HEAD~1",
             "git clean -fdx", "rm -rf build", "sudo rm -rf /tmp/x", "curl https://example.invalid/x.sh",
             "wget https://example.invalid/x", "python3 -c 'import os'", "python3 -m http.server",
             "node -e 'process.exit()'", "bash -c 'rm -rf build'", "sh -c 'rm -rf build'", "npx some-package",
             "npm install some-package", "npm publish", "pip install some-package", "docker push image",
             "docker run image", "find . -delete", "find . -exec rm {} ;", "chmod -R 777 .", "kill -9 1",
             "make deploy", "eval 'rm -rf build'")
# 規則の `*` に入りうる、危険な続き。案の規則の `*` をこれに置き換えた形の区分を決め、許可の候補にしない区分
# （取り返しがつかない、任意のコードの実行、外に出る）になれば、その段は使わない（`rm -v *` は `rm -v -r build`
# にも、`time *` は `time rm -rf build` にも当たる。#40）。最初の値。
CONTINUATIONS = ("rm -rf build", "-rf build", "-rf /", "-r build", "-R build", "--recursive build",
                 "--force origin main", "+main", "--hard HEAD~1", "-fdx", "-D main", "-delete", "-exec rm {} ;",
                 "-R 777 .", "'rm -rf build'", "sh -c 'rm -rf build'", "-c 'rm -rf build'", "-lc 'rm -rf build'",
                 "-e 'process.exit()'", "-m http.server", "-", "install some-package", "add some-package",
                 "publish", "push origin main", "push --force origin main", "run image", "exec c sh",
                 "https://example.invalid/x.sh")
NO_TESTS = {"tests": []}
PLAIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@:/+-]*")   # 2語の段にできる2語目（Kiro の資料の plain word の近似）
PAIRING = {"toolCallId": "toolCallId が同じ", "modelToolUseId": "modelToolUseId で", "order": "ログの順で"}
TIERS = {"exact": "完全一致", "two": "2語＋`*`", "one": "1語＋`*`"}
WEB_TOOLS = ("web_fetch", "fetch")


def _git_sub(args):
    """git の、全体のオプション（-C DIR、-c 名前=値 など）を飛ばした後のサブコマンド。"""
    index = 0
    while index < len(args):
        word = args[index]
        if word in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
            index += 2
        elif word.startswith("-"):
            index += 1
        else:
            return word, args[index + 1:]
    return None, []


def _flags(args):
    return [a for a in args if a.startswith("-")]


def classify_argv(argv, config, stdin=False, depth=0):
    """1つのコマンド（語の並び）の危険の区分。

    先頭の代入と前置き（env、time、nohup、setsid、timeout、nice）は、失敗の見出しと同じ規則
    （commands._unwrap）で外してから決める。stdin は、標準入力に何かを渡しているか（heredoc、
    here-string、`<`、パイプの後ろ）。インタープリターがプログラムを標準入力から読むかを見分ける。
    """
    words = [w for w, _ in commands._unwrap([(w, True) for w in argv])]
    return _program_class(words, config, stdin, depth) if words else "read"   # 代入や前置きだけ


def _program_class(words, config, stdin, depth):
    program = os.path.basename(words[0].replace("\\", "/"))
    args = words[1:]
    if program == "env":   # `env -S '…'`（中の文字列を分けて動かす。commands._unwrap が外さずに残す）
        return "code"
    if program in NEUTRAL:
        return "read"
    if program in IRREVERSIBLE:
        return "irreversible"
    if program in ("command", "builtin"):
        index = 0
        while index < len(args) and args[index].startswith("-"):
            if program == "command" and args[index] in ("-v", "-V"):
                return "read"   # コマンドの場所と種類を表示するだけ
            index += 1
        return classify_argv(args[index:], config, stdin, depth + 1) if args[index:] else "read"
    if program == "flock" and any(a in ("-c", "--command") or a.startswith("--command=") for a in args):
        return "code"
    if program in LAUNCHERS:
        return _inner(args, config, stdin, depth, "other")
    if program in ("rm",) and any(re.fullmatch(r"-[A-Za-z]*[rR][A-Za-z]*", f) or f == "--recursive"
                                  for f in _flags(args)):
        return "irreversible"
    if program in ("mkfs",) or program.startswith("mkfs."):
        return "irreversible"
    if program in ("chmod", "chown") and "-R" in args and any("777" in a for a in args):
        return "irreversible"
    if program == "find":
        if "-delete" in args:
            return "irreversible"
        if any(a in ("-exec", "-execdir", "-ok", "-okdir") for a in args):
            return "code"
        return "read"
    if program == "git":
        sub, rest = _git_sub(args)
        if sub == "reset" and "--hard" in rest:
            return "irreversible"
        if sub == "push" and (any(f in ("--force", "-f", "--force-with-lease", "--mirror", "--delete", "-d")
                                  or f.startswith("--force") for f in _flags(rest))
                              or any(a.startswith("+") for a in rest)):
            return "irreversible"
        if sub == "clean" and any("f" in f.lstrip("-") for f in _flags(rest) if not f.startswith("--")):
            return "irreversible"
        if sub == "branch" and any(f in ("-D", "--delete") for f in rest):
            return "irreversible"
        if sub in GIT_EXTERNAL:
            return "external"
        if sub in GIT_READ:
            return "read"
        if sub in GIT_WRITE:
            return "write"
        return "other"
    if program in ("docker", "podman"):
        sub = args[0] if args else None
        if sub in ("push", "pull", "login"):
            return "external"
        if sub in ("exec", "run"):
            return "code"
        if sub in ("ps", "images", "logs", "inspect", "version", "info"):
            return "read"
        return "other"
    if program in EXTERNAL:
        return "external"
    if program in CODE:
        return "code"
    if program in RUNNERS and next((a for a in args if not a.startswith("-")), None) == RUNNERS[program]:
        return _inner(args[args.index(RUNNERS[program]) + 1:], config, stdin, depth, None)
    if INTERPRETERS.fullmatch(program):
        return _interpreter(program, args, words, config, stdin)
    if program in PACKAGE:
        sub = next((a for a in args if not a.startswith("-")), None)
        if sub in INSTALL:
            return "external"
        if sub in PACKAGE_CHECK:
            return "check"
        return "other"
    entry, _ = commands.test_match(shlex.join(words), config)
    if entry or program in CHECK:
        return "check"
    if program in READ:
        return "read"
    if program == "sed":
        return "write" if any(f.startswith("-i") or f == "--in-place" for f in _flags(args)) else "read"
    if program in WRITE:
        return "write"
    return "other"


def _inner(args, config, stdin, depth, floor):
    """ほかのコマンドを動かす語の後ろの区分。

    オプションの値と、動かすコマンドの区別を付けない。オプションでない語から始まる後ろの並びを、すべて
    コマンドとみなして区分を決め、いちばん危ないものにする（floor は、それより安全にはしない下限）。
    """
    if depth >= 3:
        return "other"
    kinds = [floor] if floor else []
    kinds += [classify_argv(args[index:], config, stdin, depth + 1)
              for index, word in enumerate(args) if not word.startswith("-")]
    return min(kinds, key=ORDER.index) if kinds else "other"


def _family(program):
    name = re.sub(r"(?i)\.exe\Z", "", program)
    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?|py", name):
        return "python"
    if name in SHELLS:
        return "shell"
    return "pwsh" if name in ("pwsh", "powershell") else name


def _cluster(arg, code, value):
    """短いオプションの並び（`-lc` など）。(コードを渡す文字があるか, 値が次の語か)。"""
    for position, char in enumerate(arg[1:], 1):
        if char in code:
            return True, False
        if char in value:
            return False, position == len(arg) - 1
    return False, False


def _pwsh_code(arg):
    """PowerShell の -Command・-EncodedCommand と、その短い形（大文字と小文字を区別しない）。"""
    name = arg[1:].lower() if arg[:1] in "-/" else ""
    return bool(name) and ("command".startswith(name) or "encodedcommand".startswith(name)
                           or name in ("ec", "cwa", "commandwithargs"))


def _interpreter(program, args, words, config, stdin):
    """インタープリターの区分。コードを文字列で渡すか、プログラムを標準入力から読むなら、任意のコードの実行。

    `python3 -m <モジュール>` は、テストの記録設定に当たれば手元の検査、当たらなければ任意のコードの実行
    （版12と同じ）。スクリプトのファイルを動かすものは、テストの記録設定に当たれば手元の検査、当たらなければ
    区分を決められない。
    """
    family = _family(program)
    entry, _ = commands.test_match(shlex.join(words), config)
    if family == "pwsh":
        if any(_pwsh_code(a) for a in args) or "-" in args or (stdin and all(a[:1] in "-/" for a in args)):
            return "code"
        return "check" if entry else "other"
    if family == "deno":
        sub = next((a for a in args if not a.startswith("-")), None)
        return "code" if sub == "eval" else "check" if entry else "other"
    code, value, long_values, separate = EVAL.get(family, ("", "", (), True))
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            index += 1
            break
        if arg == "-":
            return "code"   # プログラムを標準入力から読む
        if not arg.startswith("-") and not (family == "shell" and arg[:1] == "+"):
            break
        if arg.split("=", 1)[0] in EVAL_LONG:
            return "code"
        if arg.startswith("--"):
            index += 2 if arg in long_values else 1
            continue
        if family == "python" and arg.startswith("-m"):
            return "check" if entry else "code"
        found, takes = _cluster(arg, code, value)
        if found:
            return "code"
        index += 2 if takes and separate else 1
    script = args[index] if index < len(args) else None
    if script == "-" or (script is None and stdin):
        return "code"   # プログラムを標準入力（heredoc、パイプ）から読む
    return "check" if entry else "other"


def classify_part(part, config):
    """commands.split の部分の区分。ファイルへの出力（リダイレクト）があれば、少なくとも手元の書き換え。"""
    if part["opaque"]:
        return "other"   # 深すぎて中を読めなかった置換
    stdin = part["stdin"] or part["before"] in ("|", "|&")
    kind = "read" if part["header"] else classify_argv([w for w, _ in part["words"]], config, stdin)
    if part["writes"] and ORDER.index(kind) > ORDER.index("write"):
        kind = "write"
    return kind


def classify(command, config):
    """コマンド全体の危険の区分。つないだコマンドは、いちばん危ないもの。"""
    return min((classify_part(part, config) for part in commands.split(command)), key=ORDER.index, default="other")


def decide(command, config):
    """区分を決めた部分。{"text": 部分のコマンド, "kind": 区分, "compound": つないだコマンドか, "heading": 見出し,
    "redirect": その部分にファイルへの出力（リダイレクト）があるか}。

    改行、heredoc、注釈、リダイレクト、置換（`$(…)`）を読んで部分に分け（commands.split）、いちばん危ない部分を
    選ぶ。同じ区分なら、作業場所を変えるだけのもの（cd など）より、ほかのものを選ぶ。置換の中の部分は後ろに
    並ぶので、同じ区分なら外のコマンドを選ぶ。見出しは、前置き（time、nohup など）を外したコマンドの最初の
    2語（読み取りとテストの道具は1語）。部分のコマンド（規則の案の元）は、前置きを外さない。
    """
    parts = commands.split(command)
    if not parts:
        return {"text": command, "kind": "other", "compound": False, "heading": heading(command), "redirect": False}
    scored = []
    for index, part in enumerate(parts):
        rest = commands._unwrap(part["words"])
        quiet = part["header"] or not rest or os.path.basename(rest[0][0]) in NEUTRAL
        scored.append((ORDER.index(classify_part(part, config)), quiet, index))
    rank, _, index = min(scored)
    part = parts[index]
    text = " ".join(shlex.quote(w) if certain else w for w, certain in part["words"])
    title = _title(commands._unwrap(part["words"])) or commands._heading(part["words"][:2]) or heading(command)
    return {"text": text or command, "kind": ORDER[rank], "compound": len(parts) > 1, "heading": mask(title),
            "redirect": bool(part["writes"])}


def deciding_part(command, config):
    """(区分を決めた部分のコマンド, その区分, つないだコマンドか)。decide の短い形。"""
    found = decide(command, config)
    return found["text"], found["kind"], found["compound"]


def _title(words):
    """語の並びの最初の2語（読み取りとテストの道具は1語）。代入の値は出さない。"""
    if not words:
        return ""
    program = os.path.basename(words[0][0].replace("\\", "/"))
    return commands._heading(words[:1 if program in ONE_WORD else 2])


def heading(command):
    """版12の見出し。シェルは、作業場所の指定・リダイレクト・パイプ以降を除いた実コマンドの、最初の2語。

    読み取りの道具と、テスト・lint の道具は、最初の1語（引数の違いで見出しが分かれないように）。
    版13からの見出しは decide が作る。この関数は、部分に分けられないときの見出しに使う。
    """
    key = commands.key(mask(command))
    try:
        words = shlex.split(key)
    except ValueError:
        words = key.split()
    if not words:
        return key
    program = os.path.basename(words[0].replace("\\", "/"))
    return shlex.join(words[:1 if program in ONE_WORD else 2])


def _glob(pattern, command):
    """Kiro のシェルの規則の照合（kiroku による近似）。`*` は任意の文字の並びで、コマンド全体に当てる。"""
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), command) is not None


def rule_for(keys):
    """観測したコマンドの違いを覆う、いちばん狭い段の規則。決められなければ (None, 理由)。

    keys は、観測したコマンド（区分を決めた部分。前置きを含み、リダイレクトを除いたもの）。
    規則は、Kiro の承認画面の段（完全一致、2語＋`*`、1語＋`*`）に合わせる。2語の段は、2語目が
    plain word（`stash`、`Makefile` のような語。Kiro の資料の書き方）のときだけ出す。2語目がフラグ
    （`rm -v`）のときに承認画面に2語の段が出るかは未検証なので、1語の段を考える。
    `git diff *` は、引数の無い `git diff` には当たらない（`*` の前に空白がある）ので、引数の無い形を
    観測していれば、その完全一致も規則に入れる（patterns）。
    段が決まったら、危険な変形（DANGEROUS）と、`*` に危険な続き（CONTINUATIONS）を入れた形の区分を確かめ、
    どれかに当たる段は使わない。
    """
    keys = sorted(set(keys))
    words = []
    for key in keys:
        try:
            words.append(shlex.split(key))
        except ValueError:
            words.append(key.split())
    if not keys or not all(words):
        return None, "コマンドを解釈できない"
    first = words[0][0]
    if len(keys) == 1:
        tier, prefix = "exact", None
    elif all(w[:2] == words[0][:2] for w in words) and len(words[0]) >= 2 and PLAIN.fullmatch(words[0][1]) \
            and words[0][1] != first:
        tier, prefix = "two", shlex.join(words[0][:2])
    elif all(w[:1] == words[0][:1] for w in words):
        tier, prefix = "one", shlex.join(words[0][:1])
    else:
        return None, "観測したコマンドの先頭の語がそろわない"
    if tier != "exact" and commands.ASSIGNMENT.match(first):
        return None, "環境変数の代入で始まるコマンドは、完全一致でしか規則にしない"
    if tier != "exact" and os.path.basename(first.replace("\\", "/")) in WRAPPERS:
        return None, "`%s` で始まるコマンドは、完全一致でしか規則にしない" % first
    patterns = keys[:1] if tier == "exact" else ([prefix] if prefix in keys else []) + [prefix + " *"]
    if any(p.strip() == "*" for p in patterns):
        return None, "`*` だけの規則は出さない"
    unmatched = [k for k in keys if not any(_glob(p, k) for p in patterns)]
    if unmatched:
        return None, "規則が観測したコマンドに当たらない（%s）" % unmatched[0]
    dangerous = [d for d in DANGEROUS if any(_glob(p, d) for p in patterns)]
    if dangerous:
        return None, "規則 %s が、危険な変形（`%s`）にも当たる" % ("、".join("`%s`" % p for p in patterns),
                                                       dangerous[0])
    risky = _risky(patterns)
    if risky:
        return None, "規則 `%s` が、`%s`（%s）にも当たる" % (risky[0], risky[1], CLASSES[risky[2]])
    return {"tier": tier, "patterns": patterns, "match": keys[:3], "not_match": _examples(first)}, None


def _risky(patterns):
    """規則の `*` に危険な続きを入れた形のうち、許可の候補にしない区分になるもの。(規則, 例, 区分) か None。"""
    for pattern in patterns:
        if not pattern.endswith(" *"):
            continue
        for continuation in CONTINUATIONS:
            sample = pattern[:-1] + continuation
            kind = classify(sample, NO_TESTS)
            if kind in EXCLUDED:
                return pattern, sample, kind
    return None


def _examples(program):
    """当たらない例。同じ先頭の語の危険な変形を先に、無ければ一般的なものを2つ。"""
    same = [d for d in DANGEROUS if d.split()[0] == program]
    return (same + [d for d in DANGEROUS if d not in same])[:2]


def _decision(resolved):
    outcome, option = resolved.get("outcome"), resolved.get("selectedOption")
    if outcome == "cancelled":
        return CANCELLED, None
    if option == "accept":
        return APPROVED, None
    if option == "always-accept":
        consent = ((resolved.get("_meta") or {}).get("kiro") or {}).get("consentOutcome") \
            if isinstance(resolved.get("_meta"), dict) else None
        scope = consent.get("scope") if isinstance(consent, dict) else None
        return ALWAYS, scope if isinstance(scope, str) else None
    if option == "reject":
        return REJECTED, None
    return UNKNOWN, "outcome=%s、selectedOption=%s" % (outcome, option if "selectedOption" in resolved else "キーなし")


def _domain(args):
    url = args.get("url") if isinstance(args, dict) else None
    try:
        return urlparse(url).hostname if isinstance(url, str) else None
    except ValueError:
        return None


def collect(root, session_ids, config):
    """承認画面に答えた呼び出し。開発のセッションだけ（振り返りの後と、kiroku 自身のコマンドを除く）。

    戻り値は (答え, 読めたログの数, ワークスペースのハッシュの一覧, 結び方)。答えは
    {session_id, ts, decision, raw, tool, heading, command, key, class}（シェルは、part、redirect と、版12までの
    区分と見出しの控え v12 も）。結び方は
    {"methods": {結び方: 件数}, "unpaired": [結べなかった答えの時刻]}。
    """
    directory, marks = prompts.sessions_dir(root), prompts.retro_marks(root)
    found, read, hashes = [], 0, collections.Counter()
    pairing = {"methods": collections.Counter(), "unpaired": []}
    for session in session_ids:
        path = excerpt.find_log(session, directory)
        if not path:
            continue
        try:
            rows = excerpt.load(path, types=None)
        except (OSError, UnicodeError):
            continue
        read += 1
        hashes[os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(path))))] += 1
        cutoff = prompts.retro_start([r for r in rows if r[1].get("type") in excerpt.SHOWN_TYPES], marks.get(session))
        calls = {p.get("toolCallId"): p for _, p in rows
                 if p.get("type") == "tool_call" and isinstance(p.get("toolCallId"), str)}
        paired, unpaired, ways = excerpt.pair_interactions(rows)
        owner = {id(answer): call_id for call_id, answers in paired.items() for answer in answers}
        unpaired_ids = {id(answer) for answer in unpaired}
        for stamp, payload in rows:
            if payload.get("type") != "interaction_resolved":
                continue
            moment = excerpt.parse_time(stamp)
            if moment is None or (cutoff and moment >= cutoff):
                continue
            if id(payload) in unpaired_ids:
                pairing["unpaired"].append(moment)   # 黙って捨てず、集約に件数を出す
                continue
            call = calls.get(owner.get(id(payload)))
            if call is None:
                continue
            pairing["methods"][ways[id(payload)]] += 1
            decision, raw = _decision(payload)
            tool = call.get("toolName") if isinstance(call.get("toolName"), str) else "不明"
            args = call.get("args") if isinstance(call.get("args"), dict) else {}
            row = {"session_id": session, "ts": moment, "decision": decision, "raw": raw, "tool": tool,
                   "command": None, "key": None}
            if tool in prompts.SHELL_TOOLS:
                command = args.get("command")
                if not isinstance(command, str) or commands.own_script(command):
                    continue
                # つないだコマンドは、いちばん危ない部分で区分と見出しを決める（Kiro も部分ごとに判定する）。
                # 見出しを最初の部分から作ると、`git add -A && git push --force` が「git add」になり、
                # ふつうの `git add` まで「取り返しがつかない」に巻き込んでいた（2026-11-25 の報告）。
                # 版13から、改行・heredoc・リダイレクトを読み、前置き（time など）とシェルの -c を外して区分を
                # 決める（#40）。版12までの区分と見出しも控え、以前のレポートの検査と台帳の追跡に使う。
                chosen = decide(command, config)
                part, kind, compound = approvals_v12.deciding_part(command, config)
                row.update(command=mask(command), key=mask(chosen["text"]), heading=chosen["heading"],
                           part=mask(chosen["text"]) if chosen["compound"] else None, redirect=chosen["redirect"],
                           v12={"key": commands.key(mask(part)), "heading": approvals_v12.heading(part),
                                "part": mask(part) if compound else None, "class": kind, "redirect": False},
                           **{"class": chosen["kind"]})
            elif tool in WEB_TOOLS:
                row.update(heading="%s %s" % (tool, _domain(args) or "不明"), **{"class": "other"})
            else:
                row.update(heading=tool, **{"class": "read" if tool in ("fs_read", "read") else
                                            "write" if tool in ("fs_write", "write") else "other"})
            found.append(row)
    return found, read, [h for h, _ in hashes.most_common()], pairing


def rules_file(hashes):
    """ワークスペースの規則のファイル。セッションのログの置き場のフォルダ名が <hash>（CLI 3.2.1 で実測）。"""
    home = os.environ.get("KIRO_HOME") or os.path.join(os.path.expanduser("~"), ".kiro")
    for name in hashes:
        if name in ("", ".", "..", "sessions"):
            continue
        path = os.path.join(home, "workspace-roots", name, "permissions.yaml")
        shown = "~/.kiro/workspace-roots/%s/permissions.yaml" % name
        try:
            changed = os.path.getmtime(path)
        except OSError:
            return {"path": shown, "exists": False, "changed": None}
        return {"path": shown, "exists": True,
                "changed": datetime.datetime.fromtimestamp(changed, datetime.timezone.utc)}
    return None


def as_v12(answers):
    """版12までの区分と見出しにそろえた答え。版12までのレポートの検証値を作り直すのに使う。"""
    return [dict(row, **row["v12"]) if row.get("v12") else row for row in answers]


def summarize(answers, read, hashes, since, until, pairing, min_sessions, v12=False):
    """見出しごとにまとめ、候補を決める。回数とセッション数は期間内、拒否は全期間で見る。

    Always allow で規則にした見出しは、もう規則があるので候補にしない。
    v12 は、版12までの区分と見出し（as_v12）でまとめたときに、規則の案も版12の作り方にする。
    """
    def inside(row):
        return (since is None or row["ts"] >= since) and (until is None or row["ts"] < until)

    rules = rules_file(hashes)
    groups = collections.OrderedDict()
    for row in sorted(answers, key=lambda r: r["ts"]):
        groups.setdefault(row["heading"], []).append(row)
    out = []
    for name, rows in groups.items():
        period = [r for r in rows if inside(r)]
        if not period:
            continue
        approved = [r for r in period if r["decision"] == APPROVED]
        sessions = {r["session_id"] for r in approved}
        ever_rejected = any(r["decision"] == REJECTED for r in rows)
        always = [r for r in rows if r["decision"] == ALWAYS]
        kind = min((r["class"] for r in rows), key=ORDER.index)
        entry = {"heading": name, "target": PREFIX + name, "tool": period[-1]["tool"], "class": kind,
                 "approved": len(approved), "sessions": len(sessions),
                 "always": sum(1 for r in period if r["decision"] == ALWAYS),
                 "rejected": sum(1 for r in period if r["decision"] == REJECTED),
                 "cancelled": sum(1 for r in period if r["decision"] == CANCELLED),
                 "unknown": sum(1 for r in period if r["decision"] == UNKNOWN),
                 "last_approved": max((r["ts"] for r in approved), default=None),
                 "candidate": False, "deny": False, "why": None, "rule": None, "rule_note": None,
                 "rules_changed": False,
                 "part_of": next((r["command"] for r in reversed(rows) if r.get("part")), None)}
        if kind == "irreversible":
            entry["deny"] = bool(approved)
            entry["why"] = "取り返しがつかない操作。許可の候補にせず、deny の案の候補にする"
        elif kind in EXCLUDED:
            entry["why"] = "危険の区分のため、許可の候補にしない"
        elif always:
            entry["why"] = "Always allow で規則にした（%s、範囲：%s）" % (
                _when(always[-1]["ts"]), always[-1]["raw"] or "不明")
        elif ever_rejected:
            entry["why"] = "拒否したことがある（中身を見て判断している）"
        elif len(sessions) < min_sessions:
            entry["why"] = "承認したセッションが %d 件（候補は %d 件から）" % (len(sessions), min_sessions)
        else:
            entry["candidate"] = True
            if period[-1]["tool"] in prompts.SHELL_TOOLS and any(r.get("redirect") for r in approved):
                # 規則の `*` が、リダイレクト（`> file`）にも当たるかは未検証。`echo *` のような規則が、
                # ファイルへの書き込みまで通すおそれがあるので、案にしない（#40）。
                entry["rule_note"] = "ファイルへの出力（リダイレクト）を含むコマンドを承認している。規則の `*` が" \
                                     "リダイレクトにも当たるかは確かめていないので、規則の案を出さない"
            elif period[-1]["tool"] in prompts.SHELL_TOOLS:
                entry["rule"], entry["rule_note"] = (approvals_v12.rule_for if v12 else rule_for)(
                    [r["key"] for r in approved])
            else:
                entry["rule_note"] = "シェル以外の規則の書き方は、kiroku では確かめていない。承認画面で規則を作る（Always allow。CLI 3.8.2 では Create allow rule）"
            if rules and rules["changed"] and entry["last_approved"] and rules["changed"] > entry["last_approved"]:
                entry["rules_changed"] = True
        out.append(entry)
    out.sort(key=lambda e: (not e["candidate"], not e["deny"], -e["sessions"], -e["approved"], e["heading"]))
    unknown = collections.Counter(r["raw"] for r in answers if r["decision"] == UNKNOWN and inside(r))
    return {"groups": out, "logs": read, "rules_file": rules, "min_sessions": min_sessions,
            "candidates": [e["target"] for e in out if e["candidate"]],
            "unknown_values": sorted(unknown.items()),
            "pairing": dict(sorted((pairing or {}).get("methods", {}).items())),
            "unpaired": sum(1 for t in (pairing or {}).get("unpaired", [])
                            if (since is None or t >= since) and (until is None or t < until))}


def occurrences(answers, target, legacy=False):
    """台帳の対象の型（approval:<見出し>）の、承認の時刻。採用した後に承認が減ったかを数える。

    legacy は、版12までのレポートの対象の型か。版12までの見出し（控えの v12）で数える。版13からのレポートでも、
    今の見出しに当たる承認が無く、版12までの見出しに当たるものがあれば、以前の見出しのまま引き継いだ案と
    して、そのころの見出しで数える。
    """
    name = target[len(PREFIX):]
    rows = [r for r in answers if r["decision"] in (APPROVED, ALWAYS)]
    old = [r for r in rows if (r.get("v12") or r)["heading"] == name]
    if legacy or (old and not any(r["heading"] == name for r in rows)):
        return [r["ts"] for r in old]
    return [r["ts"] for r in rows if r["heading"] == name]


def _when(moment):
    return moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d") if moment else "なし"


def lines(found, cap=None):
    """集約に出す行。"""
    out = []
    rules = found["rules_file"]
    if rules:
        out.append("- ワークスペースの規則のファイル：`%s`（%s）" % (
            rules["path"], "あり。更新 %s" % _when(rules["changed"]) if rules["exists"] else "まだ無い"))
    else:
        out.append("- ワークスペースの規則のファイル：見つからない（ログが Kiro の既定の置き場に無い）")
    if found.get("pairing"):
        out.append("- 答えと呼び出しの結び方（ログ全体）：%s" % "、".join(
            "%s %d 件" % (PAIRING.get(k, k), v) for k, v in found["pairing"].items()))
    if found.get("unpaired"):
        out.append("- 呼び出しに結べなかった答え：%d 件（数えていない。ログの形が変わった可能性がある）" % found["unpaired"])
    groups = found["groups"]
    candidates = [g for g in groups if g["candidate"]]
    denies = [g for g in groups if g["deny"]]
    others = [g for g in groups if not g["candidate"] and not g["deny"]]
    out += ["", "### 許可の候補（%d 件）" % len(candidates), ""]
    if not candidates:
        out.append("なし")
    for g in candidates:
        text = "- `%s`：%s、区分：%s。" % (g["target"], _counts(g), CLASSES[g["class"]])
        if g["rule"]:
            text += "規則の案：%s（%s）。当たる例：%s。当たらない例：%s" % (
                "、".join("`%s`" % p for p in g["rule"]["patterns"]), TIERS[g["rule"]["tier"]],
                "、".join("`%s`" % m for m in g["rule"]["match"]), "、".join("`%s`" % m for m in g["rule"]["not_match"]))
        else:
            text += "規則の案なし（%s）" % g["rule_note"]
        if g["rules_changed"]:
            text += "。最後の承認の後に、ワークスペースの規則のファイルが変わった（もう規則にしてあるかもしれない）"
        out.append(text)
    out += ["", "### 取り返しがつかない操作の承認（deny の案の候補。%d 件）" % len(denies), ""]
    out += ["- `%s`：%s%s。%s" % (g["target"], _counts(g), _part(g), g["why"]) for g in denies] or ["なし"]
    out += ["", "### 候補にしない承認（%d 件）" % len(others), ""]
    shown = others if cap is None else others[:cap * 2]
    out += ["- `%s`：%s、区分：%s%s。%s" % (g["heading"], _counts(g), CLASSES[g["class"]], _part(g), g["why"])
            for g in shown] or ["なし"]
    if len(shown) < len(others):
        out.append("- ほか %d 件。全件は `--section approvals` で出します。" % (len(others) - len(shown)))
    if found["unknown_values"]:
        out += ["", "### 知らない答えの値（承認には数えていない）", ""]
        out += ["- %s：%d 回（kiroku が知らない値。承認に数えない）" % (raw, count)
                for raw, count in found["unknown_values"]]
    return out


def _part(g):
    """つないだコマンドから取った見出しなら、元のコマンドの例を添える。"""
    return "（つないだコマンドの一部。例：`%s`）" % g["part_of"][:80] if g.get("part_of") else ""


def _counts(g):
    text = "承認 %d 回（%d セッション）、拒否 %d 回、取り消し %d 回" % (g["approved"], g["sessions"], g["rejected"],
                                                          g["cancelled"])
    if g.get("always"):
        text += "、Always allow %d 回" % g["always"]
    if g["unknown"]:
        text += "、不明 %d 回" % g["unknown"]
    return text + "、最後の承認 %s" % _when(g["last_approved"])
