# PC-Brain R01–R15 Fix & Verification Report (`FIX-VERIFICATION-HI.md`)

दिनांक: 2026-12-30 · वर्ज़न: **`0.2.1`** · प्रोजेक्ट: `C:\Users\pc\.gemini\antigravity\scratch\jarvis-pc-brain`  
स्नैपशॉट बैकअप: `C:\Users\pc\.jarvis-pc-brain\backups\pc-brain-pre-r15-20261230-121825` (`52` फ़ाइलें, ACL यूज़र-ओनली)

## R01–R15 कवरेज तालिका

| ID | समस्या / विषय | फ़ाइल:फ़ंक्शन | Before (पुनरुत्पादित प्रमाण) | Patch | Test | Status |
|---|---|---|---|---|---|---|
| R01 | Stop मिलने के बाद भी `left-down`/`left-up` चले | `input_control.py:_emit_guarded_mouse`, `mouse_action` | `ok=True`, `emitted_down_after_stop=True` (move→down→up) | केंद्रीय `_emit_guarded_mouse`/`_emit_guarded_vk` हर घटना से ठीक पहले stop/pause/deadline/focus/takeover जाँचते हैं; `SendInput==0` → `UNKNOWN_OUTCOME`; `finally` में केवल अपने पकड़े बटन/की रिलीज़ | `test_r01_stop_after_move_emits_zero_down` | VERIFIED ISOLATED |
| R02 | एक सेशन का आर्म दूसरे को मिल रहा था; NULL mutex | `gate.py:GateService`, `arm_cli.py` | दूसरी `GateService` में `g2_paused=False` | `owner_pid`, `owner_create_time`, `owner_session_id`, `session_generation` सत्यापन; वैश्विक `global_paused`; `WAIT_OBJECT_0` पर ही mutex ownership; अलग OS सबप्रोसेस ब्लॉक | `test_r02_owner_isolation_and_two_os_processes` | VERIFIED ISOLATED |
| R03 | `safe_live_test.py` में `Esc` सिर्फ़ विंडो बंद करता था | `scripts/safe_live_test.py` | कोई watcher pre-check या focus-loss disarm नहीं | watcher missing/paused पर स्टार्ट मना; `Esc` को `local_close`, `Ctrl+Alt+X` को global stop अलग किया; `FocusOut` पर `emergency_stop`; HWND/PID आउटपुट | लाइव सहमति लंबित | IMPLEMENTED UNTESTED |
| R04 | Stale map / raw bounds / कमज़ोर OCR | `input_control.py:click_id`, `mouse_action` | केवल वर्चुअल डेस्कटॉप बाउंड चेक | `client_rect` बाउंड चेक, OCR `confidence < 0.7` → `AMBIGUOUS`, `expected_name`/`expected_role` चेक, session/TTL/HWND/PID+start/DPI/hit-test | `test_r04_strict_bounds_and_ocr_confidence` | VERIFIED ISOLATED |
| R05 | पॉज़ में डेटा रीड, flag को consent मानना, `debug_save` escape | `pc_context.py`, `screen_vision.py`, `office_tools.py`, `policy.py`, `mcp_server.py` | पॉज़ में भी शीर्षक/Explorer पढ़े जाते थे; `include_clipboard` अकेले चलता था | पॉज़ में सिर्फ़ redacted स्टेटस; एकबारगी `consent_token` उपयोग से पहले consume; `region` फ़ोरग्राउंड विंडो में सीमित; `debug_save` सिर्फ़ `debug_screenshots` में बिना ओवरराइट; `.pptx` publish/launch से पहले दोबारा pause/race जाँच | `test_r05_paused_redaction_consent_tokens_and_debug_save` | VERIFIED ISOLATED |
| R06 | `UNIQUE(category,key)` से alpha की मेमोरी मिटना + SQLite `WinError 32` | `memory_db.py:migrate_up`, `_open_conn`, `remember`, `forget` | `alpha_count=0, beta_count=1`; temp `mem.db` हैंडल लीक | v3 रीबिल्ड से असली `UNIQUE(project_id,category,key)` + `ON CONFLICT(project_id,category,key)`; `_open_conn` में `conn.close()`; ऑनलाइन `backup_sqlite`; lossy downgrade अस्वीकार; बिना `project_id` के `forget` मना | `test_r06_composite_unique_backup_and_lossy_rollback_guard` | VERIFIED ISOLATED |
| R07 | `quick` rev → `normal` पर `KeyError: 'fg'` | `pc_context.py:get_pc_context`, `_compute_delta` | `KeyError: 'fg'` | full observation कैश और compressed delta अलग; `profile` मिलान पर ही `unchanged`; `deep` का अलग rev | `test_r07_all_3x3_profile_transitions` | VERIFIED ISOLATED |
| R08 | Windows ड्राइव कोलन से `rg` पार्स टूटना | `project_index.py:run_rg_json` | `rg_found=True`, `retrieve_count=0` | `rg --json` स्ट्रक्चर्ड पार्स (`path.text/bytes`, `line_number`, `byte_offset`, `--fixed-strings`, `--`), reparse-point exclude, `reset` में root↔`project_id` मिलान | `test_r08_rg_json_windows_drive_colon_hindi_and_dash` | VERIFIED ISOLATED |
| R09 | Context गति, OCR भाषा, DXcam/WGC | `pc_context.py`, `screen_vision.py` | अंग्रेज़ी OCR मौजूद, हिंदी नहीं | `quick` में `0` COM/GPU/subprocess; हिंदी पर `UNSUPPORTED_LANGUAGE`; UIA+OCR मर्ज। DXcam/WGC अलग भारी प्रयोग अभी नहीं जोड़े गए | `test_phase2_profiles_delta_and_cache`, `test_phase3_ocr_lang_merge_dpi_and_diff` | VERIFIED ISOLATED |
| R10 | Browser / Playwright | `tests/test_phases_2_to_7.py` | `.venv` में `playwright` अनुपस्थित; ग्लोबल Chromium `chromium-1091` मिसिंग | लोकल सिंथेटिक HTML टेस्ट तैयार; वास्तविक Chrome/YouTube टेस्ट अनुमति के बिना नहीं | `test_phase5_synthetic_local_browser_page` (SKIPPED) | BLOCKED |
| R11 | Office, EDL, Synthetic 30s Reel, Skills | `office_tools.py`, `media_tools.py`, `SKILL.md` | Premiere/CapCut अनुपस्थित | PPTX non-overwrite + race guard; 30s 9:16 FFmpeg रील + FFprobe; `references/` | `test_phase6_office_no_overwrite_and_synthetic_30s_reel` | VERIFIED ISOLATED |
| R12 | NVIDIA RTX 3050 `h264_nvenc` बनाम CPU `libx264` | `media_tools.py:probe_encoders`, `encode_smoke_test`, `encode_with_fallback` | सूची में `h264_nvenc` था, असली एनकोड टेस्ट नहीं था | 2s और 10s (`1080×1920`, `30fps`, `4M`) असली GPU एनकोड+डिकोड पास (`0` errors) + CPU फ़ॉलबैक | `task-312` बेंचमार्क | VERIFIED LIVE (synthetic clip) |
| R13 | Idempotency payload hash व state machine | `gate.py:check_idempotency`, `TaskSession` | अलग payload पर समान `request_id` ब्लॉक नहीं था | `sha256` payload-hash मिलान (`request_id_payload_mismatch`); `TaskSession` ट्रांज़िशन | `test_url_path_exe_and_idempotency_and_dry_run` | VERIFIED ISOLATED |
| R14 | `pyproject.toml` `0.1.0` vs `__init__.py` `0.2.0`; import side effects | `pyproject.toml`, `__init__.py`, `policy.py`, `mcp_server.py` | वर्ज़न असंगत; import पर DB seed/gate शुरू होते थे | दोनों **`0.2.1`**, `mcp[cli]>=2.0,<3.0`; `startup()` केवल `main()` में; सभी **28 टूल्स** `TOOL_POLICY` में वर्गीकृत | `test_r14_version_sync_policy_matrix_and_mcp_stdio` | VERIFIED ISOLATED |
| R15 | अंतिम बेंचमार्क व 12-केस मैट्रिक्स | `benchmark_results.json`, `BENCHMARKS.md` | पहले मिक्स यूनिट्स थीं | in-process fake, isolated paused stdio और असली FFmpeg हार्डवेयर आँकड़े अलग-अलग | `task-321` | VERIFIED ISOLATED |

