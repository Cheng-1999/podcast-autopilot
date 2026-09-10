# Adversarial review — codex 未提交後端變更（H1/H2/M4 + splice-preview）

Reviewer: claude（唯讀，未參與產出）。Date: 2026-09-11。Branch `feat/dashboard`，HEAD `2b35b82`。
Target: `git diff HEAD` 的 8 個檔案（`autopilot.py` +52/-5、`run.py` +13/-1、`server/editor.py` +23/-8、
`audit.py` +19/-6、`docs/AUTOPILOT-SPEC.md` +9/-1、三個測試檔 +148）。
未修改 repo 任何檔案（本報告除外）。`tests/test_autopilot.py tests/test_editor.py tests/test_run.py`
→ **123 passed in 96 s**；全套 608 passed 由主線提供，本次未重跑。
行號皆為工作樹行號。

---

## 一、H1 — 放寬一致性時仍需真實同意票

### 判定：**已正確關閉，無「零同意票仍 auto」路徑**

`autopilot.py:212-229` `_review_evidence_ok(reviews, unanimous)` 的實際語意：

| 情境 | 回傳 |
|---|---|
| 任一 entry 非 dict | False |
| `provider` 非 str／不在 `{claude, codex, antigravity}`／重複 | False |
| `decision` 不在 `{approve, abstain}`（即 `reject`/`error`/`unconfigured`/缺欄位） | False |
| `reason` 非 str 或 `.strip()` 為空 | False |
| strict：恰 3 票且全 approve | True |
| relaxed：至少一票 approve（且上列反例皆不存在） | True |

與 `autopilot.py:352-358` 的 consensus 閘門疊加後的完整真值表（實測，`mode=full`，scratch 腳本）：

```
BASE relaxed reviews=[] consensus=approved -> review
BASE relaxed consensus=None + 3 approvals  -> review
BASE relaxed consensus 欄位不存在 + 3 approvals -> review
BASE strict  reason 全為空白               -> review
BASE strict  reviews 為 ["approve"]*3（非 dict） -> review
BASE relaxed 2 approve + 1 unconfigured    -> review
BASE relaxed 2 approve + 1 abstain         -> auto     ← relaxed 與 strict 的唯一差異
BASE strict  3 approvals + consensus approved -> auto
```

- consensus `None`／缺席／`disputed` 在兩種模式都被 `not in ("approved","incomplete")` 擋下；
  strict 另外要求 `== "approved"`。快取的 `approved` 標籤無法取代票數（`reviews=[]` → review）。
- `ai_review.py:32-33` 對未設定的 provider 一律產生 `decision: "unconfigured"` 的 entry，
  所以真實 archive 只要有任一 provider 未設定，relaxed 也會落到 review。實務上
  `ai_require_unanimous: false` 與 `true` 的差別只剩「三家都設定、其中 1–2 家 abstain」這一格。
  這符合 review 報告 H1 的修法要求，但**行為比字面「放寬」窄很多，必須寫進 profile 註解**（見 L2）。
- provider 名稱僅為設定宣稱、非可驗證身分 —— `docs/AUTOPILOT-SPEC.md:70-76` 已明說，正確。

測試釘住情形：`tests/test_autopilot.py:37-51` 6 種 reviews × strict/relaxed 參數化，涵蓋
空陣列／error／單一 abstain／重複 provider／未知 provider／approve+unconfigured；`:54-60` 釘
「單票 approve：strict review、relaxed auto」。**未釘住**：`reason` 全空白、非 dict entry、
以及 consensus 缺席/None 搭配 3 張有效 approve（見第六節 spot check 2）。

---

## 二、H2 — profile_name 傳遞與快取鍵

### 判定：**傳遞已修好；冪等性與「不覆蓋人工決定」仍成立；dry-run 有一個新風險**

