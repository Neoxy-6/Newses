"""說話者是不是「人或機構」。

小模型常把句子的主詞當成說話者：「義大利 16 日宣布…」標成「義大利說」，
「台灣和日本互為貿易夥伴」標成「台灣和日本說」，甚至「G20峰會」。
這些不是消息來源，顯示成「引用：義大利」會誤導讀者。"""
from __future__ import annotations

import re

# 國家、地區：單獨出現時是地名，不是消息來源（「義大利政府」「澳洲總理」才是）
PLACES = set("""
台灣 臺灣 中國 大陸 中國大陸 美國 日本 韓國 南韓 北韓 朝鮮 香港 澳門 俄羅斯 俄國 烏克蘭 英國 法國 德國 義大利 意大利
西班牙 葡萄牙 荷蘭 比利時 瑞士 瑞典 挪威 芬蘭 丹麥 波蘭 捷克 奧地利 希臘 土耳其 以色列 伊朗 伊拉克 敘利亞 黎巴嫩
沙烏地阿拉伯 沙烏地 卡達 阿聯 埃及 印度 巴基斯坦 孟加拉 尼泊爾 斯里蘭卡 泰國 越南 柬埔寨 寮國 緬甸 馬來西亞 新加坡
印尼 菲律賓 汶萊 澳洲 澳大利亞 紐西蘭 加拿大 墨西哥 巴西 阿根廷 智利 秘魯 哥倫比亞 委內瑞拉 古巴 南非 奈及利亞
肯亞 衣索比亞 歐盟 歐洲 亞洲 非洲 美洲 中東 東南亞 兩岸 全球 國際 各國 多國
台北 臺北 新北 桃園 台中 臺中 台南 臺南 高雄 基隆 新竹 苗栗 彰化 南投 雲林 嘉義 屏東 宜蘭 花蓮 台東 臺東 澎湖 金門 馬祖
北京 上海 東京 首爾 華府 華盛頓 紐約 倫敦 巴黎 柏林
""".split())

# 這些雖然短，但本來就是消息來源的說法
KEEP = {"中方", "美方", "日方", "台方", "我方", "陸方", "韓方", "俄方", "歐方", "警方", "檢方", "院方", "校方",
        "資方", "勞方", "官方", "軍方", "網友", "民眾", "業者", "專家", "學者", "知情人士", "消息人士"}

# 會議、活動、文件：不是說話的人
_EVENT_END = re.compile(r"(峰會|論壇|會議|會談|會晤|協議|協定|大會|典禮|選舉|事件|事故|案|法案|報告|宣言|聲明|政策)$")
# 「台灣和日本」「美中」這類兩個地名接在一起
_PAIR = re.compile(r"^(.{1,5})[和與及、](.{1,5})$")


def is_source(name: str) -> bool:
    """name 是人或機構（可以當「誰說的」）就回傳 True。"""
    n = (name or "").strip()
    if not n or n in ("報導", "記者"):
        return False
    if n in KEEP:
        return True
    if n in PLACES or _EVENT_END.search(n):
        return False
    if re.fullmatch(r"[美中台臺日韓俄英法德歐印陸港澳兩]{2}", n):  # 「美中」「台日」
        return False
    m = _PAIR.match(n)
    if m and m.group(1) in PLACES and m.group(2) in PLACES:
        return False
    return True


def fix(speaker: str, content: str) -> tuple[str, str]:
    """說話者不是人或機構時改成「報導」；原本的主詞補回句子裡，資訊才不會不見。"""
    if speaker in ("報導", "記者") or is_source(speaker):
        return speaker, content
    if speaker and speaker not in content:
        content = speaker + content
    return "報導", content
