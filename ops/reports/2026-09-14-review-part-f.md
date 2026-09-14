# Part F 對抗式審查（2026-09-14）

- Repo `podcast-autopilot`，HEAD `4ae7d2d`，working tree 未 commit。
- 合約 `docs/PART-F-SPEC.md`；受審報告 `ops/reports/2026-09-13-part-f.md`。
- 審查者未參與產出；全程唯讀（未改 repo 檔、未 git stash/checkout/commit、未對 `out/ep5-ep09` 執行任何寫入指令）。
- 變更量：`git diff HEAD --stat` = 10 檔 +1027/-43，加上未追蹤的 `tests/test_part_f.py`（572 行，23 測試）、
  `docs/PART-F-SPEC.md`、`ops/reports/2026-09-13-part-f.md`。
- 抽驗測試：`pytest -q tests/test_run.py tests/test_plan.py tests/test_cli.py tests/test_editor.py tests/test_part_f.py`
  → **160 passed in 151.56s**（全綠）。

**結論：fix_first。** F1 有一個會讓整個 run 硬失敗的合併缺陷，F2 的 `cache rekey` 有一個可重現的
「該重跑卻標成 cached」洞，F1 宣稱保留的 per-item override 在它自己觸發的下游 stage 被無聲清掉。
三者都有重現腳本。其餘為中／低。

---

## 高（必修）

### H1 `merge_replan` 不把保留下來的 `keep` 項目當衝突 → 合併結果必然 audit 失敗，整個 run 卡死

- 檔案：`src/podcast_autopilot/plan.py:588-605`（`_conflicting_item`）、`:648-676`（`merge_replan` 主迴圈）
- `_conflicting_item` 只認 `cut`／`fade`／enabled `protect`／enabled `mute`。但 `audit.py:274-287` 的
  partition 檢查涵蓋 `PARTITION_KINDS = keep/cut/fade`：**新 pause cut 疊到保留下來的 `keep` 項目一樣是 audit error**。
- 這不是理論。只要人在「identity keep」的 plan 上畫過一刀，`plan.absorb_for_cut` → `_carve_one`
  （`plan.py:400-409`）就會把 `keep-0001` 切成 `keep-0001-a` / `keep-0001-b`。這兩個 id 都不符合
  `is_pause_planner_item`（只認 `keep-0001` + reason `no cuts found`），所以被當成人工決定原樣保留，
  之後任何一次 plan-pauses 重跑都會產出重疊的 plan。
- 後果：`run.py:605-610` 的 audit 擋下來 → `RunError` → **整個 episode 跑不動**，直到人手改 plan.json。
  資料沒丟（plan.json 位元組不變，這點是對的），但可用性直接歸零，而且錯誤訊息（`items keep-0001-b and
  cut-0001 overlap`）不會告訴使用者該怎麼辦。
- 修法：`_conflicting_item` 把 `keep` 也列為衝突種類（保守、會多丟 pause cut），或更好——對每個被接受的
  fresh pause cut 用既有的 `plan.carve_for_cut(retained, pause.start, pause.end)` 把保留的 keep 切開，
  讓 partition 保持不重疊。
- 重現（1 行）：
  ```
  .\.venv\Scripts\python.exe -c "import sys;sys.path.insert(0,'src');from podcast_autopilot import plan as P;from podcast_autopilot.plan import PlanItem as I,EditPlan,SourceInfo,ProfileInfo;p=EditPlan(schema=P.SCHEMA_ID,created='c',source=SourceInfo(path='x',sha256='a'*64,duration=9,sr=16000,channels=1),profile=ProfileInfo(name='d'),items=[I(id='keep-0001-a',kind='keep',start=0,end=1),I(id='manual-0001',kind='cut',start=1,end=2,reason='manual'),I(id='keep-0001-b',kind='keep',start=2,end=9)]);f=p.model_copy(update={'items':[I(id='cut-0001',kind='cut',start=5,end=7,reason='pause 2.00s -> 0.60s')]});print([ (i.id,i.start,i.end) for i in P.merge_replan(p,f).plan.items])"
  ```
  輸出含 `keep-0001-b (2,9)` 與 `cut-0001 (5,7)` 重疊；`dropped_pauses == []`。
  對真實檔跑 `audit_plan` 得 `['items keep-0001-b and cut-0001 overlap: [2.0, 9.0) vs [5.0, 7.0)']`。

