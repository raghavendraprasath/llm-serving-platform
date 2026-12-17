# Sweep run data: admission buffer and vCPU sizing (raw evidence)

This file replaces the generated JSON files from the two sweeps. It keeps every value that the two reports rely on, plus the per-run hardware, cgroup and gateway readings. Interpretation is in `admission-buffer-sweep.md` and `vcpu-sizing-investigation.md`. Times are UTC. Latencies are milliseconds unless a column says seconds.

Source files this was compiled from: `load-test/buffer-sweep/{overload,mild}-b<N>.json` (Artillery results, 24 files, including their 10-second windows), `config-b<N>*.json` (gateway `/debug/config` snapshots) and `load-test/vcpu-sweep/<run>/gateway-config*.json`. The text captures in `load-test/vcpu-sweep/<run>/` are unchanged.

## Part A: admission buffer sweep

Stack: 8 vCPU / 16 GiB inference task, 8 threads, 8 slots, 16384 ctx, one gateway task. Common gateway settings (identical in every snapshot): `inference_read_timeout_s=60`, `safety_mode=input_output`, `max_tokens_cap=256`, `auth_mode=optional`, `rate_limiter=NoopRateLimiter`, `history_turns=4`, `debug_slots_mode=redacted`, `alb_idle_timeout_s=60`. Limit = 8 + buffer. Tests: overload = 90 arrivals / 60 s; mild = 72 arrivals / 120 s (both non-streaming, 200 output tokens).

### A1. Artillery results per buffer

| Buffer | Limit | Test | Window (UTC) | Requests | 200 | 429 | 504 | Other codes | vusers completed / failed | Resp. time all: min / median / p95 / p99 / max | 2xx: min / median / p95 / max | 4xx: min / median / max | 5xx: min / median / max | Session length: median / p95 / max |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 8 | overload | 18:58:09-18:59:34 | 90 | 21 | 69 | 0 | none | 90 / 0 | 23 / 32.8 / 28290.8 / 28862.3 / 28600 | 20694 / 28290.8 / 28862.3 / 28600 | 23 / 30.9 / 43 | - | 63.4 / 28290.8 / 28629.7 |
| 2 | 10 | overload | 18:53:47-18:55:21 | 90 | 23 | 67 | 0 | none | 90 / 0 | 24 / 30.9 / 38189 / 48548.1 / 51973 | 14546 / 32542.3 / 43928 / 51973 | 24 / 29.1 / 98 | - | 63.4 / 38189 / 51996.6 |
| 4 | 12 | overload | 19:03:02-19:04:37 | 90 | 26 | 64 | 0 | none | 90 / 0 | 23 / 32.8 / 40550.5 / 44815.4 / 45115 | 19262 / 35252.8 / 44815.4 / 45115 | 23 / 29.1 / 41 | - | 64.7 / 40550.5 / 45143.8 |
| 8 | 16 | overload | 19:10:11-19:12:09 | 90 | 26 | 60 | 4 | none | 90 / 0 | 23 / 36.2 / 58122.9 / 60495.1 / 60064 | 21124 / 43928 / 54738 / 58738 | 23 / 30.9 / 77 | 60023 / 60495.1 / 60064 | 67.4 / 58122.9 / 60097.1 |
| 16 | 24 | overload | 19:18:32-19:20:31 | 90 | 17 | 51 | 22 | none | 90 / 0 | 22 / 37.7 / 60495.1 / 60495.1 / 60124 | 16606 / 38189 / 49528.8 / 58304 | 22 / 29.1 / 65 | 60020 / 60495.1 / 60124 | 68.7 / 60495.1 / 60167.4 |
| 24 | 32 | overload | 19:27:05-19:29:04 | 90 | 16 | 44 | 30 | none | 90 / 0 | 26 / 22254.1 / 60495.1 / 60495.1 / 60092 | 22404 / 28290.8 / 50529.4 / 50388 | 26 / 30.9 / 50 | 60022 / 60495.1 / 60092 | 22254.1 / 60495.1 / 60127.7 |
| 0 | 8 | mild | 19:51:06-19:53:26 | 72 | 37 | 35 | 0 | none | 72 / 0 | 26 / 16159.7 / 28862.3 / 28862.3 / 29315 | 16271 / 27730.6 / 28862.3 / 29315 | 26 / 30.9 / 39 | - | 16159.7 / 28862.3 / 29346.5 |
| 2 | 10 | mild | 19:45:58-19:48:19 | 72 | 42 | 30 | 0 | none | 72 / 0 | 25 / 22254.1 / 37432.7 / 40550.5 / 41660 | 10565 / 28290.8 / 38960.5 / 41660 | 25 / 32.1 / 94 | - | 22254.1 / 37432.7 / 41693 |
| 4 | 12 | mild | 19:04:42-19:07:18 | 72 | 41 | 31 | 0 | none | 72 / 0 | 27 / 27730.6 / 43928 / 47586.7 / 48775 | 22324 / 37432.7 / 46644.4 / 48775 | 27 / 30.3 / 38 | - | 27730.6 / 43928 / 48806.1 |
| 8 | 16 | mild | 19:12:13-19:15:03 | 72 | 47 | 25 | 0 | none | 72 / 0 | 25 / 38189 / 54738 / 55843.8 / 56263 | 20500 / 49528.8 / 55843.8 / 56263 | 25 / 30.3 / 50 | - | 38189 / 54738 / 56293.1 |
| 16 | 24 | mild | 19:20:56-19:23:53 | 72 | 28 | 16 | 28 | none | 72 / 0 | 27 / 50529.4 / 60495.1 / 60495.1 / 60102 | 19802 / 40550.5 / 54738 / 59986 | 27 / 27.9 / 38 | 60021 / 60495.1 / 60102 | 50529.4 / 60495.1 / 60136.1 |
| 24 | 32 | mild | 19:29:40-19:32:38 | 72 | 24 | 11 | 37 | none | 72 / 0 | 27 / 60495.1 / 60495.1 / 60495.1 / 60086 | 21057 / 41369.7 / 56972 / 57777 | 27 / 29.1 / 34 | 60021 / 60495.1 / 60086 | 60495.1 / 60495.1 / 60157.2 |

