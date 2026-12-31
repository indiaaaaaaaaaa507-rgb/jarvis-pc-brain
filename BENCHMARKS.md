# PC-Brain benchmarks

## 0.7.0 browser batch measurements on 31 December 2026

### Brave lookups

The same three commands ran separately and as a batch in alternating order, after warm-up. Each pair requested `list tabs in Brave`, `list toolbar` and `locate toolbar Address bar`. Times include the local tool transport and UI Automation. They exclude app startup, model time and the initial focus change. The Codex run used an ephemeral app-server thread. The Antigravity run used the configured stdio server in a fresh process. No Antigravity model turn was involved. Both used the shared HUD and the real Brave window. Neither required screenshots or OCR.

| Connection | Pairs with matching first four points per step | Median separate → batch | p95 separate → batch | Median response bytes separate → batch |
| --- | --- | --- | --- | --- |
| Codex app-server | 64/64 | 45.07 → 20.56 ms | 55.42 → 34.06 ms | 1,099 → 546 |
| Antigravity stdio | 64/64 | 41.08 → 19.70 ms | 49.64 → 27.55 ms | 1,117 → 552 |

The batch returns up to four points per step. The comparison checks agreement of that sample. It cannot measure correctness for elements the browser never exposed. In a smaller 16-pair run, the Antigravity batch p95 reached 63.09 ms compared with 48.35 ms separately. Short runs can vary.

### Real YouTube searches in Brave

Each fresh batch requested `youtube new songs in Brave` followed by `locate field Search`. Jarvis used the Windows cursor and keyboard and verified the query, results page title and field. The times below are reported by Jarvis. They exclude MCP startup and resetting the page. No video was played and no OCR or screenshots were needed.

| Starting condition | Search and field lookup | Same ID on the other host |
| --- | --- | --- |
| Codex app-server, no visible YouTube tab | 5.08 s | Duplicate blocked in 9.91 ms |
| Antigravity stdio, Home, fresh worker | 3.25 s | Duplicate blocked in 6.88 ms |
| Antigravity stdio, Home, warm worker | 1.99 s | Duplicate blocked in 7.05 ms |

During setup an ambiguous Home link stopped navigation. The unique YouTube Home label worked. One attempt on a loading page stopped at the field before mouse-down. Jarvis now allows two additional checks for a pending hit at the same point after refreshing the target. An explicit target change still stops input. The two Home runs above passed after this change. In the 1.99 s run, locating, focusing, typing and submitting took 656 ms, waiting for results took 1.25 s and the remaining time includes verification of the field and the batch log.

For an already open results page, eight consecutive warm Antigravity checks had a median of 93.84 ms before allowing reuse of a valid initial observation and about 31.9 ms afterward. The first check in the last process took 430 ms. Every check returned `already_open` with no submission. The timings apply to a short series on one page.

### Offline checks and tool catalog

Run `.\.venv\Scripts\python.exe evals\bench_jarvis.py` from the project. All 20 scenarios passed on all three attempts, 60 trials in total. The simulated browser uses a real clock and fake input, including checks for refused actions. Median across these mixed scenarios was 27.62 ms, p95 was 181.70 ms and p99 was 193.96 ms. These figures exclude browser and network latency.

The earlier `scripts/benchmark_browser.py` microbenchmark used 15 simulated trials per command. Before and after this update, the pointer medians were 63.65 and 63.41 ms. The single map changed from 1.85 to 2.14 ms and locating Search from 1.68 to 2.00 ms. The simulated YouTube search changed from 156.43 to 146.05 ms. The clearer speed benefit in the live runs comes from combining related calls.

Run `.\.venv\Scripts\python.exe evals\bench_catalog.py` with the sibling overlay checkout present. Both host launchers exposed the same tool sets. The combined full catalog had 47 tools and 26,483 bytes. Compact had eight tools and 4,877 bytes, a reduction of 81.6%. The preceding full catalog measured 46 tools and 26,668 bytes. Sizes are the sum of the two UTF-8 JSON tool arrays serialized without extra spaces. Actual chat tokens, billing and voice latency were not measured.

## Live MCP searches from Codex and Antigravity

On 31 December 2026, both hosts ran `youtube new songs in Brave` against a real YouTube tab on Windows at 125% scaling. Jarvis located the search box through UI Automation, clicked it, typed the query using Windows keyboard input and verified the text. The revised path clicked the named Search button once. Each completed search returned `search_verified=true` and `verification_method=results_page`. A separate read confirmed the matching query in the document URL and title. The tests used no OCR or screenshots.

| Host | Successful search times with the button | Other outcomes during testing |
| --- | --- | --- |
| Codex app-server, fresh local sessions | 2.82 s, 3.70 s, 2.49 s | One additional attempt stopped before mouse-down while Home was loading. The subsequent fix rechecks the field at the same point before any click. |
| Antigravity desktop | 3.75 s, 3.52 s | Before the fix an external-app dialog blocked one attempt. Another reached the typed query but remained on Home with suggestions open after Enter. |

These are Jarvis command times. They include any required browser focus, input and results verification. They exclude model time, chat transport, returning to Home, and MCP startup. The first Codex button test began with the earlier unsubmitted text still present. Jarvis selected it and typed the query again. The other runs used Home after navigating back. A final check detected existing results in 102 ms without new input. A profile picker also blocked the initial launch before these measurements. No profile was chosen automatically.

Earlier, the in-chat Codex connection verified the keyboard submission path in 3.97 s including opening YouTube and in 1.87 s from Home. Antigravity CLI completed two keyboard searches in 3.21 s and 3.18 s. CLI start through final model reply took 29.34 s and 27.56 s, respectively. These are different starting conditions and a small sample. They do not establish a general latency or accuracy guarantee.

## Live Brave and YouTube search

