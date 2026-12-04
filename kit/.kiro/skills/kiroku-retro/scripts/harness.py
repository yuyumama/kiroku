"""比較対象の所在と、steering の重さを出す。設定本文・秘密値は集約出力に複製しない。"""
import re
import os
import subprocess
from pathlib import Path

# git が使えないときに、AGENTS.md を探さないディレクトリ。最初の値で、根拠は薄い。
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}
KIROKU_DATA = ".kiro/kiroku/"
STEERING_GUIDE_CHARS = 8000  # 常時読み込みの目安の既定値（設定の steering_always_chars）。超えたら、足す前に分割や条件付きを検討する
# .agents/skills/ と ~/.agents/skills/ を読む Kiro の版。Kiro の資料（kiro.dev/docs/skills/、2026-11-30 更新）：
# 「In Kiro CLI 3.7.1 or later, Kiro also loads skills from .agents/skills/ in the workspace and ~/.agents/skills/
# in your home directory.」IDE が読むかは資料に無い。kiroku は Kiro の版を知らないので、表と一覧に添える（#42）。
AGENTS_SKILLS_SINCE = "Kiro CLI 3.7.1 以降"
AGENTS_SKILLS_VERSION = 13   # この置き場を出すようになった、レポートの形式の版（added_in）


def kiro_home():
    """Kiro のユーザー設定の置き場（KIRO_HOME があればそこ、無ければ ~/.kiro）。"""
    return os.environ.get("KIRO_HOME") or os.path.join(os.path.expanduser("~"), ".kiro")


def agents_home():
    """ホームの .agents。Kiro CLI 3.7.1 以降は、その下の skills/ の skill も読む。

    資料は「~/.agents/skills/ in your home directory」と書き、KIRO_HOME には触れていない。KIRO_HOME を変えても、
    ホームの下を見る。似た実装（docker-agent、OpenHands）も、ホームの下の ~/.agents/skills/ を読む。
    KIRO_HOME を変えたときに Kiro がどこを読むかは、実機で確かめていない。
    """
    return os.path.join(os.path.expanduser("~"), ".agents")


def display(root, scope, path):
    """表に出す短いパス。プロジェクト内はルートから、ユーザー共通は ~/.kiro（KIRO_HOME）か ~/.agents から。"""
    if scope == "project":
        bases = [(Path(root), "")]
    else:
        bases = [(Path(kiro_home()), "~/.kiro/"), (Path(agents_home()), "~/.agents/")]
    for base, prefix in bases:
        try:
            return prefix + Path(path).relative_to(base).as_posix()
        except ValueError:
            continue
    return str(path)