### H2 `cache rekey` 會把「設定確實改過、應該重跑」的 stage 標成 cached（且 README 主動叫使用者這樣做）

- 檔案：`src/podcast_autopilot/run.py:1760-1775`（`_rekey_one`）、`README.md`「快取」段
- `_rekey_one` 只檢查三件事：來源 key 相符、stage version 相符、輸出檔存在。舊紀錄的 `profile_sha256`
  是「整檔 sha」，**不帶任何關於當時設定值的資訊**，所以 rekey 無法區分「設定沒變（該 rekey）」與
  「設定真的改了（該重跑）」。它一律蓋上今天算出來的指紋。
- 後果：使用者改了 `pauses.target`（plan-pauses 真的會讀的設定），照 README 跑一次
  `cache rekey` 以避免 20 分鐘重跑 → plan-pauses 從 `planned` 變 `cached`，**新的 pause 設定永遠不會生效**，
  而且沒有任何警告。這正是「rekey 把其實需要重跑的條目標成 cached」的案例。
- 修法：rekey 時要求舊紀錄的 `profile_sha256` 等於**目前 profile 檔的整檔 sha**（`_profile_sha256(config_path)`），
  不等於就回報 `settings-changed` 並拒絕該 stage；或至少加 `--force` 才允許、並在 README 明寫
  「改過設定之後不要 rekey」。
- 重現（已實跑，見下方輸出）：
  ```
  run_episode(ep, AppConfig(pauses=PauseConfig(target=0.6)))          # 建立 cache
  dry_run(AppConfig(pauses=PauseConfig(target=1.5)))  -> plan-pauses: planned   # 正確
  rekey_stage_caches(ep, AppConfig(pauses=PauseConfig(target=1.5)))   -> {'plan-pauses': 'rekeyed'}
  dry_run(AppConfig(pauses=PauseConfig(target=1.5)))  -> plan-pauses: cached    # 錯誤
  ```

### H3 F1 宣稱保留的 per-item `mode`/`gain`/`splice`，在它自己觸發的 plan-fillers／plan-repeats 重跑被清掉

- 檔案：`src/podcast_autopilot/transcribe.py:500-508`、`src/podcast_autopilot/redundancy.py:170-180`
- `merge_replan` 保留 filler/repeat 的 `mode` 沒錯，但 `run.py:626` 在 plan-pauses 跑完後無條件設
  `pauses_reran = True`，於是 plan-fillers／plan-repeats **一定**會跟著重跑；它們對每個 matched 項目
  重建 `PlanItem(id, kind, start, end, reason, enabled, confidence)`，**沒有帶 `mode`／`gain_db`／
  `fade_*`／`splice`／`provenance`**。
- 後果：人設成 `mute`（保留時長、換成 room tone）的 filler 會靜悄悄變回 `cut`（真的刪掉那段音訊），
  輸出長度與所有下游時間點跟著位移；per-item splice/gain override 一併消失。F1 合約明寫要保留這些，
  實際上在 F1 的主路徑上守不住。
- 修法：兩個 merge 函式改用 `match.model_copy(update={"start":…, "end":…, "reason":…, "confidence":…})`，
  不要重新建構 `PlanItem`。
