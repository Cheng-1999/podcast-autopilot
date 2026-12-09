# podcast-autopilot

CPU-only 的 Podcast 後製自動化工具（Windows，無需 GPU）。核心流程是
`probe`（量測）→ `plan`（剪輯計畫）→ `audit`（fail-closed 驗證）→ `apply`
（用 ffmpeg 渲染）→ `receipt`（產出可追溯的收據），一個 episode 的多個
part 全部跑完後再 `assemble` 成一集；`run` 把整條流程串成一個指令（見
下面「一鍵執行」）。這個 plan/audit/apply/receipt 架構參考自
[Hao0321/video-autopilot-kit](https://github.com/Hao0321/video-autopilot-kit)，
沒有複製任何程式碼，細節見 `NOTICE`。

## 環境需求

- Windows、Python 3.12、CPU only
- ffmpeg / ffprobe：本專案不內建，安裝順序為
  `設定檔 ffmpeg_path` > `PATH` > `tools/ffmpeg/bin`（此路徑已加入
  `.gitignore`，不會被提交）
  - 建議：`winget install Gyan.FFmpeg`
  - 若 winget 失敗，改為手動下載 gyan.dev 的 release zip，把
    `ffmpeg.exe` / `ffprobe.exe` 放進 `tools/ffmpeg/bin/`
  - 兩個路徑都找不到時，程式會直接報錯並提示如何安裝（fail closed）

## 安裝（5 個指令內）

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pip install -e .
.venv\Scripts\python -m podcast_autopilot selftest
.venv\Scripts\python -m podcast_autopilot probe "路徑\到\你的錄音.wav"
```

## 指令

- `python -m podcast_autopilot probe <audio>`：印出 ffprobe 資訊（codec、
  取樣率、聲道數、sample format、長度）以及整體響度（LUFS，透過 ffmpeg
  loudnorm 量測模式）。同時支援 32-bit float WAV 與 mp3。
- `python -m podcast_autopilot selftest`：產生一段 30 秒的合成音檔
  （純音 + 白噪音），跑過完整的 probe → plan（identity keep）→ audit →
  apply → receipt 流程，並確認輸出長度與輸入誤差在 50ms 以內。
- `python -m podcast_autopilot transcribe <audio> [--model small|medium|large-v3]`：
  用 faster-whisper（CTranslate2、CPU、int8）轉錄成繁體中文，輸出到
  `out/<檔名>/`：`transcript.json`（segments + 逐字 words，含
  start/end/probability）、`transcript.srt`、`transcript.md`（每個
  segment 一段，開頭是 `[mm:ss]` 時間戳）。模型預設 `small`，可用
  `--model medium` 或設定檔 `whisper_model_size` 切換；模型檔快取在
  `tools/models/`（已加入 `.gitignore`，不會被提交，首次執行會從
  Hugging Face 下載）。Whisper 對 `language="zh"` 常常偏向簡體輸出，
  所以轉錄結果會再跑一次 `opencc s2twp` 轉換成繁體，並記錄實際改了幾個
  字（`opencc_chars_changed`）。
- `python -m podcast_autopilot plan-fillers <audio> [--model small|medium|large-v3]`：
  在 `out/<檔名>/transcript.json` 已存在時直接重用（否則先轉錄一次），
  偵測語助詞（預設 `嗯`、`呃`、`啊`、`那個`、`就是說`、`然後`，可在設定檔
  `filler_words` 覆寫），只有「該詞前後都有大於 `filler_pause_threshold_s`
  秒的停頓（預設 0.2s）且辨識機率 `probability` 大於
  `filler_min_probability`（預設 0.5）」才算數；轉錄的第一個與最後一個
  word 因為單邊沒有鄰居、無法確認停頓，一律不提案（fail closed）。
  偵測到的候選會以 `kind: "filler"`、`enabled: false` 的形式寫進
  `out/<檔名>/plan.json`（純提案，不會改變輸出，除非人工把 `enabled` 改成
  `true`）。重複執行是冪等的：區間相同的既有 filler 項目原樣保留（含人工
  改成 `enabled: true` 的），不再被偵測到的停用提案會被移除、已啟用的
  人工決定則保留，新候選補在最後一個編號之後，不會累積出重疊的重複提案。多字語助詞
  （如「那個」「然後」）能否被抓到，取決於 faster-whisper 對中文字詞邊界
  的切法，不保證每次都切成一個 word。
- `python -m podcast_autopilot plan-repeats <audio> [--model small|medium|large-v3]`：
  在 `out/<檔名>/transcript.json` 已存在時直接重用（否則先轉錄一次），
  偵測鄰近時間內重複重錄的冗餘語句（retakes）。採用字元 4-gram（character 4-gram）Jaccard 相似度演算法，
  而非語意向量（embeddings）或逐字匹配，並將匹配項傳遞群組化（transitive clustering），
  在每個群組中保留最後一個時間戳記的段落（視為最終定案），將前面較早的重複段落標記為候選剪除提案。
  候選項目以 `kind: "repeat"`、`enabled: false` 寫入 `out/<檔名>/plan.json`（純提案，預設不影響音訊，需經人工複核啟用）。
  包含 3 項設定參數（可在設定檔 `repeats:` 區塊自訂）：
  - `repeat_min_similarity`（預設 `0.6`）：判定為重錄的 Jaccard 相似度門檻；調低可抓到更多重錄，但可能誤判僅句型相似但意圖不同的語句；調高則僅匹配極度接近的重複句子。
  - `repeat_window_s`（預設 `120.0` 秒）：僅比對起始時間差距在此秒數內的段落；調大可在更長停頓或段落間捕捉重錄，但增加比對耗時並增加跨話題誤判風險；調小可避免跨段落誤抓。
  - `repeat_min_chars`（預設 `6` 字）：短於此字數的 segment 一律不予提案；避免短語強調（如「對對對」「好、好」）被誤標為剪除提案。
  **誤判風險（False-Positive Risk）**：Podcaster 若為了語氣加重而刻意重複一句話，只要長度很短（`repeat_min_chars`）或相隔較遠（`repeat_window_s`）就不會被標記；但若是長句刻意連續重複強調，演算法仍**必定會**將其標為 repeat 提案。因此必須與語助詞提案一樣，由人工在 Review 畫面核對確認後再決定是否勾選啟用。
  重複執行同樣具備冪等性（`merge_repeat_items`）：保留使用者已勾選的啟用決定，更新時間軸與關聯度，移除已不再偵測到的停用提案。
- `python -m podcast_autopilot clean <audio> [--profile default|spotify]`：依序執行
  denoise、highpass、de-ess、compression，再做響度正規化（先量測輸入、
  以線性增益推到目標 LUFS，最後用 4 倍超取樣的 look-ahead limiter 壓
  住 true peak；不用 ffmpeg loudnorm 做正規化，因為它遇到 -35 LUFS
  又有 0 dBFS 碰麥聲的家用錄音會退回 dynamic 模式而少 3 dB），輸出
  `out/<檔名>/<檔名>.clean.wav` 和含 engine/filtergraph/量測結果的 receipt。
  `denoise.engine` 支援 `auto`、`noisereduce`、`afftdn`、`off`；auto 在
  `noisereduce` 不可用時會記錄警告並使用 `afftdn=nr=12:nf=-25`。
- `python -m podcast_autopilot assemble <episode.yaml> [--out-dir out]`：把
  `parts`（清乾淨、已剪輯的 part wav）依序接起來，加上可選的 intro/outro
  crossfade、sidechain-ducked 的背景音樂、章節標記，輸出打好 ID3 tag 的
  `out/<episode>/ep<NN>/ep<NN>.mp3` 與 receipt。manifest 結構見
  `examples/episode.example.yaml`。
- `python -m podcast_autopilot clips <audio> [--model small|medium|large-v3] [--render]`：
  在 `out/<檔名>/transcript.json` 已存在時直接重用（否則先轉錄一次），從逐字稿切出
  5～10 個 30～90 秒的候選片段，見下面「Clips」。
- `python -m podcast_autopilot run <episode.yaml> [--profile default] [--model small|medium|large-v3] [--skip STAGE ...] [--force] [--dry-run]`：
  一個指令跑完整條後製線，見下面「一鍵執行」。

## 一鍵執行（`run`）

`run` 對 manifest 裡的每個 part 依序執行
`probe -> clean -> plan-pauses -> transcribe -> plan-fillers -> plan-repeats -> autopilot -> audit -> apply`，
全部 part 都跑完後再 `assemble` 成一集。

```powershell
python -m podcast_autopilot run examples\episode.example.yaml --profile default
```

或直接雙擊 / 執行 `run.ps1`（會自動建立 `.venv`、安裝依賴、檢查
ffmpeg，再呼叫上面的指令）：

```powershell
.\run.ps1 examples\episode.example.yaml
.\run.ps1 examples\episode.example.yaml -Profile spotify -ExtraArgs --dry-run
```

`examples/episode.example.yaml` 指向兩個沒有隨repo提交的佔位音檔
（`example-part-1.wav`／`example-part-2.wav`，因為本專案不提交任何音檔）；
`run.ps1` 偵測到你跑的正是這個內建範例時，會先呼叫
`python -m podcast_autopilot make-example` 產生兩段合成音檔（純音+白噪音），
所以 clone 下來馬上就能跑，不需要準備真的錄音。要跑自己的錄音，複製這個
YAML、把 `parts` 指到你自己的檔案即可。

**快取**：每個 part 在 `out/<episode>/parts/<part>/stage_cache.json`
記錄每個 stage 的來源 sha256、**該 stage 自己讀到的設定**的 sha256（欄位名仍是
`profile_sha256`）與 stage 版本號（`probe` 也快取，`transcribe` 的 key 額外含
whisper 模型大小，所以 `--model small` 之後改跑 `--model medium` 一定會重新轉錄）；
重跑時只要這三者都沒變、且 stage 的輸出檔還在，就直接跳過（狀態顯示為 `cached`）。
設定指紋是**逐 stage** 算的（`run.config_fingerprint`）：`clean` 只看 denoise／
voice_chain／loudness／ffmpeg_path，`plan-pauses` 只看 `pauses` 與 loudness，
`transcribe` 只看模型與語言，`autopilot` 看 autopilot 與 ai_suggest（不含
`timeout_s`）。所以改 `ai_suggest.timeout_s` 這種沒有任何 stage 會讀進輸出的設定，
不會再讓 `clean`／`transcribe` 白跑幾十分鐘。
舊版（0.x）的 cache 記的是整個 profile 檔的 sha，跟新算法一定不合、會全部 miss 一次；
用 `python -m podcast_autopilot cache rekey <episode.yaml>` 可以在**不重跑**的前提下
把還有效的條目（來源 sha 相符、輸出檔都在）改寫成新指紋，加 `--dry-run` 只看報告。
rekey **只搬得動「設定沒變過」的條目**：舊條目記的整檔 sha 必須等於現在 profile 檔的
整檔 sha，否則該 stage 回報 `settings-changed` 並保持 miss。所以「改完設定再 rekey 省時間」
這條路是走不通的（以前走得通，而且會讓新設定永遠不生效）——改過設定就是要重跑，
rekey 只用在「升級版本、設定一個字都沒動」的那一次。
`plan-pauses` 的指紋另外含 profile 名稱（`build_pause_plan` 會把它寫進 `plan.profile.name`）。
另外，`plan-pauses` 重跑時**只會重新產生 pause cut**：人工／AI 的 cut、filler 與
repeat 的啟用決定、protect 區段、每個項目的 gain/fade/splice/mode、splits 與 render
設定都會被合併保留，被替換掉的版本先歸檔到 `editor-history/<sha>.json`；新的 pause cut
若和這些人工決定重疊就直接丟掉（RUN_REPORT 會寫
`pauses dropped for human items: n`）。若 `clean` 重新算出不同 sha 的 WAV（例如聲音鏈
改版），既有 plan 會先被**遷移**到新音檔（長度差 ≤ 1 ms 才允許，每個項目記
`provenance: migrated_from:<舊 sha 前 12 碼>`），而不是被重建；長度不同則整個 run 失敗
並原封不動保留 plan.json，要人工用
`python -m podcast_autopilot plan migrate <episode.yaml> [--part P] [--from <歷史版本 sha>]`
處理。遷移時 `ai-suggestions/` 與 `editorial/` 的封存（AI 建議、reviewer 票數、
editorial 摘要）也會一併搬到新的指紋名稱，舊檔保留不刪；plan 的 source sha 沒變時
`plan migrate` 直接回 no-op，不會白白讓 audit/apply/assemble 失效。手動改過
`out/<episode>/parts/<part>/plan.json`（或在
Dashboard Review 介面勾選/取消 filler 或 repeat 提案）之後重新執行同一個指令，只有
`audit`／`apply` 那個 part 會重跑，`assemble` 則視渲染出來的音檔內容是否
真的變了才決定要不要重跑（見 `RUN_REPORT.md` 底部的重跑指令）；`clean`／
`plan-pauses`／`transcribe`／`plan-fillers`／`plan-repeats` 這些較貴的 stage 完全不受影響
（唯一例外：`plan-pauses` 因版本號或來源改變而重跑時，`plan-fillers` 與 `plan-repeats` 一定
跟著重跑，因為新的停頓計畫裡沒有先前合併進去的提案）。
`--force` 會忽略所有快取、全部重跑。`--dry-run` 只印出每個 stage 會是
`ran`／`cached`，不會真的執行任何東西（預覽寫到 `RUN_REPORT.dry-run.md`，
不會蓋掉上一次真正執行的 `RUN_REPORT.md`）。`--skip STAGE` 讓某個 stage 直接
沿用既有輸出檔（若該檔案還不存在會報錯）。

## Autopilot（自動剪輯政策）

`autopilot` 只做一件事：把現有提案（pause、filler、repeat，以及經過多 CLI 複審的
AI 剪輯）分成 `auto`／`review`／`rejected` 三層，再依政策決定哪些可以直接啟用。
它永遠不會關掉人類已經開啟的項目，也不會存下一份過不了 `audit` 的 plan。
合約見 [`docs/AUTOPILOT-SPEC.md`](docs/AUTOPILOT-SPEC.md)。

profile 的 `autopilot:` 區塊（`profiles/default.example.yaml` 有註解範例）：

| mode | 行為 |
|---|---|
| `off` | 什麼都不做；`run` 的 autopilot stage 顯示 `skipped`，編輯器端點回 400 |
| `review` | **預設值**：全部提案分層寫進 `autopilot.json`，一個都不啟用 |
| `assist` | filler／repeat 達到門檻就自動啟用，AI 剪輯一律留給人工 |
| `full` | 另外允許三位 reviewer 一致核可的 AI 剪輯自動啟用 |

門檻：`filler_min_probability`（預設 0.85）、`repeat_min_similarity`（0.85）、
`ai_max_cut_s`（20 秒，更長的 AI 剪輯一律進 queue）、`ai_require_unanimous`（true）。

接點品質守衛（`autopilot.join_guard`，預設 `true`）：`auto` 不只要合規，還要好聽。在 mode
gate 之前，引擎把通過前面規則的候選**全部一起啟用**，用 splice engine 跑**一次**分析，
讀每個候選預測出來的接點；出現下面任一種情況就降級成 `review`，最後一條規則寫成
`join quality: <原因>`：

| 原因 | splice engine 看到的狀況 |
|---|---|
| `speech runs up to both sides of the cut` | 這一段的前後分析窗裡都找不到靜音，等於剪在句子中間 |
| `the refined span was clamped to a neighbouring cut` | 修飾被相鄰的剪輯夾住，再延伸就會吃掉中間的保留片段 |
| `no pause at the join` | 非 filler 的剪輯接起來完全沒有間隔（`gap_source: "none"`） |
| `the pause left at the join <n> ms exceeds gap_max_ms <m> ms` | filler 接點剩下的停頓被逐字稿字邊界守衛或 protect 區段擋住修不掉，超過 `gap_max_ms` |
| `join analysis unavailable (<錯誤>)` | 分析本身失敗；候選交給人工，而不是沒聽過就啟用 |

guard 只會降級（`auto` → `review`），不會升級、不會改判 `rejected`，也不碰人類已經啟用的
項目。每個被 guard 看過的決定都帶一個 `join` 摘要：`refined`、`gap_ms`、`gap_source`、
`crossfade_ms`、`predicted_flags`；guard 沒看到的決定（protect、無效、已啟用）沒有這個欄位。
`splice.enabled: false` 時沒有東西可以預測，guard 跳過，受影響的決定寫上 `join guard off`。

這是對**整個候選集合**的預測，不是對單一剪輯的保證：所有存活候選是一起分析的，每個接點都
對著鄰居修飾，所以某個候選可能因為一個之後才被 mode gate 或移除上限降級的鄰居而被降級，
匯出時真正產生的接點也可能和預測不同。結果是確定性的（候選集合是 plan 的純函數），但
`auto` 決定上的 `join` 是預測，不是承諾。

```powershell
python -m podcast_autopilot autopilot examples\episode.example.yaml
python -m podcast_autopilot autopilot examples\episode.example.yaml --part part-1 --ai
```

`--part` 只跑指定的 part，`--ai` 允許重新呼叫 AI CLI 產生建議；`run` 內建的
autopilot stage（在 `plan-repeats` 與 `audit` 之間）只讀已封存的 AI 票，不會在
pipeline 裡呼叫任何 CLI。每個 part 印一行 JSON 摘要，任何 part 失敗就 exit 1。

編輯器（Audio editor 右側 **Queue** 分頁）：按 `Run autopilot` 重跑政策，逐項
`Accept`（寫進 draft，可以 Undo）或 `Skip`（只記在這個瀏覽器的 `sessionStorage`，
不動 plan），最後按 `Save` 才會寫回 `plan.json`。沒有 Save 就不會影響輸出。每列展開的
規則區塊裡，若這個候選被 guard 看過，會多一行預測接點（修飾後的範圍、gap 與它的來源、
crossfade、預期的 flags）；那是渲染前的預測而不是量測，所以不帶分數。

安全邊界：啟用中的 `protect` 區段永遠不會被剪；每個候選都要通過 `audit_plan`，
過不了就 `rejected`；總剪除比例受 `pauses.max_removed_fraction` 限制，超過就降級
成 review；AI 剪輯只有在 `full` 模式、三位 reviewer（Claude／Codex／Antigravity）
一致核可且長度不超過 `ai_max_cut_s` 時才會自動啟用，而這三個 CLI 目前還沒做過
真實環境驗證（見 [`docs/ADR-001-AI-REVIEWS.md`](docs/ADR-001-AI-REVIEWS.md)），
所以預設維持 `review`。

## 接點修飾（splice engine）

每個被核可的剪輯在 render 當下由 `src/podcast_autopilot/splice.py` 重新修飾接點。plan 仍然是
人類意圖的唯一來源，修飾只是渲染期政策，可以逐項覆寫（df519b2）。profile 的 `splice:` 區塊
（註解範例在 `profiles/default.example.yaml`）預設值：`enabled: true`、`snap_window_ms: 60`、
`zero_cross_ms: 5`、`silence_db: "-20LU"`（相對整合響度；也可寫絕對值如 `-45dB`）、`breath: keep_one`、`breath_max_ms: 500`、
`gap_target_ms: 200`（下限 60、上限 400、filler 用 `gap_filler_ms: 90`）、
`crossfade_silence_ms: 5`、`crossfade_speech_ms: 25`、`level_jump_db: 6`、`room_tone: auto`。

規則摘要：

- 邊界吸附到前後的靜音段再落在零交叉點；逐字稿字邊界是守衛，永遠不會吃進保留的字。
- 接點只留一次呼吸（`keep_one` 拿掉左側那次，留右側屬於下一句的那次）。
- 自然間隔修到 `gap_target_ms`：太長就修掉多的，太短就從整段最安靜的窗補 room tone。
- 逐接點選 crossfade：兩側都靜音用 5 ms `tri`，有人聲碰到邊界用 25 ms `qsin`。
- 渲染後量測每個接點（前後 RMS 落差、click、邊界上的人聲），0..1 分數與 flags 寫進 receipt。
- 啟用中的 `protect` 區段與 audit 的移除上限是硬限制，會擋下任何延伸。

編輯器裡看得到的地方：inspector 選到某個 cut 時多一條 Join 條（顯示吸附量、gap、crossfade，
可覆寫 gap / crossfade 與 Snap）、QC 分頁的 **Joins** 清單（分數 < 0.6 或有 flag 的排最前面，
點一下選取該 cut 並試聽）、Queue 每列信心條後的分數與有 flag 時的琥珀色圓點（b2cd584）。

### 移除模式：cut 或 mute

`cut`／`filler`／`repeat` 這三種可移除項目多了 `mode` 欄位（預設 `cut`，寫回
`plan.json` 時會省略，所以舊的 plan 逐位元不變）。`mode: "mute"` 保留該段的長度，
只把音訊換成 room tone（取全檔最安靜的窗、用 `aloop` 接到該段長度、前後各 5ms
淡入淡出；整份檔案找不到安靜窗時退回 `volume=0`），時間軸完全不動，章節點與 clip
時間都不會位移。

mute 不移除時間，所以**不計入** `pauses.max_removed_fraction` 的移除上限，而是套
用一條同比例但獨立計算的上限，超過時的錯誤訊息是
`enabled mutes silence NN% of source; limit is < NN%`。啟用中的 `protect` 區段一樣
拒絕 mute。被 mute 的段落不產生接點，但仍會列在 joins 輸出裡，`kind` 後面加上
`-mute`、`gap_source` 為 `mute`。

profile 的 `autopilot.filler_mode`（`cut` | `mute`，預設 `cut`）決定 autopilot 自動
啟用的 filler 與 repeat 要用哪一種模式（不套用在 AI 剪輯上），實際用的模式會記在
`autopilot.json` 的 `mode` 欄位。編輯器 inspector 有 `Cut / Mute` 切換鈕，Edits 清單
顯示 `MUTE` 標籤，逐字稿把 mute 到的字畫成灰色刪除線。

```powershell
python -m podcast_autopilot joins examples\episode.example.yaml [--part part-1]
```

`joins` 是唯讀的，只印上一次 receipt 記下的接點表；`RUN_REPORT.md` 每個 part 也多一行 Joins。
沒有靜音結構的計畫渲染結果與加入這個引擎之前逐位元相同。

## 編輯稿分析（editorial pass）

讓設定好的 CLI 讀完一整份逐字稿，回一個 JSON 物件：整集摘要、段落結構，以及五種 mark
（cut / tighten / keep / chapter / flag，各帶 severity 與理由）。隨選功能，不在 `run` 的
pipeline 裡，因為它會花掉一次推論呼叫（afba1fe）。設定：`ai_suggest.proposer:
claude | codex | antigravity`（同一區塊的 `command` 有設定時優先）。

```powershell
python -m podcast_autopilot editorial examples\episode.example.yaml [--part part-1] [--style tight]
python -m podcast_autopilot ai-check claude --editorial
```

`--style` 是 `minimal`（只挑明顯口誤與重錄）、`natural`（預設，加上離題、長停頓、重複贅述）、
`tight`（更積極）。`ai-check <provider> --editorial` 用三行合成逐字稿驗證合約，不送節目資料。
五種 mark 的去向：

- `cut`：變成一般的 AI 候選，照樣過 `audit_plan`、三位 reviewer 複審、再由 autopilot 分層。
- `tighten`：只把該段裡超過 `target_ms` 的靜音剪掉，變成同樣形式的候選。
- `keep`：變成一個**停用中**的 `protect` 提案，要人在 Queue 按 Protect 才會生效。
- `chapter` / `flag`（以及 summary、structure）：只儲存與顯示，永遠不會變成剪輯。

編輯器 Queue 分頁上方多一個 Editorial 區塊：style 選單與 `Analyze episode`，確認對話框會說出
provider 名稱並明講會送出逐字稿，沒有確認就不會送（bc415a6）。安全邊界：永遠不會自動套用，
也不會寫 `plan.json`；逐字稿與模型輸出一律當成不可信資料；驗證 fail-closed（時間須為有限值
且落在長度內、kind 與 severity 走白名單、最多 200 個 mark、每個字串 500 字），壞掉的 mark 被
丟掉並記下原因，整次 run 仍然保留。

今日以合成資料做的合約檢查：claude 6 秒通過、antigravity 54 秒通過；codex 因 ChatGPT 用量
上限已用盡（到 2026-09-15）無法測試。

## Clips

`clips` 從 `out/<檔名>/transcript.json`（沒有的話先轉錄一次）切出適合當社群
短片的候選片段，寫到 `out/<檔名>/clips.json`：

```powershell
python -m podcast_autopilot clips "路徑\到\你的錄音.wav"
python -m podcast_autopilot clips "路徑\到\你的錄音.wav" --render
```

- 每個候選片段長度 30～90 秒，起訖點一定落在逐字稿的 segment 邊界上，且該邊界
  前後都要有 >= `clips.pause_threshold_s`（預設 0.4 秒）的停頓，不會從一段話
  中間切開。
- 分數是本地、可解釋的線性組合，每個候選片段連同分數的各項組成一起寫進
  `clips.json`：關鍵字密度（`profile.clips.keywords`，使用者可自行編輯的清單）、
  問句（`？`/`?`）數量、數字出現次數、看起來像專有名詞的詞（大寫開頭的英文字或
  引號／「」『』包起來的片段）、語速是否高於全集中位數，以及語助詞密度的扣分。
- 有設定 `ANTHROPIC_API_KEY` 環境變數時，會額外呼叫 Claude Messages API
  （`claude-opus-5`）重新排序這些候選片段；沒有設定這個環境變數、或呼叫失敗，
  一律直接採用本地分數的排序，指令本身一定會成功。
- 這些候選片段也會以 `kind: "clip"`、`enabled: false` 的形式寫進
  `out/<檔名>/plan.json`（純資訊、不影響 `apply` 的渲染結果；`audit` 已經
  接受 `clip` 這個 kind）。
- `--render` 會把每個候選片段真的切出來，加上 100ms 淡入淡出、響度正規化到
  `loudness_target_i`（預設 -16 LUFS），輸出到 `out/<檔名>/clips/<n>.mp3`，
  並附上時間軸歸零到 0 的 `out/<檔名>/clips/<n>.srt`。

輸出：`out/<episode>/RUN_REPORT.md`，內容包含每個 stage 的耗時、剪掉的
秒數、清理前後的響度、轉錄檔路徑、目前停用（`enabled: false`）待人工
複核的 filler 提案清單，以及一行可以直接複製貼上、在你編輯完
`plan.json` 之後拿去重跑的指令（會把 `--profile`、`--model`、`--out-dir`、
實際用到的 `--config` 檔與 `--skip` 全部釘死，確保重跑的是同一份設定與
同一個輸出目錄）。

## Dashboard（推薦）

網頁版介面，取代 Streamlit 成為推薦的日常操作方式：

```powershell
.\dashboard.ps1
.\dashboard.ps1 -Port 9000 -NoBrowser
```

第一次執行會自動建立 `.venv`、安裝 Python 依賴、檢查 ffmpeg/ffprobe，接著
（若 `web/` 存在且 `web/dist` 不是最新的）用 `npm ci && npm run build` 建置
前端，最後用 uvicorn 把 FastAPI 後端（所有路由在 `/api/*` 下）跟建置好的 SPA
一起 serve 在同一個 port（預設 8765）。需要 **Node 20+**（`web/` 的工具鏈是
Vite 6 + React 19 + TypeScript）。

- 網頁流程：episodes 列表 → 新增 episode 精靈（用路徑註冊音檔或上傳，路徑註冊
  不會複製檔案）→ 啟動 run、透過 SSE 即時看每個 stage 的進度 → review 畫面看
  波形、逐項勾選 pause/filler/repeat 提案、單獨試聽片段、存檔（存檔前會重新
  `audit`，沒過會顯示在該項目下方）→ Reapply（沿用 stage cache，只有真的被
  改動的 part 會重新 `audit`／`apply`，再重新 `assemble`）→ Deliverables 頁面
  播放最終 mp3、瀏覽並下載 clips。
- **多語系支援（i18n）**：支援繁體中文（`zh-TW`，預設）、簡體中文（`zh-CN`）、
  英文（`en`）、日文（`ja`）、韓文（`ko`）。語系解析優先級為：
  使用者於狀態列選取並儲存於 `localStorage["autopilot.locale"]` >
  瀏覽器偏好（`navigator.languages`）> 預設 `zh-TW`；
  缺漏字串自動 fallback 至英文。所有數值、時間戳記與計數均遵循 `Intl.NumberFormat` 在地化格式。
- **互動式引導導覽（Onboarding Tour）**：內建 16 步路由感知導覽，首次造訪
  （`localStorage["autopilot.tour.status"]` 為空）自動啟動。可隨時點擊狀態列右上角的
  `?` 按鈕重新播放；瀏覽器主控台執行 `localStorage.removeItem("autopilot.tour.status")`
  可重設新使用者狀態。支援鍵盤 `Escape` 跳過與 `Tab`/`Shift+Tab` 焦點循環。
- **翻譯貢獻規範**：語系辭典位於 `web/src/i18n/messages/`，以 `en.ts` 為型別單一真實來源
  （`MessageKey`），新增字串需同步更新 5 個語系檔案，參數使用 `{{param}}` 插值，
  並通過 `npm test`（`i18n-rendering.test.ts` 自動檢驗 5 語系 0 缺漏與 0 遺留未翻譯字串）。
- 完整 16 步流程與架構細節請見 [`docs/DASHBOARD.md`](docs/DASHBOARD.md)。
- **區網存取、沒有身分驗證**：uvicorn bind 在 `0.0.0.0`，同一區網的其他裝置
  可以用終端機印出的 LAN IP 連進來操作；不要把這個 port 對外網開放，也不要在
  不信任的網路上開著跑。
- `-Port <n>`：換一個 port（例如本機 8765 已被別的服務占用時）。
  `-NoBrowser`：啟動後不要自動開瀏覽器分頁。
- **取消一個 run**：畫面上的 Cancel 呼叫 `POST /api/jobs/{id}/cancel`，只在
  stage 與 stage 之間檢查取消旗標（不會中斷正在跑的單一 ffmpeg/whisper 呼叫），
  已經快取住的 stage 輸出不會被丟掉，之後重新 Run 會從快取繼續。
- 畫面截圖在 `web/screenshots/`（episodes 列表、新增精靈、即時 run 進度、
  review 畫面、clips 表格、deliverables 頁，各附桌面／手機寬度）。
- 舊的單頁 Streamlit 介面還在，但功能是 Dashboard 的子集，不再是推薦的操作
  方式：`.venv\Scripts\python -m streamlit run app.py`。

## 非同步預覽與匯出

編輯器的 **Render edited preview** 不再佔住整個 HTTP 請求：送出時帶
`Prefer: respond-async`，伺服器回 202 與一個 job id，瀏覽器用既有的 SSE 追進度
（串流斷掉就退回輪詢 `GET /api/jobs/{id}`），畫面上有進度條、百分比與 **Cancel
render**。取消是真的停下來：ffmpeg 行程樹會被砍掉、半成品檔案刪除。預覽檔寫在
`out/<episode>/parts/<part>/previews/<job_id>.wav`，每個 part 只保留最新 3 個，新的
渲染完成時刪掉更舊的；預覽永遠不動 `<part>.edited.wav`、`plan.json` 與 `receipt.json`。

標題列的 **Export part** 只渲染這一個 part：從**已儲存**的 plan 產生
`<part>.edited.wav`、receipt 與接點分數，走的是 pipeline `apply` stage 同一段程式碼，
並把該 part 的 `apply` 標成已快取，但**不跑 assemble**。要更新整集的 MP3 仍然按
**Save & apply**（跑完整條 pipeline）。匯出先寫到暫存路徑、成功才搬到
`<part>.edited.wav`，所以取消不會毀掉上一份可用的匯出與它的 receipt。

渲染工作不佔用編輯鎖：渲染進行中仍然可以 `GET`／`PUT` 編輯器、下載 cut list、跑 QC。
它只和同一集的 `run`／`clips` 互斥，而且同一個 part 一次只能有一個渲染工作（否則回
409，訊息會指出正在跑的 job id）。

## 編輯器：剪輯吸收、跨 session undo、Revert 與響度圖

- **剪輯吸收（新剪輯吸收範圍內的既有剪輯）**：真實的 part 幾乎每三十秒就有一個停頓剪輯，
  以前要拉一段更大的移除，得先把裡面每個小剪輯還原。現在選取範圍包含既有剪輯時不再報
  「此範圍與既有剪輯或淡化重疊」：新的移除會**吸收**完全落在範圍內的啟用剪輯（那些 id
  寫進新項目 `reason` 的 `absorbs: <ids>` 後綴），只有部分重疊的剪輯修剪成落在範圍外的
  那一段，修剪後剩不到 10 ms 就一併吸收，不留下接不起來的碎片；停用的剪輯直接移除，
  因為那段音訊反正被蓋掉了。落在範圍內的 filler／repeat 提案會被**丟棄**並在結果裡列名
  （`dropped_proposals`）：同一次移除把它們所在的 keep 挖掉了，而 audit 要求提案不論
  `enabled` 與否都必須完整落在某個 keep 內。整件事是一次可 undo 的變更，一步 Undo 就把
  移除與被它吞掉的剪輯一起還原，標題列下方的狀態列會說這一刀帶走了幾個小剪輯。
  仍然拒絕的三種情況：範圍蓋到啟用中的 `protect`（受保護音訊，那是人說不行）、範圍蓋到
  `fade`（淡化不是移除，沒有東西可以被取代）、以及 `mode: "mute"` 蓋到既有剪輯（mute 的
  定義就是不動時間軸，所以一律以 overlap 拒絕）。瀏覽器端（`draft.absorbCut`）與
  `POST /api/episodes/{id}/parts/{part}/plan/cuts`（`plan.absorb_for_cut`）套用同一條
  規則，audit 仍然是最後的閘門。
- **Undo 跨重新載入與換瀏覽器**：記憶體裡的 undo 堆疊從 100 步提高到 200 步，而最新的
  30 步 undo 與 10 步 redo 會跟著草稿一起存：存進這個分頁的本地復原草稿，也存進專案草稿
  備份（放在同一份 content-addressed 快照裡，共用同一個 4 MB 上限）。按 **Restore draft**，
  或對專案草稿備份按 **Load into draft**，會把堆疊一起帶回來，所以重新載入頁面、重啟
  伺服器或換一個瀏覽器之後 Undo 仍然可用。還原之後的第一次 Undo 一定是還原「還原」這個
  動作本身，後面才是上一個 session 留下的步驟。已儲存的 plan 版本不帶堆疊，載入它仍然只
  是一次普通的可 undo 編輯。草稿加上堆疊超過大小上限時，伺服器會退回只存項目、放棄堆疊：
  畫面上的內容才是不能弄丟的東西。代價是每份專案快照變大約一個數量級，每個 part 的備份
  額度（1000 份／256 MB）也就消耗得快很多。
- **逐列 Revert**：**Edits** 清單每一列多一個 **Revert**，把該列在磁碟上 plan 裡的狀態
  （enabled、移除模式、clip gain、fade、splice 覆寫）還原回來，算一次可 undo 的變更。它
  不會移動範圍也不會改寫 reason，因為那是關於音訊的決定，不是關於這一列的。已儲存 plan
  裡不存在的列（手動剪輯、剛接受的 AI 建議）以及已經和儲存狀態相同的列沒有東西可還原，
  按鈕是停用的。Revert 一樣要過 protect 檢查：會把剪輯重新啟用在啟用中的 protect 區段上
  的還原會被擋下來。
- **QC 分頁的 Loudness 圖**：按 **Measure loudness** 會對整個 part 另外跑一趟量測再畫出來：
  short-term（3 秒）是主線，momentary（400 毫秒）在後面淡色，整合目標畫成一條線並帶 ±2 LU
  的帶狀範圍，真峰值超過上限的窗在時間軸上標成紅點。圖是刻意畫平的：1 px 線條、8% 透明度
  的格線、資料下方不填色（目標線後面的 ±2 LU 帶是唯一有底色的區塊）。它有自己的來源選單
  （clean 過的來源檔或已儲存的匯出檔，還沒匯出時該選項停用）；掛載時不會量，跑 QC 也不會
  順便量，因為那是另一趟 ffmpeg，量完依檔案雜湊快取，第二次按不用再跑。圖下方一排四格
  等寬數字是整合響度、響度範圍（LRA）、最大真峰值與距離目標的差，後面接著有幾個量測窗超過
  上限（算的是每一個窗，不是紅點數；連續超標落在同一個像素欄位時只會畫成一個紅點）。量的
  是 clean 過的來源檔時，點圖會把播放頭移到那一秒；量的是匯出檔時不會 seek，因為匯出的
  時間軸是來源扣掉所有已套用的剪輯，而 transport 播的是來源。輸出是 mono 且這次有做雙聲道
  單音補償時，面板會在目標旁邊註明。
- **狀態列的渲染工作**：預覽或匯出在跑的時候，狀態列多一列 `Rendering <part> NN%` 與
  **Stop render**，停的就是同一個 job，所以離開 Preview 分頁也看得到、停得掉。part 名稱
  太長會截斷，完整名稱放在那一列的 tooltip 裡。

## 一段錄音切成多集

一次錄很長、要分成好幾集發佈時，不必先把錄音切檔再各自剪。錄音只編輯一次、只渲染一次
（`apply` 仍然只寫出一個 `<part>.edited.wav`，有沒有 split 都逐位元相同），分集發生在
`assemble` 那一步。

**流程**：先照平常的方式把整段錄音編輯完（停頓、語助詞、重複、手動剪輯、protect），
再標出每一集從哪裡開始。加 split 有兩個入口：編輯器 inspector 的 **Episodes** 分頁
（在 Edits 與 AI 之間）按 **Add split at playhead**，或 Queue 上方 Editorial 區塊裡每一個
段落邊界的 **Split here**。每個 split 帶一個集數與一個標題，兩者都在列上直接改，離開欄位
或按 Enter 才提交（所以打一個標題是一步 undo，不是每打一個字一步）。第一集永遠從 0 開始，
用 manifest 自己的集數與標題。最後按 **Save & apply** 跑完整條 pipeline。
Split 與 items 共用同一個 undo 堆疊，Undo／Redo 會一起走，也一起算進「未儲存的變更」、
一起存進分頁草稿與專案草稿備份。Split 在 minimap 與詳細時間軸上畫成一條帶集數的白色虛線，
在逐字稿裡畫成一條帶標題的分隔線。

**規則**（`audit_plan` 是閘門，每一條錯誤訊息都會指名是哪個 split，存檔時伺服器回 422）：

- `at` 是**來源時間**（秒），和 `PlanItem` 的 `start`／`end` 同一條時間軸
- 必須嚴格遞增，且兩個邊界至少相隔 **30 秒**（`audit.MIN_SPLIT_GAP_S`）
- 必須落在 `(0, duration)` 之內
- 不可落在啟用中的 `cut`／`mute` 項目裡，也不可落在啟用中的 `protect` 區段裡：一集若從
  被渲染移除的音訊開始，它沒有第一個 sample。項目的第一個 sample 算在裡面、最後那個邊界
  不算，前後端讀法一致
- 集數不可重複：不能跟另一個 split 相同，也不能是 manifest 自己的集數（沒寫 `episode` 的
  split 表示「前一集加一」，那個解析出來的號碼一樣算數）。每一集都寫到
  `out/<id>/ep<NN>/ep<NN>.mp3`，號碼撞號的話第二次渲染會蓋掉第一次

**輸出**：`run.render_episode_splits` 把每一集的範圍從已經渲染好的 part WAV 切出來
（sample-accurate `atrim`、前後各 5 ms 淡化），再各自跑一次 assemble，所以每一集都有
`out/<episode>/ep<NN>/ep<NN>.mp3`、自己的 receipt、自己的 `chapters.json` 與自己的 ID3 tag
（標題取自該 split）。章節依各集重新定基準：落在某一集範圍內的章節換算成那一集自己的
時間軸，剛好落在 split 點上的章節屬於新的一集；因為 manifest 的章節時間是**成品匯出**的
時間軸（intro + 各 part + part 之間 0.5 秒 room tone + outro），換算時會先扣掉 intro 長度
與每個先前 part 邊界的 `assemble.ROOM_TONE_GAP_S`。**每一集都會套上 manifest 的
intro／outro／BGM**，所以邊界上的章節會落在新一集的 intro 之後。多 part 的 manifest：
split 是掛在 part 上的，依 part 順序套用，part 2 的 split 開始的那一集接在 part 1 的內容
之後。`assemble` 的 stage cache key 含每一個 split，所以移動邊界會重新匯出；
`RUN_REPORT.md` 多一個 `### Episodes (N)` 表列出產出的每一集。

Deliverables 頁面每一集一列，帶集數、標題、長度、MP3、章節與 receipt；沒有 split 的 run
仍然只顯示 `final_mp3` 指到的那一列。

CLI 也可以加 split 與列出 split：

```powershell
python -m podcast_autopilot splits <episode.yaml> [--part <stem>] --at 33:00 --title "EP10 券商與投行" --episode 10
python -m podcast_autopilot splits <episode.yaml> [--part <stem>] --list
```

`--at` 吃 `mm:ss`、`hh:mm:ss` 或純秒數；`--part` 只有多 part 的 episode 才需要。這個指令走
和編輯器同一個 `audit_plan` 閘門、透過 `save_plan_with_history` 寫入（被換掉的版本會存進
`editor-history/`，所以有還原點），成功印一行 JSON，任何拒絕都 exit 1。沒有給 `--episode`
時該 split 的集數就是「前一集加一」。

## 剪輯清單（cut list）匯出

`GET /api/episodes/{id}/parts/{part}/cutlist?format=json|edl` 從**已儲存**的 plan 產生
啟用中的移除清單，兩種格式都帶
`Content-Disposition: attachment; filename="<part>.cutlist.<ext>"`：

- `format=json`：每筆有 `id`、`kind`、`mode`、`source_in`／`source_out`（人工核可的
  邊界）、`refined_in`／`refined_out`（splice 修飾後實際切掉的邊界）與 `reason`。
- `format=edl`：25 fps 的 CMX3600 EDL，一個保留段落一個 event，註解行帶著 cut id；
  時間碼是無條件捨去（100.5 秒為 `00:01:40:12`）。mute 的段落列成 mute，不會被當成
  移除。

編輯器 Preview 分頁的 **Download cut list (JSON)** 與 **(EDL)** 就是這兩個連結，內容
永遠是最後一次儲存的 plan；草稿還沒存就會比畫面上看到的舊一版。

## 評測 corpus 與 benchmark

```powershell
python -m podcast_autopilot corpus export <episode.yaml> [--part part-1] [--out benchmarks\corpus\real]
python -m podcast_autopilot benchmark [--corpus <dir>] [-o report.json]
```

`corpus export` 從已經剪完的真實 episode 產生評測案例，每個 part 一個 case：答案卷
是**已儲存的 `plan.json`**（人工的最終決定：啟用中的 cut／filler／repeat 為
`gold_cuts`，啟用中的 protect 為 `gold_protected`），候選則是 `autopilot.json` 裡的
每一筆決定，連同 `tier` 與 `confidence`。case 只帶來源／plan／逐字稿的 digest 當佐證，
**不含任何音檔或逐字稿文字**（候選的標籤被縮成白名單內的偵測器名稱，例如 `filler`，
模型寫的敘述一律變成空字串）。

`benchmark` 會分開報告 `auto` 單獨的 precision／recall 與 `auto+review` 的
precision／recall，並把 auto 的 false positive（機器自己啟用、但不在人工答案卷裡的
項目）逐個列出 id，因為那些才是危險的。內建的範例 corpus 沒有候選項目，依設計會
exit 1；目前也還沒有經過人工評分的真實 case，所以還不能發表任何準確率數字。

## Profile 設定值

`profiles/default.example.yaml`（複製成 `profiles/<name>.yaml` 後可自行修改，
該檔已加入 `.gitignore`，不會被提交）：

| 欄位 | 用途 |
|---|---|
| `ffmpeg_path` | ffmpeg 安裝目錄或 `ffmpeg.exe` 路徑；`null` 表示走 PATH / `tools/ffmpeg/bin` |
| `loudness_target_i` / `loudness_target_tp` | 整體響度（LUFS）/ 真峰值（dBTP）目標 |
| `denoise.engine` | `auto`\|`noisereduce`\|`afftdn`\|`off` |
| `voice_chain.*` | highpass、de-esser、compressor 各項參數 |
| `whisper_model_size` | `small`\|`medium`\|`large-v3`（`transcribe`／`plan-fillers`／`plan-repeats`／`run` 的預設模型） |
| `filler_words` / `filler_pause_threshold_s` / `filler_min_probability` | 語助詞偵測門檻，見上面 `plan-fillers` 說明 |
| `repeats.min_similarity` / `repeats.window_s` / `repeats.min_chars` | 重複語句／重錄偵測門檻（預設 `0.6` / `120.0s` / `6字`），見上面 `plan-repeats` 說明 |
| `pauses.*` | 停頓收緊的閾值（`noise`、`min_duration`、`max_keep`、`target`、`guard`、`min_segment`、`head`、`tail`、`max_removed_fraction`）。`noise` 預設 `"0LU"`＝相對於該檔整合響度（-16 LUFS 的 clean 檔即 -16dB、-35 LUFS 的原始檔即 -35dB）；寫 `"-35dB"` 則是絕對 dBFS 門檻。`run` 是在 clean 過的 -16 LUFS 音檔上找停頓，固定 -35dB 在那上面找不到任何超過 `max_keep` 的停頓，所以改成相對值 |

## Edit-plan 合約

Schema id：`podcast-autopilot.edit-plan/v1`。結構：

```
{schema, created, source: {path, sha256, duration, sr, channels},
 profile: {name, sha256}, items: [{id, kind, start, end, reason, enabled}],
 render: {crossfade_ms, sample_rate, loudness_target_i, loudness_target_tp}}
```

目前支援的 `kind`：`keep` | `cut` | `fade` | `filler` | `repeat` | `clip`。
`keep`/`cut`/`fade` 這三種是「切分」型：彼此不能重疊、必須按 start 排序。`filler` 與 `repeat` 不一樣，它們是巢狀在
某個 `keep` 項目裡的提案標記（見上面 `plan-fillers` 與 `plan-repeats`），本來就該與該
`keep` 重疊，`audit.py` 對它們的規則是：同 kind 項目之間不能互相重疊、
且每個 `filler`/`repeat` 的範圍必須完全落在某個 `keep` 項目內；若計畫只有 `cut`
（`plan-pauses` 的輸出），則以 `cut` 的補集當作 keep 範圍（與 `apply.py`
的渲染方式一致，且不論 `cut` 是否啟用都算，避免切換 `enabled` 讓提案失效）。

`audit.py` 的 fail-closed 規則：來源檔案 sha256 必須與計畫記錄的一致、
`keep`/`cut`/`fade` 彼此不重疊、都在 `[0, duration]` 範圍內、未知的 kind
一律拒絕、`filler` 與 `repeat` 需完全落在某個 `keep` 內且同 kind 彼此不重疊。任何一項失敗，
整份計畫視為不可用（不會回傳部分結果）。

`apply.py` 只渲染 `enabled=true` 的 `keep` 項目；如果某個 `filler` 或 `repeat` 項目被
人工改成 `enabled: true`，渲染時會把它從所在的 `keep` 範圍裡挖掉，挖出的
兩段用 15ms 的短 crossfade 接起來（repeat 項目直接以精確逐字稿邊界挖除，不套用 filler 的前後 padding）。`enabled=false`（預設）
的 filler/repeat 提案完全不影響輸出。因為啟用的 filler 與 repeat 實際上就是一個 cut，
`audit.py` 計算 `max_removed_fraction` 與 `total_cut_duration` 時會把它們和
`cut` 項目一起算進去（`total_keep_duration` 相對扣除），不會出現「通過
audit 卻切掉超過上限」的情況。

輸出：`out/<檔名>/<檔名>.edited.wav`，以及同目錄下的 `receipt.json`
（來源/計畫/輸出三者的 sha256、ffmpeg 版本、渲染後量測到的響度）。

## 響度目標

-16 LUFS 整合響度 / -1.5 dBTP 真峰值，對應 `render` 設定裡的
`loudness_target_i` / `loudness_target_tp`，也就是 `loudness.preset: podcast` 的那一組數字。
要換投遞平台或自訂目標，見下一節。

## 響度預設與雙聲道單音補償

profile 新增 `loudness:` 區塊。`preset` 說出這集要送去哪裡，並把兩個數字一起填好：

| `loudness.preset` | 整合響度 i | 真峰值 tp | 說明 |
|---|---|---|---|
| `podcast` | -16 LUFS | -1.5 dBTP | **預設值**：Apple／Spotify 都安全，真峰值多留 0.5 dB 餘裕 |
| `spotify` | -14 | -1 | Spotify／Amazon Music 正規化目標 |
| `apple` | -16 | -1 | Apple Podcasts 建議投遞目標 |
| `youtube` | -14 | -1 | YouTube 播放正規化目標 |
| `ebu` | -23 | -1 | EBU R128 廣播目標 |
| `custom` | -16 | -1.5 | 直接用 profile 裡寫的 `loudness_target_i` / `loudness_target_tp` |

profile 裡明確寫出的 `loudness_target_i` / `loudness_target_tp` 一律蓋過 preset（`custom`
就是為此存在），沒寫的才由 preset 補上，所以 `clean`、`assemble`、`plan.render` 與 QC 目標
看到的是同一組數字。

**EBU R128 s1 真峰值規則**：整合目標高於 -23 LUFS 時，真峰值上限最多 -1 dBTP；在 -24 LUFS
或更低時最多 -2 dBTP（中間那一段不受限，R128 自己的 -23 就在那裡）。規則只會收緊：它把
preset 的上限往下夾，而 profile 若寫了比規則更寬的上限，載入 profile 當下就會被拒絕，錯誤
訊息會指名這條規則以及它來自哪個區塊；更嚴格的明確值永遠勝出。

**雙聲道單音補償**（`loudness.dual_mono_compensation`，**預設 `false`，要自己打開**）：
`ebur128` 量 mono 檔時當成 dual-mono，讀數比同樣素材的 stereo 高約 3 LU。打開之後，**輸出
是 mono** 時整合目標下修 3 LU（-16 變 -19，Auphonic 的慣例），stereo 輸出永遠不補償。預設
關掉是因為各平台量的是你交出去的那個檔案，多數節目並不需要這個補償；打開它會讓 mono 的成品
聽起來比平台目標小聲 3 LU。`clean` 與 `assemble` 的 receipt 會記下 `loudness.preset`、
`target_i`、`target_i_effective` 與 `dual_mono_compensated`。

`GET /api/loudness/presets` 回傳整張表（`name`、`i`、`tp`、`note`）以及
`dual_mono_compensation_lu`；Deliverables 頁面則從該集的 receipt 顯示這次實際用到的 preset。

`voice_chain.loudness_target_i` / `_tp` 若有設定，就是每個 **part** 的那一組數字：`clean`、
`plan.render`、QC 分頁與響度圖都讀它，而 `assemble` 仍然用上面那組整集目標。沒有特別理由就
讓兩邊相等。

## 轉錄 CPU 速度（實測）

機器：本專案開發機（Windows，CPU only，faster-whisper `small`、
`compute_type=int8`）。測試素材：`EP3-1.wav` 前 5 分鐘（300 秒，
44.1kHz mono 32-bit float wav）。

結果：135.7 秒轉錄完 300 秒音檔，約 **2.2x 即時速度**（即時長度的
45% 耗時）。換算下來，一集 60 分鐘的 podcast 大約需要 27 分鐘 CPU 時間。

驗收：完整轉錄 `EP3-1.wav`（1225 秒／約 20.4 分鐘）耗時 691.4 秒，
約 1.77x 即時速度，產出 922 個 segment，`opencc_chars_changed=12`
（s2twp 後製把 12 個字從簡體/異體轉回正體）。已知限制：922 個
segment 中有 15 個（1.6%，集中在音檔開頭 10 秒內與一段 25–57
秒的區間）出現 Whisper 常見的低信心幻覺（重複字元或尾綴一個
全形「１」），這是 `small` 模型在真實錄音上的已知行為，不是程式
邏輯錯誤；其餘 907 個 segment 文字通順、時間軸正確。

完整 `run`（兩集 part、`probe -> clean -> plan-pauses -> transcribe ->
plan-fillers -> plan-repeats -> autopilot -> audit -> apply -> assemble`）的實測時間見
`docs/RUNS.md`。

## 已知限制

- **CPU-only 時間**：轉錄是整條 pipeline最貴的一步，`small` 模型約
  1.8–2.2x 即時速度；`medium` 模型準確度較高但更慢，本專案未在這台機器
  上做過 `medium` 的完整計時。denoise／voice chain／pause 偵測都是
  ffmpeg 單趟濾鏡，遠比轉錄快。沒有 GPU 加速路徑。
- **Whisper 幻覺**：如上，`small` 模型在真實錄音上偶爾會在低信心片段
  重複字元或吐出雜訊字元，需要人工看過 `transcript.md`／`.srt`。
- **語助詞、重複語句與停頓提案都需要人工複核**：`plan-pauses` 的停頓收緊、
  `plan-fillers` 的語助詞提案以及 `plan-repeats` 的重錄提案都只是「提案」（後兩者預設
  `enabled: false`），`run` 之後務必看過 `RUN_REPORT.md` 裡列出的
  停用提案清單，或在 Dashboard Review 畫面裡逐一勾選，不要盲目全部啟用。
- **重複語句刻意強調誤判風險**：Podcaster 若為了語氣加重而故意重複同一句話，若該句字數大於
  `repeat_min_chars` 且時間距離在 `repeat_window_s` 之內，演算法仍會將前句標記為重錄提案；
  這屬於字元 n-gram 相似度演算法的預期特性而非 bug，務必由人工在審查時複核確認。
- **多字語助詞抓取不保證**：「那個」「然後」這類多字語助詞能否被抓成
  一個 word，取決於 faster-whisper 的中文分詞，不是每次都切在同一個
  邊界上。
- **BGM／intro／outro 混音沒有自動響度匹配**：`assemble` 的
  sidechain ducking 用固定的 threshold/ratio/attack/release（見
  `examples/episode.example.yaml` 的 `bgm.duck`），不同素材可能需要
  手動調整這幾個參數才會聽起來自然。

## 測試

```powershell
.venv\Scripts\python.exe -m pytest -q
```

如果執行環境看不到 `.venv`（例如 sandbox 內的 reviewer），改用系統的
Python 3.12 直接裝依賴再跑：

```powershell
py -3.12 -m pip install -r requirements.txt -e .
py -3.12 -m pytest -q
```

（`faster-whisper` 的 smoke test 會透過 CLI 的 `transcribe` 指令跑
`small` 模型，第一次執行會從 Hugging Face 下載到 `tools/models/`，
需要網路；已快取則離線可跑。下載時會設定 `HF_HUB_DISABLE_SYMLINKS=1`：
Windows 沒開開發人員模式就不能建 symlink，huggingface_hub 會在下載
途中噴 `WinError 1314`，改用純檔案複製就沒這個問題。）

涵蓋 audit 的拒絕案例（重疊、超出範圍、hash 不符、未知 kind、filler 未落在
keep 內、filler 互相重疊）、filler 偵測的單元測試（人造 word 清單）、
一個轉錄 30 秒合成音檔（無語音，純音+白噪音）的 smoke test，以及完整
selftest 流程。

---

## English (short)

CPU-only podcast post-production CLI for Windows. `probe` (ffprobe +
loudnorm measure) -> `plan` (edit-plan JSON, schema
`podcast-autopilot.edit-plan/v1`) -> `audit` (fail-closed: hash match, no
overlaps, in-range, known kinds only) -> `apply` (ffmpeg renders `keep`
segments with a short acrossfade at each join) -> `receipt` (sha256 of
source/plan/output + ffmpeg version + post-render loudness).

`transcribe <audio> [--model small|medium|large-v3]` runs faster-whisper
(CTranslate2, CPU, `compute_type=int8`, model cached under `tools/models/`,
gitignored, downloaded with `HF_HUB_DISABLE_SYMLINKS=1` because symlinks
need Developer Mode on Windows and otherwise fail with WinError 1314) with `language="zh"`, `word_timestamps=True`, `vad_filter=True`.
Output leans Simplified even with `language="zh"`, so every segment/word is
re-run through `opencc s2twp`; the number of characters that pass changed is
logged as `opencc_chars_changed`. Writes `out/<stem>/transcript.{json,srt,md}`
(the `.md` has one `[mm:ss]`-prefixed paragraph per segment).

`plan-fillers <audio> [--model small|medium|large-v3]` reuses `transcript.json` if
present, flags filler words (`filler_words` in config, default 嗯/呃/啊/那個/
就是說/然後) that are isolated by a pause > `filler_pause_threshold_s` (0.2s)
on both sides with `probability > filler_min_probability` (0.5), and writes
them into `out/<stem>/plan.json` as `kind: "filler"`, `enabled: false`
(idempotent: re-running replaces stale disabled proposals instead of
appending duplicates; matching and human-enabled items are kept; first/last
words are never proposed since one-sided pauses cannot be confirmed)
proposals — no effect on the render until a human flips `enabled` to `true`.
`audit.py` requires every `filler` item to sit fully inside a `keep` item (or,
for a cut-only pause plan, inside the complement of the `cut` items) and
not overlap other `filler` items (a different rule than the `keep`/`cut`/`fade`
no-overlap partition check). `apply.py` carves an enabled `filler` item out of
its enclosing `keep` item at render time, joining the two remaining pieces
with a 15ms crossfade instead of the plan's configured one.

Setup: `python -m venv .venv && .venv\Scripts\pip install -r
requirements.txt && .venv\Scripts\pip install -e . && .venv\Scripts\python
-m podcast_autopilot selftest`. ffmpeg/ffprobe resolve in order:
`config.ffmpeg_path` > `PATH` > `tools/ffmpeg/bin` (gitignored); install
with `winget install Gyan.FFmpeg` or drop the binaries into
`tools/ffmpeg/bin` manually.

### One-command run

`python -m podcast_autopilot run <episode.yaml> [--profile default]
[--model small|medium|large-v3] [--skip STAGE ...] [--force] [--dry-run]` runs, per
part in the manifest, `probe -> clean -> plan-pauses -> transcribe ->
plan-fillers -> audit -> apply`, then `assemble`s all parts into one
episode. Or just run `.\run.ps1 examples\episode.example.yaml` (creates
`.venv` if missing, installs requirements, checks ffmpeg, then calls the
same command; `.\run.ps1 examples\episode.example.yaml -Profile spotify
-ExtraArgs --dry-run` forwards extra flags).

Each part caches every stage's outputs in
`out/<episode>/parts/<part>/stage_cache.json`, keyed on the source file's
sha256, the profile's sha256, and a per-stage version number (`probe` is
cached too, and `transcribe`'s key also includes the whisper model size, so
`--model medium` after a `--model small` run never reuses the old
transcript); a re-run skips a stage (`cached`) only if all three still
match and its output files still exist. `--force` ignores the cache and reruns everything.
Whenever `plan-pauses` re-runs, `plan-fillers` re-runs too (a rebuilt
pause plan no longer holds the earlier filler proposals).
`--dry-run` prints each stage's would-be status (`ran`/`cached`) without
doing anything (the preview goes to `RUN_REPORT.dry-run.md`, so the last
real run's `RUN_REPORT.md` is kept). `--skip STAGE` reuses an existing output file for that
stage (errors if it does not exist yet).

Output: `out/<episode>/RUN_REPORT.md` with per-stage timings, seconds
removed, loudness before/after cleaning, the transcript path, the list of
disabled (`enabled: false`) filler proposals to review, and a
copy-pasteable command to re-run after you hand-edit a part's `plan.json`
(it pins `--profile`, `--model`, `--out-dir`, the exact `--config` file used
and any `--skip`, so it reproduces the same configuration and output
directory; only `audit`/`apply`, and `assemble` if the rendered audio actually
changed, re-run — `clean`/`plan-pauses`/`transcribe`/`plan-fillers` stay
cached).

`examples/episode.example.yaml` points at two placeholder WAVs
(`example-part-1.wav` / `example-part-2.wav`) that are not committed (no
audio ships with this repo); `run.ps1` detects when you run that exact
bundled file and first calls `python -m podcast_autopilot make-example` to
generate synthetic tone+noise audio for them, so the one-command run works
right after a fresh clone with no real recording needed. Copy the YAML and
point `parts` at your own audio to use it for real.

### Dashboard (recommended)

**macOS:** `brew install ffmpeg`, then double-click `start-dashboard.command`
(or run `./dashboard.sh [--port N] [--no-browser] [--lan]`). To get a
Launchpad/Dock app, run `scripts/build-mac-app.sh` once; it creates
`~/Applications/Podcast Autopilot.app`. It binds to localhost by default;
pass `--lan` to listen on 0.0.0.0 like the Windows script.

For one-click startup on Windows, double-click [`start-dashboard.bat`](start-dashboard.bat).
It runs the complete setup flow below (virtual environment, Python dependencies,
FFmpeg check, frontend build, and sample assets), then opens the dashboard at
<http://localhost:8766>. Keep the command window open while using the dashboard;
close it or press `Ctrl+C` to stop the server. If port 8766 is already in use,
run `dashboard.ps1` manually with another port.

A web UI that replaces Streamlit as the recommended day-to-day way to use
the tool:

```powershell
.\dashboard.ps1
.\dashboard.ps1 -Port 9000 -NoBrowser
```

First run creates/updates `.venv`, installs Python dependencies, checks
ffmpeg/ffprobe, then (if `web/` exists and `web/dist` is stale) builds the
frontend with `npm ci && npm run build`, and finally serves the FastAPI
backend (all routes under `/api/*`) and the built SPA together with
uvicorn on one port (default 8765). Requires **Node 20+** (the `web/`
toolchain is Vite 6 + React 19 + TypeScript).

- Flow: episodes list -> new-episode wizard (register a file by path or
  upload it; registering by path never copies the source) -> start a run
  and watch per-stage SSE progress -> review screen (waveform, per-item
  pause/filler toggles with inline `422` audit errors if a save fails,
  snippet playback, save) -> Reapply (same caching as the CLI: only the
  parts you actually changed re-`audit`/`apply`, then `assemble` re-runs if
  the rendered audio changed) -> Deliverables screen to play the final MP3
  and browse/download clips.
- **Localization (i18n)**: Supports Traditional Chinese (`zh-TW`, default), Simplified Chinese
  (`zh-CN`), English (`en`), Japanese (`ja`), and Korean (`ko`). Locale resolution precedence:
  user selection stored in `localStorage["autopilot.locale"]` > browser preference (`navigator.languages`) > default `zh-TW`;
  missing keys fall back to English. All numbers, durations, and counts follow `Intl.NumberFormat` localization.
- **Onboarding Guide (Tour)**: Built-in 16-step route-aware interactive tour that auto-launches on first visit
  (`localStorage["autopilot.tour.status"]` is empty). Replay at any time via the `?` button on the top-right
  of the status bar; reset first-time state via `localStorage.removeItem("autopilot.tour.status")`.
  Supports `Escape` to dismiss and `Tab`/`Shift+Tab` focus cycling.
- **Translation Contribution Rules**: Catalogs live under `web/src/i18n/messages/`, keyed by `en.ts` as the single
  source of truth (`MessageKey`). Additions must update all 5 locale catalogs, use `{{param}}` interpolation,
  and pass `npm test` (`i18n-rendering.test.ts` validates zero missing keys and zero unlocalized strings).
- Detailed 16-step guide and architecture reference: [`docs/DASHBOARD.md`](docs/DASHBOARD.md).
- **LAN-reachable, no authentication**: uvicorn binds `0.0.0.0`, so other
  devices on the same network can reach it at the LAN IP printed at
  startup. Do not expose this port to the internet or run it on an
  untrusted network.
- `-Port <n>` picks a different port (e.g. if 8765 is already taken by
  something else). `-NoBrowser` skips auto-opening a browser tab.
- **Cancelling a run**: the UI's Cancel button calls
  `POST /api/jobs/{id}/cancel`, which is checked between pipeline stages
  only (it does not interrupt an in-flight ffmpeg/whisper call); stage
  outputs already cached are kept, so a subsequent Run resumes from cache.
- Screenshots in `web/screenshots/` (episodes list, new-episode wizard,
  live run progress, review screen, clips table, deliverables screen, each
  at desktop and mobile widths).
- The old single-page Streamlit app is still there but is a functional
  subset of the dashboard, no longer the recommended way to use the tool:
  `.venv\Scripts\python -m streamlit run app.py`.

### Profile keys

Copy `profiles/default.example.yaml` to `profiles/<name>.yaml` (gitignored,
so edits are never committed):

| Key | Purpose |
|---|---|
| `ffmpeg_path` | ffmpeg install dir or `ffmpeg.exe` path; `null` = PATH / `tools/ffmpeg/bin` |
| `loudness_target_i` / `loudness_target_tp` | integrated loudness (LUFS) / true peak (dBTP) target |
| `denoise.engine` | `auto`\|`noisereduce`\|`afftdn`\|`off` |
| `voice_chain.*` | highpass, de-esser, compressor parameters |
| `whisper_model_size` | `small`\|`medium`\|`large-v3`, default model for `transcribe`/`plan-fillers`/`run` |
| `filler_words` / `filler_pause_threshold_s` / `filler_min_probability` | filler-word detection thresholds |
| `pauses.*` | pause-tightening thresholds (`noise`, `min_duration`, `max_keep`, `target`, `guard`, `min_segment`, `head`, `tail`, `max_removed_fraction`). `noise` defaults to `"0LU"` = relative to the file's integrated loudness (-16dB on a -16 LUFS cleaned part, -35dB on a -35 LUFS raw take); `"-35dB"` is an absolute dBFS threshold. `run` detects pauses on the cleaned -16 LUFS audio, where a fixed -35dB never finds a pause longer than `max_keep` |

### Reviewing plan.json

Every stage that proposes an edit (`plan-pauses`, `plan-fillers`) writes to
`out/<episode>/parts/<part>/plan.json` rather than rendering directly.
Pause cuts default to `enabled: true`; filler-word proposals default to
`enabled: false` since they are lower-confidence. Before trusting the
final MP3, open `RUN_REPORT.md`'s disabled-proposal table (or the
Streamlit checkboxes) and flip `enabled` only on the filler cuts you agree
with, then re-run the printed re-apply command — caching means this only
re-renders `audit`/`apply`/`assemble` for the part(s) you touched.

### Known limitations

- **CPU-only timing**: transcription is the most expensive stage —
  `small` runs at roughly 1.8-2.2x real time; `medium` is more accurate
  but slower, and `large-v3` is the most accurate and slowest of the
  three -- reach for it when `medium` still mis-transcribes too much.
  Denoise, the
  voice chain, and pause detection are single-pass ffmpeg filters, far
  cheaper than transcription. There is no GPU path.
- **Whisper hallucination**: the `small` model occasionally repeats
  characters or emits stray characters on low-confidence segments in real
  recordings; always spot-check `transcript.md`/`.srt`.
- **Pause and filler proposals need human review**: `plan-pauses` cuts and
  `plan-fillers` proposals (the latter `enabled: false` by default) are
  proposals, not final decisions — always check `RUN_REPORT.md`'s disabled
  list or the Streamlit checkboxes before treating a `run` as final.
- **Multi-character filler words are not guaranteed to be caught as one
  word**: whether "那個"/"然後" tokenize as a single word depends on
  faster-whisper's Chinese word segmentation.
- **BGM/intro/outro mixing has no automatic loudness matching**:
  `assemble`'s sidechain ducking uses fixed threshold/ratio/attack/release
  values (see `examples/episode.example.yaml`'s `bgm.duck`); different
  source material may need those tuned by hand to sound natural.

See `docs/RUNS.md` for a real end-to-end `run` timing/quality record.

Architectural reference: Hao0321/video-autopilot-kit (see `NOTICE`).
License: MIT.
