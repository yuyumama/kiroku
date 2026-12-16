"""ハーネスの診断値。ファイルだけから決まる（同じファイルなら、いつも同じ結果になる）。

一歩先の改善案の手がかりにする。事例が無くても、ハーネス自体の欠けや古びを示せるようにするため。
意味（決まりが正しいか、矛盾していないか）は判定しない。それは振り返りのエージェントが読む。

  D1  読み込みの条件（fileMatchPattern）に当たるファイルが無い steering
  D2  決まりに書かれた参照の参照先が無い。2つに分ける。
        断定：Kiro やツールが機械的に読む書き方（Kiro のファイル参照 #[[file:…]]、Markdown のリンク、
              hook のコマンド、エージェント定義）。
        候補：文章の中でコードとして書かれた語（パス、make の target、npm script）。参照なのか、例・
              使わない手順・これから作る場所なのかは文脈で決まるので、行の文面を添えて出し、
              振り返りのエージェントが読んで決める。
  D3  同じ文が、複数のファイルにある
  D5  事後の検査（テスト、hook、pre-commit、CI、lint）の一覧。記録があれば、書き込みの後のテスト実行の数も
  D6  型ごとの負担（回数、セッション数、割合）
  D7  不安定なテストの候補：同じ中身のまま、前の実行と成否が変わったテスト（版14から。記録と git から）
  D8  直らない修正の繰り返し：同じセッションで、書き込みの後に動かしても同じテストの失敗が続いたもの（版14から）
  D9  コミットの前のテスト：コミットごとの、直前のテストの記録（版14から。HEAD の履歴（reflog）と記録から）
D7〜D9 は、ファイルではなく記録から決まる。集約（aggregate.py）が求め、ここでは行にするだけ。

判定できない参照は数えない。「確かめられない」ものを「壊れている」とは書かない。
意味（参照か例か、決まりが正しいか）はコードで決めない。コードは、構文と実在だけで決まることを確かめ、
候補を絞って根拠（行の文面）を添える。
モノレポでは、参照先がルート以外にあることが多い。ルート、書いたファイルのディレクトリ、リポジトリ内の
同じ名前（末尾が一致する）パスのどこにも無いものだけを「見つからない」とする。npm script と make の target も、
リポジトリ内のすべての package.json と Makefile を見る。
"""
import itertools
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote

import harness
from record import mask

# kiroku 自身のファイル。診断の対象にしない（skeleton.OWN_FILES と同じ）
OWN_FILES = (".kiro/skills/kiroku-retro/", ".kiro/hooks/kiroku.json", ".kiro/agents/kiroku-retro.json",
             ".kiro/kiroku/")
OWN_HOOK_PREFIX = "kiroku-record-"
DUPLICATE_MIN_CHARS = 12   # これより短い行は、同じでも重複に数えない。最初の値で、根拠は薄い
PATH_EXTENSIONS = {"py", "md", "json", "js", "mjs", "cjs", "ts", "tsx", "jsx", "sh", "ps1", "yml", "yaml",
                   "toml", "txt", "cfg", "ini", "xml", "mdc", "rb", "go", "rs", "java", "kt", "sql", "html",
                   "css", "lock"}
NOT_PATH_CHARS = set("<>{}$*?[]=|&;\"'`")
INLINE_CODE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
TRIGGER_LABELS = {"pretooluse": "実行前", "posttooluse": "実行後", "postfilesave": "保存時", "filesave": "保存時",
                  "postfilecreate": "作成時", "stop": "終了時", "agentstop": "終了時",
                  "userpromptsubmit": "発話時", "promptsubmit": "発話時", "sessionstart": "セッション開始時"}
PRECOMMIT_FILES = (".pre-commit-config.yaml", ".husky/", "lefthook.yml", "lefthook.yaml", ".lefthook.yml")
CI_PATTERNS = (re.compile(r"^\.github/workflows/[^/]+\.ya?ml$"), re.compile(r"^\.gitlab-ci\.yml$"),
               re.compile(r"^\.circleci/config\.ya?ml$"), re.compile(r"^azure-pipelines\.ya?ml$"),
               re.compile(r"^Jenkinsfile$"), re.compile(r"^\.buildkite/.+\.ya?ml$"))
LINT_FILES = ("ruff.toml", ".ruff.toml", ".flake8", ".pylintrc", "mypy.ini", ".mypy.ini", "tsconfig.json",
              ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", ".eslintrc.yml", ".eslintrc.yaml",
              "eslint.config.js", "eslint.config.mjs", "eslint.config.cjs", "eslint.config.ts", "biome.json",
              ".golangci.yml", ".golangci.yaml", ".rubocop.yml")
LINT_SECTIONS = {"pyproject.toml": ("[tool.ruff", "[tool.mypy", "[tool.pylint", "[tool.flake8"),
                 "setup.cfg": ("[flake8]", "[mypy]")}


def _own(relative):
    return relative.startswith(OWN_FILES)


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def _home():
    return Path(os.environ.get("KIRO_HOME") or os.path.join(os.path.expanduser("~"), ".kiro"))


def harness_texts(root, files):
    """診断する決まりのファイル。[(表示名, 絶対パス, 種類, 範囲)]。kiroku 自身のものは除く。"""
    found = []
    for name in files:
        if _own(name):
            continue
        if name.startswith(".kiro/steering/") and name.endswith(".md"):
            found.append((name, Path(root) / name, "steering", "project"))
        elif name.split("/")[-1] == "AGENTS.md":
            found.append((name, Path(root) / name, "agents_md", "project"))
        elif name.startswith((".kiro/skills/", ".agents/skills/")) and name.endswith("/SKILL.md"):
            # .agents/skills/ は Kiro CLI 3.7.1 以降が読む skill の置き場（版13から。#42）
            found.append((name, Path(root) / name, "skill", "project"))
        elif re.fullmatch(r"\.kiro/hooks/[^/]+\.json", name):
            found.append((name, Path(root) / name, "hooks", "project"))
        elif re.fullmatch(r"\.kiro/agents/[^/]+\.json", name):
            found.append((name, Path(root) / name, "agent", "project"))
    steering = _home() / "steering"
    for directory, dirs, names in os.walk(steering, followlinks=False):
        dirs.sort()
        for name in sorted(names):
            if name.lower().endswith(".md"):
                path = Path(directory) / name
                found.append(("~/.kiro/" + path.relative_to(_home()).as_posix(), path, "steering", "user"))
    return found


def front_matter(text):
    """先頭の front matter を、簡単な key: value の辞書にする（値はそのままの文字列か、文字列の一覧）。"""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    values, key = {}, None
    for line in text[3:end].splitlines():
        item = re.match(r"^\s*-\s*(.+?)\s*$", line)
        if item and key:
            values.setdefault(key, [])
            if isinstance(values[key], list):
                values[key].append(item.group(1).strip("\"'"))
            continue
        pair = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*?)\s*$", line)
        if not pair:
            continue
        key, value = pair.group(1), pair.group(2)
        if value.startswith("[") and value.endswith("]"):
            values[key] = [v.strip().strip("\"'") for v in value[1:-1].split(",") if v.strip()]
        elif value:
            values[key] = value.strip("\"'")
        else:
            values[key] = []
    return values