- 重現（1 行）：
  ```
  .\.venv\Scripts\python.exe -c "import sys;sys.path.insert(0,'src');from podcast_autopilot.plan import PlanItem,SpliceOverride;from podcast_autopilot.transcribe import merge_filler_items;i=merge_filler_items([PlanItem(id='filler-0001',kind='filler',start=5,end=5.4,reason='f',mode='mute',gain_db=-6.0,splice=SpliceOverride(gap_ms=150.0))],[{'start':5.0,'end':5.4,'word':'um','probability':0.9}])[0];print(i.mode,i.gain_db,i.splice)"
  ```
  輸出 `cut None None`（期望 `mute -6.0 gap_ms=150`）。

---

## 中

### M1 `autopilot` 的 fingerprint 漏掉它真的會讀的 `splice` 與 `filler_carve_padding_*`

- 檔案：`src/podcast_autopilot/run.py:279-291`（`stage_config("autopilot")`）
- `autopilot._guard_joins`（`autopilot.py:609-663`）呼叫 `splice_mod.splice_config(config)` 與
  `analyze_joins(..., config)`：`splice.silence_db`／`enabled`／`gap_*`／`breath` 直接決定哪些候選被
  join guard 降級成 `review`。`autopilot.py:497-498` 又讀 `config.filler_carve_padding_*`。兩者都不在指紋裡。
- 後果：改 `splice.silence_db` 之後 `audit`／`apply` 會重跑，`autopilot` 卻維持 cached，
  auto/review 分層停留在舊設定算出來的結果。
- 修法：`stage_config("autopilot")` 加上 `"splice": _block(config.splice)` 與兩個 carve padding。
- 重現：`config_fingerprint('autopilot', AppConfig(splice=SpliceConfig(silence_db='-40dB'))) ==
  config_fingerprint('autopilot', AppConfig())` → `True`（實跑：`moved=['audit','apply']`，沒有 autopilot）。

### M2 `apply` 的 fingerprint 漏掉 `ffmpeg_path`，但 apply 會 shell out 到 ffmpeg

- 檔案：`src/podcast_autopilot/run.py:292-298`；`src/podcast_autopilot/apply.py:605-607`（`run_ffmpeg(args, config)`）
- 把 profile 指向另一個 ffmpeg build 會讓 `clean` 與 `assemble` 重跑（兩者都含 `ffmpeg_path`），
  `apply` 卻沿用舊 binary 產的 `*.edited.wav`。
- 修法：`stage_config` 的 `("audit","apply")` 分支加 `"ffmpeg_path": config.ffmpeg_path`。
- 重現：`[s for s in ALL_STAGES if config_fingerprint(s,AppConfig(ffmpeg_path='C:/x/ffmpeg.exe'))!=config_fingerprint(s,AppConfig())]`
  → `['clean','assemble']`。

### M3 `migrate_plan` 不搬 AI 建議／editorial 封存 → 遷移後審查紀錄整批孤兒化（EP5 已實際發生）

- 檔案：`src/podcast_autopilot/plan.py:766-784`、`src/podcast_autopilot/run.py:377-422`
- `autopilot.suggestion_archive_path`（`autopilot.py:170-172`）與 `ai_editorial`（`ai_editorial.py:677-683`）
  都用 `input_fingerprint(part_dir, profile, source_sha256)` 命名；`run.py:802`、`run.py:822`、
  `server/editor.py:580`、`server/routes.py:620` 全部以 `plan.source.sha256` 去查。遷移換掉 source sha
  之後，這些檔案一個都對不上。
- 現場證據（唯讀讀 `out/ep5-ep09/parts/EP5`）：
  - 目前 plan source = `badb0284385d`，期望的封存檔 `05c40b6eb022….json` **不存在**；
  - `ai-suggestions/` 只有 `b2f542114c4b…`（40 筆建議）與 `9266e89639ea…`（7 筆），都是舊 sha 的；
  - 於是 `run` 的 autopilot stage 目前是以 `archive_digest="missing"` 快取的。
  38 個 `ai-*` 項目本身有回來（plan.json 確認 38 ai / 3 manual / 10 cut / 10 repeat / 3 filler、
  每項帶 `provenance: migrated_from:0f3af588ad6a`、splits=1），但**共識／reviewer 票數／severity 的來源
  檔已經接不上**，報告只寫「38 個 AI 候選回來」是不完整的。
