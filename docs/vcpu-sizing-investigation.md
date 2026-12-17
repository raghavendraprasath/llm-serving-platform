# Why did 16 vCPUs underperform 8 vCPUs? Investigation

Measured with `scripts/measure_throughput.py` (5 repeats, 200 output tokens, `--slots` = deployed slots) against the deployed gateway, us-east-1, December 2026. Follow-up to `docs/inference-sizing-sweep.md`, finding 5.

## Short answer

**The earlier 16 vCPU deficit is probably not a vCPU-count effect.** Fargate puts each new task on a randomly chosen host, and the hosts differ a lot: four different CPU models showed up in 11 runs. Throughput followed the CPU model much more than the vCPU count, thread settings or slot count. Every tuning flag I tried on the slow CPU made no difference.

What is **not** established: a clean 8 vCPU vs 16 vCPU comparison on the *same* CPU model. I never got an 8 vCPU task on an Intel 8259CL or 8488C, so the original claim ("16 vCPU is slower than 8 vCPU") is neither confirmed nor refuted. See "What is still open".

## Results

All rows: 8 slots / 16384 ctx unless noted. "Eff." = aggregate / (slots x single).

| Run | vCPU | Host CPU | Config change | Aggregate tok/s | Single tok/s | Eff. | TTFT full load (ms) |
|---|---|---|---|---|---|---|---|
| e0 | 8 | not captured | baseline | 28.0 | 22.3 | 16% | 2716 |
| e0b | 8 | AMD EPYC 9R14 | repeat | 56.7 | 17.3 | 41% | 1227 |
| e1 | 16 | not captured | baseline | 51.0 | 36.4 | 18% | 1509 |
| e1b | 16 | AMD EPYC 7R13 | repeat | 75.8 | 27.6 | 34% | 1075 |
| e2b | 16 | Intel Xeon 8259CL | 16 slots, 32768 ctx | 72.7 | 37.0 | 12% | 8227 |
| e3 | 16 | Intel Xeon 8488C | 4 slots, 8192 ctx | **105.1** | 43.8 | 60% | 132 |
| e4 | 16 | Intel Xeon 8259CL | threads 8, `--threads-batch 16` | 51.1 | 30.2 | 21% | 1654 |
| e5 | 16 | Intel Xeon 8259CL | `--threads-batch 8` | 45.6 | 35.6 | 16% | 1680 |
| e6 | 16 | Intel Xeon 8488C | `--poll 0` | **143.2** | 40.6 | 44% | 605 |
| e7 | 16 | Intel Xeon 8259CL | `--cpu-strict 1` | 51.0 | 35.8 | 18% | 1525 |
| e8 | 2 x 8 | Intel Xeon 8259CL (one task checked) | two tasks, 16 requests | 49.9 | 24.2 | 13% | 1613 |

The older Sizing Sweep (`inference-sizing-sweep.md`) measured 8 vCPU / 8 slots at 96-111 tok/s and 16 vCPU / 8 slots at 47-55.

## Findings