def _braces(pattern):
    found = re.search(r"\{([^{}]*)\}", pattern)
    if not found:
        return [pattern]
    return [expanded for option in found.group(1).split(",")
            for expanded in _braces(pattern[:found.start()] + option + pattern[found.end():])]


def glob_regex(pattern):
    """`**` を階層またぎとして扱う glob を、正規表現にする。"""
    out, index = [], 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        elif pattern[index] == "[" and "]" in pattern[index + 1:]:
            end = pattern.index("]", index + 1)
            out.append("[" + pattern[index + 1:end].replace("\\", "\\\\") + "]")
            index = end + 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(out) + r"\Z")


def matches(pattern, files):
    """パターンに当たるファイルがあるか。Kiro の照合の細部は未確認なので、広めに当てる。

    `/` を含まないパターンは、ファイル名だけでも照合する（どの階層でも当たるとみなす）。
    """
    for option in _braces(pattern.strip()):
        option = option[2:] if option.startswith("./") else option
        regex = glob_regex(option)
        if any(regex.match(name) or ("/" not in option and regex.match(name.split("/")[-1])) for name in files):
            return True
    return False


def unloaded_steering(texts, files):
    """D1：読み込みの条件が fileMatch なのに、条件に当たるファイルが無い steering。"""
    found = []
    for shown, path, kind, scope in texts:
        if kind != "steering" or scope != "project":
            continue
        meta = front_matter(_read(path) or "")
        if str(meta.get("inclusion", "")).lower() != "filematch":
            continue
        patterns = meta.get("fileMatchPattern") or []
        patterns = [patterns] if isinstance(patterns, str) else list(patterns)
        if patterns and not any(matches(p, files) for p in patterns):
            found.append({"key": "D1:%s" % shown, "path": shown, "patterns": patterns})
    return found


def _ignored(root, relative):
    try:
        return subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--", relative],
                              capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _looks_like_path(token):
    """パスらしさ。False（パスではない）、"path"（確かめる）、"maybe"（最初の区切りがディレクトリとして
    実在するときだけ確かめる）。

    拡張子の無い a/b は、`owner/repo`、`Given/When/Then`、「登録/削除」のような、/ で区切った語のことが多い。
    最初の区切りがリポジトリに無ければ、パスとはみなさない。
    """
    if not token or any(c in NOT_PATH_CHARS for c in token) or "://" in token:
        return False
    if token.startswith(("-", "~", "#", "@", "/", "\\")):
        return False
    found = re.fullmatch(r"[\w.-]+\.([A-Za-z0-9]+)", token.rsplit("/", 1)[-1])
    if found and found.group(1).lower() in PATH_EXTENSIONS:
        return "path"
    if "/" not in token:
        return False
    if token.endswith("/"):
        return "path" if token.strip("/") else False
    return "maybe"


def _repo_index(files):
    """リポジトリのパス（ファイルとディレクトリ）を、最後の名前で引く表と、ディレクトリの名前の集合。"""
    index, directories = {}, set()
    for name in files:
        parts = name.split("/")
        directories.update(parts[:-1])
        for depth in range(1, len(parts) + 1):
            index.setdefault(parts[depth - 1], set()).add("/".join(parts[:depth]))
    return index, directories


def _elsewhere(token, index):
    """リポジトリのどこかに、末尾が token と一致するパスがあるか。"""
    token = token.strip("/")
    while token.startswith("./"):
        token = token[2:]
    if not token or ".." in token.split("/"):
        return False
    return any(p == token or p.endswith("/" + token) for p in index.get(token.split("/")[-1], ()))


def _make_targets(text):
    targets = set()
    for line in text.splitlines():
        found = re.match(r"^([A-Za-z0-9_.%/ -]+?)\s*::?(?!=)", line)
        if found and not line.startswith("\t"):
            targets.update(found.group(1).split())
    return targets


def _package_scripts(text):
    try:
        scripts = json.loads(text).get("scripts")
    except (ValueError, AttributeError):
        return None
    return set(scripts) if isinstance(scripts, dict) else set()


MAKEFILES = ("GNUmakefile", "makefile", "Makefile")


def _definitions(root, files, names, parse):
    """リポジトリ内の package.json や Makefile ごとの定義。([(相対パス, 名前の集合)], 読めなかった数)。

    同じディレクトリに複数の Makefile があるときは、make が読むもの（GNUmakefile、makefile、Makefile の順）だけ。
    """
    chosen = {}
    for name in set(files) | {n for n in names if (Path(root) / n).is_file()}:
        directory, _, base = name.rpartition("/")
        if base in names and (directory not in chosen or names.index(base) < names.index(chosen[directory])):
            chosen[directory] = base
    found, unreadable = [], 0
    for directory, base in sorted(chosen.items()):
        relative = directory + "/" + base if directory else base
        text = _read(Path(root) / relative)
        value = parse(text) if text is not None else None
        if value is None:
            unreadable += 1
        else:
            found.append((relative, value))
    return found, unreadable


def _missing_definition(defined, unreadable, label, what, name, written):
    """npm script や make の target が、どの定義にも無いか。判定できなければ None。"""
    if any(name in names for _, names in defined):
        return None
    if unreadable:
        return None   # 読めない定義に書かれているかもしれない
    if not defined:
        return (written, "%s が無い" % label)
    if len(defined) == 1:
        return (written, "%s に %s `%s` が無い" % (defined[0][0], what, name))
    return (written, "どの %s（%d 個）にも %s `%s` が無い" % (label, len(defined), what, name))


def _context(root, cache):
    if "files" not in cache:
        cache["files"] = harness.repo_files(root)
    if "index" not in cache:
        cache["index"] = _repo_index(cache["files"])
    return cache["files"], cache["index"]


SEPARATORS = ("|", "||", "&&", ";", "&")
REDIRECTS = (">", ">>", "1>", "2>", "&>", "1>>", "2>>", "&>>")
CREATING = ("mkdir", "touch", "tee")   # 引数のパスを作るコマンド。引数は、今あるものへの参照ではない


def _outputs(tokens):
    """コマンドが作る・書き出すパスの位置（リダイレクトの先、mkdir・touch・tee の引数）。構文だけで決まる。"""
    found, start, creating, redirected = set(), True, False, False
    for position, token in enumerate(tokens):
        if token in SEPARATORS:
            start, creating, redirected = True, False, False
            continue
        if redirected:
            found.add(position)
            redirected = False
        elif token in REDIRECTS:
            redirected = True
        elif start and token in CREATING:
            creating = True
        elif creating and not token.startswith("-"):
            found.add(position)
        start = False
    return found