### A2. Outcome timeline (Artillery 10-second windows: 200 / 429 / 504 per window)

| Buffer | Test | Windows |
|---|---|---|
| 0 | overload | 0/0/0 ; 0/7/0 ; 0/15/0 ; 3/12/0 ; 5/10/0 ; 1/14/0 ; 5/11/0 ; 2/0/0 ; 2/0/0 ; 3/0/0 |
| 2 | overload | 0/0/0 ; 0/9/0 ; 1/14/0 ; 3/12/0 ; 4/11/0 ; 1/14/0 ; 6/7/0 ; 1/0/0 ; 1/0/0 ; 4/0/0 ; 2/0/0 |
| 4 | overload | 0/0/0 ; 0/15/0 ; 3/12/0 ; 6/9/0 ; 1/14/0 ; 3/12/0 ; 4/2/0 ; 2/0/0 ; 4/0/0 ; 3/0/0 |
| 8 | overload | 0/0/0 ; 0/12/0 ; 3/12/0 ; 5/10/0 ; 0/15/0 ; 5/10/0 ; 3/1/0 ; 3/0/0 ; 5/0/0 ; 1/0/0 ; 1/0/4 |
| 16 | overload | 0/0/0 ; 1/2/0 ; 2/13/0 ; 5/10/0 ; 2/13/0 ; 4/11/0 ; 2/2/0 ; 1/0/8 ; 0/0/2 ; 0/0/5 ; 0/0/2 ; 0/0/4 ; 0/0/1 |
| 24 | overload | 0/0/0 ; 0/0/0 ; 1/4/0 ; 7/8/0 ; 0/15/0 ; 3/12/0 ; 5/5/0 ; 0/0/6 ; 0/0/11 ; 0/0/7 ; 0/0/3 ; 0/0/3 |
| 0 | mild | 0/0/0 ; 0/0/0 ; 1/6/0 ; 2/3/0 ; 5/1/0 ; 1/6/0 ; 5/1/0 ; 3/3/0 ; 0/5/0 ; 5/1/0 ; 4/4/0 ; 1/4/0 ; 4/1/0 ; 2/0/0 ; 4/0/0 |
| 2 | mild | 0/0/0 ; 0/0/0 ; 0/3/0 ; 4/3/0 ; 4/1/0 ; 0/6/0 ; 5/1/0 ; 4/2/0 ; 2/5/0 ; 4/3/0 ; 3/1/0 ; 2/5/0 ; 5/0/0 ; 3/0/0 ; 6/0/0 |
| 4 | mild | 0/0/0 ; 0/0/0 ; 3/3/0 ; 3/3/0 ; 2/3/0 ; 3/3/0 ; 5/3/0 ; 1/3/0 ; 3/3/0 ; 4/2/0 ; 3/3/0 ; 2/4/0 ; 3/1/0 ; 5/0/0 ; 4/0/0 |
| 8 | mild | 0/0/0 ; 0/0/0 ; 1/0/0 ; 6/2/0 ; 1/2/0 ; 3/4/0 ; 5/1/0 ; 1/5/0 ; 4/1/0 ; 3/3/0 ; 3/3/0 ; 3/4/0 ; 3/0/0 ; 2/0/0 ; 4/0/0 ; 3/0/0 ; 2/0/0 ; 3/0/0 |
| 16 | mild | 0/0/0 ; 0/0/0 ; 1/0/0 ; 4/0/0 ; 3/0/0 ; 3/0/0 ; 3/1/0 ; 2/3/0 ; 5/4/0 ; 2/1/0 ; 2/4/1 ; 2/2/4 ; 0/1/5 ; 0/0/3 ; 0/0/2 ; 1/0/5 ; 0/0/1 ; 0/0/4 ; 0/0/3 |
| 24 | mild | 0/0/0 ; 0/0/0 ; 2/0/0 ; 6/0/0 ; 1/0/0 ; 2/0/0 ; 5/0/0 ; 1/0/0 ; 5/2/0 ; 2/2/0 ; 0/5/6 ; 0/2/6 ; 0/0/6 ; 0/0/6 ; 0/0/4 ; 0/0/4 ; 0/0/1 ; 0/0/4 |

### A3. Gateway counters, cross-checked against Artillery

