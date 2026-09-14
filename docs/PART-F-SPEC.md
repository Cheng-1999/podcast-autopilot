# Part F 合約：重跑不得吃掉人工決定

- 日期：2026-09-13
- HEAD：`4ae7d2d`（branch `feat/dashboard`，tree clean）

以下為交辦原文照抄。

---

目標與動機：修一個剛在真實資料上發生的資料遺失缺陷。repo "C:\Users\a8878\OneDrive\桌面\podcast-autopilot"，branch feat/dashboard，HEAD 4ae7d2d，tree clean。事件：使用者本機 profiles/default.yaml 改了 `ai_suggest.timeout_s`，profile sha 改變 → `run` 重跑所有 stage（clean 449 s、transcribe 771 s），重跑的 clean 產出不同 sha 的 WAV，`plan-pauses`（run.py ~:382-386：build_pause_plan → carry_protections → save_plan）直接覆蓋 plan.json：人工儲存的 plan（38 個 editorial 候選 `ai-*`、3 個 `manual-*` cut、剛加的 split）全部消失，且沒有歸檔（只有編輯器的 PUT 會歸檔到 editor-history）。證據：out/ep5-ep09/parts/EP5/editor-history/c1f41e22*.json 是事前 plan（source sha 0f3af588…），現在 plan.json 是 pipeline 新產的 19 個 pause cut（source sha badb0284…）。

先把這份合約存成 docs/PART-F-SPEC.md（原文照抄，加上日期 2026-09-13 與 HEAD），然後實作：

## F1 plan-pauses 只重生 pause cuts，其餘人工決定一律保留
- run.py plan-pauses stage：若 plan.json 已存在，先把它歸檔到 `editor-history/<sha>.json`（與 server/editor 相同的 save_plan_with_history 路徑），再產生新 pause plan，然後 **merge**：新 plan = 新的 pause cuts（`cut-NNNN`、reason 以 "pause " 開頭）＋舊 plan 中所有非 pause 項目（manual-*/ai-* cut、filler/repeat（含 enabled 決定）、protect、每個項目的 gain/fade/splice/mode）＋舊 plan 的 splits 與 render 設定。衝突：新 pause cut 若與保留的 cut/mute/protect/split 重疊 → 丟棄該 pause cut（記錄在 stage_cache 的 record extra 與 RUN_REPORT 一行「pauses dropped for human items: n」）。保留的 filler/repeat 提案若落在新 keep span 之外 → 丟棄並列名（既有 merge_filler_items/merge_repeat_items 之後照常執行）。合併結果必須通過 audit_plan，否則 stage 失敗並保留舊 plan（不寫入）。
- 同樣的合併規則寫成 plan.py 的純函式 `merge_replan(previous: EditPlan, fresh_pauses: EditPlan) -> MergeResult`，供 run.py、CLI plan-pauses 指令與 F3 共用。

## F2 每個 stage 只對「與它相關的設定」取 fingerprint
- run.py 的 `profile_sha` 目前是整個 profile 檔的 sha。改成每 stage 的 `config_fingerprint(stage, config)`：probe: {}；clean: denoise + voice_chain + loudness（preset/targets/dual_mono）+ ffmpeg_path；plan-pauses: pauses + loudness；transcribe: whisper_model_size + whisper_language；plan-fillers: filler_*；plan-repeats: repeats；autopilot: autopilot + ai_suggest（不含 timeout_s）；audit/apply: splice + render 相關 + loudness；assemble: loudness + assemble 相關。用 json.dumps(sort_keys=True) 的 sha256。stage_cache 記錄的 `profile_sha` 改為這個值（欄位名可保留以相容）。既有 cache 條目（整檔 sha）與新算法必然不符 → 這一次會 miss；為了不讓使用者再被迫重跑 20 分鐘，提供 `python -m podcast_autopilot cache rekey <episode.yaml>`：在輸出檔都存在且來源 sha 相符時，把舊條目改寫成新 fingerprint 而不重跑（只做 rekey，不驗證內容）。docs 說明。
- 測試：改 ai_suggest.timeout_s 後 dry-run 全部 cached；改 pauses.target 後只有 plan-pauses 之後的 stage planned；rekey 後 dry-run cached。

## F3 來源指紋改變時的遷移，而不是丟棄
- `plan.migrate_plan(previous: EditPlan, new_source: SourceInfo, audio_path) -> EditPlan`：duration 相差 ≤ 1 ms 時，把所有項目與 splits 原樣帶到新 source（更新 source.sha256/path），每個項目記錄 `migrated_from: <old sha 前 12 碼>`（可放在 reason 後綴或新的可選欄位 provenance，擇一並在 plan_document 剝除 None），audit 通過才回傳；duration 不同 → raise `MigrationError` 說明差異。
- run.py：clean 重跑後若既有 plan 的 source sha ≠ 新 clean wav sha → 先 migrate（成功則歸檔舊 plan 並寫入遷移後的 plan，RUN_REPORT 記一行），失敗則 stage 失敗、保留舊 plan、報錯要求人工處理；不得再靜默重建。
- CLI `python -m podcast_autopilot plan migrate <episode.yaml> [--part] [--from <editor-history sha 或檔名>]`：把指定歷史版本遷移到目前 clean wav 並存為目前 plan（歸檔現在的）。endpoint `POST .../editor/migrate {from_revision}` 同義（@exclusive_edit，409 on busy）。
- 測試：同長度不同 sha → 項目與 splits 保留；長度不同 → 拒絕且 plan.json 位元組不變；endpoint 200/409/422。

