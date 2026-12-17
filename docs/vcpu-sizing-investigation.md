# Why did 16 vCPUs underperform 8 vCPUs? Investigation

Measured with `scripts/measure_throughput.py` (5 repeats, 200 output tokens, `--slots` = deployed slots) against the deployed gateway, us-east-1, December 2026. Follow-up to `docs/inference-sizing-sweep.md`, finding 5.

## Short answer

**The 16 vCPU deficit is a host-CPU effect, not a vCPU-count effect.** Fargate puts each new task on a randomly chosen host, and the hosts differ a lot: five CPU models showed up across the two rounds (Intel 8259CL, 8488C and 6975P-C; AMD EPYC 7R13 and 9R14). Throughput followed the CPU model much more than the vCPU count, thread settings or slot count.

The follow-up round (17 December, "Follow-up: same-CPU sampling" below) settled the like-for-like question for one CPU:

- **On the same Intel 8259CL, 16 vCPU is about 1.8x faster than 8 vCPU** at 8 slots (about 50 tok/s against about 28, 8 confirmed 16 vCPU draws and 2 8 vCPU draws).
- **The older "8 vCPU wins at 96-111 tok/s" claim is reproducible, but only on AMX-capable Intel hosts.** 8 vCPU reached 81-94 tok/s on the Xeon 8488C (3 draws) and 107 on the Xeon 6975P-C (1 draw), but 28-29 on the 8259CL and 55 on the AMD EPYC 9R14.
- **16 vCPU tasks almost never landed on an AMX host.** Across both rounds, 2 of 16 captured 16 vCPU draws were on an 8488C (both in the first round); 8 vCPU tasks were on an AMX host in 4 of 9 captured draws. In practice, "8 vCPU beats 16 vCPU" shows up on Fargate because of which hosts each size tends to get, not because fewer vCPUs are faster.

What is **not** established: 16 vCPU vs 8 vCPU on an AMX host at the default `--poll`. I did not draw a 16 vCPU task on an AMX host in the follow-up (see "What is still open"), and the `--poll 0` follow-up was not run.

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

The older Sizing Sweep (`inference-sizing-sweep.md`) measured 8 vCPU / 8 slots at 96-111 tok/s and 16 vCPU / 8 slots at 47-55. The host CPU was not recorded for those runs, so I cannot say which hosts they were on.

## Follow-up: same-CPU sampling (17 December 2026)

Goal: get 8 vCPU and 16 vCPU numbers on the *same* host CPU, because the first round never did. Config for every draw: 8 slots, 16384 ctx, default `--poll`, threads = vCPU count, the same common flags as above. Each draw is a fresh Fargate task: 8 vCPU draws were force-replaced in place, 16 vCPU draws were cycled through desired count 0 then 1 (two 16 vCPU tasks would exceed the 30 vCPU quota). `lscpu` was captured over ECS Exec before each load run. Per-draw values are in `docs/sweep-run-data.md`, Part D.

Aggregate tok/s at 8 slots, default poll, by host CPU (every draw listed, none dropped):

| Host CPU | AMX | 8 vCPU draws | 16 vCPU draws |
|---|---|---|---|
| Intel Xeon 6975P-C | yes | 107.4 | none |
| Intel Xeon 8488C | yes | 86.9, 93.9, 81.4 | none at default poll (first round: 105.1 at 4 slots; 143.2 with `--poll 0`) |
| AMD EPYC 9R14 | no | 55.2 (first round: 56.7) | none |
| AMD EPYC 7R13 | no | none | 73.3 (first round: 75.8) |
| Intel Xeon 8259CL | no | 27.7, 29.1 | 50.1, 50.2, 50.5, 50.5, 50.6, 50.8, 49.9, 48.5 |

Draws without a captured CPU model: 16 vCPU samples 3 (73.6 tok/s), 7 (50.5) and 8 (50.6). Their throughput matches the EPYC 7R13 and 8259CL rows, but I did not confirm it, so they are not counted in the table. 16 vCPU sample 12 produced no throughput data (the loop was cut off). 8 vCPU sample 1's CPU was read interactively (8259CL, 4 cores x 2 threads), not saved to a file.

Scaling efficiency is a property of the CPU, not the vCPU count: on the 8259CL both sizes sit at 16% (8 vCPU) and 16-17% (16 vCPU), while the AMX hosts at 8 vCPU reach 43-49%. Single-request speed does scale with vCPUs on the 8259CL (22-23 tok/s at 8 vCPU, 35-37 at 16 vCPU).

## Findings