`admitted_total` and `admission_rejected_total` come from the gateway's `/debug/config` and are cumulative since that gateway deploy. Deltas are taken between snapshots. Each should equal Artillery's 200 plus 504 (admitted) and 429 (rejected). The first snapshot of a stack also includes one warm-up request.

| Buffer | Test | Snapshot base | Admitted (delta) | Rejected (delta) | Artillery 200+504 | Artillery 429 | Match |
|---|---|---|---|---|---|---|---|
| 0 | overload | config-b0 (before test) | 21 | 69 | 21 | 69 | yes |
| 0 | mild | config-b0-mild-start (re-deploy) | 37 | 35 | 37 | 35 | yes |
| 2 | overload | config-b2 (before test) | 23 | 67 | 23 | 67 | yes |
| 2 | mild | config-b2-mild-start (re-deploy) | 42 | 30 | 42 | 30 | yes |
| 4 | overload | config-b4 (before test) | 26 | 64 | 26 | 64 | yes |
| 4 | mild | config-b4-after-overload | 41 | 31 | 41 | 31 | yes |
| 8 | overload | config-b8 (before test) | 30 | 60 | 30 | 60 | yes |
| 8 | mild | config-b8-after-overload | 47 | 25 | 47 | 25 | yes |
| 16 | overload | config-b16 (before test) | 39 | 51 | 39 | 51 | yes |
| 16 | mild | config-b16-after-overload | 56 | 16 | 56 | 16 | yes |
| 24 | overload | config-b24 (before test) | 46 | 44 | 46 | 44 | yes |
| 24 | mild | config-b24-after-overload | 61 | 11 | 61 | 11 | yes |

## Part B: vCPU sizing investigation

Common gateway settings in every run (all 24 snapshots were identical apart from the cumulative counters): `safety_mode=off`, `admission_max_inflight=0` (admission off), `max_tokens_cap=256`, `auth_mode=optional`, `rate_limiter=NoopRateLimiter`, `inference_read_timeout_s=60`, `history_turns=4`, `alb_idle_timeout_s=120`, token budgets off. The gateway's `admitted_total` counter rose across runs (the gateway was not redeployed), so it is not meaningful per run.

### B1. Per-run configuration, hardware and cgroup readings

| Run | vCPU | Slots / threads / ctx | Extra | Host CPU | Sockets x cores x threads | NUMA nodes | CFS quota / period | nr_throttled before -> after | CPU steal during load | Notes |
|---|---|---|---|---|---|---|---|---|---|---|
| e0-8v-baseline | 8 | 8 / 8 threads / ctx 16384 | - | not captured | not captured | 3.7 | not captured | n/a -> n/a | not captured |  |
| e0b-8v-repeat | 8 | 8 / 8 / 16384 | - | AMD EPYC 9R14 | 1 x 8 x 1 | 7.5 | -1 / 100000 us | 0 -> 0 | 0.00% |  |
| e1-16v-baseline | 16 | 8 / 16 / 16384 | - | not captured | not captured | 6.7 | -1 / 100000 us | 0 -> 0 | not captured |  |
| e1b-16v-repeat | 16 | 8 / 16 / 16384 | - | AMD EPYC 7R13 Processor | 1 x 8 x 2 | 10.1 | -1 / 100000 us | 0 -> 0 | 0.00% |  |
| e2-16v-16slots | 16 | 16 / 16 / 32768 | FAILED: DNS outage during measurement | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 1 x 8 x 2 | 1 | -1 / 100000 us | 0 -> n/a | not captured | no throughput data |
| e2b-16v-16slots-rerun | 16 | 16 / 16 / 32768 | re-run of e2 | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 1 x 8 x 2 | 5.6 | -1 / 100000 us | 0 -> 0 | 0.00% |  |
| e3-16v-4slots | 16 | 4 / 16 / 8192 | - | Intel(R) Xeon(R) Platinum 8488C | 1 x 8 x 2 | 27.1 | -1 / 100000 us | 0 -> 0 | 0.00% |  |
| e4-16v-t8-tb16 | 16 | 8 / 8 / 16384 | `--threads-batch 16` | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 1 x 8 x 2 | 6.8 | -1 / 100000 us | 0 -> 0 | 0.00% |  |
| e5-16v-t16-tb8 | 16 | 8 / 16 / 16384 | `--threads-batch 8` | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 1 x 8 x 2 | 6.0 | -1 / 100000 us | 0 -> 0 | 0.01% |  |
| e6-16v-poll0 | 16 | 8 / 16 / 16384 | `--poll 0` | Intel(R) Xeon(R) Platinum 8488C | 1 x 8 x 2 | 19.2 | -1 / 100000 us | 0 -> 0 | 0.00% |  |
| e7-16v-strict | 16 | 8 / 16 / 16384 | `--cpu-strict 1` | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 1 x 8 x 2 | 6.7 | -1 / 100000 us | 0 -> 0 | 0.00% |  |
| e8-2x8v | 2 x 8 | 8 per task / 8 / 16384 | two tasks, 16 requests | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 1 x 4 x 2 | 7.4 | -1 / 100000 us | 0 -> 0 | 0.00% |  |

