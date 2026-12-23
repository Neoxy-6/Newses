"""檢查 AI 寫出的數字是不是真的出現在原文裡。

小模型整理數字時偶爾會寫錯（例如把「38 億」寫成「3、8 億」）或自己補上數字。
數字錯了讀者很難發現，所以寫進日報前逐一比對：找不到出處的那一句就不用。
"""
from __future__ import annotations

import re

_UNITS = "億萬千百%％元年月日歲人倍度名家國項成號"
_NUM = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*([" + _UNITS + r"])?")
_CN_DIGITS = str.maketrans("０１２３４５６７８９．，％", "0123456789.,%")


def _norm(text: str) -> str:
    t = (text or "").translate(_CN_DIGITS)
    return re.sub(r"(?<=\d),(?=\d{3})", "", t)  # 1,400 → 1400


def numbers(text: str) -> list[tuple[str, str]]:
    """[(數字, 單位)]，單位沒有就是空字串。"""
    return [(m.group(1), m.group(2) or "") for m in _NUM.finditer(_norm(text))]


_CN = {"零": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_NUM = re.compile(r"([零一二兩三四五六七八九十]{1,3})([" + _UNITS + r"])")


def _cn_value(t: str) -> int | None:
    if "十" in t:
        a, _, b = t.partition("十")
        if len(a) > 1 or len(b) > 1:
            return None
        return (_CN.get(a, 1) if a else 1) * 10 + (_CN.get(b, 0) if b else 0)
    if len(t) == 1:
        return _CN.get(t)
    return None


def _cn_numbers(text: str) -> str:
    """原文的「兩名」「四項」「十二年」也算出處：轉成「2名」「4項」「12年」另外列出。"""
    out = []
    for m in _CN_NUM.finditer(text or ""):
        v = _cn_value(m.group(1))
        if v is not None:
            out.append(f"{v}{m.group(2)}")
    return " ".join(out)


_CURRENCY = {"新台幣": "台幣", "台幣": "台幣", "臺幣": "台幣", "美元": "美元", "美金": "美元", "人民幣": "人民幣",
             "日圓": "日圓", "日元": "日圓", "歐元": "歐元", "港幣": "港幣", "港元": "港幣", "韓元": "韓元", "英鎊": "英鎊"}
_CUR_RE = "|".join(sorted(_CURRENCY, key=len, reverse=True))


def _currencies(text: str, before: bool) -> list[tuple[str, str, str]]:
    """[(數字, 單位, 幣別)]：數字後面緊接著幣別（「2億美元」）；before=True 時也算前面的（「新台幣約66億元」）。"""
    t = _norm(text)
    out = []
    for m in _NUM.finditer(t):
        n, u = m.group(1), m.group(2) or ""
        after = re.match(r"\s*(?:" + _CUR_RE + ")", t[m.end():m.end() + 6])
        if after:
            out.append((n, u, _CURRENCY[after.group(0).strip()]))
        if before:
            pre = re.search(r"(" + _CUR_RE + r")[約约]?\s*$", t[max(0, m.start() - 5):m.start()])
            if pre:
                out.append((n, u, _CURRENCY[pre.group(1)]))
    return out


class Source:
    """原文（可以是多篇合在一起）裡出現過的數字。"""

    def __init__(self, *texts: str):
        joined = "\n".join(t for t in texts if t)
        found = numbers(joined + "\n" + _cn_numbers(joined))
        self.nums = {n for n, _u in found}
        self.with_unit = {(n, u) for n, u in found if u}
        self.money = set(_currencies(joined, before=True))

    def ok(self, text: str) -> bool:
        for n, u in numbers(text):
            if n not in self.nums:
                return False
            if u and (n, u) not in self.with_unit and u not in "年月日":
                # 有單位時連單位一起比對（「8億」不能拿「38億」當出處）；原文寫「8 成」「8成」都算
                return False
        for n, u, c in _currencies(text, before=False):
            # 幣別也要對：原文「2億美元（新台幣約66億元）」，寫成「66億美元」就是錯的
            if (n, u, c) not in self.money:
                return False
        return True