These earlier runs used PC-Brain 0.6.0's local `jarvis` command handler and the 0.7.0 HUD at 125% display scaling. Before each run Jarvis clicked the site's Home link in the same tab and verified the homepage. The timer starts with the search command and excludes that reset, process startup, model latency and host transport. Both Windows workers were warm. A guard raised an error if screenshot, visual diff or OCR paths were called.

| Run | Locate | Move, click and verify focus | Select, type, verify and submit | Wait for matching URL and title | Total |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 78 ms | 156 ms | 234 ms | 1,079 ms | 1,565.89 ms |
| 2 | 79 ms | 140 ms | 188 ms | 1,093 ms | 1,525.48 ms |
| 3 | 62 ms | 141 ms | 218 ms | 938 ms | 1,390.43 ms |

All three runs verified the query in the field before pressing Enter once. Each emitted ten mouse events, nine Unicode character inputs and six key-down or key-up events. Median command time was 1.53 seconds. Median time through submission was about 421 ms. Phase times use the adapter's monotonic clock. The total uses a higher-resolution timer and includes dispatch, the request ledger and HUD reporting. Page rendering and video rankings were outside this measurement.

Earlier attempts uncovered a closed browser, a transient missing selection, the address bar changing before the document loaded and a stale hit after pointer movement. The reader now rechecks a pending hit at the original point before pressing the mouse button. It can poll a live document after Enter, reacquiring the document on replacement. It never resubmits to recover from a missing result. An independent check found the results already open in 116.25 ms with no further input. This is a small live sample on one machine. Site and network latency vary.

Set `JARVIS_SEARCH_TIMING=1` in the launching process for per-phase timings in interactive search responses. The timings contain no query text. Normal responses omit them.

## Browser controls in 0.6.0

Run `.venv\Scripts\python.exe scripts\benchmark_browser.py` from this folder. Each row shows the median of 15 runs using the Windows clock, an isolated gate, simulated UI Automation responses and fake input. The values exclude network requests, web rendering and live input. Result sizes are compact JSON in UTF-8 before MCP framing. Actual chat token usage depends on the host and model.

| Operation | Median | Result size |
| --- | ---: | ---: |
| Move pointer 480 pixels | 63.05 ms | 446 bytes |
| Browser map | 1.86 ms | 512 bytes |
| Locate search field | 1.80 ms | 163 bytes |
| Interactive YouTube search with simulated results | 157.54 ms | 211 bytes |

The immediate-results fixture now makes one full tree scan and three smaller state reads. A slower navigation can require additional full scans at roughly 400 ms intervals. Each of the three live searches above needed three full scans. Typing checks field identity for each character.

An independent read-only experiment used a temporary Brave profile and local HTML on an inactive Windows desktop. A test harness supplied the fixture window as foreground to the C# reader. The real foreground guard correctly rejected this inactive desktop. With the fixture handle supplied, the first map took 64.09 ms, another full scan took 26.40 ms, and four cached map reads took 0.48–0.63 ms. Three active-page checks took 0.88–1.13 ms. The probe recognized page controls, tab selection, address bar, the search field's ID and value, excluded the password field and rejected the old cache after 1.3 seconds. These samples measure the reader alone. There were no live clicks, keystrokes or public searches.

## Historical measurements in 0.2.1

Machine-readable data: [benchmark_results.json](benchmark_results.json)  
Hardware: Windows 11 Home `10.0.26300`, i5-12450HX, 15.8 GB RAM, RTX 3050 Laptop 6 GB (Driver `617.71`), `C:` free `45.5 GB`.  
**Strict Separation**: In-process fake-adapter timings, isolated paused MCP stdio timings, and real FFmpeg hardware timings are NEVER mixed. UTF-8 bytes ≠ exact model tokens.

## 1. Context Microbenchmarks (5 warmups, 30 measured runs)

| Mode | n | p50 (ms) | p95 (ms) | Median Bytes | Notes |
|---|---:|---:|---:|---:|---|
| Legacy v0.1 default (prior run, real desktop, unsafe) | 10 | 183.14 | 208.30 | 6,006 B | Exposed clipboard/recent/GPU |
| v0.2.1 `quick` cached (in-process, fake adapter) | 30 | **0.893** | **1.222** | **224 B** | No COM/GPU/clipboard/recent |
| v0.2.1 `quick` unchanged (`since_revision`, fake) | 30 | **0.679** | **0.735** | **98 B** | Compact unchanged delta |
| v0.2.1 isolated MCP stdio `quick` (paused redacted) | 30 | **3.132** | **4.670** | **161 B** | Cold init: `1669.12 ms`, `28` tools |

## 2. Real RTX 3050 `h264_nvenc` vs CPU `libx264` (`1080×1920`, `30 fps`, `4M`, 0 decode errors)

| Workload | Encoder | Encode (ms) | Decode (ms) | Frames | Bytes | Notes |
|---|---|---:|---:|---:|---:|---|
| 2s synthetic (n=3 median) | `h264_nvenc` | **626.68** (cold `1275.32`) | 165.81–311.01 | 60 | 1,535,664 | Init dominates tiny clips |
| 2s synthetic (n=3 median) | `libx264` | **637.06** | 150.10–175.40 | 60 | 1,186,834 | CPU ≈ GPU on 2s clip |
| 10s synthetic (n=1) | `h264_nvenc` | **1,277.48** | **316.01** | 300 | 5,785,465 | **2.18× faster** than libx264 |
| 10s synthetic (n=1) | `libx264` | 2,789.20 | 358.67 | 300 | 5,156,063 | Smaller file at same 4M target |

*Caveat: Equal bitrate target does not prove identical visual quality (SSIM/PSNR not yet measured); 10s clip is `n=1` raw timing, not a p95 claim.*