Hardware capture failed for e0 and e1 (a shell comment bug in the first capture command, fixed afterwards). e2 captured hardware but its throughput run failed.

### B2. Throughput results (`scripts/measure_throughput.py`, 5 repeats, 200 output tokens)

| Run | Single: tok/s | Single: TTFT ms | Single: sec/request | Full load: requests ok / failed | Full load: TTFT ms | Full load: tok/s per request | Full load: sec/request | Aggregate tok/s | Efficiency | Max sustainable req/s |
|---|---|---|---|---|---|---|---|---|---|---|
| e0-8v-baseline | 22.3 | 120 | 9.1 | 8 / 0 | 2716 | 3.7 | 57.0 | 28.0 | 16% | 0.14 |
| e0b-8v-repeat | 17.3 | 68 | 11.7 | 8 / 0 | 1227 | 7.5 | 28.1 | 56.7 | 41% | 0.28 |
| e1-16v-baseline | 36.4 | 84 | 5.6 | 8 / 0 | 1509 | 6.7 | 31.4 | 51.0 | 18% | 0.25 |
| e1b-16v-repeat | 27.6 | 70 | 7.4 | 8 / 0 | 1075 | 10.1 | 21.0 | 75.8 | 34% | 0.38 |
| e2-16v-16slots | no data | | | | | | | | | |
| e2b-16v-16slots-rerun | 37.0 | 84 | 5.5 | 16 / 0 | 8227 | 5.6 | 44.0 | 72.7 | 12% | 0.36 |
| e3-16v-4slots | 43.8 | 61 | 4.7 | 4 / 0 | 132 | 27.1 | 7.6 | 105.1 | 60% | 0.53 |
| e4-16v-t8-tb16 | 30.2 | 88 | 6.8 | 8 / 0 | 1654 | 6.8 | 31.2 | 51.1 | 21% | 0.26 |
| e5-16v-t16-tb8 | 35.6 | 95 | 5.8 | 8 / 0 | 1680 | 6.0 | 35.0 | 45.6 | 16% | 0.23 |
| e6-16v-poll0 | 40.6 | 58 | 5.1 | 8 / 0 | 605 | 19.2 | 11.1 | 143.2 | 44% | 0.72 |
| e7-16v-strict | 35.8 | 87 | 5.7 | 8 / 0 | 1525 | 6.7 | 31.3 | 51.0 | 18% | 0.26 |
| e8-2x8v | 24.2 | 86 | 8.5 | 16 / 0 | 1613 | 7.4 | 41.1 | 49.9 | 13% | 0.39 |

The per-run text captures behind this table (`throughput.txt`, `hardware.txt`, `cpustat-*.txt`, `llama-startup.txt`, `deploy.log`) and the driver `sweep.log` were compiled into Part C and deleted.


## Part C: supporting captures (replaces the generated .txt and .log files)

Compiled from the per-run text captures before they were deleted. Task IDs are the last path segment of the ECS task ARN. Only log lines belonging to the run's own task IDs are kept: each original `llama-startup.txt` was a 40-minute CloudWatch tail cut to its first 40 matching lines, so it also held lines from neighbouring runs and sometimes missed the run's own. Times in the driver logs are local (UTC-5); Artillery windows in Part A and the CloudWatch lines are UTC.

### C1. CPU detail per run (from `lscpu` over ECS Exec)

| Run | Vendor | Model name | Family / model / stepping | BogoMIPS | L1d / L2 / L3 | AVX2 | AVX-512F | AVX512 VNNI | AVX512 BF16 | AMX | AVX512 FP16 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| e0-8v-baseline | not captured |||||||||||
| e0b-8v-repeat | AuthenticAMD | AMD EPYC 9R14 | 25 / 17 / 1 | 5199.99 | 256 KiB (8 instances) / 8 MiB (8 instances) / 32 MiB (1 instance) | yes | yes | yes | yes | no | no |
| e1-16v-baseline | not captured |||||||||||
| e1b-16v-repeat | AuthenticAMD | AMD EPYC 7R13 Processor | 25 / 1 / 1 | 5300.00 | 256 KiB (8 instances) / 4 MiB (8 instances) / 32 MiB (1 instance) | yes | no | no | no | no | no |
| e2-16v-16slots | GenuineIntel | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 6 / 85 / 7 | 4999.98 | 256 KiB (8 instances) / 8 MiB (8 instances) / 35.8 MiB (1 instance) | yes | yes | no | no | no | no |
| e2b-16v-16slots-rerun | GenuineIntel | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 6 / 85 / 7 | 4999.99 | 256 KiB (8 instances) / 8 MiB (8 instances) / 35.8 MiB (1 instance) | yes | yes | no | no | no | no |
| e3-16v-4slots | GenuineIntel | Intel(R) Xeon(R) Platinum 8488C | 6 / 143 / 8 | 4800.00 | 384 KiB (8 instances) / 16 MiB (8 instances) / 105 MiB (1 instance) | yes | yes | yes | yes | yes (amx_bf16, amx_int8, amx_tile) | yes |
| e4-16v-t8-tb16 | GenuineIntel | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 6 / 85 / 7 | 4999.99 | 256 KiB (8 instances) / 8 MiB (8 instances) / 35.8 MiB (1 instance) | yes | yes | no | no | no | no |
| e5-16v-t16-tb8 | GenuineIntel | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 6 / 85 / 7 | 4999.98 | 256 KiB (8 instances) / 8 MiB (8 instances) / 35.8 MiB (1 instance) | yes | yes | no | no | no | no |
| e6-16v-poll0 | GenuineIntel | Intel(R) Xeon(R) Platinum 8488C | 6 / 143 / 8 | 4800.00 | 384 KiB (8 instances) / 16 MiB (8 instances) / 105 MiB (1 instance) | yes | yes | yes | yes | yes (amx_bf16, amx_int8, amx_tile) | yes |
| e7-16v-strict | GenuineIntel | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 6 / 85 / 7 | 4999.99 | 256 KiB (8 instances) / 8 MiB (8 instances) / 35.8 MiB (1 instance) | yes | yes | no | no | no | no |
| e8-2x8v | GenuineIntel | Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz | 6 / 85 / 7 | 4999.99 | 128 KiB (4 instances) / 4 MiB (4 instances) / 35.8 MiB (1 instance) | yes | yes | no | no | no | no |