## चलाने का सुरक्षित कमांड
```powershell
$proj = "C:\Users\pc\.gemini\antigravity\scratch\jarvis-pc-brain"
$env:PYTHONDONTWRITEBYTECODE = "1"
& "$proj\.venv\Scripts\python.exe" -m pytest -v -p no:cacheprovider "$proj\tests"
```
ताज़ा परिणाम: **`23 passed, 1 skipped in 11.41s`** (`PYTEST_EXIT=0`).

## बची हुई सीमाएँ
- Antigravity व Codex अभी पुराने लोडेड प्रोसेस पर हैं (`windows-mcp` 09:47, `pc_brain_local` 10:47, `pc-brain` 10:47); डिस्क कॉन्फ़िग में दोनों प्रतिस्पर्धी कंट्रोलर बंद हैं पर **रीलोड के बिना live exclusive control सत्यापित नहीं**।
- **समान Windows यूज़र** की अन्य प्रक्रियाओं से क्रिप्टोग्राफ़िक अलगाव संभव नहीं।
- **`debug_screenshots` / पुराने `screenshots`**: 6 फ़ाइलें (`678,856 B`) बिना खोले और बिना हटाए छोड़ी गई हैं।
- **असली DB माइग्रेशन**: लाइव `~/.jarvis-pc-brain/memory.db` को बिना अलग अनुमति बदला नहीं गया (v3 टेस्ट केवल अस्थायी DB पर चला)।
