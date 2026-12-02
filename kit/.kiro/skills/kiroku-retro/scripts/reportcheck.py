"""レポートの数値・対象の型を記録と照合する。文章の意味は判定しない。"""
import json
import re

import diagnose
import skeleton
from ledger import HEADING, TARGET, form_of


def facts(data):
    targets = {}
    for row in data['tool_failures']:
        prefix = {'tool_failure': 'tool', 'tool_denied': 'denied',
                  'tool_cancelled': 'cancelled', 'tool_timeout': 'timeout'}[row['type']]
        targets[prefix + ':' + row['command_key']] = {'count': row['count'], 'sessions': row['sessions']}
    for row in data['topics']:
        if row['candidate']:
            targets['topic:' + row['topic']] = {'count': row['count'], 'sessions': row['sessions']}
    for row in data['test_failures']:
        if row['class'] == 'regression':
            targets['test:' + row['test_id']] = {'count': row['count'], 'sessions': row['sessions']}
    for row in (data.get('approvals') or {}).get('groups') or []:   # 版8から。以前の版の検証値（as_version）では除く
        if row['candidate']:
            targets[row['target']] = {'count': row['approved'], 'sessions': row['sessions']}
    plan = data['reading_plan']
    found = {'since': data['since'], 'until': data['until'], 'events': data['event_count'],
            'sessions': {k: data['coverage'][k] for k in ('sessions', 'recorded', 'log_only')},
            'session_agents': {r['session_id']: r.get('agent') for r in data['sessions']},
            'unread': len(plan['read']) + plan['rest'],
            'test_runs': sum(p['test_runs'] for p in data['periods'].values()),
            'test_results_unknown': len(data['test_result_gaps']),
            'unrecorded_calls': {kind: sum(r['count'] for r in data['unrecorded_calls'] if r['kind'] == kind)
                                 for kind in ('blocked', 'interrupted')},
            'targets': targets,
            'harness': [{k: r[k] for k in ('scope', 'path', 'status')} for r in data['harness']],
            'test_configuration': data['test_configuration']}
    if data.get('diagnostics') is not None:   # 版4から。以前の版の検証値（as_version）では除く
        found['diagnostics'] = diagnose.keys(data['diagnostics'])
    return found


def extract(text):
    blocks = re.findall(r'^```kiroku-facts\s*\n(.*?)^```\s*$', text, re.M | re.S)
    if len(blocks) != 1:
        raise ValueError('kiroku-facts の JSON ブロックを1個書いてください')
    value = json.loads(blocks[0])
    if not isinstance(value, dict) or not all(k in value for k in ('since', 'until')):
        raise ValueError('kiroku-facts の期間がありません')
    return value


LENSES = tuple("V%d" % n for n in range(1, 9))   # 一歩先の観点（references/harness-guide.md）
ONE_STEP_HEADING = "## 一歩先の改善案"
FIELD = re.compile(r"^\s*[-*]\s*(観点|段|手がかり|確かめ方)[：:]\s*(.*)$")
FILE_CITATION = re.compile(r"引用（ファイル）[：:]\s*`([^`]+)`")