### C2. Tasks and llama.cpp startup per run

| Run | Desired / running tasks | Task IDs | Startup lines (own tasks only) |
|---|---|---|---|
| e0-8v-baseline | 1 / 1 | f9522f35d170... | entrypoint: parallel=8 ctx_total=16384 ctx_per_slot=2048 threads=8<br>llama threadpool n_threads=8<br>n_slots=8 n_ctx_slot=2048 |
| e0b-8v-repeat | 1 / 1 | 9d377576aa0c... | not in the capture (log tail cut at 40 lines) |
| e1-16v-baseline | 1 / 1 | e130d927d3d4... | entrypoint: parallel=8 ctx_total=16384 ctx_per_slot=2048 threads=16<br>llama threadpool n_threads=16<br>n_slots=8 n_ctx_slot=2048 |
| e1b-16v-repeat | 1 / 1 | cb038df10172... | not in the capture (log tail cut at 40 lines) |
| e2-16v-16slots | 1 / 1 | 2f4b8c05cedd... | entrypoint: parallel=16 ctx_total=32768 ctx_per_slot=2048 threads=16<br>llama threadpool n_threads=16<br>n_slots=16 n_ctx_slot=2048 |
| e2b-16v-16slots-rerun | 1 / 1 | 4e21cf829eb2... | not in the capture (log tail cut at 40 lines) |
| e3-16v-4slots | 1 / 1 | 899543d5718a... | entrypoint: parallel=4 ctx_total=8192 ctx_per_slot=2048 threads=16<br>llama threadpool n_threads=16<br>n_slots=4 n_ctx_slot=2048 |
| e4-16v-t8-tb16 | 1 / 1 | 9fafb910afd8... | entrypoint: parallel=8 ctx_total=16384 ctx_per_slot=2048 threads=8<br>llama threadpool n_threads=8<br>n_slots=8 n_ctx_slot=2048 |
| e5-16v-t16-tb8 | 1 / 1 | a8ec899153c5... | entrypoint: parallel=8 ctx_total=16384 ctx_per_slot=2048 threads=16<br>llama threadpool n_threads=16<br>n_slots=8 n_ctx_slot=2048 |
| e6-16v-poll0 | 1 / 1 | df3431470cea... | entrypoint: parallel=8 ctx_total=16384 ctx_per_slot=2048 threads=16<br>llama threadpool n_threads=16<br>n_slots=8 n_ctx_slot=2048 |
| e7-16v-strict | 1 / 1 | af57d0521c53... | entrypoint: parallel=8 ctx_total=16384 ctx_per_slot=2048 threads=16 |
| e8-2x8v | 2 / 2 | 2ef27301c6c7..., 62efe0ff87bb... | not in the capture (log tail cut at 40 lines) |

### C3. Raw cgroup and /proc/stat readings (taken over ECS Exec on the first task, before and after the load run)

`/proc/stat` CPU line fields: user nice system idle iowait irq softirq steal guest guest_nice, in clock ticks. Steal % = delta(steal) / delta(total). cgroup v1 `cpu` controller: quota -1 means no CFS limit.