- 修法：`_migrate_plan_to_clean` 與 CLI/endpoint 的 migrate 一併把
  `ai-suggestions/<old fp>.json`、`editorial/<old fp>.json` 複製（或 hardlink）到新 fingerprint 名稱。

### M4 migrate 沒有 `revision` 防護，且繞過 `save_plan` 的 protect 保險

- 檔案：`src/podcast_autopilot/server/editor.py:508-547`（`MigrateRequest` 明示不要 revision guard）、
  `src/podcast_autopilot/cli.py:1090-1122`
- 兩條路徑都直接 `save_plan_with_history(plan_path, <目前 revision>, migrated)`。
  `save_plan_with_history`（`plan.py:224-258`）**沒有** `save_plan`（`plan.py:213-221`）的
  「Refusing to discard protected regions」檢查。
- 後果 (a)：`POST /migrate {"from_revision": R_old}` 會用舊版覆蓋使用者剛存好的 plan（舊版已歸檔可救，
  但沒有任何警示，也沒有 If-Match）。(b)：若目前 plan 有 enabled `protect` 而被還原的舊版沒有，
  protect 區段會靜悄悄消失。
- 修法：`MigrateRequest` 加選用 `revision`（有帶就比對，不符 409）；`save_plan_with_history`
  比照 `save_plan` 做 protect 子集檢查。
- 重現：對任一 part 先 PUT 一個新 plan，再 `POST .../editor/migrate {"from_revision": "<更舊的 revision>"}`
  → 200，`plan.json` 變回舊內容。

---

## 低