- `run.py:661` `run_episode` → `run_part(..., profile_name=profile_name)`，`run_part` 簽名
  `run.py:226`。`run_part` 全 repo 只有這一個生產呼叫點（`grep run_part(` → `run.py:659`
  與三個測試點），所以歸檔 fingerprint 現在確實跟著 `--profile` 走。
  `tests/test_run.py:722-748` `test_episode_autopilot_uses_selected_profiles_archive` 同時放
  `default` 與 `broadcast` 兩份 archive，斷言只有 `broadcast` 那筆進入 plan 且 enabled —— 
  這是有效的反例測試（若 `profile_name=` 漏傳會抓到 `default` 那筆 reason，斷言失敗）。
- 引擎仍**不會**把 `enabled: true` 翻成 false：`autopilot.py:396-398` 是唯一改動 items 的地方，
  只寫 `enabled: True`；已 enabled 的項目在 `autopilot.py:347` 就以
  `already enabled by human or earlier run` 短路。新增的 padding 檢查（`:333-340`）**不會**停用，
  只會 raise 或給 rejected 決策。因此「人工啟用的決定不被 pipeline 重跑覆蓋」不變式維持。
- 冪等性：新快取鍵 `run.py:504` `sha256(f"{files}:{profile_name}:{archive_digest}")`，
  三個輸入在 autopilot stage 自身執行期間都不變（autopilot 只寫 `plan.json` 與 `autopilot.json`，
  不寫 archive），所以第二次跑仍是 `cached`。`tests/test_run.py:775-789` 反向釘住：新增 archive
  後狀態必須從 `cached` 變回 `ran`。
- **副作用（可接受）**：鍵的公式改變 → 既有 `stage_cache.json` 全部 miss，升級後第一次跑
  autopilot 一律重跑。因引擎不會停用任何東西，無資料風險。
- **dry-run 新風險（M3 見下）**：`run.py:498-503` 把 `plan_mod.load_plan(plan_path)` 移進了
  快取鍵計算，而該段位於 `if dry_run:` **之前**。原本 `--dry-run` 完全不解析 plan.json。

---

## 三、M4 — item_id null 的 rejected decision

### 判定：**欄位完整、計數正確、排序正確、不插 cut、不碰保護區、與前端一致**

`autopilot.py:171-177` `reject()` 產出：
`{item_id: None, kind: "cut", start, end, reason, confidence: 0.5, tier: "rejected", rules: [rule], consensus, reviews}`
—— 與 `_decision()`（`autopilot.py:240-253`）欄位集合相同，`web/src/editor/autopilotApi.ts:12-25`
`AutopilotDecision` 的必填欄位全部齊備。

- 觸發點只有兩處：`autopilot.py:193` `overlaps an existing cut or fade`、`:196` `protected`。
  兩處都是 `continue`，**沒有** `carve_for_cut`、**沒有**新增 PlanItem，plan 完全不動
  （`tests/test_autopilot.py:225-234` 斷言 `result.plan.items == plan.items`）。
- `summary.rejected` 由 `autopilot.py:428` `sum(d["tier"] == "rejected")` 計入，測試 `:234` 釘住 `== 1`。
  `seconds_auto/seconds_review` 只統計 auto/review（`autopilot.py:415-417`），rejected 不灌水，正確。
- 排序：`autopilot.py:406` `TIERS.index(tier)`（`autopilot.py:44` = auto/review/rejected）→
  rejected 永遠墊底；同層再按 `-confidence, start`。rejected 一律 0.5，等值時按 start，穩定。
- 前端一致性：`ReviewQueue.tsx:85-100` `decision.item_id ? byId.get(...) : null`，
  item 為 null 時 `tier` 強制 `"rejected"`、`start/end` 取 `decision.start/end`、
  `key = declinedKey(decision)`。`autopilotApi.ts:66-69` 對 item_id null 產生
  `ai:${start.toFixed(3)}-${end.toFixed(3)}`。後端 start/end 是原始 float，前端自行四捨五入，
  一致。render 全用 `item?.id`／`item?.` 保護，**不會**因 item null 崩潰（`ReviewQueue.tsx:243-260`）。
- **仍靜默的漏網**：`valid: false`、start/end 非有限或越界（`autopilot.py:163-167`）、
  以及與 **pause cut** 在 1 ms 內相符的建議（`autopilot.py:178-190` 命中 `existing` 後
  `reviewed[<pause id>]` 被寫入但 `autopilot.py:310` 又把 pause cut 排除在候選外）
  —— 這三類仍然沒有任何 decision 列。舊 review 的 L6 未動。

