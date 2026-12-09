"""Content-level cumulative owner-result audit, not technical acceptance.

Rewording, withdrawal or status updates are allowed only through explicit
stage_changes referencing the previous item fingerprint. Original attempts
remain immutable; this function does not decide whether a revision is correct.
"""
from collections import Counter
import html
import json
import chip_review as review

CATEGORIES = ('findings', 'forward_risks', 'assumptions', 'questions', 'traceability_observations')


def history_html(history):
    """Escape all owner content and collapse revision evidence by default."""
    if history.get('fingerprint') != review.fingerprint({k:v for k,v in history.items() if k!='fingerprint'}):
        raise ValueError('Stage history content changed')
    labels = dict(zip(CATEGORIES, ('发现','前瞻风险','假设','待答问题','追溯观察')))
    def text(value):
        return html.escape(str(value), quote=True)
    def original(value):
        return text(json.dumps(value, ensure_ascii=False, indent=2)) if value is not None else '无（显式撤回）'
    cross=history.get('continuation',{}).get('cross_attempt_content_retention',[])
    for row in cross:
        if (row.get('fingerprint')!=review.fingerprint({k:v for k,v in row.items() if k!='fingerprint'})
                or row.get('format')!='ccr-cross-attempt-content-retention/v1' or row.get('audit_status')!='checked'):
            raise ValueError('Cross-attempt content history changed')
    displayed=[*history['transitions'],*cross]
    parts = ['<section id="stage-history"><h2>分阶段审查与修订记录</h2>',
             '<p>记录变更不等于技术批准；累计检查只验证内容连续性，不证明理由正确、问题已修复或实际调用已返回。</p>',
             '<p>保留阶段数：'+text(len(history['stages']))+'；显式修订数：'+
             text(sum(len(row['changes']) for row in displayed))+'</p>']
    if cross:
        parts.append('<p>跨轮结果替换内容核验：'+text(len(cross))+
            ' 项；前轮会话和读取证明仍为历史来源，不计作本轮读取。</p>')
    for transition in displayed:
        if transition['audit_status']!='checked':
            parts.append('<p>'+text(transition['task_id'])+'：本阶段未建立累计内容检查，不应视为已验证保留。</p>')
        for entry in transition['changes']:
            declaration = entry['declaration']
            parts.append('<details><summary>'+text(transition['task_id'])+'：'+
                         text(labels[declaration['category']])+'显式'+
                         ('撤回' if declaration['replacement_fingerprint'] is None else '修订')+'</summary><p>阶段：'+
                         text(transition['previous_slot'])+' → '+text(transition['slot'])+'</p><p>理由：'+
                         text(declaration['reason'])+'</p><p>数量：'+text(declaration['count'])+
                         '；技术批准：未建立</p><h3>先前原文</h3><pre>'+original(entry['previous_item'])+
                         '</pre><h3>当前原文</h3><pre>'+original(entry['replacement_item'])+'</pre></details>')
    parts.append('<details><summary>阶段与不可变制品索引</summary><ul>')
    for stage in history['stages']:
        parts.append('<li>'+text(stage['task_id'])+' / '+text(stage['slot'])+
                     '：<code>'+text(stage['snapshot_path'])+'</code><br>SHA-256：<code>'+
                     text(stage['result_sha256'])+'</code></li>')
    parts.append('</ul></details>')
    if history.get('continuation'):
        previous=history['continuation']['historical_stage_history']
        if previous.get('fingerprint')!=review.fingerprint({k:v for k,v in previous.items() if k!='fingerprint'}):
            raise ValueError('Historical stage history changed')
        parts.append('<h3>前轮保留记录</h3><p>前轮阶段与修订未改写，不计作本轮原生成功。'
            '保留历史阶段数：'+text(len(previous['stages']))+'。</p>'
            '<details><summary>查看前轮阶段、修订和来源</summary><pre>'+
            original(history['continuation'])+'</pre></details>')
    parts.append('</section>')
    return ''.join(parts)


def items(document, category):
    values = document.get(category, [])
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        raise ValueError('Cumulative '+category+' must be an object array')
    return Counter(review.fingerprint(value) for value in values)


def audit(previous, current):
    if not isinstance(previous, dict) or not isinstance(current, dict):
        raise ValueError('Cumulative audit needs two original result objects')
    for name in ('format', 'task_id', 'task_fingerprint', 'manifest_fingerprint'):
        if previous.get(name) != current.get(name) or not current.get(name):
            raise ValueError('Cumulative audit must use the same original owner/scope')
    old_changes, new_changes = items(previous, 'stage_changes'), items(current, 'stage_changes')
    if old_changes - new_changes:
        raise ValueError('Prior stage_changes history disappeared')
    changes = current.get('stage_changes', [])
    introduced = new_changes - old_changes
    replacements = {category: Counter() for category in CATEGORIES}
    explicit = []
    for change in changes:
        change_hash = review.fingerprint(change)
        if introduced[change_hash] == 0:
            continue
        introduced[change_hash] -= 1
        if (set(change) != {'category', 'previous_fingerprint', 'replacement_fingerprint', 'reason', 'count'} or
            change['category'] not in CATEGORIES or type(change['count']) is not int or
            change['count'] < 1 or not isinstance(change['reason'], str) or
            not change['reason'].strip() or len(change['reason']) > 16384):
            raise ValueError('New stage_changes needs category/previous/replacement/reason/positive count')
        category = change['category']
        old = items(previous, category)
        new = items(current, category)
        missing = old - new
        prior = change['previous_fingerprint']
        replacement = change['replacement_fingerprint']
        if not isinstance(prior, str) or prior not in missing:
            raise ValueError('Revision must reference an actually removed previous item')
        if replacement is not None and (not isinstance(replacement, str) or replacement not in new):
            raise ValueError('Revision replacement must occur in the current same-category result')
        replacements[category][prior] += change['count']
        explicit.append(change)
    for category in CATEGORIES:
        missing = items(previous, category) - items(current, category)
        if missing != replacements[category]:
            raise ValueError('Cumulative '+category+' dropped/changed without exact explicit revision')
    previous_coverage = previous.get('file_coverage')
    current_coverage = current.get('file_coverage')
    if not isinstance(previous_coverage, dict) or not isinstance(current_coverage, dict):
        raise ValueError('Cumulative audit needs original whole-file coverage')
    if set(previous_coverage) != set(current_coverage):
        raise ValueError('Cumulative file scope changed')
    for path, value in previous_coverage.items():
        candidate = current_coverage[path]
        if (not isinstance(value, dict) or not isinstance(candidate, dict) or
            value.get('source_sha256') != candidate.get('source_sha256') or
            current.get('status') == 'completed' and value.get('status') == 'complete' and candidate.get('status') != 'complete'):
            raise ValueError('Cumulative file coverage/hash regressed')
    return {'format':'chip-review-stage-retention/v1', 'previous_result_fingerprint':review.fingerprint(previous),
            'current_result_fingerprint':review.fingerprint(current), 'retained_or_explicitly_revised':True,
            'explicit_changes':explicit, 'technical_revision_accepted':False,
            'policy':'Content continuity only. Explicit revisions are not approved technical decisions.'}
