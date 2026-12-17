# Inference sizing sweep: Qwen3.5-2B (Q4_K_M) on ECS Fargate CPU

Measured with `scripts/measure_throughput.py` against the deployed gateway (public ALB -> gateway -> internal ALB -> llama.cpp `llama-server`), us-east-1, December 2026.

## Question

How should the inference task be sized (vCPU, `--threads`, `--parallel` slots) to get the most throughput per dollar from a CPU-only Fargate deployment?

## Result

**Winner in this sweep: 8 vCPU / 16 GiB, 8 threads, 8 slots, 16384 ctx.**
It reached **96-111 tokens/s aggregate** (two separate tasks) and a sustainable **~0.5 requests/s** at 200 output tokens per request. These are now the defaults in `cdk/stack.py`.

A 16 vCPU task was fastest for a single request (37 tok/s) but delivered about half the aggregate throughput of 8 vCPU under load, at twice the price.

**Caveat (17 December): these two results depend on which host CPU Fargate gave each task, which this sweep did not record.** A follow-up with the CPU captured per task (`docs/vcpu-sizing-investigation.md`) found 8 vCPU / 8 slots gives 81-107 tok/s on AMX-capable hosts (Xeon 8488C, 6975P-C) but only 28 on a Xeon 8259CL and 55 on an AMD EPYC 9R14. On the same 8259CL, 16 vCPU was about 1.8x *faster* than 8 vCPU (about 50 against 28 tok/s). So "8 vCPU is the best size" holds for tokens per dollar only on a fast host, and "16 vCPU gives half the throughput" came from the hosts those tasks happened to get. See finding 5.

## Method

- Each run redeploys (or force-replaces) only the inference service with new `-c` flags. Everything else is held constant.
- Per-slot context is fixed at 2048 (`inference_ctx = 2048 x slots`), so context is not a variable.
- The script warms up, runs the single-request phase (5 repeats, 200 output tokens), then sends `slots` requests at once and reports medians. `--slots` always matched the deployed slot count.
- Common flags for every run, so the gateway cannot interfere with the measurement:
  `rate_limit_input_tokens_per_min=0`, `rate_limit_output_tokens_per_min=0`, `safety_mode=off`, `max_tokens_cap=256`, `alb_idle_timeout_s=120`.
- Fargate assigns a different host to every new task. Repeat runs on the same task agree within about 2%, but a fresh task with identical settings differed by up to 17% (single-request) and 50% (aggregate) at 4 vCPUs. Where a config has several rows below, each row is a different task.

## All runs

| Run | vCPU / mem | Threads | Slots | Single tok/s | TTFT single (ms) | TTFT full load (ms) | tok/s per request at full load | Aggregate tok/s | Scaling efficiency | Sec/request at full load | Max rate (req/s) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 4 / 8 GiB | 4 | 4 | 16.3 | 82 | 269 | 8.8 | 34.4 | 53% | 23.3 | 0.17 |
| 2 | 4 / 8 GiB | 4 | 2 | 12.9 | 188 | 315 | 7.5 | 14.8 | 57% | 27.0 | 0.07 |
| 2b (same task as 2) | 4 / 8 GiB | 4 | 2 | 12.8 | 189 | 302 | 7.4 | 14.6 | 57% | 27.3 | 0.07 |
| 2c (new task) | 4 / 8 GiB | 4 | 2 | 15.0 | 111 | 166 | 11.1 | 21.9 | 73% | 18.2 | 0.11 |
| 3a | 8 / 16 GiB | 8 | 4 | 24.9 | 76 | 202 | 16.4 | 64.3 | 65% | 12.4 | 0.32 |
| 3b (new task) | 8 / 16 GiB | 8 | 4 | 27.6 | 69 | 139 | 18.4 | 71.9 | 65% | 11.1 | 0.36 |
| 4a | 8 / 16 GiB | 4 | 4 | 27.1 | 81 | 220 | 14.9 | 58.4 | 54% | 13.7 | 0.29 |
| 5a | 8 / 16 GiB | 8 | 8 | 24.3 | 79 | 279 | 12.3 | 95.7 | 49% | 16.6 | 0.48 |
| 5b (new task) | 8 / 16 GiB | 8 | 8 | 27.7 | 68 | 453 | 14.6 | 111.4 | 50% | 14.3 | 0.56 |
| 6a | 2 / 4 GiB | 2 | 2 | 7.0 | 326 | 563 | 4.0 | 7.8 | 56% | 51.2 | 0.04 |
| 7a | 16 / 32 GiB | 16 | 8 | 37.4 | 83 | 800 | 6.8 | 52.5 | 18% | 30.5 | 0.26 |
| 7b (new task) | 16 / 32 GiB | 16 | 8 | 37.4 | 85 | 438 | 6.9 | 54.5 | 18% | 29.4 | 0.27 |
| 8a | 16 / 32 GiB | 8 | 8 | 30.4 | 93 | 847 | 6.1 | 47.4 | 19% | 33.7 | 0.24 |

