# Admission buffer sweep: how many requests should wait behind the 8 slots?

Measured with Artillery against the deployed gateway (public ALB -> gateway -> internal ALB -> llama.cpp `llama-server`), us-east-1, December 2026.

## Question

The gateway admits `slots x tasks + admission_queue_buffer` requests (`cdk/stack.py`). With the default 8 slots and buffer 2 the limit is 10. Is 2 a good buffer, or would a smaller or larger one give better results, judged by completed requests, tail latency and 504s?

## Result

**Keep the buffer at 2 (limit 10).** Raising it to 4 completes about as many requests with a slightly higher tail. From a buffer of 8 on, requests start to hit the load balancer's 60 s idle timeout and come back as 504s. At 16 and above, 504s outnumber completions in the overload run.

## Method

- One deployed stack, one inference task (8 vCPU / 16 GiB, 8 threads, 8 slots, 16384 ctx). **The inference task was never replaced during the sweep**, so host variance does not affect the comparison. Only the gateway was redeployed, with `-c admission_max_inflight=<8 + buffer>`.
- Common flags on every deploy: `rate_limit_input_tokens_per_min=0`, `rate_limit_output_tokens_per_min=0`, so the token budgets cannot interfere. Everything else was default (`safety_mode=input_output`, `max_tokens_cap=256`, `alb_idle_timeout_s=60`, `auth_mode=optional`).
- Before each test the script waited until every slot was idle (`/debug/slots`).
- Two tests per buffer, both non-streaming, 200 output tokens, one `user_id`:
  - **Overload**: `load-test/load-test-overload.yml`, 90 arrivals over 60 s (1.5 req/s).
  - **Mild**: `load-test/buffer-sweep/load-test-mild.yml`, 72 arrivals over 120 s (0.6 req/s). See the note on its label below.
- The full Artillery metrics and the gateway's `/debug/config` counters are compiled in `docs/sweep-run-data.md` (Part A). The original JSON files were deleted after compiling.

## Configs tested

| Buffer | `admission_max_inflight` | Deploy flag |
|---|---|---|
| 0 | 8 | `-c admission_max_inflight=8` |
| 2 (default) | 10 | `-c admission_max_inflight=10` |
| 4 | 12 | `-c admission_max_inflight=12` |
| 8 | 16 | `-c admission_max_inflight=16` |
| 16 | 24 | `-c admission_max_inflight=24` |
| 24 | 32 | `-c admission_max_inflight=32` |

## Overload test (90 arrivals in 60 s)

| Buffer | Limit | 200 | 429 | 504 | 2xx p50 (s) | 2xx p95 (s) | 2xx max (s) |
|---|---|---|---|---|---|---|---|
| 0 | 8 | 21 | 69 | 0 | 28.3 | 28.9 | 28.6 |
| **2** | **10** | **23** | **67** | **0** | 32.5 | 43.9 | 52.0 |
| 4 | 12 | 26 | 64 | 0 | 35.3 | 44.8 | 45.1 |
| 8 | 16 | 26 | 60 | **4** | 43.9 | 54.7 | 58.7 |
| 16 | 24 | 17 | 51 | **22** | 38.2 | 49.5 | 58.3 |
| 24 | 32 | 16 | 44 | **30** | 28.3 | 50.5 | 50.4 |

## Mild test (72 arrivals in 120 s)

| Buffer | Limit | 200 | 429 | 504 | 2xx p50 (s) | 2xx p95 (s) | 2xx max (s) |
|---|---|---|---|---|---|---|---|
| 0 | 8 | 37 | 35 | 0 | 27.7 | 28.9 | 29.3 |
| **2** | **10** | **42** | **30** | **0** | 28.3 | 39.0 | 41.7 |
| 4 | 12 | 41 | 31 | 0 | 37.4 | 46.6 | 48.8 |
| 8 | 16 | 47 | 25 | 0 | 49.5 | 55.8 | 56.3 |
| 16 | 24 | 28 | 16 | **28** | 40.6 | 54.7 | 60.0 |
| 24 | 32 | 24 | 11 | **37** | 41.4 | 57.0 | 57.8 |

Every 504 arrived at 60.0 s, which is the ALB idle timeout.

## Findings

1. **Buffer 0 wastes capacity.** It completed the fewest requests in both tests (21 and 37). A freed slot sits idle until the next request arrives, instead of refilling from a waiting request. Its latency is the best, since every admitted request starts at once.
2. **Buffer 2 is the sweet spot.** It completed 23 and 42 requests, with no 504s and a p95 of 39-44 s, about 16-20 s under the timeout.
3. **Buffer 4 is equally safe** (26 and 41 completions, no 504s) at a p95 of 45-47 s. The gain over 2 is within noise for this sample size.
4. **Buffer 8 is at the edge.** The mild test completed the most requests of any run (47), but with a p95 of 55.8 s and a max of 56.3 s, only about 4 s from the timeout. Under overload it already produced 4 504s.
5. **Buffer 16 and 24 are harmful.** A request admitted behind a full queue waits about one request time (about 28 s here) and then runs for about as long, which passes 60 s. The gateway burns compute on requests the client never receives, and completions fall (17 and 16 in overload, against 26 at buffer 4). The 504s also show up in the mild test, so this is not only an overload effect.
6. **The cliff matches the theory.** The estimate for the safe ceiling is `slots x (timeout / request_time - 1)`. With a measured full-load request time of about 28 s, that is `8 x (60 / 28 - 1)`, about 9 requests of buffer. The first 504s appeared at 8 (overload only) and became heavy at 16.

## Notes and limitations

- **Request time was longer than documented.** At full load a request took about 28 s here. `docs/inference-sizing-sweep.md` and the load-test comments assume 14-17 s. The sweep ran on a different Fargate task, and host variance of up to 50% in aggregate throughput is already documented there. Sustainable capacity is therefore about 8 / 28 = 0.29 req/s, not 0.5.
- **The "mild" test is not 1.2x capacity.** I sized it for 0.5 req/s of capacity, but at 0.29 req/s the 0.6 req/s arrival rate is about 2x. It still produced a different mix of outcomes from the overload test, but it is not a near-capacity test. A true near-capacity run (about 0.3 req/s) was not done.
- **One run per config**, on one inference task. Differences of a few requests between neighbouring buffers (for example 2 and 4) are not significant. The trends (no 504s up to 4, heavy 504s from 16) are large enough to trust.
- **Non-streaming only.** Streaming responses reset the ALB idle timer with every chunk, so streaming clients would not see these 504s. The sweep applies to clients that wait for the whole reply.
- **The test order was 2, 0, 4, 8, 16, 24**, then the mild test was re-run for 2 and 0 at the end because the first attempt failed on a wrong `prompts.csv` path in the mild config (fixed). All runs used the same inference task.
- A single gateway task was used, so the in-process admission counter is exact.

## Raw files

All raw data from this sweep is compiled in `docs/sweep-run-data.md`: Part A has every Artillery metric, the 10-second outcome timelines and the gateway counters (which match Artillery's 200/504 and 429 counts in all 12 runs), and Part C has the deploy durations and the driver timeline. The generated JSON, console-output and log files were deleted after compiling. The only file kept in `load-test/buffer-sweep/` is `load-test-mild.yml`, the mild-load test config.