1. **The host CPU varies per task and dominates the result.** Models seen: Intel Xeon Platinum 8259CL (Cascade Lake), Intel Xeon Platinum 8488C (Sapphire Rapids), AMD EPYC 7R13 and AMD EPYC 9R14. Fargate offers no way to choose one. This also explains the noise the original sweep noted (up to 50% between tasks with identical settings).
2. **On the 8259CL, nothing I changed helped.** Four 16 vCPU runs at 8 slots (e4, e5, e7, plus the earlier baseline) all landed at 46-51 tok/s whatever the thread count, `--threads-batch` or CPU pinning. Thread overhead and CPU affinity are ruled out as the cause on that CPU.
3. **The 8488C was 2-3x faster.** 105 tok/s at 4 slots and 143 tok/s at 8 slots with `--poll 0`. The 8488C (Sapphire Rapids) is a newer generation than the 8259CL (Cascade Lake). I did not verify which instruction set the faster run used, so the reason is still unconfirmed.
4. **More slots helped on the slow CPU.** At 16 slots the 8259CL reached 72.7 tok/s, against about 51 at 8 slots. The cost was time to first token of 8.2 s under full load.
5. **Not throttling, not steal.** `cpu.cfs_quota_us` is -1 and `nr_throttled` stayed 0 in the 11 runs that have cgroup data (e0 has none). CPU steal time was 0.00-0.01% during the 9 load runs with a `/proc/stat` capture (e0, e1 and the failed e2 have none). This rules out the cgroup-quota and noisy-neighbour (steal) explanations.
6. **No NUMA effect visible.** Every 16 vCPU task reported 1 socket, 8 cores x 2 threads and 1 NUMA node. Cross-socket traffic cannot explain the gap.
7. **Two 8 vCPU tasks did not double throughput** (e8: 49.9 tok/s for 16 requests, one task on the slow 8259CL). With one task on a slow CPU this does not test the "scale out vs scale up" question fairly.
8. **The 8 vCPU baseline itself is not stable.** Two 8 vCPU tasks gave 28.0 and 56.7 tok/s in the first round, against 96-111 in the older sweep. The follow-up explains this: 9 captured 8 vCPU draws ranged from 27.7 to 107.4 tok/s purely by host CPU.
9. **On the same CPU, more vCPUs is faster (follow-up).** On the 8259CL, 8 vCPU gave 27.7-29.1 tok/s and 16 vCPU gave 48.5-50.8 across 8 confirmed draws, about 1.8x. The 16 vCPU figure is very stable on that CPU (spread of 2.3 tok/s), so it is a per-CPU constant, not noise. This is the Little's Law result you would expect: with slots fixed at 8, a higher service rate lowers seconds per request (57 s at 8 vCPU, 32 s at 16 vCPU).
10. **The 96-111 tok/s claim reproduces on AMX hosts only (follow-up).** 8 vCPU / 8 slots gave 81.4-93.9 on the 8488C (3 draws) and 107.4 on the 6975P-C (1 draw). It did not reproduce on the 8259CL (27.7, 29.1) or the AMD EPYC 9R14 (55.2). The older sweep did not record the CPU, so I cannot confirm those runs were on AMX hosts, only that such hosts produce those numbers.
11. **16 vCPU tasks rarely get AMX hosts.** Across both rounds 16 vCPU tasks have 16 draws with a captured CPU model: 12 were the 8259CL (4 in the first round, 8 in the follow-up), 2 the EPYC 7R13 (1 and 1) and only 2 the 8488C (both first round, e3 and e6). The follow-up's 9 captured draws had no AMX host at all. For comparison, 4 of 9 captured 8 vCPU draws were AMX hosts. A targeted loop of 7 more draws (draws 7-13, stopped at its one-hour limit) found none among the 4 that had a CPU capture. Why larger tasks land on older hosts is unverified: Fargate does not document host placement, and a third-party report ([Classmethod](https://dev.classmethod.jp/articles/fargate-32vcpu-host-generation/)) only shows that several host generations coexist.
12. **Topology differs with size.** 8 vCPU tasks reported 4 cores x 2 threads on Intel and 8 cores x 1 thread on the EPYC 9R14. 16 vCPU tasks reported 8 cores x 2 threads. All 16 vCPU tasks are therefore 8 physical cores with SMT, which the first round's flag tests (threads, `--threads-batch`, `--cpu-strict`) did not change.

## What is still open