| Run | Quota / period (us) | nr_periods | nr_throttled | throttled_time | /proc/stat before | /proc/stat after |
|---|---|---|---|---|---|---|
| e0-8v-baseline | not captured | n/a -> n/a | n/a -> n/a | n/a -> n/a | not captured | not captured |
| e0b-8v-repeat | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 2000 0 1435 222340 2071 0 103 22 0 0 | 44685 0 1626 256913 2074 0 107 22 0 0 |
| e1-16v-baseline | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | not captured | not captured |
| e1b-16v-repeat | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 3752 0 2253 916936 2145 0 127 12 0 0 | 96875 0 2514 934892 2146 0 143 17 0 0 |
| e2-16v-16slots | -1 / 100000 | 0 -> n/a | 0 -> n/a | 0 -> n/a | 4550 0 1706 481681 2287 0 68 64 0 0 | not captured |
| e2b-16v-16slots-rerun | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 4436 0 1606 520207 2259 0 77 33 0 0 | 115126 0 1904 541961 2260 0 85 36 0 0 |
| e3-16v-4slots | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 2738 0 1363 849778 2228 0 702 14 0 0 | 52092 0 1536 868567 2229 0 725 14 0 0 |
| e4-16v-t8-tb16 | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 4245 0 1652 421764 2275 0 82 23 0 0 | 80590 0 1867 468689 2278 0 89 24 0 0 |
| e5-16v-t16-tb8 | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 3869 0 1643 676165 2281 0 72 48 0 0 | 77353 0 1875 724122 2283 0 78 58 0 0 |
| e6-16v-poll0 | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 3051 0 1524 756502 2230 0 723 13 0 0 | 60344 0 1725 776487 2231 0 748 14 0 0 |
| e7-16v-strict | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 4488 0 1615 420495 2371 0 88 23 0 0 | 99353 0 1848 439960 2371 0 96 23 0 0 |
| e8-2x8v | -1 / 100000 | 0 -> 0 | 0 -> 0 | 0 -> 0 | 4120 0 1883 655516 2238 0 107 22 0 0 | 55380 0 2054 698852 2241 0 110 22 0 0 |

e0 and e1 have no `/proc/stat` (capture failed); e2 has only the before-load reading (the after-load exec failed during the DNS outage).

### C4. Deploy durations and run timelines

CDK `Total time` from each deploy log. Deploys build and push the gateway image and wait for CloudFormation.

| Deploy | Total time (s) | Note |
|---|---|---|
| buffer sweep: b0-rerun | 161.13 |  |
| buffer sweep: b0 | 162.5 |  |
| buffer sweep: b16 | 203.04 |  |
| buffer sweep: b2-rerun | 207.26 |  |
| buffer sweep: b24 | 167.39 |  |
| buffer sweep: b4 | 202.96 |  |
| buffer sweep: b8 | 167.33 |  |
| buffer sweep: initial | 395.11 |  |
| vCPU sweep: e0-8v-baseline | 387.27 |  |
| vCPU sweep: e0b-8v-repeat | 205.67 |  |
| vCPU sweep: e1-16v-baseline | 5.75 | no-op: the config had already been applied by the earlier aborted attempt |
| vCPU sweep: e1b-16v-repeat | 205.96 |  |
| vCPU sweep: e2-16v-16slots | 6.72 | no-op: the config had already been applied by the earlier aborted attempt |
| vCPU sweep: e2b-16v-16slots-rerun | 166.18 |  |
| vCPU sweep: e3-16v-4slots | 596.85 |  |
| vCPU sweep: e4-16v-t8-tb16 | 598.18 |  |
| vCPU sweep: e5-16v-t16-tb8 | 536.57 |  |
| vCPU sweep: e6-16v-poll0 | 173.6 |  |
| vCPU sweep: e7-16v-strict | 480.21 |  |
| vCPU sweep: e8-2x8v | 247.86 |  |

Driver timelines (`sweep.log`, local time UTC-5). Throughput dumps in the log duplicate Part B and are omitted.

**Buffer sweep**

```
=== buffer=2 limit=10 13:53:45
done buffer=2 13:55:23
=== buffer=0 limit=8 13:55:23
done buffer=0 13:59:36
=== buffer=4 limit=12 13:59:36
done buffer=4 14:07:20
=== buffer=8 limit=16 14:07:20
done buffer=8 14:15:05
=== buffer=16 limit=24 14:15:05
done buffer=16 14:24:15
=== buffer=24 limit=32 14:24:15
done buffer=24 14:33:00
ALLDONE
```

**vCPU sweep**