1. **The host CPU varies per task and dominates the result.** Models seen: Intel Xeon Platinum 8259CL (Cascade Lake), Intel Xeon Platinum 8488C (Sapphire Rapids), AMD EPYC 7R13 and AMD EPYC 9R14. Fargate offers no way to choose one. This also explains the noise the original sweep noted (up to 50% between tasks with identical settings).
2. **On the 8259CL, nothing I changed helped.** Four 16 vCPU runs at 8 slots (e4, e5, e7, plus the earlier baseline) all landed at 46-51 tok/s whatever the thread count, `--threads-batch` or CPU pinning. Thread overhead and CPU affinity are ruled out as the cause on that CPU.
3. **The 8488C was 2-3x faster.** 105 tok/s at 4 slots and 143 tok/s at 8 slots with `--poll 0`. The 8488C (Sapphire Rapids) is a newer generation than the 8259CL (Cascade Lake). I did not verify which instruction set the faster run used, so the reason is still unconfirmed.
4. **More slots helped on the slow CPU.** At 16 slots the 8259CL reached 72.7 tok/s, against about 51 at 8 slots. The cost was time to first token of 8.2 s under full load.
5. **Not throttling, not steal.** `cpu.cfs_quota_us` is -1 and `nr_throttled` stayed 0 in the 11 runs that have cgroup data (e0 has none). CPU steal time was 0.00-0.01% during the 9 load runs with a `/proc/stat` capture (e0, e1 and the failed e2 have none). This rules out the cgroup-quota and noisy-neighbour (steal) explanations.
6. **No NUMA effect visible.** Every 16 vCPU task reported 1 socket, 8 cores x 2 threads and 1 NUMA node. Cross-socket traffic cannot explain the gap.
7. **Two 8 vCPU tasks did not double throughput** (e8: 49.9 tok/s for 16 requests, one task on the slow 8259CL). With one task on a slow CPU this does not test the "scale out vs scale up" question fairly.
8. **The 8 vCPU baseline itself is not stable.** Two 8 vCPU tasks gave 28.0 and 56.7 tok/s, against 96-111 in the older sweep.

## What is still open

- **The core question.** 8 vCPU and 16 vCPU were never both measured on the same CPU model. To settle it, each size needs a run on the 8259CL and on the 8488C (re-deploying until the host lottery delivers them).
- **`--poll 0`.** e6 (143 tok/s) ran on the 8488C with `--poll 0`, but there is no 8488C run at 8 slots with the default poll to compare it with, so its effect is not isolated.
- **What differs between the CPUs.** The captured CPU flags (Part C1 of the data file) show the 8488C is the only model with AMX (`amx_bf16`, `amx_int8`, `amx_tile`) and also has AVX-512 VNNI, BF16 and FP16. The 8259CL has AVX-512F but none of those. The AMD 9R14 has AVX-512 VNNI and BF16 but no AMX. That fits the 8488C being fastest, but it does not prove it: I did not capture which llama.cpp CPU backend each task loaded, and the AMD 9R14 (no AMX) was slower than the 8259CL at 8 vCPU.
- **Two runs have no CPU model** (e0, e1). The hardware capture failed for them because of a shell bug, since fixed.
- **One sample per config**, so small differences (for example 45.6 against 51.0) are noise.

## Method and caveats

- Each config is a separate CDK deploy of the inference service only. The service was scaled to 0 before each deploy because the 30 vCPU Fargate quota cannot hold two 16 vCPU tasks. Every config therefore ran on a fresh host.
- Common flags: `rate_limit_*_tokens_per_min=0`, `safety_mode=off`, `max_tokens_cap=256`, `alb_idle_timeout_s=120`, `admission_max_inflight=0`.
- Per task I captured `lscpu`, the cgroup CPU files and `/proc/stat` over ECS Exec, before and after the load run, plus the llama.cpp startup log.
- e2 first failed because the client machine lost DNS during the measurement. It was re-run as e2b.
- `cdk/stack.py` gained one setting, `inference_extra_args` (default empty), passed to llama-server as `LLAMA_EXTRA_ARGS`. It is uncommitted on the `storage-sweep-test` branch.
- The stack was destroyed after the sweep. The model bucket was left in place.

## Raw data

All raw data from this sweep is compiled in `docs/sweep-run-data.md`: Part B has the per-run configuration, CPU model, topology, cgroup quota, `nr_throttled`, steal time and the full throughput table; Part C has the CPU flags (AVX2, AVX-512, VNNI, BF16, AMX), task IDs and llama.cpp startup lines, raw `/proc/stat` and cgroup readings, deploy durations and the driver timeline. The generated JSON, text and log files were deleted after compiling, and `load-test/vcpu-sweep/` no longer exists.

## Suggested follow-up

Re-roll 8 vCPU / 8 slots until it lands on an 8488C and on an 8259CL, and do the same for 16 vCPU / 8 slots on the 8488C with the default poll, about 4-6 deploys at roughly 13 minutes and $0.20 each. That would give a like-for-like answer.
