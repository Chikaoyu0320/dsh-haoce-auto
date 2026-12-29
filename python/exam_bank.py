"""题库匹配：把「正确答案」映射到「当前这张卷子上的选项字母」。

难点全在选项乱序上。平台每次下发试卷，选项顺序都可能变
（试卷的 optionShuffle = "1" 就是允许打乱），所以题库里存字母是没用的。

正确做法：题库里存**正确答案的选项文本**，答题时在当前卷子的选项里
按文本反查，得到这一刻的字母。

匹配优先级（从最可靠到最不可靠）：
  1. questionUuid 完全相同          → 同一道题，直接用
  2. 题干文本高相似（>=0.86）        → 同一道题，选项再按文本对
  3. 题干相似 + 选项集合高度重合     → 同一道题
  4. 只给了字母（题库太旧）          → 标为 low，除非调用方明确允许否则不采用

选项文本比较前要归一化：去标签、去标点、压空格、转小写、统一引号。
真题里同一句话常有 "don't" / "don’t" 这种弯引号差异，不归一化会对不上。
"""

import html
import re
import unicodedata
from difflib import SequenceMatcher

# 题干相似度门槛：低于这个值就当没匹配到，宁可空着也不乱填
STEM_MATCH_MIN = 0.86
# 选项相似度门槛：选项文本比题干短，容忍度要低一点
OPTION_MATCH_MIN = 0.90


def normalize(text):
    """把文本压成可比较的形状。"""
    s = str(text or '')
    s = re.sub(r'<br\s*/?>', ' ', s, flags=re.I)
    s = re.sub(r'</?p[^>]*>', ' ', s, flags=re.I)
    s = re.sub(r'<[^>]+>', ' ', s)
    s = html.unescape(s)
    s = unicodedata.normalize('NFKC', s)      # 弯引号、全角字母统一
    s = s.replace('\u2019', "'").replace('\u2018', "'")
    s = s.replace('\u201c', '"').replace('\u201d', '"')
    s = s.lower()
    s = re.sub(r'[^a-z0-9\u4e00-\u9fff]+', ' ', s)  # 标点全变空格
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def similarity(a, b):
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # 一方是另一方的子串（题干常带 "Question - 1" 之类前缀）时给个高一点的基准
    if na in nb or nb in na:
        shorter, longer = (na, nb) if len(na) < len(nb) else (nb, na)
        if len(shorter) >= 12:
            return max(0.92, len(shorter) / len(longer))
    return SequenceMatcher(None, na, nb).ratio()


def best_option_letter(answer_text, options):
    """在 options=[(letter, text), ...] 里找出和 answer_text 最像的那个。

    返回 (letter, score)。找不到返回 (None, 0)。
    """
    target = normalize(answer_text)
    if not target:
        return None, 0.0

    scored = []
    for letter, text in options:
        n = normalize(text)
        if not n:
            continue
        if n == target:
            return letter, 1.0
        scored.append((letter, SequenceMatcher(None, target, n).ratio()))

    if not scored:
        return None, 0.0
    scored.sort(key=lambda x: -x[1])
    letter, score = scored[0]

    # 并列第一且分数不高 → 不敢选，避免两个选项都像时瞎猜
    if len(scored) > 1 and abs(scored[0][1] - scored[1][1]) < 0.02 and score < 0.97:
        return None, score
    return (letter, score) if score >= OPTION_MATCH_MIN else (None, score)