def broken_references(root, command, bases, cache, missing="見つからない", strict=False):
    """1つのコマンドや参照の中の、参照先が無いもの。[(参照, 理由)]。判定できないものは返さない。

    cache には、リポジトリのファイル一覧（"files"）を入れておける。無ければ、ここで求める。
    missing は、パスが見つからないときの理由の書き出し。参照と決まっているもの（hook のコマンドなど）は
    「参照先が無い」、文章の中のコードとして書かれた語は「見つからない」（参照かどうかは未確認）にする。
    strict は、実行・読み込みされるもの（hook のコマンド、エージェント定義）。ルートからだけ解決し、
    別の場所の同じ名前のファイルでは「有る」としない（実行すると見つからずに失敗するため）。
    """
    tokens = command.split()
    if not tokens:
        return []
    files, (index, directories) = _context(root, cache)
    if tokens[0] in ("make", "gmake"):
        target = next((t for t in tokens[1:] if not t.startswith("-") and "=" not in t), None)
        if "make" not in cache:
            cache["make"] = _definitions(root, files, MAKEFILES, _make_targets)
        defined, unreadable = cache["make"]
        if not defined and not unreadable:
            return [(" ".join(tokens[:2] if target else tokens[:1]), "Makefile が無い")]
        if target:
            missing = _missing_definition(defined, unreadable, "Makefile", "target", target, "make %s" % target)
            return [missing] if missing else []
        return []
    script = None
    if tokens[0] in ("npm", "pnpm", "yarn") and len(tokens) >= 3 and tokens[1] == "run":
        script, written = tokens[2], " ".join(tokens[:3])
    elif tokens[0] == "npm" and len(tokens) >= 2 and tokens[1] == "test":
        script, written = "test", "npm test"
    if script:
        if "npm" not in cache:
            cache["npm"] = _definitions(root, files, ("package.json",), _package_scripts)
        missing = _missing_definition(*cache["npm"], "package.json", "script", script, written)
        return [missing] if missing else []
    problems = []
    roots = [Path(root)] + ([] if strict else [Path(b) for b in bases if Path(b) != Path(root)])
    outputs = _outputs(tokens)
    for position, token in enumerate(tokens):
        if position in outputs:
            continue   # これから作る・書き出すパス（`> out.json`、`mkdir -p dist/`）
        token = token.strip("()[],;:。、")
        kind = _looks_like_path(token)
        if not kind:
            continue
        if any((base / token).exists() for base in roots):
            continue
        first = token.split("/")[0]
        if kind == "maybe" and first not in directories and not any((b / first).is_dir() for b in roots):
            continue   # / で区切った語（owner/repo など）。パスとして読む根拠が無いので、候補にも出さない
        if not strict and _elsewhere(token, index):
            continue   # 別の場所にある同じ名前のもの。どれを指すかは分からないが、無いとは言えない
        if not strict and token.startswith(".") and "/" not in token and token.count(".") >= 2 \
                and any(name.endswith(token) for name in index):
            continue   # `.test.ts` のような、名前の末尾の説明。末尾が一致するファイルがある
        if _ignored(root, token):
            continue   # 実行時にできるファイル（記録など）。git が無視するものは、無くても誤りではない
        problems.append((token, "%s（基準：ルート）" % missing if strict
                         else "%s（探した場所：%s）" % (missing, _places(root, roots, token))))
    return problems


def _places(root, roots, token):
    places = ["ルート"] + ["`%s/`" % os.path.relpath(b, root).replace(os.sep, "/") for b in roots[1:]]
    return "、".join(places + ["リポジトリ内の同じ名前のファイル" if "/" not in token.strip("/")
                               else "リポジトリ内で末尾が一致するパス"])


