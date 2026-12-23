"""跨來源歸併同一事件，用「被幾家媒體報導」修正熱門程度。

因為標題已被模型翻成中文，不同語言的媒體報導同一事件也能比對。
"""
from __future__ import annotations

import json
import re

SIM_THRESHOLD = 0.32


def _bigrams(text: str) -> set[str]:
    t = re.sub(r"[\s\W_]+", "", text.lower())
    return {t[i : i + 2] for i in range(len(t) - 1)}


def _features(a: dict) -> tuple[set[str], set[str]]:
    kws = a["keywords"] if isinstance(a["keywords"], list) else json.loads(a["keywords"] or "[]")
    return _bigrams(a["title"]), {k.lower() for k in kws}


def _sim(fa, fb) -> float:
    (ba, ka), (bb, kb) = fa, fb
    j = len(ba & bb) / len(ba | bb) if ba and bb else 0.0
    kw = len(ka & kb) / min(len(ka), len(kb)) if ka and kb else 0.0
    return 0.6 * j + 0.4 * kw


STRICT_THRESHOLD = 0.5
SAME_TITLE = 0.8         # 標題、關鍵字幾乎一樣：不用問模型  # 已有模型分組時，只用標題相似度補上「幾乎一樣」的報導


CANDIDATE_THRESHOLD = 0.22  # 標題有點像的配對，交給模型確認


def similar_pairs(articles: list[dict], threshold: float = CANDIDATE_THRESHOLD) -> list[tuple[int, int]]:
    """標題/關鍵字相似度達門檻的配對，依相似度由高到低。"""
    feats = {a["id"]: _features(a) for a in articles}
    ids = [a["id"] for a in articles]
    scored = []
    for i, x in enumerate(ids):
        for y in ids[i + 1 :]:
            v = _sim(feats[x], feats[y])
            if v >= threshold:
                scored.append((v, x, y))
    return [(x, y) for _v, x, y in sorted(scored, reverse=True)]


def keyword_pairs(articles: list[dict], max_df: int = 5) -> list[tuple[int, int]]:
    """有共同「少見」關鍵字的配對（例如當天只有 3 則提到「川習會談」），共同關鍵字多的排前面。
    標題用字不同、相似度算不出來的同一件事，靠這個找出來交給模型確認。"""
    from collections import Counter

    kws = {a["id"]: _features(a)[1] for a in articles}
    df = Counter(k for ks in kws.values() for k in ks)
    by_kw: dict[str, list[int]] = {}
    for i, ks in kws.items():
        for k in ks:
            if 2 <= df[k] <= max_df and len(k) >= 2:
                by_kw.setdefault(k, []).append(i)
    shared: Counter = Counter()
    for ids in by_kw.values():
        ids = sorted(ids)
        for n, x in enumerate(ids):
            for y in ids[n + 1:]:
                shared[(x, y)] += 1
    return [p for p, _n in shared.most_common()]


def cluster(
    articles: list[dict], groups: list[list[int]] | None = None, threshold: float = SIM_THRESHOLD
) -> dict[int, tuple[int, int]]:
    """回傳 {article_id: (cluster_id, 不同來源數)}。cluster_id 取群內最小文章 id。
    groups：模型判斷為同一事件的文章 id 群組，會和標題相似度的結果合併。"""
    feats = {a["id"]: _features(a) for a in articles}
    parent = {a["id"]: a["id"] for a in articles}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[max(rx, ry)] = min(rx, ry)

    ids = [a["id"] for a in articles]
    for i, x in enumerate(ids):
        for y in ids[i + 1 :]:
            if _sim(feats[x], feats[y]) >= threshold:
                union(x, y)
    for g in groups or []:
        g = [i for i in g if i in parent]
        for y in g[1:]:
            union(g[0], y)

    by_root: dict[int, set[int]] = {}
    src = {a["id"]: a["source_id"] for a in articles}
    for x in ids:
        by_root.setdefault(find(x), set()).add(src[x])
    return {x: (find(x), len(by_root[find(x)])) for x in ids}


def adjust(hot_llm: int, cred_llm: int, n_sources: int) -> tuple[int, int]:
    """多家媒體同時報導 → 更熱門；多方印證 → 可信度 +1。"""
    bonus = 0 if n_sources <= 1 else (1 if n_sources == 2 else 2)
    hot = min(5, hot_llm + bonus)
    cred = min(5, cred_llm + (1 if n_sources >= 2 and cred_llm >= 2 else 0))
    return hot, cred


def split_by_majority(nodes: list[int], verdict: dict[tuple[int, int], bool]) -> list[list[int]]:
    """把一個「連在一起」的群組拆成真正的同一事件。

    只要有一組配對被判為相同，聯集就會把兩群接起來（甲像乙、乙像丙 → 甲丙也被放在一起），
    主題相近的新聞很容易一路串成一大團。這裡要求每個成員和群組裡「判斷過的」其他成員，
    多數是判為相同才留下；沒留下的另外再分組。verdict：(小 id, 大 id) → 是否同一件事。"""
    def v(a: int, b: int):
        return verdict.get((min(a, b), max(a, b)))

    remaining = set(nodes)
    groups: list[list[int]] = []
    while remaining:
        deg = {n: sum(1 for m in remaining if m != n and v(n, m)) for n in remaining}
        seed = max(remaining, key=lambda n: (deg[n], -n))
        g = [seed]
        changed = True
        while changed:
            changed = False
            for c in sorted(remaining - set(g), key=lambda n: (-deg[n], n)):
                yes = sum(1 for m in g if v(c, m) is True)
                no = sum(1 for m in g if v(c, m) is False)
                if yes and yes > no:
                    g.append(c)
                    changed = True
        remaining -= set(g)
        if len(g) >= 2:
            groups.append(sorted(g))
    return groups