```
[17:12:24] === e0-8v-baseline cpu=8192 mem=16384 threads=8 slots=8 ctx=16384 count=1 extra=''
[17:12:25] deploy
[17:18:57] waiting for model to serve
[17:19:32] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/f9522f35d170474aac997e1d21d89ca0
[17:19:38] measure_throughput (slots=8)
[17:21:26] done e0-8v-baseline
[17:21:26] === e1-16v-baseline cpu=16384 mem=32768 threads=16 slots=8 ctx=16384 count=1 extra=''
[17:21:28] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[17:21:45] deploy
[17:25:10] === e1-16v-baseline cpu=16384 mem=32768 threads=16 slots=8 ctx=16384 count=1 extra=''
[17:25:12] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[17:25:29] deploy
[17:25:39] desiredCount=0, setting 1
[17:25:40] waiting for model to serve
[17:32:30] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/e130d927d3d445dd8c5cc53b06add52e
[17:32:53] measure_throughput (slots=8)
[17:34:04] done e1-16v-baseline
[17:34:04] === e2-16v-16slots cpu=16384 mem=32768 threads=16 slots=16 ctx=32768 count=1 extra=''
[17:34:07] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[17:34:24] deploy
[17:42:33] === e2-16v-16slots cpu=16384 mem=32768 threads=16 slots=16 ctx=32768 count=1 extra=''
[17:42:35] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[17:42:53] deploy
[17:43:04] desiredCount=0, setting 1
[17:43:05] waiting for model to serve
[17:50:12] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/2f4b8c05cedd45709c7d836a74d546d7
[17:56:20] measure_throughput (slots=16)
[17:56:32] done e2-16v-16slots
[17:56:32] === e3-16v-4slots cpu=16384 mem=32768 threads=16 slots=4 ctx=8192 count=1 extra=''
[17:56:34] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[17:56:51] deploy
[18:06:52] waiting for model to serve
[18:07:25] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/899543d5718a4a78815c00f68c057a8a
[18:07:48] measure_throughput (slots=4)
[18:08:31] done e3-16v-4slots
[18:08:31] === e4-16v-t8-tb16 cpu=16384 mem=32768 threads=8 slots=8 ctx=16384 count=1 extra='--threads-batch 16'
[18:08:33] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[18:08:51] deploy
[18:18:54] waiting for model to serve
[18:19:28] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/9fafb910afd84409b8a2f9ca0ee2cc7f
[18:19:52] measure_throughput (slots=8)
[18:21:09] done e4-16v-t8-tb16
[18:21:09] === e5-16v-t16-tb8 cpu=16384 mem=32768 threads=16 slots=8 ctx=16384 count=1 extra='--threads-batch 8'
[18:21:11] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[18:21:29] deploy
[18:30:30] waiting for model to serve
[18:31:04] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/a8ec899153c544009d7cc1b6bea3a12b
[18:31:33] measure_throughput (slots=8)
[18:32:50] done e5-16v-t16-tb8
[18:32:50] === e6-16v-poll0 cpu=16384 mem=32768 threads=16 slots=8 ctx=16384 count=1 extra='--poll 0'
[18:32:52] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[18:32:54] deploy
[18:35:52] waiting for model to serve
[18:36:25] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/df3431470cea4e9a87d656964f6a5426
[18:37:00] measure_throughput (slots=8)
[18:37:49] done e6-16v-poll0
[18:37:49] === e7-16v-strict cpu=16384 mem=32768 threads=16 slots=8 ctx=16384 count=1 extra='--cpu-strict 1'
[18:37:51] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[18:38:08] deploy
[18:46:13] waiting for model to serve
[18:46:46] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/af57d0521c534a3fa9cbaacb64c92edf
[18:47:08] measure_throughput (slots=8)
[18:48:20] done e7-16v-strict
[18:48:20] === e8-2x8v cpu=8192 mem=16384 threads=8 slots=8 ctx=16384 count=2 extra=''
[18:48:22] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[18:48:23] deploy
[18:52:34] waiting for model to serve
[18:54:39] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/2ef27301c6c74a60ad811ba8bbab5596
[18:55:01] measure_throughput (slots=16)
[18:57:00] done e8-2x8v
[18:57:00] === e1b-16v-repeat cpu=16384 mem=32768 threads=16 slots=8 ctx=16384 count=1 extra=''
[18:57:02] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[18:57:19] deploy
[19:00:48] waiting for model to serve
[19:01:21] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/cb038df1017248739e1392d4aefea89c
[19:01:50] measure_throughput (slots=8)
[19:02:59] done e1b-16v-repeat
[19:02:59] === e0b-8v-repeat cpu=8192 mem=16384 threads=8 slots=8 ctx=16384 count=1 extra=''
[19:03:01] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[19:03:18] deploy
[19:06:47] waiting for model to serve
[19:07:20] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/9d377576aa0c46ff964a6cee26bd6aa5
[19:07:49] measure_throughput (slots=8)
[19:09:28] done e0b-8v-repeat
[19:09:28] ALLDONE
[19:13:35] === e2b-16v-16slots-rerun cpu=16384 mem=32768 threads=16 slots=16 ctx=32768 count=1 extra=''
[19:13:36] scale LlmServingStack-InferenceService1C7A7625-ywyiKdbW0q2x to 0 (quota: replacement tasks start before old ones stop)
[19:13:53] deploy
[19:16:43] waiting for model to serve
[19:17:16] hardware snapshot on arn:aws:ecs:us-east-1:640012953662:task/LlmServingStack-ClusterEB0386A7-VUmQ9N2LMEbx/4e21cf829eb24ddba9028417c06db025
[19:17:51] measure_throughput (slots=16)
[19:19:14] done e2b-16v-16slots-rerun
[19:19:14] ALLDONE
```

In the vCPU log, the first `e1-16v-baseline` entry (17:21) and the first `e2-16v-16slots` entry (17:34) were aborted when the driver was stopped to fix capture bugs. The second `e1` entry produced the 51.0 tok/s result, and the second `e2` entry (17:42) is the run that hit the DNS outage (re-run as e2b). `e0-8v-baseline` has a single entry and produced the 28.0 tok/s result. In the buffer-sweep log, the mild tests for b0 and b2 failed on a wrong `prompts.csv` path and were re-run at the end on a fresh deploy of each.



## Part D: same-CPU sampling follow-up (17 December 2026)

Compiled from the per-draw output of `scripts/measure_throughput.py` (5 repeats, 200 output tokens, `--slots 8`) and `lscpu` over ECS Exec. Config for every draw: 8 slots, ctx 16384, default `--poll`, threads = vCPU count, gateway flags as in Part B (`safety_mode=off`, rate limits off, `admission_max_inflight=0`, `max_tokens_cap=256`, `alb_idle_timeout_s=120`). 8 vCPU = 8192 CPU units / 16384 MiB; 16 vCPU = 16384 CPU units / 32768 MiB. Draw order is chronological. Task IDs are the first 12 characters of the ECS task ID. cgroup, steal and llama.cpp startup lines were not captured in this round. "Cores x threads" is as reported by `lscpu` (cores per socket x threads per core).