- **16 vCPU vs 8 vCPU on an AMX host at the default poll.** Never measured. If 16 vCPU gives well above 94 tok/s there, 16 vCPU wins on every CPU; if not, 8 vCPU may genuinely win on fast hosts. The first round's two 16 vCPU AMX runs are not clean comparisons (105.1 was at 4 slots, 143.2 used `--poll 0`).
- **`--poll 0`.** Not re-run in the follow-up. e6 (143 tok/s) ran on the 8488C with `--poll 0`, but the follow-up's 8 vCPU 8488C draws (81-94) were at the default poll with a different vCPU count, so the effect of the flag is still not isolated.
- **What differs between the CPUs.** The captured CPU flags (Part C1 of the data file) show the 8488C is the only model with AMX (`amx_bf16`, `amx_int8`, `amx_tile`) and also has AVX-512 VNNI, BF16 and FP16. The 8259CL has AVX-512F but none of those. The AMD 9R14 has AVX-512 VNNI and BF16 but no AMX. That fits the 8488C being fastest, but it does not prove it: I did not capture which llama.cpp CPU backend each task loaded, and the AMD 9R14 (no AMX) was slower than the 8259CL at 8 vCPU.
- **Two first-round runs have no CPU model** (e0, e1). The hardware capture failed for them because of a shell bug, since fixed. In the follow-up, three 16 vCPU draws (samples 3, 7, 8) also lack a CPU capture.
- **Sample sizes.** The 8259CL at 16 vCPU has 8 confirmed draws, but every other CPU/size cell has 1-3, so differences between those cells (for example 81.4 against 93.9 on the 8488C) are noise-level.
- **The host mix is not a random sample of the fleet.** The last loop of 16 vCPU draws was a targeted search for an AMX host, so it should not be used to estimate how often each CPU appears. All draws are reported, none dropped, but the draw counts are not frequencies.
- **Not captured in the follow-up:** cgroup quota, `nr_throttled`, steal time and llama.cpp startup lines. The first round already ruled out throttling and steal, but the follow-up did not re-check them.

## Method and caveats

- Each config is a separate CDK deploy of the inference service only. The service was scaled to 0 before each deploy because the 30 vCPU Fargate quota cannot hold two 16 vCPU tasks. Every config therefore ran on a fresh host.
- Common flags: `rate_limit_*_tokens_per_min=0`, `safety_mode=off`, `max_tokens_cap=256`, `alb_idle_timeout_s=120`, `admission_max_inflight=0`.
- Per task I captured `lscpu`, the cgroup CPU files and `/proc/stat` over ECS Exec, before and after the load run, plus the llama.cpp startup log.
- e2 first failed because the client machine lost DNS during the measurement. It was re-run as e2b.
- `cdk/stack.py` gained one setting, `inference_extra_args` (default empty), passed to llama-server as `LLAMA_EXTRA_ARGS`. The first round's version of this change was uncommitted on the `storage-sweep-test` branch and was no longer in the file by the follow-up, so it was re-added on 17 December (still uncommitted).
- The stack was destroyed after the first round. The follow-up reused a stack that was already deployed at the demo defaults, redeployed with the common measurement flags above, and ran the 16 vCPU configuration (16384 CPU units, 32768 MiB, 16 threads) after scaling the service to 0. On 17 December the stack was then redeployed with no context overrides, which returned it to the `cdk/stack.py` defaults (8 vCPU, 8 slots, safety on, rate limits on, `admission_max_inflight=10`); the inference task definition now also carries an empty `LLAMA_EXTRA_ARGS`. The stack was not destroyed. The model bucket was left in place.
- Draw counts in the follow-up: 8 vCPU 7 draws (6 captured to file, 1 read interactively); 16 vCPU 13 draws (9 captured to file, 3 without a CPU capture, 1 without data).

## Raw data

The follow-up's per-draw values are in `docs/sweep-run-data.md` Part D. The first round's raw data is compiled in the same file: Part B has the per-run configuration, CPU model, topology, cgroup quota, `nr_throttled`, steal time and the full throughput table; Part C has the CPU flags (AVX2, AVX-512, VNNI, BF16, AMX), task IDs and llama.cpp startup lines, raw `/proc/stat` and cgroup readings, deploy durations and the driver timeline. The generated JSON, text and log files were deleted after compiling, and `load-test/vcpu-sweep/` no longer exists.

## Suggested follow-up

The 8259CL like-for-like comparison is done (see above). Two things remain:

1. **16 vCPU / 8 slots on an AMX host at the default poll**, and then the same host with `--poll 0`. Fargate rarely gives a 16 vCPU task an AMX host (0 of 9 captured draws in the follow-up), so expect many draws at about 7 minutes each.
2. **To remove the host lottery**, run the inference tier on ECS on EC2 with a pinned instance type (`c7i.2xlarge` for 8 vCPU, `c7i.4xlarge` for 16 vCPU). Both are offered in us-east-1 and fit the account's 32 vCPU On-Demand EC2 quota one at a time. This needs an Auto Scaling group and capacity provider, `Ec2TaskDefinition` and `Ec2Service` in `cdk/stack.py` (about 40-60 lines); the gateway can stay on Fargate. Not implemented.

For the presentation, the defensible claim is that throughput at a fixed Fargate task size varies about 3-4x by host CPU (8 vCPU: 28-107 tok/s), not that 8 vCPU beats 16 vCPU.