def one_step(text, expected, limit, paths=None, targets=()):
    """一歩先の改善案の節を確かめる。文章の意味と、案の価値は判定しない。

    確かめるのは、件数が上限以内か、各案に観点（V1〜V8）、段（観測の段→案の段。上がっていること）、
    手がかり（集約にある型か診断値を1つ以上）、確かめ方が書かれているか。
    paths は、比べたハーネスの表のファイル（版6から。それより前の版は None）。手がかりに書けるが、
    そのときは、その案の中に、そのファイルからの引用（引用（ファイル）：…）が要る。
    文書に書かれた手作業の確認などを、根拠を示して手がかりにするため。引用の実在は citations が確かめる。
    targets は、骨組みを作った時点のベストプラクティス集の候補と未確認の項目（practice:<ID>。版7から）。
    """
    lines = text.splitlines()
    if ONE_STEP_HEADING not in lines:
        return ['「%s」の節がありません。骨組みのとおりに残してください。' % ONE_STEP_HEADING[3:]]
    section = []
    for line in lines[lines.index(ONE_STEP_HEADING) + 1:]:
        if line.startswith('## '):
            break
        if not skeleton.BUDGET_LINE.match(line):   # スクリプトが書いた目安の行（版12から）は、案に数えない
            section.append(line)
    content = [line.strip() for line in section if line.strip()]
    if content in ([], ['なし'], ['なし。']):
        return []
    proposals, current = [], None
    for line in section:
        heading = HEADING.match(line)
        if heading:
            current = {'number': heading.group(1), 'fields': {}, 'files': set()}
            proposals.append(current)
        elif current is not None:
            field = FIELD.match(line)
            if field:
                current['fields'][field.group(1)] = field.group(2).strip()
            quoted = FILE_CITATION.search(line)
            if quoted:
                current['files'].add(quoted.group(1).strip())
    if not proposals:
        return ['一歩先の改善案は、案ごとに `### P<番号>. ` の見出しで書いてください。無ければ「なし」と書きます。']
    errors = []
    if limit is not None and len(proposals) > limit:
        errors.append('一歩先の改善案が %d 件あります。上限は %d 件です。価値の大きいものに絞り、残りは個別の改善案か'
                      '様子見にしてください。' % (len(proposals), limit))
    files = set(paths or ())
    known = set(expected.get('targets', {})) | set(expected.get('diagnostics', [])) | files | set(targets)
    for row in proposals:
        fields, name = row['fields'], row['number']
        lenses = re.findall(r'V\d+', fields.get('観点', ''))
        if not lenses or any(lens not in LENSES for lens in lenses):
            errors.append('%s：観点を V1〜V8 で書いてください（手引きの「一歩先の案」）。' % name)
        steps = [int(n) for n in re.findall(r'[1-3]', fields.get('段', ''))]
        if len(steps) < 2 or steps[1] <= steps[0]:
            errors.append('%s：段を「観測の段→案の段」で書き、案の段を観測より上にしてください'
                          '（1 事例、2 種類、3 環境）。上がらない案は、個別の改善案にします。' % name)
        cited = re.findall(r'`([^`]+)`', fields.get('手がかり', ''))
        if not any(c in known for c in cited):
            errors.append('%s：手がかりに、集約にある型か診断値（`D1:…` など）%sを1つ以上、バッククォートで'
                          '囲んで書いてください。観測につながらない一般論は、一歩先の案にしません。' % (
                              name, '、比べたハーネスの表のファイル' if paths is not None else ''))
        unquoted = sorted(c for c in set(cited) & files if c not in row['files'])
        if unquoted:
            errors.append('%s：手がかりのファイル %s からの引用（引用（ファイル）：`…`「…」）を、この案に書いてください。'
                          'ファイルを手がかりにするときは、根拠にした一節を示します。' % (
                              name, '、'.join('`%s`' % c for c in unquoted)))
        unknown = [c for c in cited if (c.startswith('D') and ':' in c or re.fullmatch(r'D\d', c)
                                        or c.split(':', 1)[0] in ('topic', 'tool', 'denied', 'cancelled',
                                                                  'timeout', 'test', 'practice', 'approval'))
                   and c not in known]
        if unknown:
            errors.append('%s：集約に無い手がかり：%s' % (name, '、'.join(unknown)))
        if not fields.get('確かめ方'):
            errors.append('%s：確かめ方（案が働いたと分かるもの）を書いてください。' % name)
    return errors


TRACKED = ('approval:', 'practice:')   # 回数や状態で追う型。手がかりに書いたら、対象の型にも書く


def untracked(text, known):
    """`approval:…`・`practice:…` を書いたのに、「対象の型」の行が無い案（版9から）。

    対象の型が無いと、台帳が採否と、その後の承認の数や状態を追えない（2026-11-25 の実機の確認の D33）。
    """
    errors, current = [], None
    sections = []
    for line in text.splitlines():
        heading = HEADING.match(line)
        if heading:
            current = [heading.group(1), [], False]
            sections.append(current)
        elif line.startswith('#'):
            current = None
        elif current is not None:
            current[1] += [c for c in re.findall(r'`([^`]+)`', line) if c.startswith(TRACKED) and c in known]
            current[2] = current[2] or bool(TARGET.search(line))
    for number, names, has_target in sections:
        if names and not has_target:
            errors.append('%s：%s を書いた案には、「- 対象の型：`%s`」の行も書いてください。採否と、その後の追跡に使います。'
                          % (number, '、'.join('`%s`' % n for n in dict.fromkeys(names)), names[0]))
    return errors