def repo_files(root):
    """リポジトリのファイル（ルートからの相対パス、/ 区切り）。kiroku の生データは除く。

    git が使えれば、追跡しているファイルと、無視されていない未追跡のファイル。
    使えなければ、ディレクトリを辿る（SKIP_DIRS は辿らない）。
    """
    try:
        done = subprocess.run(["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
                              capture_output=True, timeout=60)
        names = done.stdout.decode("utf-8", "replace").split("\0") if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        names = None
    if names is not None:
        return sorted({n for n in names if n and not n.startswith(KIROKU_DATA)})
    found = []
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        relative = Path(directory).relative_to(root).as_posix()
        prefix = "" if relative == "." else relative + "/"
        if prefix.startswith(KIROKU_DATA):
            continue
        found += [prefix + name for name in files]
    return sorted(found)


def agents_files(root):
    """リポジトリ内の AGENTS.md（直下とサブディレクトリ）。Kiro はサブディレクトリのものも常に読み込む。"""
    return [Path(root) / name for name in repo_files(root) if name.split("/")[-1] == "AGENTS.md"]


def _location(scope, path):
    """1つの所在の行。ファイルの一覧（ディレクトリなら中のすべて）と、あり・なし・読めないの状態。"""
    row = {"scope": scope, "path": str(path), "status": "present", "files": []}
    try:
        path.stat()
        if path.is_file():
            row["files"] = [str(path)]
        else:
            def onerror(error):
                row["status"] = "unreadable"
            for directory, dirs, files in os.walk(path, onerror=onerror, followlinks=False):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                row["files"].extend(str(Path(directory) / f) for f in sorted(files) if not f.endswith(".pyc"))
    except FileNotFoundError:
        row["status"] = "absent"
    except OSError:
        row["status"] = "unreadable"
    return row


def inventory(root):
    result = []
    for scope, base, agents in (("project", Path(root) / ".kiro", Path(root) / ".agents"),
                                ("user", Path(kiro_home()), Path(agents_home()))):
        for name in ("steering", "hooks", "skills", "agents", "settings/mcp.json"):
            result.append(_location(scope, base / name))
            if name == "skills":
                # Kiro CLI 3.7.1 以降は、.agents/skills/ と ~/.agents/skills/ の skill も読む（#42）。
                # added_in：この所在を出すようになった、レポートの形式の版。以前の版のレポートの検査では除く。
                result.append(dict(_location(scope, agents / "skills"), added_in=AGENTS_SKILLS_VERSION,
                                   since=AGENTS_SKILLS_SINCE))
        if scope == "project":
            # AGENTS.md はディレクトリにまとまっていないので、リポジトリ内のすべてを1つの所在として出す。
            # ユーザー共通の AGENTS.md は ~/.kiro/steering/ に置くので、steering の所在に含まれる。
            # added_in：この所在を出すようになった、レポートの形式の版。以前の版のレポートの検査では除く。
            row = {"scope": scope, "path": str(Path(root) / "AGENTS.md"), "status": "absent", "files": [],
                   "added_in": 3}
            try:
                Path(root).stat()
                steering = (Path(root) / ".kiro" / "steering").resolve()
                for path in agents_files(root):
                    try:
                        path.stat()
                    except FileNotFoundError:
                        continue   # 追跡されているが、作業ツリーから消えたもの
                    if not path.resolve().is_relative_to(steering):
                        row["files"].append(str(path))
                row["status"] = "present" if row["files"] else "absent"
            except OSError:
                row["status"] = "unreadable"
            result.append(row)
    return result


INCLUSION = re.compile(r"^inclusion:\s*[\"']?([A-Za-z]+)", re.M)


def steering_weight(root):
    """steering と AGENTS.md の大きさと、読み込みの条件を出す。

    常時読み込みが増え続けると、既存の決まりが埋もれる。足す案の前に合計を見られるようにする。
    """
    home = os.environ.get("KIRO_HOME") or os.path.join(os.path.expanduser("~"), ".kiro")
    places = [("project", Path(root) / ".kiro" / "steering"), ("user", Path(home) / "steering")]
    files = []
    for scope, base in places:
        for directory, dirs, names in os.walk(base, followlinks=False):
            dirs.sort()
            for name in sorted(names):
                if name.lower().endswith(".md"):
                    files.append((scope, Path(directory) / name))
    seen = {path.resolve() for _, path in files}
    for agents in agents_files(root):   # 直下とサブディレクトリ。steering の中にあるものは数え済み
        if agents.is_file() and agents.resolve() not in seen:
            seen.add(agents.resolve())
            files.append(("project", agents))
    rows = []

    def display(scope, path):
        """表に出す短いパス。プロジェクト内はルートから、ユーザー共通は ~/.kiro から。"""
        base, prefix = (Path(root), "") if scope == "project" else (Path(home), "~/.kiro/")
        try:
            return prefix + path.relative_to(base).as_posix()
        except ValueError:
            return str(path)

    for scope, path in files:
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            rows.append({"scope": scope, "path": str(path), "display": display(scope, path),
                         "inclusion": "unreadable", "chars": 0})
            continue
        inclusion = "always"  # 既定。AGENTS.md は条件を指定できず、常に読み込まれる。
        if path.name != "AGENTS.md" and text.startswith("---"):
            end = text.find("\n---", 3)
            found = INCLUSION.search(text[:end]) if end != -1 else None
            if found:
                inclusion = found.group(1)
        rows.append({"scope": scope, "path": str(path), "display": display(scope, path),
                     "inclusion": inclusion, "chars": len(text)})
    always = {scope: sum(r["chars"] for r in rows if r["scope"] == scope and r["inclusion"] == "always")
              for scope in ("project", "user")}
    return {"files": rows, "always_chars": always, "always_total": sum(always.values())}


OWN_SKILL = "kiroku-retro"
OWN_AGENT_FILES = ("kiroku-retro.json",)
OWN_HOOK_PREFIX = "kiroku-"
DESCRIPTION_CHARS = 160   # 集約に出す説明文の長さ。最初の値


def _front_matter(text):
    """先頭の `---` で囲まれた部分の、`名前: 値` の組（1行の値と、`>`・`|` で続く数行の値）。"""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    found, key = {}, None
    for line in text[3:end].splitlines():
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$", line)
        if match:
            key, value = match.group(1), match.group(2).strip()
            found[key] = "" if value in (">", "|", ">-", "|-") else value.strip("'\"")
        elif key and line.startswith((" ", "\t")):
            found[key] = (found[key] + " " + line.strip()).strip()
    return found


def _short(text):
    text = " ".join(str(text or "").split())
    return text if len(text) <= DESCRIPTION_CHARS else text[:DESCRIPTION_CHARS] + "…"


def mechanisms(root):
    """kiroku 以外の skill、エージェント、hook と、その説明文（プロジェクト内とユーザー共通）。

    案を作る前に、型に関わる既存の仕組みを使えないかを見るため（「文章を足す前に、仕組みを使う」）。
    説明文だけを出し、本文は出さない。中身は、振り返りのエージェントが読み取りツールで開く。
    読めない定義は、黙って飛ばさず、kind が unread の行にする（hook が動いていないことの手がかりになる）。
    """
    import json   # このモジュールの読み込みを軽く保つ
    rows = []

    def unread(scope, path, base, prefix, reason, **extra):
        rows.append(dict({"kind": "unread", "scope": scope, "path": prefix + path.relative_to(base).as_posix(),
                          "name": path.name, "description": reason}, **extra))

    def skills(scope, base, prefix, **extra):
        for path in sorted((base / "skills").glob("*/SKILL.md")):
            if path.parent.name == OWN_SKILL:
                continue
            try:
                meta = _front_matter(path.read_text(encoding="utf-8-sig", errors="replace"))
            except OSError:
                unread(scope, path, base, prefix, "ファイルを読めない", **extra)
                continue
            rows.append(dict({"kind": "skill", "scope": scope, "path": prefix + path.relative_to(base).as_posix(),
                              "name": meta.get("name") or path.parent.name,
                              "description": _short(meta.get("description"))}, **extra))

    # .agents/skills/ と ~/.agents/skills/ は Kiro CLI 3.7.1 以降が読む（#42）。added_in は、一覧に出すようになった
    # レポートの形式の版。以前の版のレポートの手がかりの照合では除く。
    later = {"added_in": AGENTS_SKILLS_VERSION, "since": AGENTS_SKILLS_SINCE}
    for scope, base, prefix, agents, agents_prefix in (
            ("project", Path(root) / ".kiro", ".kiro/", Path(root) / ".agents", ".agents/"),
            ("user", Path(kiro_home()), "~/.kiro/", Path(agents_home()), "~/.agents/")):
        skills(scope, base, prefix)
        skills(scope, agents, agents_prefix, **later)
        for path in sorted((base / "agents").glob("*")):
            if not path.is_file() or path.name in OWN_AGENT_FILES or path.suffix not in (".json", ".md"):
                continue
            try:
                text = path.read_text(encoding="utf-8-sig", errors="replace")
                meta = json.loads(text) if path.suffix == ".json" else _front_matter(text)
            except (OSError, ValueError):
                unread(scope, path, base, prefix, "ファイルを読めない、または JSON として読めない")
                continue
            if not isinstance(meta, dict):
                unread(scope, path, base, prefix, "定義の形が分からない（JSON のオブジェクトでない）")
                continue
            rows.append({"kind": "agent", "scope": scope, "path": prefix + path.relative_to(base).as_posix(),
                         "name": str(meta.get("name") or path.stem), "description": _short(meta.get("description"))})
        for path in sorted((base / "hooks").glob("*.json")):
            try:
                hooks = json.loads(path.read_text(encoding="utf-8-sig", errors="replace")).get("hooks")
            except (OSError, ValueError):
                unread(scope, path, base, prefix, "ファイルを読めない、または JSON として読めない")
                continue
            except AttributeError:
                hooks = None
            if not isinstance(hooks, list):
                unread(scope, path, base, prefix, "定義の形が分からない（`hooks` の一覧が無い）")
                continue
            for hook in hooks:
                if not isinstance(hook, dict) or str(hook.get("name") or "").startswith(OWN_HOOK_PREFIX):
                    continue
                rows.append({"kind": "hook", "scope": scope, "path": prefix + path.relative_to(base).as_posix(),
                             "name": str(hook.get("name") or "名前なし"), "trigger": str(hook.get("trigger") or "不明"),
                             "description": _short(hook.get("description"))})
    shadow_skills(rows)
    return rows


def shadow_skills(rows):
    """同じ名前の skill のうち、Kiro が読まない側に、優先される側のパス（shadowed_by）を書く。

    Kiro の資料（kiro.dev/docs/skills/、2026-11-30 更新）：「Within one scope, a .kiro/skills/ skill wins over an
    .agents/skills/ skill with the same name.」「When skills share the same name, workspace skills take priority over
    global skills.」一覧の並び（.kiro/skills/、.agents/skills/、~/.kiro/skills/、~/.agents/skills/）が、そのまま優先の
    順になる。.agents/skills/ と ~/.kiro/skills/ の間は、2つ目の一般の決まり（ワークスペースが勝つ）による。どれも実機
    では確かめていない。名前は、資料でフォルダ名と同じにする決まりなので、フォルダ名で比べる（front matter の name が
    フォルダ名と違うときの Kiro の振る舞いは、資料に無い）。読めない定義は比べない。
    """
    first = {}
    for row in rows:
        if row["kind"] != "skill":
            continue
        folder = row["path"].rsplit("/", 2)[-2]
        if folder in first:
            row["shadowed_by"] = first[folder]
        else:
            first[folder] = row["path"]