def resolve_question(current, bank):
    """在当前卷的一道题 current 上，用题库条目 bank 推出答案。

    current: {
        'uuid': str, 'index': int, 'type': 'sc'|'mc'|'sa',
        'stem': str, 'options': [(letter, text), ...]
    }
    bank: {
        'uuid': str?, 'stem': str?, 'answer': str|list,
        'answerLetters': str|list?（旧格式，只在没有 answer 文本时兜底）
        'options': {letter: text}?（题库里记的选项表，用来判断字母是否可信）
    }

    返回 {
        'ok': bool, 'content': str|list, 'confidence': 'high'|'mid'|'low',
        'reason': str, 'letter': str
    }
    """
    qtype = current.get('type', 'sc')
    options = current.get('options') or []

    # 主观题：题库给什么就写什么，不需要选项匹配
    if qtype == 'sa':
        ans = bank.get('answer')
        if isinstance(ans, list):
            ans = '\n'.join(str(x) for x in ans)
        if not ans:
            return {'ok': False, 'reason': '题库没给主观题答案', 'confidence': 'low'}
        return {'ok': True, 'content': str(ans), 'confidence': 'high',
                'reason': '主观题直接采用', 'letter': ''}

    answer = bank.get('answer')

    # 首选：题库存的是选项文本 → 在当前选项里反查字母
    if answer:
        texts = answer if isinstance(answer, list) else [answer]
        letters = []
        scores = []
        for t in texts:
            letter, score = best_option_letter(t, options)
            if letter is None:
                return {
                    'ok': False,
                    'reason': f'答案文本「{str(t)[:40]}」在当前选项里找不到对应项（最高相似度 {score:.2f}）',
                    'confidence': 'low',
                }
            letters.append(letter)
            scores.append(score)
        letters.sort()
        confidence = 'high' if min(scores) >= 0.99 else ('mid' if min(scores) >= OPTION_MATCH_MIN else 'low')
        content = letters[0] if qtype != 'mc' else letters
        return {
            'ok': True,
            'content': content,
            'confidence': confidence,
            'reason': f'按答案文本反查选项，相似度 {min(scores):.2f}',
            'letter': ''.join(letters),
        }

    # 兜底：题库只有字母
    letters = bank.get('answerLetters')
    if letters:
        ls = letters if isinstance(letters, list) else list(str(letters))
        ls = [str(x).strip().upper() for x in ls if str(x).strip()]
        bank_options = bank.get('options') or {}
        # 如果题库记了自己当时的选项表，能验证字母含义有没有变
        if bank_options:
            drift = []
            for L in ls:
                old_text = bank_options.get(L)
                cur = dict(options).get(L)
                if old_text and cur and normalize(old_text) != normalize(cur):
                    drift.append(L)
            if drift:
                # 字母含义变了 → 说明选项被重排过，字母不可用，改用文本反查
                new_letters = []
                for L in ls:
                    old_text = bank_options.get(L)
                    if not old_text:
                        return {'ok': False, 'reason': f'题库字母 {L} 无对应文本，且选项已重排',
                                'confidence': 'low'}
                    letter, score = best_option_letter(old_text, options)
                    if letter is None:
                        return {'ok': False,
                                'reason': f'选项已重排，文本「{old_text[:30]}」找不到（相似度 {score:.2f}）',
                                'confidence': 'low'}
                    new_letters.append(letter)
                new_letters.sort()
                content = new_letters[0] if qtype != 'mc' else new_letters
                return {'ok': True, 'content': content, 'confidence': 'mid',
                        'reason': f'题库字母 {letters} 已按文本重映射到 {"".join(new_letters)}',
                        'letter': ''.join(new_letters)}
        content = ls[0] if qtype != 'mc' else ls
        return {
            'ok': True,
            'content': content,
            'confidence': 'low',
            'reason': f'题库只有字母 {letters}，无法验证选项是否重排，按原字母写入',
            'letter': ''.join(ls),
        }

    return {'ok': False, 'reason': '题库条目既没有 answer 也没有 answerLetters', 'confidence': 'low'}


def find_bank_entry(current, entries):
    """在一组题库条目里找和 current 最匹配的那条。

    返回 (entry, score) 或 (None, 0)。
    """
    cur_uuid = str(current.get('uuid') or '')
    cur_stem = current.get('stem') or ''
    cur_opts = {normalize(t) for _, t in (current.get('options') or [])}

    # 1. uuid 精确命中
    if cur_uuid:
        for e in entries:
            if str(e.get('uuid') or '') == cur_uuid:
                return e, 1.0

    # 2. 题干相似度
    best, best_score = None, 0.0
    for e in entries:
        stem = e.get('stem') or ''
        if not stem:
            continue
        score = similarity(cur_stem, stem)
        # 选项重合度加成：题干像 + 选项也像，几乎肯定是同一题
        e_opts = {normalize(t) for t in (e.get('options') or {}).values()}
        if cur_opts and e_opts:
            overlap = len(cur_opts & e_opts) / max(1, len(cur_opts | e_opts))
            score = score * 0.7 + overlap * 0.3
        if score > best_score:
            best, best_score = e, score

    if best is not None and best_score >= STEM_MATCH_MIN:
        return best, best_score
    return None, best_score