| # | 位置 | 問題 | 修法 |
|---|---|---|---|
| L1 | `plan.py:678-684` | merge 的 `render` 取自 previous，所以改 `loudness.preset` 雖然讓 plan-pauses 重跑，新的 `render.loudness_target_i` 永遠寫不進 plan（目前該欄位只有 `pauses.py:172` 寫、無人讀，故僅為隱患） | 明示以 fresh 的 render 覆蓋、或在註解寫清楚它是 write-only |
| L2 | `plan.py:531`（`_PAUSE_ITEM_ID`）＋`plan.py:616-621`（`_free_item_id`） | id 撞名時 fresh pause cut 被改名為 `cut-0001-r2`，而該 pattern 不符 `is_pause_item` → 之後每次 replan 都被當人工項目永久保留、逐次累積 | rename 後改用 `-b<n>` 形式，或在 MergeResult 額外記錄 pause id 集合 |
| L3 | `run.py:243-262` | 沒有任何 stage 的指紋含 `profile_name`，但 `pauses.py:152` 會把它寫進 `plan.profile.name` | plan-pauses 的 stage_config 加 `profile_name` |
| L4 | `cli.py:1029-1049`（`_archived_plan_path`） | `--from ""`／`--from ".json"` 會 `startswith("")` 命中全部；只有一個封存檔時就靜默選中它 | 要求至少 8 個 hex 字元 |
| L5 | `cli.py:1112-1113`、`editor.py:538` | source sha 已相同時 migrate 仍會對每一項蓋 `provenance` 並改寫 plan.json → 白白讓 audit/apply/assemble 失效（EP5 規模約 7.6 分鐘） | sha 相同就回 no-op |
| L6 | `editor.py:409-410` | 遷移後，舊 source sha 的 editor-history 版本在 Versions 分頁標成 incompatible、UI 無法還原（只能用 CLI `plan migrate --from`） | 在 UI 提供「遷移此版本」入口（web/** 本次未動，屬已知遺留） |
| L7 | `plan.py:763`（1 ms 容差） | duration 相等不等於時間軸對齊：若某次 voice chain 改動在頭尾各補／去同量 padding，長度相同但所有時間點整體位移，migrate 仍會通過 | 加一個廉價對齊檢查（前後各 10 s 的每秒 RMS 包絡相關性），或至少在 RUN_REPORT 標記 channels/sr 有變 |

---

## 已檢查、未發現問題的區域（附檢查方法）

- **F1 保留清單完整性**：逐條比對 `merge_replan` 的 `retained = [非 is_pause_planner_item]`。
  manual/ai cut、enabled 與 disabled 的 filler/repeat、protect、fade、splits 全部落在 retained，
  `render` 由 previous 帶（L1）。`declined` 不在 plan.json，存於 `autopilot.json`，
  由 `run.py:824` 的 `record_declined` 重新讀入 → 不受 merge 影響（EP5 現況 declined=0，已驗）。
- **「audit 失敗時 plan.json 位元組不變」**：`run.py:605-611` 先 `audit_plan` 才
  `save_plan_with_history`；`test_a_replan_that_fails_the_audit_leaves_the_saved_plan_untouched`
  以 monkeypatch 讓 merge 產出越界項目並斷言位元組相同。程式碼與測試一致。
- **歸檔在寫入之前、且用同一個命名**：`plan.save_plan_with_history` 先寫
  `editor-history/<previous revision>.json`（內容為現檔 bytes），再 `os.replace` 換檔；
  與 editor PUT 走同一個函式，所以 Versions 分頁看得到（`editor.py:380-395` 列 `editor-history/*.json`）。
- **cross-source 先走 F3**：`run.py:544-546` 的 `_migrate_plan_to_clean` 排在 plan-pauses 之前；
  merge 自身對 sha 不符直接 `MergeError`（`plan.py:641-646`）→ `RunError`，不會跨音檔猜測。
- **identity keep 的處理**：`build_pause_plan`（`pauses.py:144-149`）只會產 `cut-NNNN` 或單一
  `keep-0001 / "no cuts found"`；兩者都被 `is_pause_planner_item` 認出並重取。
  merge 後全空時回退成 fresh 的 identity keep（`plan.py:668-672`）。實測 identity-keep ↔ 有 pause
  兩個方向都正確（唯一破口是 H1 的被切開的 keep）。
- **`_conflicting_split`**：`pause.start <= at < pause.end`，與 `audit.split_errors` 的
  「split 不得落在被移除音訊內」一致；邊界 `at == pause.end` 允許，正確。
- **endpoint 狀態碼**：`@exclusive_edit` 在 `POST /migrate` 上（`editor.py:509-510`）；
  忙碌 409、`from_revision` 非 64 hex → 422、找不到封存 → `_history_document` 404、
  封存整合性失敗／長度不符 → 422。測試 `test_migrate_endpoint_*` 三項覆蓋，實跑通過。
- **`--from` 前綴歧義**：`cli.py:1044-1048` 明確在 `len(matches) > 1` 時報錯並列出候選（除 L4 的空前綴）。
- **stage_cache 欄位相容**：新指紋仍寫在既有的 `profile_sha256` key（`run.py:340-346`），
  舊檔照樣載入、只是 miss 一次。
- **`server/jobs.py:_record_export_cache`**：改用 `_apply_cache_key` + `config_fingerprint("apply", job.config)`，
  與 `run_part` 的 apply 分支（`run.py:880`）同一組函式；`job.config` 就是 render 當下用的 config
  （`jobs.py:821` 傳給 `render_part_export`），兩邊一致。
- **F4 歸因「EP5 digest 改變來自 782a80c」**：報告沒附證據，但證據存在且成立——
  `git merge-base --is-ancestor 782a80c HEAD` = YES，該 commit 只動 `voice_chain.py`；
  `editor-history/` 中 source `0f3af588` 的六個版本全部 `channels=1`，
  `badb0284` 的三個版本全部 `channels=2`，duration 兩邊都是 `3980.146961`。
  單聲道→雙聲道解釋了 sha 改變而長度不變，與「不決定性」無關。**歸因採信。**

---

## 測試有效性抽查

1. `test_each_stage_is_invalidated_only_by_the_settings_it_reads`（`tests/test_part_f.py:294-306`）—— **弱**。
   它只驗「改一個設定時，只有這個 stage 的指紋動」，也就是「不要誤失效」這個方向；
   完全沒有驗「stage 讀到的設定都在指紋裡」。把 `plan-pauses` 的 `stage_config` 裡的
   `loudness` 整塊刪掉，這個測試仍會過（它只改 `PauseConfig(target=1.5)`）。
   另外 `probe`／`audit`／`apply`／`assemble` 四個 stage 完全沒有對應的 changed 條目。
   M1、M2 就是被它放過的。

2. `test_cache_rekey_carries_a_legacy_cache_onto_the_new_fingerprints`（`:341-368`）—— **弱（就安全性而言）**。
   它把 `profile_sha256` 手動改成 `"f"*64` 之後、用**產生這份 cache 的同一個 config** 做 rekey，
   所以只驗了快樂路徑。危險路徑（設定真的改過 → rekey → 誤標 cached，即 H2）一個測試都沒有。
   建議補一個斷言：改 `pauses.target` 後 rekey，plan-pauses 必須**不是** `rekeyed`。

3. `test_a_replan_that_fails_the_audit_leaves_the_saved_plan_untouched`（`:261-282`）—— **有效**。
   走真實的 `run_part` plan-pauses 分支，monkeypatch 只用來注入一個越界項目，
   斷言 `RunError` 且 `plan_path.read_bytes() == before`。把 `run.py:605-610` 的 audit gate 拿掉
   就會失敗，是真的在測那個 gate。

（附帶）`test_clean_audio_renders_the_same_bytes_twice[afftdn|noisereduce]`（`:555-572`）—— **有效但窄**。
確實是兩次獨立的 `clean_audio` 呼叫、輸出到不同 `out_dir`、比較兩個檔各自的 sha，不是同一輸出讀兩次。
但輸入是 3 秒合成音、只跑一個 ffmpeg build，無法涵蓋「換 ffmpeg 版本」這個真正會讓 F3 從安全網
變成日常步驟的維度。

---

## 必修清單（commit 前）

1. **H1** `plan.py:588-605`：`_conflicting_item` 納入 `keep`，或改用 `carve_for_cut` 切開保留的 keep。
   補測試：previous 含 `keep-0001-a`/`keep-0001-b` 的合併結果必須 `audit_plan(...).ok`。
2. **H2** `run.py:1760-1775`：rekey 必須能證明設定沒變（比對舊紀錄的整檔 sha 與目前 profile 檔 sha），
   否則回報 `settings-changed` 並跳過。README 同步加警語。
   補測試：改 `pauses.target` 後 rekey，plan-pauses 不得變成 `cached`。
3. **H3** `transcribe.py:500-508`、`redundancy.py:170-180`：改成 `match.model_copy(update=…)`，
   保留 `mode`/`gain_db`/`fade_*`/`splice`/`provenance`。
   補測試：mute 的 filler 走完一次 plan-pauses 重跑後仍是 mute。
4. **M1/M2** `run.py:279-298`：autopilot 指紋加 `splice` 與 `filler_carve_padding_*`；apply 指紋加 `ffmpeg_path`。
5. **M3** migrate 三條路徑（run／CLI／endpoint）一併搬 `ai-suggestions/` 與 `editorial/` 的 fingerprint 檔。
6. **M4** migrate 加選用 `revision` 防護；`save_plan_with_history` 補 protect 子集檢查。

L1–L7 可在後續 commit 處理，但 L2（`cut-NNNN-rN` 永久累積）與 L5（no-op migrate 浪費 7.6 分鐘）
建議順手一起修。