def validate(text, expected, numbers=True, extra=()):
    """numbers は、案の番号の重複を不一致にするか。版2までのレポートは、そのころの規則どおり見ない
    （台帳は、どの版のレポートでも、重複した番号への判断を記録しない）。
    extra は、検証値の外で対象の型に認めるもの（骨組みを作った時点のベストプラクティス集の候補と未確認の項目。
    版7から）。"""
    errors = []
    try:
        if extract(text) != expected:
            errors.append('検証値が集約と一致しません。件数・所在・設定を再確認してください。')
    except (ValueError, TypeError):
        errors.append('kiroku-facts を読み取れません。集約の検証値をそのまま使ってください。')
    # 引用した過去の案ではなく、今回の案に属する対象だけを検査する。
    current = False
    titles = {}
    for line in text.splitlines():
        heading = HEADING.match(line)
        if heading:
            current = True
            titles.setdefault(heading.group(1), []).append(heading.group(2).strip())
        elif line.startswith('#'):
            current = False
        elif current:
            target = TARGET.search(line)
            name = target.group(1).strip() if target else None
            if name and name.startswith('practice:') and name not in expected['targets'] and name not in extra:
                errors.append('ベストプラクティス集の候補にない対象の型：%s（対象の型に書けるのは、骨組みの'
                              '「ベストプラクティス集との照らし合わせ」の「候補」と「未確認」の項目だけです）' % name)
            elif name and name not in expected['targets'] and name not in extra:
                errors.append('集約にない対象の型：' + name)
    for number, names in titles.items() if numbers else ():
        if len(names) > 1:
            # 同じ番号の案が複数あると、「P1 は採用」がどの案のことか決まらない。
            errors.append('案の番号 %s が %d 回使われています。プロジェクト内とユーザー共通を通して、'
                          'P1 からの通し番号にしてください：%s' % (number, len(names), '／'.join(names)))
    return errors


# 版12から：案を「決まりの文章を足す」だけにしないための形の検査。文章の意味と、案の妥当性は判定しない。
PROPOSAL_SECTIONS = ("## 一歩先の改善案", "## ハーネスへの改善案（プロジェクト内）", "## ハーネスへの改善案（ユーザー共通）")
OBSERVED_SECTION = "## 観測した型・継続方針"
ANY_FIELD = re.compile(r"^\s*[-*]\s*([^：:`]{1,20})[：:]\s*(.*)$")
TYPE_HEADING = re.compile(r"^###\s+\d+[.．]")
# 新しく作ると、既定で常時読み込みになる決まりのファイル（表示の形のパス）。steering は inclusion の既定が always、
# AGENTS.md は条件を指定できない（references/harness-guide.md の「steering の案」）。
RULE_FILE = re.compile(r"^(~/)?\.kiro/steering/.+\.md$|(^|/)AGENTS\.md$")
# 既存の決まりが効かなかった理由（references/harness-guide.md の「既存の決まりが効かなかった理由を切り分ける」）
NOT_WORKED = ("読み込まれていない", "渡っていない", "呼ばれていない", "上書きされている", "曖昧", "埋もれている",
              "実行できない", "文章では守れない")
CANNOT_WRITE = "文章では守れない"
# 記録から数える型。採用した後の効果を、記録から数えて追える（会話からの型 topic: は、のちのノートのトピックの
# 名前に頼る）。同じ出来事なら、対象の型にはこちらを書く（2026-12-02 の実機の確認、D40）。
RECORD_KINDS = ("tool:", "test:", "timeout:", "denied:", "cancelled:")


def _blank(value):
    """欄の値が空か「なし」か。"""
    value = (value or "").strip()
    return not value or value.startswith(("なし", "無し"))


def _sections(text, headings, heading_re):
    """指定した節の中の、見出しごとの欄（名前 → 値。同じ名前は最初のもの）。"""
    rows, current, inside = [], None, False
    for line in text.splitlines():
        if line.startswith("## "):
            inside, current = line.strip() in headings, None
            continue
        if not inside:
            continue
        match = heading_re.match(line)
        if match:
            current = {"number": match.group(1) if match.groups() else line.strip(), "fields": {}}
            rows.append(current)
        elif line.startswith("#"):
            current = None
        elif current is not None:
            field = ANY_FIELD.match(line)
            if field:
                current["fields"].setdefault(field.group(1).strip(), field.group(2).strip())
    return rows


