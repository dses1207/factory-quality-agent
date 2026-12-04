# factory-quality-agent

[English](README.md) | 繁體中文

這是一個工廠統計製程管制（SPC）系統的 agent 層，用 LangGraph 寫成。

它會 24 小時巡邏：檢查新進的量測批次，對管制外的狀況做分診，通知對的人，沒人回應就升級，問題結案後起草異常報告。它也回答工程師對資料的提問，而且只看得到提問者本來就有權限看的資料。

資料全部是合成的。架構來自我在工作上為一套 SPC 系統（PCB 廠的品質系統）寫的 agent 設計。那套系統是另一個私有的 codebase，這個 repo 沒有用到它的任何程式或資料。這裡是可以跑的原型，不是正式上線的版本，還差什麼寫在[現況](#現況與上線前還差什麼)。

架構圖、各 graph 的流程圖見[英文版](README.md#how-it-works)（GitHub 會把 Mermaid 畫出來）。

## 設計決策

| 決策 | 理由 |
|---|---|
| 規則負責偵測，LLM 負責解讀。管制外訊號來自固定的 SPC 規則（OOS、Western Electric R1–R4、趨勢）。 | 偵測要能重現，而且要和管制圖畫面一致。LLM 掛掉時告警照發。 |
| 模型不能調低嚴重度。每條規則有嚴重度下限（OOS 一定是 P1），分診只能往上調。 | 模型把規格外的批次講成沒事，是這個系統最糟的失誤。 |
| 權限由 API 決定，不靠 prompt。工具用提問者自己的 token 呼叫 API，回 403 就直接拒答。 | prompt 只是建議。就算模型被操弄，API 才是決定回答能包含什麼的地方。 |
| 不讓模型寫 SQL，工具就是既有的查詢 API。 | API 已經有必填條件、日期上限和分頁。模型產生的 SQL 打到大型正式表，會繞過這些保護。 |
| 使用者 token 不落地。放在執行設定裡，不放 graph state；問答 graph 不存 checkpoint。 | checkpoint 會寫到磁碟，token 不應該。 |
| 數字一定要有來源。回答裡的數字必須出現在工具結果中，否則重寫最多兩次，再不行就直接列原始資料。 | 講得很順但 Cpk 是編的，比沒有回答更糟。 |
| 草稿不能被搜尋。agent 寫的報告先是 `draft`，搜尋只回 `approved`。 | 不然沒驗證過的原因下次會被當成「過去案例」引用，知識庫會被自己污染。 |
| 一台機台一張事件單，後續合併更新。 | 阻抗和介電層厚度一起漂移是同一個問題，只通知一次。 |
| LangGraph 管流程，模型用 OpenAI 相容的 client 直接呼叫，不用 LangChain 的 chain。 | 巡邏是有人工關卡的狀態機，正是 LangGraph 的用途。模型呼叫保持單純、走 gateway，換模型不用改程式。 |

## 失敗處理

| 狀況 | 行為 |
|---|---|
| LLM gateway 掛掉 | 跳過分診，用規則的嚴重度照發告警，註明「分診暫停」 |
| 模型把規格外判成 P3 | 調回 P1，告警裡註明 |
| 模型回傳格式錯誤 | 同 LLM 掛掉 |
| 模型編數字 | 重寫，再不行列原始資料 |
| Prompt injection 要看別廠資料 | API 回 403，agent 拒答 |
| Quality API 連不到 | 通知系統負責人「偵測目前看不到資料」 |
| 等人回應時服務重啟 | 從 checkpoint 接著跑，不重複通知 |
| 偵測後、建單前當掉 | 所有事件都建單後才移動 watermark，下次掃描會重新偵測 |

「API 連不到」來自開發時真的發生的事：在 Docker 裡，容器繼承了公司 proxy 設定，agent 呼叫內部服務全部被送去 proxy 然後逾時。第一版巡邏回報「沒有新狀況」，看起來跟產線正常沒兩樣。現在任何讀取失敗都會變成系統事件通知負責人，也加了測試。

## 評估

`python -m evals.run` 對 `LLM_MODE` 選到的模型跑同一組案例：問答 13 題、權限（必須 100%，否則 CI 失敗）、數字來源、分診 2 個情境、LLM 掛掉時告警送達率（必須 100%）、正常資料下產生的事件數。

用離線 `FakeLLM` 的結果：

```
QA            13 cases  accuracy 100%  permission 100%  grounded 100%  avg tools 1.0
Triage        2 cases  accuracy 100%
LLM down      2 incidents  alerts delivered 100%
Normal data   120 lots  incidents 5  paged 1  digest only 4
```

`FakeLLM` 是固定行為的測試替身，用關鍵字選工具，所以這些數字測的是流程、權限、防護和退路，不是模型品質。要測真的模型，把 `LLM_MODE=openai` 指向 OpenAI 相容的端點再跑一次。

最值得看的是最後一行：Western Electric 規則在正常的隨機資料上還是會觸發。5 件裡有 4 件只進每日摘要，沒有打擾人；120 批裡通知了 1 次，是目前規則設定下的誤報成本，之後要依管制圖個別調整。

## 執行

需要 Docker。

```bash
cp .env.example .env
sh scripts/demo.sh                 # 10 個步驟跑完整個流程
docker compose run --rm test       # 29 個測試 + 評估
```

個別指令見[英文版](README.md#run-it)。示範使用者：`alice` 只能看 A 廠、`bob` 只能看 B 廠、`carol` 兩廠都能看。

## 現況與上線前還差什麼

已完成：流程圖裡的所有步驟、失敗處理表裡的防護、評估工具。

上線前還要：

- 用真的模型、從結案事件和實際提問建立更大的 golden set 來評估。目前的題組小，而且只用 `FakeLLM` 驗證流程。
- 換掉替代品：公司 SSO 取代固定 token、真的 Quality API、有混合檢索的 RAG 平台取代關鍵字比對、有「確認／誤報」按鈕的 IM bot 取代通知表。
- checkpoint 和 agent 資料庫改用 PostgreSQL，獨立部署。
- 用現場標的誤報資料逐張管制圖調整規則；用 SLA 計時服務取代 `timeout` 指令。
- 交班摘要、規則觸發前的 Cpk 劣化預警、需要核准的寫入動作（例如開異常單）。