## F4 clean 是否決定性
- 對合成音跑兩次 clean_audio（noisereduce 與 afftdn 兩條路徑），比較 sha；若 noisereduce 非決定性，找出原因（隨機種子？多執行緒？），能修就修（例如固定 seed、`n_jobs=1`），修不了就在 receipt 記 `deterministic: false` 並在 docs 說明「同一來源重跑 clean 需要 migrate」。報告寫明結論。

## 完成後：對 EP5 做真實復原（唯讀先驗證再寫）
1. `python -m podcast_autopilot cache rekey episodes/ep5-ep09.yaml`，然後 `run --dry-run` 應全 cached。
2. `python -m podcast_autopilot plan migrate episodes/ep5-ep09.yaml --part EP5 --from c1f41e22`（把事前 plan 遷移到現在的 clean wav；38 個 ai 候選、3 個 manual、既有決定回來）。
3. 用 TestClient 對 /api/episodes/ep5-ep09/parts/EP5/editor PUT 加回 split `{"id":"split-0001","at":1980.0,"title":"EP5 下半：券商、固定收益與投行","episode":10}`。
4. `run episodes/ep5-ep09.yaml`：預期只有 audit/apply/assemble 重跑；輸出 out/ep5-ep09/ep09/ep09.mp3 與 ep10/ep10.mp3，RUN_REPORT 的 Episodes 表列兩集；GET deliverables 的 episodes 有兩列（各自 duration）。把每步輸出（stage 狀態、耗時、兩集長度）寫進報告。

檔案所有權：src/podcast_autopilot/**、tests/**、docs/API.md、docs/RUNS.md（若有 cache 說明）、README.md 的「快取」段（定點 Edit 一段，繁中）、docs/PART-F-SPEC.md（新）。不動 web/**。不跑 git commit/stash/checkout。
驗收：`".\.venv\Scripts\python.exe" -m pytest -q -p no:cacheprovider 2>&1 | Select-Object -Last 3` 全綠、數量 ≥ 1053＋新測試；EP5 復原四步全部成功並有數字證據。
回報 ≤30 行：F1–F4 逐項勾/叉＋測試名、改動檔案:行號、測試數、EP5 復原結果（stage 狀態、兩集時長）、遺留。失敗也要交報告到 ops/reports/2026-09-13-part-f.md。

---

## 2026-09-14 修訂（對抗式審查後）

審查報告：`ops/reports/2026-09-14-review-part-f.md`；修正報告：`ops/reports/2026-09-14-fix-part-f.md`。
合約在以下幾點上被收緊，實作以本節為準：

- **F1**：保留下來的 `keep`（人工在 identity keep 上切過刀留下的 `keep-0001-a/-b`）與新的
  pause cut 同屬 `audit.PARTITION_KINDS`。合併時對這些 keep 做 carve（`_carve_retained_keeps`），
  而不是把 pause cut 丟掉；只有 cut／fade／enabled protect／enabled mute 才算衝突。
  id 撞名時改用 `-b<n>`（仍符合 `is_pause_item`），避免每次 replan 累積一份。
  `render` 的 `loudness_target_i/tp` 取自 fresh（profile 導出值），其餘欄位（crossfade、
  sample_rate）仍是人工設定。
- **F2**：`cache rekey` 只在舊紀錄的 `profile_sha256` 等於**目前 profile 檔的整檔 sha** 時才改寫，
  否則回報 `settings-changed`。改過設定就必須重跑。`plan-pauses` 指紋補 `profile_name`；
  `autopilot` 補 `splice` 與 `filler_carve_padding_*`；`audit`/`apply` 補 `ffmpeg_path`。
- **F1 下游**：`transcribe.merge_filler_items` 與 `redundancy.merge_repeat_items` 更新既有項目時
  用 `model_copy`，保留 `mode`/`gain_db`/`fade_*`/`splice`/`provenance`。
- **F3**：遷移一併搬 `ai-suggestions/<fp>.json`、`editorial/<fp>.json` 與各自的 `runs/`
  （以封存檔自己記的 `source_hash` 認家族，因為 transcript 也可能重生、舊 fingerprint 算不回來）；
  舊檔不刪、同名新檔不覆蓋。source sha 相同時 migrate 回 no-op。
  已經被舊版遷移過的 part 用 `python -m podcast_autopilot plan migrate-evidence` 補救。
- **F3 防護**：CLI `plan migrate --revision` 與 endpoint 的 `revision` 欄位（不符 409）；
  `save_plan_with_history` 比照 `save_plan` 拒絕丟棄 enabled protect。
  `--from` 至少要 8 個 hex 字元。
