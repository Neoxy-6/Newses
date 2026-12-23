# Newses

早上打開電腦，昨晚到今天的新聞已經排成一份報紙。

![今日日報](docs/report.png)

你挑要看的網站，Newses 每天固定時間去抓，再用你自己電腦上的 AI 模型讀過一遍：同一件事的報導併成一則，留下誰說了什麼，最後排版。不用註冊帳號，也不用買 API。

（截圖裡的城市和新聞都是編的。）

## 安裝

需要 64 位元的 Windows 10 或 11。

到 [Releases](https://github.com/Neoxy-6/Newses/releases/latest) 下載 `Newses-Setup-x.x.x.exe`，雙擊安裝。我沒有買數位簽章，所以 Windows 可能會跳出「已保護您的電腦」，按「其他資訊」再按「仍要執行」。

第一次開啟時它會看你的硬體推薦一個模型。電腦上沒有 [Ollama](https://ollama.com) 的話會順便下載，大約 1.7 GB，模型另外算：

| 模型 | 下載大小 | 顯示卡記憶體 | 沒有顯示卡時的記憶體 |
|---|---|---|---|
| qwen3:4b | 2.5 GB | 4 GB | 12 GB |
| qwen3:8b | 5.2 GB | 8 GB | 16 GB |
| gemma4:12b | 8 GB | 11 GB | 24 GB |
| qwen3:14b | 9.3 GB | 14 GB | 32 GB |

只用 CPU 也跑得動，但會慢很多。

## 使用

在「新聞來源」貼上網址就好，不必自己找 RSS。除了新聞網站，也可以加論壇（PTT、巴哈姆特、Discourse 之類）、部落格、政府公告和 arXiv。

預設每天早上 8 點蒐集，時間可以改。關掉視窗後 Newses 會待在系統匣，要完全結束請在圖示上按右鍵。

![同一件事的各家報導](docs/detail.png)

點開一則新聞，可以看到每家媒體各自多寫了什麼。點上面的標籤可以關注，或是以後都不要再看到。日報能另存成圖片、Markdown 或純文字。

## 做不到的事

- 要真人驗證的網站（Dcard、Mobile01 這類）和 Reddit 抓不到，Newses 不會去繞過。
- 付費文章只有在你自己登入、而且有訂閱時才讀得到。
- AI 會寫錯。數字會跟原文核對，對不上就不採用，但重要的事還是請點開原文看。

## 從原始碼執行

用 Python 3.11：

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\pythonw Newses.pyw
```

要自己做安裝檔，先 `pip install pyinstaller`，再執行 `packaging\build.py`。新聞怎麼合併、排序，還有各個檔案負責什麼，寫在 [docs/design.md](docs/design.md)。

## 授權

[GPL-3.0](LICENSE)
