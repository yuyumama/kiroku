"""版12までの、承認の危険の区分・見出し・規則の案（main の 474613d の approvals.py から写したもの）。

版13で、承認の区分の決め方を変えた（前置きとシェルの -c を外して読む、改行・heredoc・リダイレクトを読む、
2語目がフラグの段を出さない、など。#40）。版12までのレポートの検証値（許可の候補の対象の型と回数）と、
台帳に残った版12までの対象の型（approval:<見出し>）は、作ったときの区分と見出しで数える。更新しただけで、
以前に検査を通ったレポートが不一致になったり、採用した案の追跡が途切れたりしないようにするため。

このファイルは変えない。区分を直すときは approvals.py を直す。
"""
import os
import re
import shlex

import commands
from record import mask

ORDER = ("irreversible", "code", "external", "other", "write", "check", "read")   # 危ないものが先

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
INTERPRETERS = re.compile(r"(?:python(?:\d+(?:\.\d+)*)?|py|node|deno|ruby|perl|php|bash|sh|zsh|fish|pwsh|"
                          r"powershell)(?:\.exe)?")
IRREVERSIBLE = {"sudo", "doas", "dd", "shred", "kill", "pkill", "killall", "shutdown", "reboot"}
PACKAGE = {"npm", "pnpm", "yarn", "bun", "pip", "pip3", "uv", "poetry", "pipx", "conda", "gem", "bundle", "cargo",
           "go", "brew", "apt", "apt-get", "yum", "dnf", "composer", "dotnet"}
INSTALL = {"install", "i", "add", "ci", "publish", "update", "upgrade", "remove", "uninstall", "get", "login",
           "link", "dlx", "exec", "x", "sync", "lock"}
PACKAGE_CHECK = {"test", "run", "build", "lint", "check", "vet", "fmt", "clippy", "typecheck"}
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
NO_WIDE_TIERS = ("sudo", "env")   # Kiro も、この語で始まるコマンドには2語・1語の段を出さない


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


def classify_argv(argv, config):
    """1つのコマンド（語の並び）の危険の区分。"""
    words = [w for w in argv]
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
        words = words[1:]   # 先頭の環境変数の指定
    if not words:
        return "other"
    program = os.path.basename(words[0].replace("\\", "/"))
    args = words[1:]
    if program == "env":   # env と、その後の指定を飛ばし、実行するコマンドで決める
        rest = [w for w in args if not (w.startswith("-") or "=" in w)]
        return classify_argv(rest, config) if rest else "read"
    if program in NEUTRAL:
        return "read"
    if program in IRREVERSIBLE:
        return "irreversible"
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
    if INTERPRETERS.fullmatch(program):
        if any(a in ("-c", "-e", "--eval", "-m", "-r", "--command") or a.startswith("-c") for a in args[:2]):
            entry, _ = commands.test_match(shlex.join(words), config)
            return "check" if entry else "code"
        entry, _ = commands.test_match(shlex.join(words), config)
        return "check" if entry else "other"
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


def _parts(command):
    """つないだコマンドを、1つずつのコマンドの語の並びに分ける（Kiro も、分けて1つずつ判定する）。"""
    parts, current, position, text = [], [], 0, command.strip()
    while position < len(text):
        match = commands.TOKEN.match(text, position)
        if not match:
            return [text.split()]   # 解釈できない入力は、全体を1つとして見る
        position = match.end()
        if match.group("op"):
            if match.group("op") in ("&&", "||", ";", "|", "&") and current:
                parts.append(current)
                current = []
            continue
        try:
            current += shlex.split(match.group("word"))
        except ValueError:
            current.append(match.group("word"))
    if current:
        parts.append(current)
    return parts


def deciding_part(command, config):
    """(区分を決めた部分のコマンド, その区分, つないだコマンドか)。

    いちばん危ない部分を選ぶ。同じ区分なら、作業場所を変えるだけのもの（cd など）より、ほかのものを選ぶ。
    """
    parts = _parts(command)
    if len(parts) <= 1:
        return command, classify(command, config), False
    scored = []
    for index, words in enumerate(parts):
        kind = classify_argv(words, config)
        program = os.path.basename(words[0].replace("\\", "/")) if words else ""
        scored.append((ORDER.index(kind), program in NEUTRAL, index, words, kind))
    _, _, _, words, kind = min(scored)
    return shlex.join(words), kind, True


def classify(command, config):
    """コマンド全体の危険の区分。つないだコマンドは、いちばん危ないもの。"""
    found = [classify_argv(part, config) for part in _parts(command)] or ["other"]
    return min(found, key=ORDER.index)


def heading(command):
    """見出し。シェルは、作業場所の指定・リダイレクト・パイプ以降を除いた実コマンドの、最初の2語。

    読み取りの道具と、テスト・lint の道具は、最初の1語（引数の違いで見出しが分かれないように）。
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

    keys は、観測したコマンド（作業場所の指定・リダイレクト・パイプ以降を除いたもの）。
    規則は、Kiro の承認画面の段（完全一致、2語＋`*`、1語＋`*`）に合わせる。`git diff *` は、
    引数の無い `git diff` には当たらない（`*` の前に空白がある）ので、引数の無い形を観測していれば、
    その完全一致も規則に入れる（patterns）。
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
    if len(keys) == 1:
        tier, prefix = "exact", None
    elif all(w[:2] == words[0][:2] for w in words) and len(words[0]) >= 2:
        tier, prefix = "two", shlex.join(words[0][:2])
    elif all(w[:1] == words[0][:1] for w in words):
        tier, prefix = "one", shlex.join(words[0][:1])
    else:
        return None, "観測したコマンドの先頭の語がそろわない"
    if tier != "exact" and words[0][0] in NO_WIDE_TIERS:
        return None, "`%s` で始まるコマンドは、完全一致でしか規則にしない" % words[0][0]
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
    return {"tier": tier, "patterns": patterns, "match": keys[:3], "not_match": _examples(words[0][0])}, None


def _examples(program):
    """当たらない例。同じ先頭の語の危険な変形を先に、無ければ一般的なものを2つ。"""
    same = [d for d in DANGEROUS if d.split()[0] == program]
    return (same + [d for d in DANGEROUS if d not in same])[:2]