---

## 四、splice-preview 的 mode/curve/roll 驗證

`server/editor.py:44-49`：

| 欄位 | 現況 | 未知值行為 |
|---|---|---|
| `mode` | `Literal["cut","original"]` | **422**（pydantic），不再回傳未驗證 header |
| `crossfade_curve` | `Literal["tri","qsin","esin","log","hsin"]` | **422**，不再靜默 fallback 到 plan 的 curve |
| `crossfade_ms` | `Field(ge=0)`，**無上界** | 負數 422；過大值由 `editor.py:405` `min(xf_s, left/2, right/2)` 夾住，無害 |
| `pre_roll_s` / `post_roll_s` | `Field(ge=0.1, le=10, allow_inf_nan=False)` | 0 / 11 / nan / inf → 422 |
| `items` | `Field(max_length=20000)` | 超長 422（前一輪 M7 完成） |

`editor.py:378-379` 原本的 `max(0.1, min(10.0, ...))` 靜默夾擠已移除，改為直接使用已驗證值。
`tests/test_editor.py:400-410` 用 monkeypatch 讓 `run_ffmpeg` 直接 `pytest.fail`，
證明 422 發生在渲染之前 —— 這是有效的測試設計。

**範圍仍不一致（見 M2）**：`le=10`，但 `docs/AUDIO-EDITOR.md:181` 寫 0.1–5.0，
`docs/PRO-EDITOR-ROADMAP.md:114` 明文要求「統一為 0.1–5」，
`web/src/editor/AudioEditorPage.tsx:435-436` 的 input 是 `min=0.1 max=10`。
三處仍是兩個不同的上界，這批改動只把伺服器端從「夾擠」變成「422」，沒有統一數值。

---

## 五、發現（依嚴重度）

### 高

**H-A（既有，非本 diff 引入；但本 diff 讓它更常被觸發）— 前端 Queue 的 Skip 會打到不存在的端點**
`web/src/editor/autopilotApi.ts:88-96`（已 commit）呼叫 `PATCH .../editor/autopilot/declined`，
並讀 `record.declined`；後端 `grep -rn "declined" src/**/*.py` → **0 筆**。
`ReviewQueue.tsx:149-161` 每次 Skip 都會 `patchDeclined` 失敗並顯示 `declineFailed` 錯誤。
M4 新增的 rejected 列讓 Queue 多出可 Skip 的列，撞到這條路徑的機會變高。
一句修法：實作 `PATCH .../editor/autopilot/declined`（revision 檢查 + 寫入 `autopilot.json` 的
`declined: string[]`），或先把前端 Skip 降級為純 sessionStorage。
重現：編輯器 Queue 分頁點任一列的 Skip → 出現 `editor.queue.declineFailed 405/404`。

### 中

**M1 — splice-preview 每次試聽都對整個 clean WAV 做一次 sha256，且在編輯鎖內**
`src/podcast_autopilot/server/editor.py:335`
`sha256_of_file(audio) != plan.source.sha256`。`@exclusive_edit` 期間持有 episode 鎖，
60 分鐘單聲道 16 kHz clean WAV ≈ 115 MB，立體聲 48 kHz ≈ 690 MB；A/B 試聽是編輯器的主迴圈操作，
每按一次就整檔讀一遍。正確性目的（不對過期音檔試聽）合理，成本不合理。
一句修法：加一個以 `(path, st_mtime_ns, st_size)` 為鍵的 digest 記憶體快取，或改比對
`audio.stat()` 與 plan 建立時記錄的 size/mtime，只在不符時才 hash。
重現：`python -c "import time,hashlib;p=r'<part>/voice.clean.wav';t=time.time();hashlib.sha256(open(p,'rb').read()).hexdigest();print(time.time()-t)"` × 每次 audition。

