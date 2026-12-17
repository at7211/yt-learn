"""Second look at the finished translation: every cue is read again with its neighbours, and only the
cues that are blank, incomplete or incoherent come back with a new ``zh``.

Segmentation translates ~120 words per call without seeing the other chunks, so this is the one step
that sees both sides of a chunk border. It never changes the English, the cue spans or the timing,
and a failure leaves the translation as it was.
"""
from __future__ import annotations

import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from pipeline.llm import ProviderError, ProviderFatal

WINDOW = 60  # cues checked per call
CONTEXT = 6  # read-only cues shown on each side of the window
MISSING = "（缺）"
SECOND_NOTE = "\n\n（第二次檢查：上次回答後仍有句子缺翻譯。）"  # also a new cache key when nothing changed

REVIEW_SYSTEM = f"""你是英文影片中文字幕的審稿編輯。使用者訊息是依序排列的中英對照字幕，每句兩行：「#編號 英文」與「→ 中文」。中文是「{MISSING}」代表這句還沒有翻譯。標示為「前文」「後文」的句子只供理解上下文，不要修改。

請逐句對照英文檢查「檢查範圍」內的中文，只回傳需要修改的句子：
1. 缺翻譯：中文是「{MISSING}」的句子一定要補上翻譯，一句都不能漏。
2. 漏內容：英文有的資訊（人事物、數字、否定、條件、轉折、整個子句）在這句和相鄰句的中文裡都找不到，就補進去。一個英文句子常被拆成好幾句字幕，中文語序不同，意思落在相鄰那一句不算漏。
3. 錯位或重複：中文內容其實屬於別句，或同一個意思在相鄰兩句重複出現，就改成對應自己的英文。
4. 前後文不通：連著讀不通順、代名詞指錯對象、同一個術語或人名前後譯法不同、明顯誤譯，就修正。

不要動的情況：意思完整、讀得通的句子就不要回傳，不要為了個人偏好改寫文筆。省略 uh、um、you know、口吃重複、或中文自然會省略的詞，不算漏。歌名、人名等保留英文是可以的。

zh 是該句修改後的完整中文：繁體中文（台灣用語）、口語、簡短、自然，語氣跟隨說話者，不得加入英文沒有的內容，不要包含編號、箭頭或英文原句。
沒有需要修改的句子就回傳空陣列。只輸出符合 schema 的 JSON，不要任何說明文字。"""

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "fixes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"i": {"type": "integer"}, "zh": {"type": "string"}},
                "required": ["i", "zh"],
            },
        }
    },
    "required": ["fixes"],
}

_CJK = re.compile(r"[㐀-鿿]")


def _blank(cue: dict) -> bool:
    return not cue["zh"].strip()


def review_user_prompt(cues: list[dict], lo: int, hi: int) -> str:
    """Prompt for checking cues lo..hi (inclusive), with CONTEXT read-only cues on each side."""
    def rows(start, end):
        out = []
        for i in range(start, end):
            out += [f"#{i} {cues[i]['en']}", f"→ {' '.join(cues[i]['zh'].split()) or MISSING}"]
        return out
    before, after = rows(max(0, lo - CONTEXT), lo), rows(hi + 1, min(len(cues), hi + 1 + CONTEXT))
    lines = []
    if before:
        lines += ["前文（不要修改）：", *before, ""]
    lines += [f"檢查範圍 #{lo}..#{hi}：", *rows(lo, hi + 1)]
    if after:
        lines += ["", "後文（不要修改）：", *after]
    blanks = [f"#{i}" for i in range(lo, hi + 1) if _blank(cues[i])]
    if blanks:
        lines += ["", f"這些句子缺翻譯，必須全部補上：{'、'.join(blanks)}"]
    return "\n".join(lines)


def usable_fixes(resp, cues: list[dict], lo: int, hi: int) -> dict[int, str]:
    """``{cue index: zh}`` from a reply, dropping anything that could make a cue worse."""
    fixes = resp.get("fixes") if isinstance(resp, dict) else None
    out = {}
    for f in fixes if isinstance(fixes, list) else []:
        if not isinstance(f, dict):
            continue
        i, zh = f.get("i"), f.get("zh")
        if not (isinstance(i, int) and not isinstance(i, bool) and lo <= i <= hi and isinstance(zh, str)):
            continue
        zh, old, en = " ".join(zh.split()), cues[i]["zh"], cues[i]["en"]
        if not zh or zh == old or MISSING in zh or zh.startswith(("#", "→")):
            continue
        if _CJK.search(old) and not _CJK.search(zh):
            continue  # a translation replaced by English
        if len(zh) > len(en) + 20:
            continue  # Chinese runs shorter than its English: this is a note or several cues at once
        out[i] = zh
    return out


def _warn(lo: int, hi: int, why: str) -> None:
    print(f"warning: translation check of cues {lo}..{hi} skipped ({why})", file=sys.stderr)


def review_cues(cues: list[dict], provider, stats: dict | None = None, workers: int = 1) -> list[dict]:
    """Return ``cues`` with repaired ``zh``. ``stats`` gets ``review_fixes`` (cues changed),
    ``review_failed`` (calls that failed) and ``untranslated`` (cues still blank at the end).

    Windows are checked concurrently against the original text. Cues still blank afterwards get one
    more round, which also sees the repairs of the first. ``ProviderFatal`` propagates."""
    out = [dict(c) for c in cues]
    stop = threading.Event()
    failed = 0

    def check(win):
        lo, hi = win
        user = review_user_prompt(out, lo, hi) + note
        if stop.is_set():
            return {}, 0
        try:
            fixes = usable_fixes(provider.complete_json(REVIEW_SYSTEM, user, REVIEW_SCHEMA), out, lo, hi)
            if any(_blank(out[i]) and i not in fixes for i in range(lo, hi + 1)) and hasattr(provider, "forget"):
                provider.forget(REVIEW_SYSTEM, user, REVIEW_SCHEMA)  # let the next build ask again
            return fixes, 0
        except ProviderFatal:
            stop.set()
            raise
        except ProviderError as e:
            _warn(lo, hi, str(e))
            return {}, 1

    windows = [(lo, min(lo + WINDOW, len(out)) - 1) for lo in range(0, len(out), WINDOW)]
    changed = set()
    for note in ("", SECOND_NOTE):
        if workers <= 1:
            results = [check(w) for w in windows]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(check, windows))
        for fixes, bad in results:  # applied after the whole round: no window sees a half-updated text
            failed += bad
            for i, zh in fixes.items():
                out[i]["zh"] = zh
                changed.add(i)
        windows = [(lo, hi) for lo, hi in windows if any(_blank(c) for c in out[lo:hi + 1])]
        if not windows:
            break
    if stats is not None:
        stats["review_fixes"] = len(changed)
        stats["review_failed"] = failed
        stats["untranslated"] = sum(_blank(c) for c in out)
    return out