Scaling efficiency = aggregate / (slots x single-request tok/s). Max rate = slots / seconds-per-request at full load (Little's Law).

## Summary by config

| Config | Aggregate tok/s | Single tok/s | Max rate (req/s) | Tasks sampled |
|---|---|---|---|---|
| 2 vCPU / 2 slots | 7.8 | 7.0 | 0.04 | 1 |
| 4 vCPU / 2 slots | 14.6-21.9 | 12.8-15.0 | 0.07-0.11 | 2 |
| 4 vCPU / 4 slots | 34.4 | 16.3 | 0.17 | 1 |
| 8 vCPU / 4 threads / 4 slots | 58.4 | 27.1 | 0.29 | 1 |
| 8 vCPU / 8 threads / 4 slots | 64.3-71.9 | 24.9-27.6 | 0.32-0.36 | 2 |
| **8 vCPU / 8 threads / 8 slots** | **95.7-111.4** | 24.3-27.7 | **0.48-0.56** | 2 |
| 16 vCPU / 16 threads / 8 slots | 52.5-54.5 | 37.4 | 0.26-0.27 | 2 |
| 16 vCPU / 8 threads / 8 slots | 47.4 | 30.4 | 0.24 | 1 |

## Findings

1. **More vCPUs make a single request faster, all the way to 16.** Median single-request speed: 2 vCPU 7 tok/s, 4 vCPU 13-16, 8 vCPU 24-28, 16 vCPU 30-37. TTFT at idle is 70-90 ms from 4 vCPUs up.
2. **Slots are a throughput knob, not a latency knob.** On 4 vCPUs, going from 2 to 4 slots roughly doubled aggregate throughput for the same price. On 8 vCPUs, going from 4 to 8 slots raised it about 50% (64-72 to 96-111; these tasks' host CPUs were not recorded, see finding 5). The cost is that each concurrent request is slower (about 12-15 tok/s at 8 slots against 16-18 at 4 slots). Idle-slot speed does not change.
3. **Doubling vCPUs from 4 to 8 at 4 slots nearly doubled aggregate throughput** (34 to 64-72).
4. **Threads above 4 barely matter for a single request** (27.1 at 4 threads against 24.9-27.6 at 8 threads on the same 8 vCPUs). With 4 slots decoding together, 8 threads were 10-20% better in aggregate, which is close to noise. Setting threads equal to the vCPU count never hurt on 8 vCPUs.
5. **16 vCPUs collapses under concurrency.** With 8 slots, aggregate throughput fell to 47-55 tok/s, scaling efficiency to 18-19%, and time to first token under load to 440-850 ms. This reproduced on three separate tasks. Halving the thread count to 8 did not fix it, so thread overhead is not the cause. **Update (17 December): this is a host-CPU effect, not a vCPU-count effect.** Fargate assigns a different host CPU to every new task, and these 16 vCPU tasks most likely ran on older hosts than the 8 vCPU ones (the CPU was not recorded in this sweep). On the same Intel Xeon 8259CL, 16 vCPU gave about 50 tok/s and 8 vCPU about 28, so 16 vCPU was about 1.8x faster. The 96-111 tok/s for 8 vCPU reproduces only on AMX-capable hosts (81-94 on a Xeon 8488C, 107 on a Xeon 6975P-C); 8 vCPU gave 28-29 tok/s on the 8259CL and 55 on an AMD EPYC 9R14. 16 vCPU tasks rarely landed on AMX hosts. Not yet measured: 16 vCPU on an AMX host at the default `--poll`. Details and per-draw data: `docs/vcpu-sizing-investigation.md` and `docs/sweep-run-data.md` Part D.
6. **2 vCPUs is too slow for chat** (7 tok/s, about 29 s for a 200-token reply, 51 s with two users).

## Cost per token

Estimated Fargate list price (us-east-1, Linux/x86): $0.04048 per vCPU-hour + $0.004445 per GB-hour. **These prices are from memory and not verified against the AWS price page.** Tokens per dollar assume the task is saturated, which a real demo will not be.

| Task size | $/hr (inference task only) | Config | Million tokens per $ at saturation |
|---|---|---|---|
| 2 vCPU / 4 GiB | ~0.10 | 2 slots | 0.28 |
| 4 vCPU / 8 GiB | ~0.20 | 2 slots | 0.27-0.40 |
| 4 vCPU / 8 GiB | ~0.20 | 4 slots | 0.63 |
| 8 vCPU / 16 GiB | ~0.39 | 4 slots, 8 threads | 0.59-0.66 |
| **8 vCPU / 16 GiB** | **~0.39** | **8 slots, 8 threads** | **0.87-1.02** in this sweep; 0.75-0.99 on AMX hosts and 0.26-0.27 on a Xeon 8259CL in the 17 December follow-up |
| 16 vCPU / 32 GiB | ~0.79 | 8 slots | 0.22-0.25 in this sweep; 0.22-0.23 on a Xeon 8259CL and about 0.33 on an AMD EPYC 7R13 in the follow-up |

The follow-up figures use the same price assumptions and are tokens per hour at saturation divided by the hourly price. On the same Xeon 8259CL, 8 vCPU (28 tok/s) and 16 vCPU (50 tok/s) cost about the same per token (0.26 against 0.23 M tokens per $), so the 8 vCPU advantage in this table comes from the faster hosts those tasks got, not from the size.

The whole stack also carries a NAT gateway, two ALBs and the gateway task, roughly $0.20/hr on top of the inference task.

## Operational notes

- **Fargate vCPU quota.** The account has a 30 vCPU On-Demand Fargate quota. ECS starts the replacement task before stopping the old one, so replacing a 16 vCPU task with another 16 vCPU task needs 32 vCPUs and fails. The first Run 8 deploy tripped the ECS circuit breaker for this reason ("You've reached the limit on the number of vCPUs you can run concurrently") and CloudFormation rolled back. Workaround used: scale the service to 0, deploy, scale back to 1. Going from 8 to 16 vCPUs or from 16 to 8 stays under the quota. It is also a reason not to pick 16 vCPUs for the demo.
- **Deploy time.** An in-place inference update took about 3-4 minutes, plus another 1-3 minutes for the model to load before `/health` returned ok.
- **Defaults changed.** `cdk/stack.py` now defaults to `inference_cpu=8192`, `inference_memory=16384`, `inference_threads=8`, `inference_slots=8`, `inference_ctx=16384`.

## Limitations

- Several configs have a single sample, and Fargate host variance reaches about +/-20%. Differences smaller than about 30% between configs should not be treated as real.
- Only 200-token replies and a single user id were tested. Longer prompts, streaming, and mixed traffic were not measured.
- All benchmark runs used `safety_mode=off` and the per-user token rate limits disabled. The stack defaults have safety on and an output limit of 8000 tokens/min per user (raised from 4000, which this config could exceed on its own at about 6000 tokens/min). Re-test with defaults before the TAs' Artillery run.
- Autoscaling (more tasks rather than a bigger task) was not tested.
- No GPU or ECS Managed Instances configuration was tried.

## Reproduce one run

```bash
cd cdk
poetry run cdk deploy --require-approval never \
  -c model_bucket=<your-model-bucket> \
  -c rate_limit_input_tokens_per_min=0 -c rate_limit_output_tokens_per_min=0 \
  -c safety_mode=off -c max_tokens_cap=256 -c alb_idle_timeout_s=120 \
  -c inference_cpu=8192 -c inference_memory=16384 \
  -c inference_threads=8 -c inference_slots=8 -c inference_ctx=16384

cd ..
poetry run python scripts/measure_throughput.py --url http://$ALB_DNS --slots 8 --repeats 5
```

Raw outputs for each run are in `~/sweep/` (`run1-...` through `run8a-...`), outside this repo.