def form_rules(text, budget=None):
    """案の形の検査（版12から）。(不一致, 知らせ) を返す。

    - 形が steering の案には「仕組みにしない理由」が要る。hook、テスト、lint、skill にしない理由を書かせ、
      決まりの文章を足すだけの案を、仕組みにできないかを考えた後にだけ出させる（Claude Code の
      ベストプラクティス：「If something has to happen every time, make it a hook」）。
    - 対象の型に、既存の決まりがある（観測した型の「対応する既存の決まり」が「なし」でない）案には、
      「効かなかった理由」が要る（手引きの8つの理由のどれか）。「文章では守れない」なら、steering にはしない
      （同：強調しても守られない行は hook に移す）。
    - 対象の型が会話からの型（topic:）で、同じ案に記録からの型があるときは、知らせる（不一致にはしない）。
      同じ出来事なら、記録からの型のほうが、採用した後の効果を記録から数えて追える。
    - 常時読み込みの決まりが目安を超えているとき（budget。骨組みを作った時点の控え）、常時読み込みのファイルか、
      新しい steering・AGENTS.md（控えに無いもの。既定で常時読み込みになる）を対象にする案には「削る・移すもの」が要る
      （backpass の予算：足す案は、何を削って払うかを書く）。新しいファイルを条件付きにするなら、そう書けばよい。
    """
    errors, notices = [], []
    observed = {}
    for row in _sections(text, (OBSERVED_SECTION,), TYPE_HEADING):
        for name in re.findall(r"`([^`]+)`", row["fields"].get("対象の型", "")):
            observed.setdefault(name, row["fields"].get("対応する既存の決まり"))
    over = bool(budget) and budget.get("total", 0) > budget.get("guide", 0)
    always = set(budget.get("files") or []) if over else set()
    known = always | set(budget.get("other") or []) if over else set()
    forms = {}
    for row in _sections(text, PROPOSAL_SECTIONS, HEADING):
        fields, number = row["fields"], row["number"]
        form = form_of(fields.get("形"))
        forms[form or "記載なし"] = forms.get(form or "記載なし", 0) + 1
        steering = "steering" in form
        if steering and _blank(fields.get("仕組みにしない理由")):
            errors.append("%s：形が steering の案には、「- 仕組みにしない理由：」を書いてください。hook、テスト、lint、"
                          "skill にしない理由です。「不要になる条件」に今すぐ作れる仕組みを書いたなら、その仕組みを案にします。"
                          % number)
        existing = [name for name in re.findall(r"`([^`]+)`", fields.get("対象の型", ""))
                    if name in observed and not _blank(observed[name])]
        if existing:
            reason = fields.get("効かなかった理由", "")
            if not any(label in reason for label in NOT_WORKED):
                errors.append("%s：対象の型 `%s` には、既存の決まりがあります。足す前に、「- 効かなかった理由：」を、"
                              "手引きの理由（%s）のどれかで書いてください。" % (number, existing[0], "、".join(NOT_WORKED)))
            elif CANNOT_WRITE in reason and steering:
                errors.append("%s：「%s」とした決まりを、steering に書き足しています。hook、テスト、lint などの"
                              "仕組みにしてください。" % (number, CANNOT_WRITE))
        named = re.findall(r"`([^`]+)`", fields.get("対象の型", ""))
        recorded = sorted({name for value in fields.values() for name in re.findall(r"`([^`]+)`", value)
                           if name.startswith(RECORD_KINDS)})
        if named and named[0].startswith("topic:") and recorded:
            notices.append("%s：対象の型は会話からの型 `%s` ですが、この案に記録からの型（%s）があります。同じ出来事なら、"
                           "対象の型には記録からの型を書き、観測した型の対象の型にも同じ型を書きます。採用した後の効果を、"
                           "記録から数えて追えるためです。" % (number, named[0], "、".join("`%s`" % n for n in recorded)))
        targets = {re.sub(r"^\./", "", p.strip()) for p in re.findall(r"`([^`]+)`", fields.get("対象のファイル", ""))}
        hit = sorted(targets & always)
        new = sorted(p for p in targets - known if RULE_FILE.search(p)) if over else []
        if (hit or new) and _blank(fields.get("削る・移すもの")):
            what = ["常時読み込みのファイル（%s）" % "、".join("`%s`" % p for p in hit)] if hit else []
            what += ["新しい steering か AGENTS.md（%s）" % "、".join("`%s`" % p for p in new)] if new else []
            errors.append("%s：常時読み込みの決まりは %d 文字で、目安（%d 文字）を超えています。%sを対象にする案には、"
                          "「- 削る・移すもの：」に、削るものか、条件付きの読み込みや skill に移すものを書いてください。"
                          "新しいファイルを条件付きで読み込む（fileMatch、auto、manual）なら、そう書きます。" % (
                              number, budget["total"], budget["guide"], "や".join(what)))
    if forms:
        notices.append("案の形：%s" % "、".join("%s %d 件" % item for item in sorted(
            forms.items(), key=lambda item: (-item[1], item[0]))))
    return errors, notices