**M2 — pre/post-roll 上界 10 s 與文件的 0.1–5.0 相衝，且 roadmap 已裁定為 5**
`src/podcast_autopilot/server/editor.py:44-45`（`le=10`）vs `docs/AUDIO-EDITOR.md:181`（0.1–5.0）
vs `docs/PRO-EDITOR-ROADMAP.md:114`（「三處不一致，統一為 0.1-5」）vs
`web/src/editor/AudioEditorPage.tsx:435-436`（`max="10"`）。
一句修法：`le=5` 三處同步（server Field、UI input max、AUDIO-EDITOR.md 那行維持 5.0）。
重現：`POST .../splice-preview {"pre_roll_s": 8}` → 200，但文件說上限 5。

**M3 — 新快取鍵把 `load_plan` 拉進 `--dry-run` 路徑**
`src/podcast_autopilot/run.py:498-503`。`plan_mod.load_plan(plan_path)` 現在在
`if dry_run:`（`:506`）之前無條件執行；`plan.json` 若是舊 schema／損毀，
`--dry-run` 會由「回報狀態」變成「拋例外中止」，而 dry-run 原本不解析 plan。
一句修法：把 `load_plan` 包成 `try/except Exception: archive_digest = "unreadable"`。
重現：`echo "{}" > <part>/plan.json && python -m podcast_autopilot run ep.yaml --dry-run` → ValidationError。

**M4 — `AutopilotError`（filler padding）讓整個 stage 硬失敗，且規格沒寫**
`src/podcast_autopilot/autopilot.py:333-340`。已 enabled 的 filler 若 padding 觸及保護區，
`run_autopilot` 直接 raise → 編輯器 POST 422、pipeline `RunError`，人工無法用 Queue 修。
安全方向正確（`apply.py:256-258` 本來就會炸，提早失敗較好），但：
(a) `docs/AUTOPILOT-SPEC.md:59-101` 的規則清單完全沒有這條新規則，也沒有 item_id null 的
rejected 決策；(b) 訊息沒有指出是哪個 protect 區間。
一句修法：規格加「規則 1b: filler padding 觸及 protect → rejected；已 enabled 者 raise」，
訊息帶上 `region.id`。
重現：`tests/test_autopilot.py:139-147`（已存在的測試即為此行為）。

> 附註（已查證、非缺陷）：autopilot 的 padded 檢查用 `[0, duration]` 夾擠，而 `apply._carve_filler_cuts`
> 是夾到 keep span，理論上 autopilot 可能誤判。但 keep 的左邊界只可能由 enabled cut/fade 產生，
> 而 protect 不得與 enabled cut 重疊（`audit.py:172`），所以「padding 越過 keep 左界又落進 protect」
> 在合法 plan 中構造不出來。無誤報風險。

### 低

**L1 — `profiles/default.example.yaml:125` 仍是舊 review 判定為錯誤的敘述**
`# ai_require_unanimous: true  # only "approved" consensus auto-enables; false also accepts "incomplete"`。
現況是 false 另外要求「至少一票 approve、且無 reject/error/unconfigured/重複/未知 provider」。
一句修法：改寫該行；重現：讀該行對照第一節真值表。

**L2 — `docs/AUTOPILOT-SPEC.md:161` 的快取鍵敘述已過時**
仍寫「cache key follows the plan-fillers pattern (`_hash_files(clean_wav, transcript_path)`)」，
實際是 `sha256(f"{files}:{profile_name}:{archive_digest}")`（`run.py:504`）。
一句修法：改寫該句並補上「AI archive digest 進鍵，因此 suggest 之後的下一次 run 會重跑」。

**L3 — `reject()` 定義在 for 迴圈內、閉包捕捉迴圈變數**
`src/podcast_autopilot/autopilot.py:171-177`。目前只在同一輪立即呼叫，行為正確，但這是 B023 型
的脆弱寫法。一句修法：抽成模組層 `_rejected_decision(suggestion, start, end, consensus, reviews, rule)`。

**L4 — `overlaps an existing cut or fade` 可能指的是同一輪剛加入的 AI cut**
`src/podcast_autopilot/autopilot.py:193`。兩個互相重疊的 AI 建議，第二個的 rule 文字會誤導人以為
撞到既有人工 cut。一句修法：分辨 `item.id.startswith("ai-")` 給不同 rule 文字。