### D1. 8 vCPU draws (7 draws, each a force-replaced task)

| Draw | Task | Host CPU | Cores x threads | AMX | Aggregate tok/s | Single tok/s | Eff. | TTFT full load (ms) | Sec/request full load |
|---|---|---|---|---|---|---|---|---|---|
| 1 | ff1378696e9c | Intel Xeon Platinum 8259CL | 4 x 2 | no | 27.7 | 22.3 | 16% | 3318 | 57.6 |
| 2 | e32b778b9004 | Intel Xeon Platinum 8488C | 4 x 2 | yes | 86.9 | 24.3 | 45% | 1219 | 18.3 |
| 3 | a8a960fac7f3 | Intel Xeon Platinum 8259CL | 4 x 2 | no | 29.1 | 22.8 | 16% | 3367 | 54.9 |
| 4 | 69b24e956132 | Intel Xeon Platinum 8488C | 4 x 2 | yes | 93.9 | 24.6 | 48% | 1075 | 16.9 |
| 5 | 37077a2d5936 | Intel Xeon 6975P-C | 4 x 2 | yes | 107.4 | 27.4 | 49% | 878 | 14.8 |
| 6 | 5471f3930000 | Intel Xeon Platinum 8488C | 4 x 2 | yes | 81.4 | 23.4 | 43% | 1295 | 19.5 |
| 7 | b114e1767a80 | AMD EPYC 9R14 | 8 x 1 | no | 55.2 | 16.1 | 43% | 1445 | 28.9 |

Draw 1's CPU was read interactively (not saved to a file); its throughput output was saved. A draw 4 attempt was killed by a session restart before finishing and was repeated as draw 4 above (task shown is the completed one).

### D2. 16 vCPU draws (13 draws, each a fresh task from scaling the service 0 then 1; draws 7-13 came from a loop that stopped after one hour)

| Draw | Task | Host CPU | Cores x threads | AMX | Aggregate tok/s | Single tok/s | Eff. | TTFT full load (ms) | Sec/request full load |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 613b075dada3 | Intel Xeon Platinum 8259CL | 8 x 2 | no | 50.5 | 36.3 | 17% | 1802 | 31.7 |
| 2 | 0703c3eaae72 | Intel Xeon Platinum 8259CL | 8 x 2 | no | 50.8 | 36.8 | 17% | 1801 | 31.4 |
| 3 | 19beb79aa66d | not captured | not captured | not captured | 73.6 | 27.7 | 33% | 1263 | 21.7 |
| 4 | 690d89008cbb | AMD EPYC 7R13 | 8 x 2 | no | 73.3 | 27.4 | 34% | 1271 | 21.7 |
| 5 | 42ed553d3d90 | Intel Xeon Platinum 8259CL | 8 x 2 | no | 50.1 | 35.9 | 17% | 1793 | 31.9 |
| 6 | 6c84b21a5421 | Intel Xeon Platinum 8259CL | 8 x 2 | no | 50.2 | 36.6 | 17% | 1813 | 31.8 |
| 7 | d9a86dd12951 | not captured | not captured | not captured | 50.5 | 34.7 | 18% | 1833 | 31.6 |
| 8 | 38fb0e09f559 | not captured | not captured | not captured | 50.6 | 35.8 | 18% | 1839 | 31.6 |
| 9 | 06122081343e | Intel Xeon Platinum 8259CL | 8 x 2 | no | 49.9 | 36.9 | 17% | 1780 | 32.0 |
| 10 | f36d39768d9f | Intel Xeon Platinum 8259CL | 8 x 2 | no | 50.5 | 36.5 | 17% | 1799 | 31.6 |
| 11 | 9a512c17e2dc | Intel Xeon Platinum 8259CL | 8 x 2 | no | 48.5 | 36.8 | 16% | 1808 | 32.9 |
| 12 | 4c72918b494e | not captured | not captured | not captured | no data | no data | no data | no data | no data |
| 13 | 4c72918b494e | Intel Xeon Platinum 8259CL | 8 x 2 | no | 50.6 | 36.6 | 17% | 1784 | 31.5 |

Draws 3, 7 and 8 have no CPU capture (the `lscpu` exec call returned no model line). Draw 12 produced no throughput data and shows the same task ID as draw 13, so draws 12 and 13 may be the same task; treat draw 13 as the only measurement of that task.

### D3. Summary by host CPU (captured draws only)

| Host CPU | 8 vCPU: n, aggregate tok/s range | 16 vCPU: n, aggregate tok/s range |
|---|---|---|
| Intel Xeon 8259CL | 2, 27.7-29.1 | 8, 48.5-50.8 |
| Intel Xeon 8488C | 3, 81.4-93.9 | 0 (first round only, see Part B) |
| Intel Xeon 6975P-C | 1, 107.4 | 0 |
| AMD EPYC 9R14 | 1, 55.2 | 0 |
| AMD EPYC 7R13 | 0 | 1, 73.3 |