FILE_REFERENCE = re.compile(r"#\[\[(file|folder):([^\]\n]+?)\]\]")
MARKDOWN_LINK = re.compile(r"!?\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
LINE_TEXT_CHARS = 100   # 候補に添える行の文面の長さ（文字数）。最初の値で、根拠は薄い


def _scan(text):
    """文書を行ごとに読み、(コードとして書かれた部分, 書き方から参照と決まるもの, ツリー図) を返す。

    コード：[(行番号, 中身, 行の文面)]。インラインのコードと、コードブロックの各行。
    参照：[(行番号, 種類, 参照先, 行の文面)]。種類は file・folder（Kiro のファイル参照 #[[file:…]]）か
    link（Markdown のリンク）。コードの中に書かれたものは、記法の説明や例なので、参照として数えない。
    ツリー図：コードブロックの中の構成図（_trees）。版13から、行ごとではなく、図の上の行からつないだパスで確かめる。
    """
    spans, refs, trees, fenced, block = [], [], [], False, []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            if fenced:
                trees += _trees(block)
            fenced, block = not fenced, []
            continue
        if fenced:
            block.append((number, line))
            if line.strip():
                spans.append((number, line.strip(), line.strip()))
            continue
        spans += [(number, m.group(1).strip(), line.strip()) for m in INLINE_CODE.finditer(line)
                  if m.group(1).strip()]
        prose = INLINE_CODE.sub(" ", line)
        refs += [(number, m.group(1), m.group(2).strip(), line.strip()) for m in FILE_REFERENCE.finditer(prose)]
        refs += [(number, "link", m.group(1), line.strip()) for m in MARKDOWN_LINK.finditer(prose)]
    if fenced:
        trees += _trees(block)   # 閉じていないコードブロック
    return spans, refs, trees


# ツリー図の行（版13から。#41）。行の頭の罫線の位置で深さを決める。罫線は、tree の UTF-8 の ├── └──（縦線 │ の
# 後ろは NBSP と空白）と ASCII の |-- `--（tree の color.c で確認。2026-12）、Windows の tree /A の +--- \---。
# 似た実装の tree2dir（github.com/solancer/tree2dir）は、│ の数と空白の幅で深さを数え、ASCII の罫線は読まない。
# ここでは、罫線の位置（列）を比べ、上の行のうち、より浅い位置にある最も近い行を親にする（スタック）。
TREE_LINE = re.compile(r"^([\s│|\u00a0]*?)((?:├|└)─+|[|`+\\]-{2,})[ \t\u00a0]*(.*)$")


def _tree_name(text):
    """ツリー図の行の名前。最初の語（後ろの説明や注記は除く）。名前と読めないもの（[id]、…）は None。"""
    words = (text or "").split()
    token = words[0].rstrip(":：,，、") if words else ""
    if not token or token in ("...", "…", "⋮") or "://" in token or any(c in NOT_PATH_CHARS for c in token) \
            or ".." in token.strip("/").split("/"):
        return None
    return token


def _trees(block):
    """コードブロックの行から、ツリー図を読む。[{"root", "entries", "lines"}]。

    root：図のすぐ上の、罫線の無い1語の行（tree の出力の1行目、`notes/` など）。(行番号, 名前, 行) か None。
    entries：[(行番号, 根からの名前の並び, 行)]。名前と読めない段は None。lines：図に使った行の番号。
    """
    trees, current, previous = [], None, None
    for number, line in block:
        found = TREE_LINE.match(line)
        if not found or not found.group(3).strip():
            stripped = line.strip()
            if current is not None and stripped and set(stripped) <= set("│|"):
                current["lines"].add(number)   # 縦線だけの行。図の続き
                continue
            if current is not None:
                trees.append(current)
                current = None
            previous = (number, line) if stripped else None
            continue
        if current is None:
            current = {"root": None, "entries": [], "lines": set(), "stack": []}
            words = previous[1].split() if previous else []
            if len(words) == 1 and _tree_name(words[0]):
                current["root"] = (previous[0], _tree_name(words[0]), previous[1].strip())
                current["lines"].add(previous[0])
        column, stack = len(found.group(1)), current["stack"]
        while stack and stack[-1][0] >= column:
            stack.pop()
        name = _tree_name(found.group(3))
        current["entries"].append((number, [segment for _, segment in stack] + [name], line.strip()))
        current["lines"].add(number)
        stack.append((column, name))
        previous = None
    if current is not None:
        trees.append(current)
    for tree in trees:
        del tree["stack"]
    return trees


def _tree_problems(root, tree, bases, cache):
    """ツリー図のうち、見つからないもの。[(参照, 理由, 行番号, 行)]。

    図の名前は、上の行からつないだパスで確かめる。無いところは一番上だけを出し、その下の行の数を添える
    （作る予定のフォルダの図が、行の数だけ候補にならないように）。根が無く、図の1段目がルートか文書の
    フォルダにあるときは、根はリポジトリ自身の名前とみなす。名前と読めない段（[id] など）の下は確かめない。
    """
    _, (index, _) = _context(root, cache)
    roots = [Path(root)] + [Path(b) for b in bases if Path(b) != Path(root)]

    def at_base(relative):
        return any((base / relative).exists() for base in roots)

    def found(relative):
        return at_base(relative) or _elsewhere(relative, index) or _ignored(root, relative)

    entries, prefix = tree["entries"], ""
    if tree["root"] is not None:
        number, name, line = tree["root"]
        base = name.strip("/")
        if base not in ("", "."):
            tops = [segments[0].strip("/") for _, segments, _ in entries if len(segments) == 1 and segments[0]]
            if at_base(base) or (not any(at_base(top) for top in tops) and found(base)):
                prefix = base
            elif not any(at_base(top) for top in tops):
                below = len(entries)
                return [(name, "見つからない（ツリー図の根。探した場所：%s）%s" % (
                    _places(root, roots, name), "。この下の %d 行は、確かめていない" % below if below else ""),
                    number, line)]
    problems, missing = [], {}
    for number, segments, line in entries:
        if any(segment is None for segment in segments):
            continue
        parts = tuple(segment.strip("/") for segment in segments)
        ancestor = next((parts[:depth] for depth in range(1, len(parts)) if parts[:depth] in missing), None)
        if ancestor is not None:
            problems[missing[ancestor]][3] += 1
            continue
        relative = "/".join(((prefix,) if prefix else ()) + parts)
        if found(relative):
            continue
        missing[parts] = len(problems)
        problems.append([relative + ("/" if segments[-1].endswith("/") else ""), number, line, 0])
    return [(ref, "見つからない（ツリー図。図の上の行からつないだパス。探した場所：%s）%s" % (
        _places(root, roots, ref), "。この下の %d 行も、見つからない" % below if below else ""), number, line)
        for ref, number, line, below in problems]


def _link_target(target):
    """Markdown のリンク先のうち、リポジトリの中のパス。URL、見出し、絶対パス、型紙は None。"""
    if not target or target.startswith(("#", "/", "~", "\\")) or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
        return None
    path = unquote(target.split("#", 1)[0].split("?", 1)[0])
    if not path or any(c in NOT_PATH_CHARS for c in path):
        return None
    return path


def _reference_bases(root, path, kind, scope):
    """Kiro のファイル参照の基準（kiro.dev/docs/steering の File references）。(基準の一覧, 表示)。

    ワークスペースの steering はルート、ユーザー共通の steering は ~/.kiro/steering/、AGENTS.md は
    そのファイルのフォルダ。skill などは公式資料に記述が無いので、ルートと、そのファイルのフォルダの
    どちらかにあれば有るとする。
    """
    if kind == "steering":
        return ([_home() / "steering"], "`~/.kiro/steering/`") if scope == "user" else ([Path(root)], "ルート")
    folder = os.path.relpath(path.parent, root).replace(os.sep, "/")
    if kind == "agents_md":
        return [path.parent], "ルート" if folder == "." else "`%s/`" % folder
    return [Path(root), path.parent], "ルート、`%s/`" % folder


def _explicit(root, path, kind, scope, how, target):
    """書き方から参照と決まるものが、参照先を持つか。無ければ (参照, 理由)、有れば None。"""
    if how == "link":
        relative = _link_target(target)
        if relative is None:
            return None
        bases = [path.parent, Path(root)]
        where = "このファイルのフォルダ、ルート"
        label = "Markdown のリンク先が無い"
    else:
        relative = re.sub(r":\d+(?:-\d+)?$", "", target) if how == "file" else target
        bases, where = _reference_bases(root, path, kind, scope)
        label = "Kiro のファイル参照 `#[[%s:…]]` の参照先が無い" % how
    if not relative or any((base / relative).exists() for base in bases):
        return None
    if scope == "project":
        inside = os.path.relpath(bases[0] / relative, root).replace(os.sep, "/")
        if not inside.startswith("..") and _ignored(root, inside):
            return None   # 実行時にできるファイル。git が無視するものは、無くても誤りではない
    return relative, "%s（基準：%s）" % (label, where)


def _around(line, ref):
    """候補に添える行の文面。長い行は、参照の前後だけを残す。"""
    if len(line) <= LINE_TEXT_CHARS:
        return line
    at = max(line.find(ref.split()[0] if ref.split() else ref), 0)
    start = max(0, min(at - LINE_TEXT_CHARS // 3, len(line) - LINE_TEXT_CHARS))
    return ("…" if start else "") + line[start:start + LINE_TEXT_CHARS] + \
        ("…" if start + LINE_TEXT_CHARS < len(line) else "")


def _json_commands(path, kind):
    """hook とエージェントの定義が実行・参照するもの。"""
    try:
        data = json.loads(_read(path) or "")
    except ValueError:
        return []
    found = []
    if kind == "hooks":
        for hook in data.get("hooks", []) if isinstance(data, dict) else []:
            action = hook.get("action") if isinstance(hook, dict) else None
            if isinstance(action, dict) and isinstance(action.get("command"), str):
                found.append(action["command"])
    elif kind == "agent" and isinstance(data, dict):
        for resource in data.get("resources") or []:
            if isinstance(resource, str) and "://" in resource:
                found.append(resource.split("://", 1)[1])
        rules = (data.get("permissions") or {}).get("rules") if isinstance(data.get("permissions"), dict) else None
        for rule in rules or []:
            if isinstance(rule, dict) and rule.get("capability") == "shell" and rule.get("effect") == "allow":
                found += [m for m in rule.get("match") or [] if isinstance(m, str)]
    return found


def broken_refs(root, texts, files=None):
    """D2（版13から）。_broken の今の行。"""
    return _broken(root, texts, files)[0]


def _broken(root, texts, files=None):
    """D2：決まりに書かれた参照のうち、参照先が見つからないもの。(今の行, 版12までの行) を返す。

    confirmed が真（断定）：Kiro やツールが機械的に読む書き方。Kiro のファイル参照（#[[file:…]]、
    #[[folder:…]]）、Markdown のリンク、hook のコマンド、エージェント定義の resources と許可するコマンド。
    confirmed が偽（候補）：文章の中で、コードとして書かれた語。パスや npm script として探して見つからなくても、
    参照なのか、例・使わない手順・これから作る場所なのかは、文脈を読まないと決まらない。
    行の文面を添えて出し、振り返りのエージェントが読んで決める。
    ユーザー共通の steering は、Kiro のファイル参照だけを見る（基準が ~/.kiro/steering/ と決まっているため）。
    版13から、コードブロックの中のツリー図は、行ごとに確かめず、図の上の行からつないだパスで確かめる（#41。
    _tree_problems）。版12までのレポートの検査には、そのころの行（ツリー図も行ごと）を使う（aggregate.as_version）。
    """
    current, legacy, cache = [], [], {} if files is None else {"files": files}
    seen = (set(), set())

    def add(shown, ref, reason, confirmed, number=None, line=None, where=(True, True)):
        key = "D2:%s:%s" % (shown, ref)
        row = {"key": key, "path": shown, "ref": mask(ref), "reason": reason, "confirmed": confirmed}
        if number is not None:
            row.update(line=number, text=mask(_around(line, ref)))
        for wanted, rows, keys in zip(where, (current, legacy), seen):
            if wanted and key not in keys:
                keys.add(key)
                rows.append(dict(row))

    for shown, path, kind, scope in texts:
        if kind in ("hooks", "agent"):
            if scope == "project":
                for command in _json_commands(path, kind):
                    for ref, reason in broken_references(root, command, [], cache, "参照先が無い", strict=True):
                        add(shown, ref, reason, True)
            continue
        spans, refs, trees = _scan(_read(path) or "")
        for number, how, target, line in refs:
            if scope == "project" or how != "link":
                problem = _explicit(root, path, kind, scope, how, target)
                if problem:
                    add(shown, problem[0], problem[1], True, number, line)
        if scope != "project":
            continue   # ユーザー共通の文書の中のコードは、どのリポジトリを指すか決まらない
        drawn = {number for tree in trees for number in tree["lines"]}
        for number, span, line in spans:
            for ref, reason in broken_references(root, span, [path.parent], cache):
                add(shown, ref, reason, False, number, line, where=(number not in drawn, True))
        for tree in trees:
            for ref, reason, number, line in _tree_problems(root, tree, [path.parent], cache):
                add(shown, ref, reason, False, number, line, where=(True, False))
    return current, legacy


def _normalize(line):
    line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line)
    return " ".join(line.split())


def duplicates(texts):
    """D3：同じ文が、複数のファイルにある。見出し、表、コードブロック、front matter、短い行は見ない。"""
    owners = {}
    for shown, path, kind, scope in texts:
        if kind in ("hooks", "agent"):
            continue
        text = _read(path) or ""
        if text.startswith("---"):
            end = text.find("\n---", 3)
            text = text[end + 4:] if end != -1 else text
        fenced = False
        for line in text.splitlines():
            if line.lstrip().startswith("```"):
                fenced = not fenced
                continue
            stripped = line.strip()
            if fenced or not stripped or stripped.startswith(("#", "|", "---", ">")):
                continue
            normal = _normalize(stripped)
            if len(normal) >= DUPLICATE_MIN_CHARS:
                owners.setdefault(normal, set()).add(shown)
    pairs = {}
    for line, files in owners.items():
        for first, second in itertools.combinations(sorted(files), 2):
            pairs.setdefault((first, second), []).append(line)
    return [{"key": "D3:%s|%s" % pair, "files": list(pair), "lines": len(lines),
             "sample": mask(sorted(lines)[0])} for pair, lines in sorted(pairs.items())]


def _uncommented(line, marker):
    """行から、引用符の外のコメントを除く。marker は "#"（YAML）か "//"（Jenkinsfile）。

    YAML の # は、行頭か空白の後に来たときだけコメントになる（`http://x/#y` の # は残す）。
    """
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
            continue
        if char in "'\"":
            quote = char
        elif line.startswith(marker, index) and (marker != "#" or index == 0 or line[index - 1].isspace()):
            return line[:index]
    return line


def ci_lines(name, text):
    """CI の定義のうち、コメントを除いた行。Issue #24 のレビューで、コメントにテスト名があるだけで
    「CI がテストを動かす」と判定していたため。文面の一致が実行か言及かは、これまでどおり区別しない。"""
    marker = "//" if name.rsplit("/", 1)[-1] == "Jenkinsfile" else "#"
    return [kept for kept in (_uncommented(line, marker) for line in text.splitlines()) if kept.strip()]


def sensors(root, files, config, hooks_by_name):
    """D5：事後の検査の一覧。有無だけを見る。動いているか（発火するか）は見ない。"""
    hooks = {}
    for name, trigger in sorted(hooks_by_name.items()):
        if name.startswith(OWN_HOOK_PREFIX):
            continue
        hooks.setdefault(TRIGGER_LABELS.get(trigger.lower(), trigger), []).append(name)
    precommit = [n for n in files if any(n == p or (p.endswith("/") and n.startswith(p)) for p in PRECOMMIT_FILES)]
    git_hook = Path(root) / ".git" / "hooks" / "pre-commit"
    if git_hook.is_file() and os.access(git_hook, os.X_OK):
        precommit.append(".git/hooks/pre-commit")
    precommit = sorted({p.split("/")[0] + "/" if p.startswith(".husky/") else p for p in precommit})
    ci = [n for n in files if any(p.match(n) for p in CI_PATTERNS)]
    tests = [t for t in config.get("tests") or [] if isinstance(t, dict) and isinstance(t.get("match"), str)]
    ci_runs_tests = None
    if tests and ci:
        ci_runs_tests = False
        for name in ci:
            for line in ci_lines(name, _read(Path(root) / name) or ""):
                for entry in tests:
                    try:
                        if re.search(entry["match"], line):
                            ci_runs_tests = True
                    except re.error:
                        continue
    # モノレポでは、設定がサブディレクトリごとにある。どの階層でも、ファイル名で見る。
    lint = [n for n in files if n.rsplit("/", 1)[-1] in LINT_FILES]
    for name in files:
        sections = LINT_SECTIONS.get(name.rsplit("/", 1)[-1])
        if sections and any(s in (_read(Path(root) / name) or "") for s in sections):
            lint.append(name)
    return {"test_configs": len(tests), "hooks": hooks, "precommit": precommit, "ci": ci,
            "ci_runs_tests": ci_runs_tests, "lint": sorted(set(lint))}


def diagnose(root, config, hooks_by_name):
    """D1〜D3 と D5。ファイルだけから決まる。"""
    files = harness.repo_files(root)
    texts = harness_texts(root, files)
    broken, broken_v12 = _broken(root, texts, files)
    found = duplicates(texts)
    # 版12までは、.agents/skills/ の SKILL.md を診断しなかった（版13から。#42）。そのころの範囲で、もう一度決める。
    before = [text for text in texts if not text[0].startswith(".agents/")]
    found_v12 = duplicates(before) if len(before) != len(texts) else found
    if len(before) != len(texts):
        broken_v12 = _broken(root, before, files)[1]
    # broken_v12、duplicates_v12：版12までのレポートの検査に使う D2（ツリー図も行ごと）と D3 の行。今と同じなら持たない。
    return {"unloaded": unloaded_steering(texts, files), "broken": broken,
            "broken_v12": None if broken_v12 == broken else broken_v12,
            "duplicates": found, "duplicates_v12": None if found_v12 == found else found_v12,
            "sensors": sensors(root, files, config, hooks_by_name)}


def burden(data):
    """D6：型ごとの負担。回数、セッション数と、分母に対する割合。検証値の対象の型だけを出す。

    分母は、記録からの型（tool、denied、cancelled、timeout、test）なら期間内の記録があるセッション、
    会話からの型（topic）と承認（approval。ログから数える）なら期間内に発話があるセッション。
    """
    recorded = data["coverage"]["recorded"]
    talked = sum(1 for s in data["sessions"] if s["prompts"])
    rows = []
    for target, value in data["report_facts"]["targets"].items():
        spoken = target.startswith(("topic:", "approval:"))
        base = talked if spoken else recorded
        rows.append({"target": target, "count": value["count"], "sessions": value["sessions"], "base": base,
                     "share": round(100 * value["sessions"] / base) if base else None,
                     "base_label": "発話があるセッション" if spoken else "記録のあるセッション"})
    return sorted(rows, key=lambda r: (-r["sessions"], -r["count"], r["target"]))


def keys(found):
    """レポートの手がかりに書ける、診断値の名前。D7〜D9 は版14から（以前の版の検証値では、集約が除く）。"""
    names = [row["key"] for row in found["unloaded"]] + [row["key"] for row in found["broken"]] \
        + [row["key"] for row in found["duplicates"]] + ["D5", "D6"]
    names += [row["key"] for row in found.get("unstable") or []] + [row["key"] for row in found.get("stuck") or []]
    if (found.get("commits") or {}).get("total"):
        names.append("D9")
    return sorted(names)


REPORT_CAP = 12   # レポートの骨組みに載せる、診断値の一覧1つあたりの件数。最初の値で、根拠は薄い


def _capped(rows, cap):
    if cap is None or len(rows) <= cap:
        return rows, []
    return rows[:cap], ["  - ほか %d 件。全件は `aggregate.py --section harness` で出します。" % (len(rows) - cap)]


HEALTH_HEADING = "## 記録の健康診断"
HEALTH_INTRO = ("次は、スクリプトが記録から数えた、記録の欠けです。記録が欠けているところに何も出ないのは、"
                "問題が無いからではありません。")


def health_problems(health):
    """記録の健康診断で見つかった欠け（ふだんの言葉の短い句）。無ければ空。

    版13から、結果を取り込めなかったテストの実行が1件でもあれば、取り込めた数を書く（#39 の1）。しきい値は
    置かない。1件でも取り込めると欠けが無いように読めた（版12までの値には、この内訳が無い）。
    「テストの実行」は、内訳と期間の表（検証値の test_runs）と同じく、裏で起動したテストを含まない。
    裏で起動したテストは、結果を読まないので、別に書く。
    """
    tests = health["tests"]
    found = []
    if tests["blind"]:
        found.append("テストの結果を1件も取り込めていない")
    else:
        if tests.get("runs"):
            found.append("テストの結果を取り込めたのは、テストの実行 %d 件のうち %d 件" % (
                tests["taken"] + tests["runs"], tests["taken"]))
        if tests.get("background"):
            found.append("裏で起動したテスト %d 件の結果を読んでいない" % tests["background"])
    if health["outside"]["files"]:
        found.append("リポジトリの外のファイルへの書き込み（%d ファイル）を記録していない" % health["outside"]["files"])
    return found


def health_summary(health):
    """骨組みの冒頭に置く1行（版11から）。欠けがあれば、まとめを読む前に分かるようにする。"""
    problems = health_problems(health)
    return "- 記録の健康診断：%s（下の「%s」）" % (
        "。".join(problems) if problems else "記録の欠けは見つかっていない", HEALTH_HEADING[3:])


def health_lines(health):
    """記録の健康診断の行。骨組みと集約の表示で同じ文面を使う。同じ記録からは、いつも同じ文面になる。"""
    tests, outside = health["tests"], health["outside"]
    total = tests["taken"] + tests["unknown"]
    reasons = _reasons(tests["reasons"])
    # ワークツリーで動いたテストを取り込めたときだけ添える（無いときの文面は、版11のときと同じ）。
    in_trees = "（うち、ワークツリーで動いたもの %d 件）" % tests["taken_in_worktrees"] \
        if tests.get("taken_in_worktrees") else ""
    if not tests["configured"]:
        out = ["- テストの結果：テストの記録設定が無いので、取り込んでいません。"]
    elif not total:
        out = ["- テストの結果：テストの記録設定に当たる実行は、この期間にありません。"]
    elif not tests["unknown"]:
        out = ["- テストの結果：テストの記録設定に当たる実行 %d 件。すべて結果を取り込めました%s。" % (total, in_trees)]
    elif "runs" not in tests:   # 版12までの値（as_version）。そのころの文面で書く
        out = ["- テストの結果：テストの記録設定に当たる実行 %d 件のうち、結果を取り込めたもの %d 件%s、結果不明 %d 件"
               "（多い理由：%s）。結果不明には、テストの名前に触れただけのコマンドも入ります。" % (
                   total, tests["taken"], in_trees, tests["unknown"], reasons)]
    else:
        # 版13から、結果不明を、テストの実行、裏で起動したもの、文面だけで一致したものに分ける（#39 の7）。
        kinds = []
        if tests["runs"]:
            kinds.append("テストの実行 %d 件（多い理由：%s）" % (tests["runs"], _reasons(tests["run_reasons"])))
        if tests["background"]:
            kinds.append("裏で起動したテスト %d 件（終わる前に記録したので、結果を読んでいない）" % tests["background"])
        if tests["mentions"]:
            kinds.append("文面だけで一致したコマンド %d 件（テストの名前に触れただけのものを含む）" % tests["mentions"])
        out = ["- テストの結果：テストの記録設定に当たる実行 %d 件のうち、結果を取り込めたもの %d 件%s、結果不明 %d 件。"
               "結果不明の内訳は、%s。" % (total, tests["taken"], in_trees, tests["unknown"], "、".join(kinds))]
        stale = dict(tests["run_reasons"]).get("report_stale")
        if stale:
            out.append("  - 結果不明のテストの実行のうち %d 件は `report_stale`（実行の前後で、テストの結果のファイルが"
                       "変わらなかった）です。テストが結果のファイル（JUnit）を書いていないか、書く場所が設定の `report` と"
                       "違う可能性があります（未確認）。確かめ方：そのコマンドを Kiro から1回動かし、"
                       "`aggregate.py --section summary` の「テスト結果の記録不足」に、その実行が出ないかを見ます"
                       "（`doctor.py --command` が見るのは、kiroku の設定とフックの定義だけです）。" % stale)
        if tests["background"]:
            out.append("  - 裏で起動したテスト（`run_in_background` や、末尾の `&`）は、終わる前に記録されるので、"
                       "結果を読みません。結果を記録したいときは、テストを裏に回さずに動かします。")
    if tests["blind"]:
        out.append("  - この期間は、テストの結果を1件も取り込めていません。テストの失敗の型と、書き込みの後のテストの数"
                   "（`D5`）は、この期間の根拠になりません。テストを、Kiro を起動したフォルダの外（ワークツリーなど）で"
                   "動かしている、テストの結果のファイル（JUnit）の場所が設定と違う、などが考えられます（未確認）。")
    if outside["files"]:
        trees = "。うち、このリポジトリのワークツリーの中 %d ファイル（ワークツリー %d 個）" % (
            outside["worktree_files"], outside["worktrees"]) if outside["worktree_files"] else ""
        out.append("- リポジトリの外のファイルへの書き込み：%d ファイル（%d セッション）%s。kiroku は、これらの書き込みの"
                   "中身を記録していません。書き込みの数、書き込みの後のテスト（`D5`）、手直し候補に入っていません。"
                   % (outside["files"], outside["sessions"], trees))
    else:
        out.append("- リポジトリの外のファイルへの書き込み：なし。")
    if outside.get("temp_files"):   # 版13から（#39 の6）。無いときは出さない
        out.append("- 一時フォルダへの書き込み：%d ファイル。作業用のファイルとみなし、記録の欠けに数えていません。"
                   % outside["temp_files"])
    trees = health.get("worktrees") or {}
    if trees.get("files"):   # 記録したワークツリーの書き込みがあるときだけ（無いときの文面は、版11のときと同じ）
        out.append("- ワークツリーの中の書き込み：%d ファイル（ワークツリー %d 個）。主のフォルダの書き込みと同じく"
                   "記録しています。" % (trees["files"], trees["worktrees"]))
    kits = health.get("kits") or {}
    if kits.get("versions", 0) > 1:   # 版13から（#39 の5）。1つの版だけなら出さない
        newest = "`%s`" % kits["newest"] if kits["newest"] else "（版の印の無い版）"
        out.append("- 記録した kiroku の版：この期間の記録を書いた kiroku の版は %d 個です%s。いちばん新しい版 %s の"
                   "最初の記録は %s です。更新の後の記録だけで確かめるときは、`aggregate.py --since %s` で期間を区切ります。"
                   % (kits["versions"], "（版の印の無い、印を入れる前の版の記録 %d 件を含む）" % kits["unmarked"]
                      if kits["unmarked"] else "", newest, kits["since"], kits["since"]))
    return out


def _reasons(rows):
    """多い理由の上位2つと、ほかの件数。"""
    shown = "、".join("`%s` %d 件" % (reason, count) for reason, count in rows[:2])
    if len(rows) > 2:
        shown += "、ほか %d 件" % sum(count for _, count in rows[2:])
    return shown


def uncounted(health):
    """テストの実行に数えなかったもの（裏で起動したテストと、文面だけで一致したコマンド）の句。無ければ空。"""
    tests = health["tests"]
    shown = []
    if tests.get("background"):
        shown.append("裏で起動したテスト %d 件" % tests["background"])
    if tests.get("mentions"):
        shown.append("文面だけで一致したコマンド %d 件（実行か、名前への言及かは未確認）" % tests["mentions"])
    return "、".join(shown)


ONE_OFF_KINDS = ("tool:", "timeout:")   # D6 で、1回だけのものを1行にまとめる種類（版11から）
# D9 の内訳の言葉（集約の COMMIT_KINDS の順）
COMMIT_LABELS = (("verified", "テストが通り、その時点の中身のままコミットしたもの"),
                 ("changed", "テストが通った後に変えたファイルを入れたもの"),
                 ("failed", "直前のテストが通っていなかったもの"),
                 ("no_test", "直前のテストの記録が無いもの"),
                 ("unknown", "直前のテストの結果か、その時点の中身が分からないもの"))


def test_lines(found, cap=None, health=None):
    """D7〜D9 の行（版14から）。集約が求めていない（テストの記録設定が無い、以前の版の骨組み）ときは空。

    cap が None（`--section harness`）のときだけ、D9 のコミットごとの内訳を出す。骨組みには入れない。
    """
    if found.get("unstable") is None:
        return []
    if health and health["tests"]["blind"]:
        return ["- D7〜D9：この期間はテストの結果を取り込めていないので、数えていない（記録の健康診断）。"]
    out = []
    unstable, stuck = found["unstable"], found["stuck"]
    if unstable:
        out.append("- 不安定なテストの候補（D7）%d 件：同じ中身（git から見えるファイル）のまま、そのテストを含む前の実行と"
                   "成否が変わったテスト。原因（テストの不安定さか、git が無視するファイル・環境変数・時刻などの違いか）は"
                   "見ていない。" % len(unstable))
        shown, more = _capped(unstable, cap)
        for row in shown:
            out.append("  - `%s`：成否の変化 %d 回（失敗へ %d 回、成功へ %d 回）、%d セッション" % (
                row["key"], row["count"], row["to_fail"], row["to_pass"], row["sessions"]))
        out += more
    if stuck:
        out.append("- 直らない修正の繰り返し（D8）%d 件：同じセッションで、テストの失敗の後に書き込み、また動かしても同じテストが"
                   "失敗した回数が %d 回以上のもの（設定の stuck_fix_attempts）。書き込みがそのテストに関わるかは見ていない。"
                   % (len(stuck), found["stuck_min"]))
        shown, more = _capped(stuck, cap)
        for row in shown:
            out.append("  - `%s`：最多 %d 回、%d セッション（うち、記録の中で通らないまま終わったもの %d）" % (
                row["key"], row["attempts"], row["sessions"], row["unfixed"]))
        out += more
    if not (unstable or stuck):
        out.append("- 不安定なテストの候補（D7）と、直らない修正の繰り返し（D8）は、見つからなかった。")
    commits = found["commits"]
    if not commits["total"]:
        out.append("- コミットの前のテスト（D9）：この期間に、記録の始まりより後のコミットは無い（HEAD の履歴で見る）。")
        return out
    counts = commits["counts"]
    out.append("- `D9`：コミット %d 件の、直前のテストの記録。%s。テストは kiroku が記録したもの（Kiro の中で動いたもの）"
               "だけを見る。人が端末でしたコミットも数え、誰がしたかは区別していない。" % (
                   commits["total"], "、".join("%s %d 件" % (label, counts[kind])
                                              for kind, label in COMMIT_LABELS if counts.get(kind))))
    if cap is None:
        labels = dict(COMMIT_LABELS)
        for row in commits["rows"]:
            if row["kind"] != "verified":
                place = "（ワークツリー `%s`）" % row["worktree"] if row.get("worktree") else ""
                out.append("  - `%s`（%s）%s：%s" % (row["commit"][:12], row["ts"], place, labels[row["kind"]]))
    return out


def lines(found, rows, cap=None, health=None, fold=False):
    """診断値を、人が読む行にする。骨組みと集約の表示で同じ文面を使う。cap は一覧1つあたりの件数。

    health は記録の健康診断（版11から）。テストの結果を取り込めていないとき、D5 の「書き込みの後のテスト」の
    数を出さない（0件と書くと、確かめていないことの根拠に読まれる。2026-12 の利用者の報告）。
    fold は、D6 で1回だけのツール失敗とタイムアウトを1行にまとめるか（版11から）。版10までの骨組みは、
    どちらも渡さずに、そのころの文面で作る。
    """
    out = []
    for row in found["unloaded"]:
        out.append("- `%s`：読み込みの条件 %s に当たるファイルが、リポジトリに無い。この決まりは読み込まれていない"
                   "（照合は kiroku による。Kiro の照合の細部は未確認）。" % (
                       row["key"], "、".join("`%s`" % p for p in row["patterns"])))
    confirmed = [r for r in found["broken"] if r.get("confirmed", True)]
    candidates = [r for r in found["broken"] if not r.get("confirmed", True)]
    shown, more = _capped(confirmed, cap)
    for row in shown:
        out.append("- `%s`：%s。%s" % (row["key"], row["reason"],
                                      "%d 行目。" % row["line"] if row.get("line") else ""))
    out += [line[2:] for line in more]
    if candidates:
        out.append("- D2 の候補 %d 件：文章の中でコードとして書かれた語のうち、リポジトリに見つからないもの。"
                   "参照なのか、例・使わない手順・これから作る場所なのかは未確認。"
                   "手がかりに使う前に、その行を読んで確かめる。" % len(candidates))
        shown, more = _capped(candidates, cap)
        for row in shown:
            out.append("  - `%s`：%s。%d 行目「%s」" % (row["key"], row["reason"], row["line"], row["text"]))
        out += more
    shown, more = _capped(found["duplicates"], cap)
    for row in shown:
        out.append("- `%s`：同じ文が %d 行ある（例：「%s」）。" % (
            row["key"], row["lines"], row["sample"][:60] + ("…" if len(row["sample"]) > 60 else "")))
    out += [line[2:] for line in more]
    if not (found["unloaded"] or found["broken"] or found["duplicates"]):
        out.append("- 読み込まれない決まり、参照先の無い記述、複数のファイルにある同じ文は、見つからなかった。")
    sense = found["sensors"]
    hooks = "、".join("%s %s" % (label, "・".join("`%s`" % n for n in names))
                     for label, names in sorted(sense["hooks"].items())) or "無し"
    ci = "、".join("`%s`" % n for n in sense["ci"]) or "無し"
    if sense["ci_runs_tests"] is not None:
        ci += "（テストの記録設定の match に一致する行が%s）" % ("ある" if sense["ci_runs_tests"] else "無い")
    lint, more = _capped(sense["lint"], cap)
    after = sense.get("after_writes")
    if after is None:
        written = ""
    elif health and health["tests"]["blind"]:
        written = "記録から：この期間はテストの結果を取り込めていないので、書き込みの後のテストは数えていない（記録の健康診断）。"
    else:
        written = ("記録から：書き込みのあったターン %d 件のうち、最後の書き込みの後に同じターンでテスト実行の記録が"
                   "あるもの %d 件（テストで確かめる必要の無い書き込みも含む）。" % (after["turns"], after["tested"]))
    if after is not None and health and not health["tests"]["blind"] and uncounted(health):
        # 版13から、テストの実行に数えなかったものの数を添える（#39 の2）。版12までの値には、この内訳が無い
        written += "テストの実行に数えていないもの（この期間）：%s。" % uncounted(health)
    if after is not None and health and health["outside"]["files"]:
        written += "リポジトリの外のファイルへの書き込み（%d ファイル）は、数えていない。" % health["outside"]["files"]
    out += ["- `D5`：事後の検査。テストの記録設定 %d 件。hook（kiroku 自身のものを除く）：%s。pre-commit：%s。"
            "CI：%s。lint・型検査の設定：%s。%s" % (
                sense["test_configs"], hooks, "、".join("`%s`" % n for n in sense["precommit"]) or "無し", ci,
                "、".join("`%s`" % n for n in lint) + ("、ほか %d 個" % (len(sense["lint"]) - len(lint)) if more else "")
                or "無し", written)]
    out += test_lines(found, cap, health)
    if rows:
        out += ["", "型ごとの負担（`D6`。回数、セッション数、分母に対する割合）："]
        shown = [row for row in rows if not (fold and row["count"] == 1 and row["target"].startswith(ONE_OFF_KINDS))]
        for row in shown:
            share = "%d%%" % row["share"] if row["share"] is not None else "分母なし"
            out.append("- `%s`：%d 回、%d セッション（%s %d 件のうち %s）" % (
                row["target"], row["count"], row["sessions"], row["base_label"], row["base"], share))
        if len(shown) < len(rows):
            out.append("- このほか、1回だけのツール失敗とタイムアウト：%d 種類（一覧は `aggregate.py --section tools`）。"
                       % (len(rows) - len(shown)))
    return out