**L5 — `audit_plan` 的新 `ValueError` 沒有任何測試**
`src/podcast_autopilot/audit.py:91-92`。實測：`source_sha256="not-hex"` → ValueError；
大寫 hex → ValueError（大寫被拒是刻意且正確，`sha256_of_file` 產生小寫）；
位置參數傳 digest → TypeError（keyword-only 生效）。全部行為正確，但零覆蓋。
一句修法：`tests/test_audit.py` 加三個 `pytest.raises` 案例。

---

## 六、無問題區域與檢查方法

| 區域 | 結論 | 檢查方法 |
|---|---|---|
| 不儲存 audit 失敗的 plan | 成立 | `autopilot.py:402-404` 最終 `audit_plan` 失敗即 raise；`editor.py:286-288` 在 `_write_plan`（`:290`）**之前**捕捉轉 422；`run.py:523-525` 轉 `RunError` 且在 `save_plan` 之前；padding raise 更早 |
| 引擎不把 enabled true→false | 成立 | `autopilot.py:396-398` 是唯一改 items 之處，只寫 `enabled: True`；`grep -n "enabled\": False\|enabled=False" autopilot.py` 僅出現在新建 ai item |
| off/review 不啟用 | 成立 | `off` 於 `autopilot.py:287-293` 早退；`review` 於 `:371-373` 攔截所有倖存者，`pending` 永遠空 |
| `audit.py` keyword-only + hex 驗證與 codex 改動互踩 | 無衝突 | `grep -rn "audit_plan(" src/` → 16 個呼叫點，只有 `autopilot.py:323,402` 傳 digest 且皆用關鍵字；其餘 14 處不傳。實測位置參數已被 TypeError 擋下 |
| M4 不碰保護區 | 成立 | `autopilot.py:194-197` 在 protect 判定後只 `reject()`＋`continue`，不呼叫 `carve_for_cut` |
| 冪等性 | 成立 | 快取鍵三個輸入在 stage 執行期間不變；`tests/test_run.py:764-773` ran→cached |

---

## 七、測試有效性抽查（3 個）

**1. 變異 `autopilot.py:212` `_review_evidence_ok` 的 relaxed 分支 → 恆真。**
→ **RED。** 實測：以 `lambda r,u: True if not u else orig(r,u)` 覆蓋後，
`relaxed + reviews=[] + consensus=approved` 由 `review` 變成 `auto`，
`test_untrusted_approved_label_never_overrides_bad_votes[reviews0-False]` 的
`assert not any(item.enabled ...)` 與 `tier == "review"` 兩條都會失敗。**有效**。

**2. 變異 `autopilot.py:353` 的 consensus 閘門 → 允許 `None`
（`candidate.consensus not in ("approved","incomplete",None)`）。**
→ **GREEN。真實缺口。** `_suggestion()`（`tests/test_autopilot.py:63`）永遠帶 `consensus`，
全檔只用到 `"approved"/"disputed"/"incomplete"` 三值，沒有任何測試構造
「consensus 缺席／None ＋ 三張有效 approve」。實測 base 給 `review`（正確），
但變異體不會被任何斷言抓到 —— 這正是舊 review H1 點名的「絕不 auto-enable consensus is None」。
**修法：** 在 `test_ai_cut_needs_unanimous_approval` 加
`_suggestion(60,65,consensus=None)` 於 strict 與 relaxed 皆斷言 `review`。

**3. 變異 `audit.py:91-92` → 刪除 hex 驗證與 `*`（回到位置參數、無驗證）。**
→ **GREEN 全套。** 沒有任何測試傳非法 `source_sha256`，也沒有測試以位置參數呼叫；
生產端 16 個呼叫點都相容。這個「唯一完整性檢查的後門」修好了但無回歸保護。
**修法：** `tests/test_audit.py` 加 `pytest.raises(ValueError)`（非 hex、大寫）與
`pytest.raises(TypeError)`（位置參數）三案。

