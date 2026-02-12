# zhwiki-dob-extractor

從中文維基百科 dump（`.xml.bz2`）以**串流解壓 + 串流解析**方式逐篇處理條目，抽取「人物」的出生日期（DOB）。  
作業不追求速度，重點是**批次穩定、不中斷、可續跑（resume）**。  
LLM（地端 vLLM 端點）僅作為規則抽取失敗時的兜底。

---

## 專案目標

- 從專案data目錄內已下載的 Wikipedia dump（建議使用 multistream + index）逐篇讀取文章。
- 只處理主命名空間條目（`ns=0`），跳過 redirect。
- 針對「人物條目」抽取出生日期（若有）。
- 結果以結構化格式持久化（SQLite 或 JSONL），支援中斷後續跑。
- 測試與正式執行皆在**遠端 GPU 主機**上進行（本機只透過 SSH 觸發）。

---

## 執行環境（重要）

### 遠端執行
- 本專案的批次作業 **只能在遠端 GPU 主機上跑**（你會透過 OpenVPN 進入內網後 SSH 登入遠端）。
- 本機僅作為控制端：用 SSH 下指令、看遠端輸出、抓結果檔。

### 依賴管理：uv
- 使用 `uv` 管理 Python 依賴與虛擬環境（不使用 conda）。
- 遠端主機在專案目錄下建立 `.venv`，並透過 `uv sync` 安裝依賴，透過 `uv run ...` 執行命令。

---

## 資料來源（Dump）

建議使用：
- `zhwiki-*-pages-articles-multistream.xml.bz2`
- `zhwiki-*-pages-articles-multistream-index.txt.bz2`

原因：multistream + index 便於做 checkpoint/resume（可從 offset 區段續跑），中斷後不需要從頭解壓到尾。

---

## 處理流程（Pipeline）

對每個條目（page）依序：

1. **讀取與過濾**
   - 串流解壓 `.bz2`
   - 串流 XML 解析（逐 `<page>`）
   - 僅處理 `ns=0`（條目），跳過 redirect

2. **人物判斷（避免非人物亂抽）**
   - 先用規則/分類/infobox 特徵做粗篩（或可選：若有 Wikidata 資訊可做更準判斷）
   - 非人物：標記 `status=not_a_person` 後跳過

3. **規則抽取（優先）**
   - 從 infobox 欄位或首段括號格式抓出生日期
   - 支援中文常見格式：`YYYY年M月D日` / `YYYY年M月` / `YYYY年`
   - 成功：標記 `status=rule_ok`

4. **LLM 兜底（必要時才呼叫）**
   - 僅提供短片段（infobox + 首段，或「出生/生於」附近 snippet）
   - 強制模型只輸出 JSON
   - 找不到就回 `dob=null`，禁止猜
   - 成功：標記 `status=llm_ok`

5. **驗證與持久化**
   - DOB 格式驗證：只接受 `YYYY` / `YYYY-MM` / `YYYY-MM-DD` / `null`
   - evidence 必須能對應年份（至少包含年份字串）
   - 每筆結果立即寫入（commit/flush），確保中斷不丟資料

---

## 輸出格式（建議）

每筆輸出至少包含：

- `pageid`（若 dump 內可取）
- `title`
- `dob`：`YYYY-MM-DD | YYYY-MM | YYYY | null`
- `precision`：`day | month | year | null`
- `source`：`rule_infobox | rule_lead | llm | unknown`
- `evidence`：原文片段（建議限制長度）
- `status`：`done | rule_ok | llm_ok | not_a_person | failed_*`
- `attempts_*`：重試次數（fetch/llm）
- `error`：錯誤訊息（若有）

---

## 設定（環境變數）

在遠端主機設定（或用 `.env`）：

- `VLLM_BASE_URL`：例如 `http://127.0.0.1:8000/v1`
- `VLLM_API_KEY`：若有（可空）
- `VLLM_MODEL`：端點上可用的模型名（如需要指定）
- （可選）`HTTP_TIMEOUT_SECONDS`、`LLM_TIMEOUT_SECONDS` 等

---

## 快速開始（遠端主機）

### 1) 進入專案 & 安裝依賴
```bash
cd /data/wiki_dob_job
uv sync
