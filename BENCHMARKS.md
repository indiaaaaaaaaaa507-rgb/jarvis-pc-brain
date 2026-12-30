# PC-Brain Benchmarks v0.2.1 (`BENCHMARKS.md`)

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