**（額外）4. 變異 `autopilot.py:196` → 刪除 `reject("protected")`。**
→ **RED。** `test_ai_suggestion_inside_a_protected_region_is_never_added:217-222` 斷言
`len([d for d in decisions if d["item_id"] is None]) == 1` 且 `rules == ["protected"]`。**有效**。

---

## 八、2026-09-11-fix-autopilot-backend.md「Still open」逐項狀態

| 項目 | 狀態 |
|---|---|
| M3 padding-aware protect check | **已做** `autopilot.py:333-340` + 3 個測試 `tests/test_autopilot.py:118-147`（規格未同步，見 M4） |
| M4 synthetic `rejected` decisions（item_id null） | **已做** `autopilot.py:171-177,193,196` + 測試 `:217-234` |
| M6 durable `declined` list + `PATCH .../editor/autopilot/declined` | **未動**（後端零實作；前端已 commit 且會 404/405 → 本報告 H-A） |
| M7 從 `GET .../editor/autopilot` 拿掉 `@exclusive_edit` | **未動** `server/editor.py:299` 仍有裝飾 |
| 前一輪 M7 `SplicePreviewRequest.items` `max_length=20000` | **已做** `server/editor.py:49` |
| 前一輪 M8 從 QC 端點拿掉 `@exclusive_edit` | **未動** `server/routes.py:877` 仍有裝飾 |
| 前一輪 M10 `save_plan`/`_dump_plan` 剝除預設 `render.crossfade_curve` | **未動**（`plan.py:51` 無剝除邏輯） |
| LOW splice `mode` 422 | **已做** `server/editor.py:46`（`crossfade_curve` 一併，`:48`） |
| LOW pre/post-roll clamp 統一為 0.1–5.0 | **未做**，現為 0.1–10（本報告 M2） |
| LOW `apply._build_filter_complex` 的 curve allowlist | **未動** `apply.py:261` 仍是 `getattr(...) or "tri"`，無 allowlist |
| LOW `save_plan_with_history` 由 `cli.py`/`editor.py` 共用 | **未動**（`grep save_plan_with_history` → 0 筆） |
| LOW budget 邊界測試（12.5+12.5 s / 25 %） | **未做**（`tests/test_autopilot.py` 無 12.5 案例） |
| LOW review-pages helper 的 502/409 案例 | **未做**（`tests/test_editor.py:624-648` 仍只有一個成功樁） |
| LOW `docs/API.md` autopilot 端點 | **未做**（`grep autopilot docs/API.md` 只有 stage 名稱） |
| LOW `p=1` / `repeat:1` regex | **未動** `autopilot.py:54-55` 仍要求小數點 |
| 舊 review L4 dry-run `cached` 忽略 `proposals_reran` | **未動** `run.py:506-508` |
| 舊 review L6 pause cut 相符的建議無 decision | **未動** `autopilot.py:178-190` |

順手改到但不在清單上的：`tests/test_editor.py:648` 把
`test_autopilot_with_fresh_ai_uses_the_review_pages_helper` 的斷言從 `enabled is True`
翻成 `False`（該樁的 `reviews: []` 在新規則下必須進 review）—— 這是 H1 的必然後果，改得正確。

---

## 九、結論

功能面：H1、H2、M4、splice-preview 驗證四項**都達到了規格要求**，測試對主要反例有覆蓋，
三個不變式（不存 audit 失敗的 plan、引擎不停用、off/review 不啟用）全部維持，
`audit.py` 的 keyword-only + hex 驗證與 codex 的改動無衝突。
阻擋提交的是一個效能回歸（每次試聽整檔 hash）與三處文件/範圍不一致。

**需先修：M1（splice-preview 每請求整檔 sha256，改為 stat 快取）、M2（pre/post-roll 上界統一為 5，
server Field + UI input + 文件三處）、L1（`profiles/default.example.yaml:125` 敘述）、
L2（`docs/AUTOPILOT-SPEC.md:161` 快取鍵敘述）、M4 的規格補寫（規則 1b 與 item_id null 決策）。**
M3、L3–L5 與第八節「未動」清單可另開任務；H-A（`declined` 端點缺失）是既有缺陷，
不由本 diff 引入，但必須立刻排程，否則編輯器 Queue 的 Skip 是壞的。
