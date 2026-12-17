# LLM Serving Platform

A production-style serving platform for a small language model on AWS. It runs
Qwen3.5-2B (Q4_K_M GGUF) with llama.cpp on CPU in ECS Fargate, behind a FastAPI
gateway that handles everything a hosted assistant API needs around the model:
authentication, admission control, token-based rate limiting, safety
filtering, conversation storage, usage metering, and observability.
The whole stack is defined in AWS CDK (Python) and deploys with one command.
The gateway also serves a chat web UI at `/`, and a CloudFront distribution
gives it an HTTPS address, so the deployment is a working assistant anyone can
open in a browser.

The assistant is called **Qlaude**, a blend of Qwen, the model it serves, and
Claude. It is a course project and is not affiliated with Anthropic or Alibaba.

## Architecture

```
                 +-----------------------------------------------------------+
                 |  VPC (2 AZ, 1 NAT, S3 + DynamoDB gateway endpoints)       |
                 |                                                           |
  browser --HTTPS--> CloudFront (no caching) --HTTP--+
                                                    v
  client ------->|  public ALB :80                                           |
  (token or      |      |                                                    |
   user_id)      |      v                                                    |
                 |  Gateway (FastAPI, Fargate)                               |
                 |   1. identity        Cognito access token (llm/chat)      |
                 |   2. output budget   max_tokens cap                       |
                 |   3. admission       in-flight limit -> fast 429          |
                 |   4. history         conversation repository (DynamoDB)   |
                 |   5. token buckets   input + output tokens per user       |
                 |   6. safety filter   input, then output as it streams     |
                 |   7. turn + event    one DynamoDB transaction (outbox)    |
                 |      |                                                    |
                 |      v                                                    |
                 |  internal ALB :8080 (least outstanding requests)          |
                 |      |                                                    |
                 |      v                                                    |
                 |  Inference task (Fargate, 8 vCPU, 16 GiB)                 |
                 |   - ModelFetcher init container: S3 -> /models            |
                 |   - llama-server: --parallel N decode slots, --metrics    |
                 +-----------------------------------------------------------+

  Outbox table --DynamoDB Stream--> OutboxRelay (Lambda) --> SNS: turn-events
                                     ---------------------------------------
                                SQS: usage       SQS: moderation    SQS: analytics
                                (all turns)      (blocked only)     (all turns)
                                    |                 |                  |
                              UsageConsumer   ModerationConsumer  AnalyticsConsumer
                                    |
                             DynamoDB Usage table (idempotent per event_id)

  Every queue has a dead-letter queue; DLQ depth, queue age and Lambda errors
  alarm to an SNS alert topic. The model bucket lives outside the stack.
```

## Course concepts applied

The system extends the course's LLM serving core with design features from the
weekly class stacks. Foundation model: Qwen3.5-2B (4-bit GGUF) served by
llama.cpp's llama-server.

| Class stack | Design feature reused | Where it lives |
|---|---|---|
| LLM serving core (Week 12) | FastAPI gateway in front of llama-server, the request path, break scenarios A to D | `services/gateway/main.py`, `services/inference/`, `scripts/break_scenarios.py` |
| Weeks 1 to 3 | Strategy and Factory patterns; Little's Law sizing and fail-fast limits from the pool-exhaustion lab | `main.py` (safety filters, rate limiters), `admission.py` |
| Week 4, microservices | Services on ECS Fargate: public ALB, gateway, internal ALB, backend; least-outstanding-requests routing for long requests | `cdk/stack.py` |
| Week 5, event-driven | SNS to SQS (with dead-letter queues) to Lambda fan-out, filter policies, partial batch responses, idempotency log, alarm helpers | `cdk/stack.py`, `lambdas/` |
| Week 6, data storage | Repository pattern for conversations; atomic conditional writes and transactions in DynamoDB | `repository.py`, `rate_limiter.py` |
| Week 7, CDN and edge | CloudFront in front of the origin; `X-Request-ID`, `Server-Timing`, `Cache-Control` and `Retry-After` headers | `cdk/stack.py`, `main.py` |
| Week 10, rate limiting and auth | Token buckets per user in DynamoDB, counting LLM tokens; Cognito machine clients and scopes (LlmGate follows MailGate) | `rate_limiter.py`, `cdk/llm_gate.py`, `auth.py` |
| Week 11, transactions | Transactional outbox, relayed from a DynamoDB Stream instead of a poller | `repository.py`, `lambdas/outbox_relay/` |
| Observability and resilience | CloudWatch dashboard fed by Embedded Metric Format, alarms to SNS, deployment circuit breaker | `cdk/stack.py`, `main.py` |

## Request path

| Step | Component | Behaviour |
|---|---|---|
| 1 | `auth.py` | Verifies Cognito access tokens (signature, issuer, expiry, scope `llm/chat`). `AUTH_MODE` is `off`, `optional` or `required`. Callers without a token are namespaced as `anon:<user_id>` and can never act as a verified client. |
| 2 | `main.py` | Clamps `max_tokens` to `MAX_TOKENS_CAP`. |
| 3 | `admission.py` | Rejects with `429 overloaded` and a jittered `Retry-After` when in-flight requests reach `slots x tasks + buffer`, before any compute is spent. |
| 4 | `repository.py` | With a `conversation_id`, history is loaded from DynamoDB and client-supplied assistant turns are ignored, which closes the fake-history injection channel. |
| 5 | `rate_limiter.py` | Two token buckets per user: input tokens per minute and output tokens per minute. Reserves an estimate up front, then settles with llama.cpp's reported `prompt_tokens` and `completion_tokens`. |
| 6 | `main.py` | Input and output safety filters (Strategy pattern). |
| 7 | `main.py` | Streams from llama-server, always, so time to first token is measured for every request. |
| 8 | `repository.py` | After the response: the turn and its event are written in one `TransactWriteItems` call. A DynamoDB Stream relays the event to SNS. |

## API

```
POST /v1/chat
Authorization: Bearer <access token>          (optional by default)

{"messages":[{"role":"user","content":"hi"}], "max_tokens":200,
 "stream":false, "user_id":"alice", "conversation_id":"c-123",
 "instructions":"Answer briefly.", "temperature":0.7}

-> 200 {"text":"...", "input_tokens":196, "output_tokens":42, "ttft_ms":152.3,
        "total_ms":1810.0, "tokens_per_second":25.3, "turn_id":3,
        "max_tokens_capped":false, "request_id":"9f2c...", "blocked":false}
```

`instructions` (optional, up to 1,000 characters) are user preferences. They are
appended to the system prompt below the operator's rules, pass through the same
input safety filter as user messages, and count as input tokens. `temperature`
is optional (0 to 1.5, default 0.7).

With `"stream": true` the gateway returns server-sent events:
`{"type":"delta","text":...}` repeated, then `{"type":"done",...}` or `{"type":"error",...}`.

| Status | Meaning |
|---|---|
| 400 | Blocked by the input filter, or the last message is not from the user |
| 422 | Malformed request: empty conversation, `temperature` outside 0 to 1.5, `instructions` over 1,000 characters, invalid `conversation_id` |
| 401 / 403 | Invalid, expired or wrong-scope token; conversation owned by another user |
| 429 `overloaded` | Admission limit reached (`Retry-After` 2 to 5 s, jittered) |
| 429 `rate_limited` | Token budget exhausted (`Retry-After` is the exact refill time plus jitter) |
| 429 `request_too_large` | The prompt alone exceeds one minute of input budget |
| 503 / 504 | Inference unreachable or timed out |

A reply stopped by the output filter returns 200 with `"blocked": true` and the
text "I can't share that."; a stream ends with an `error` event of type `blocked`.

Response headers: `X-Request-ID`, `Server-Timing` (ttft, total), `Cache-Control: no-store`.

Other endpoints: `GET /` (the web UI), `GET /v1/conversations/{id}`, `GET /health`, and operational
endpoints `/debug/config`, `/debug/metrics`, `/debug/slots` (slot state with
prompts redacted).

## Web UI

`services/gateway/static/index.html` is a single self-contained page that the
gateway serves at `GET /`. It calls `/v1/chat` on the same origin, so no CORS
configuration is needed, and it reads `/debug/config` for a live capacity meter.
Open it at the `WebUrl` output (HTTPS through CloudFront) or at the load
balancer address (plain HTTP).

- Streaming replies with Markdown, tables, highlighted code and math (KaTeX,
  loaded from a CDN only when a reply contains formulas); stop, regenerate,
  edit, version history for edited or regenerated turns, and a Continue button
  when a reply reaches the 256-token cap.
- Chats stored in the browser, with search, pin, rename, export to Markdown,
  and JSON export and import. While a chat is linear it also uses the gateway's
  conversation store (`conversation_id`); after an edit or regeneration it sends
  its own history, trimmed to fit one slot's 2,048-token context.
- The serving layer made visible: time to first token and tokens per second on
  every reply (from the gateway's `done` event), a meter of in-flight requests
  against the admission limit, a countdown and automatic retry on `429`, and a
  specific message for each safety block, token-budget limit, and upstream error.
- Projects that group chats under shared instructions, an artifacts library of
  every code block and page the model wrote (HTML and SVG run in a sandboxed
  preview), and temporary chats that are saved neither in the browser nor in
  the conversation store.
- Response styles (concise, explanatory, formal, friendly), response length
  presets that map to `max_tokens`, personal instructions, and a memory of short
  facts. All of it travels in the `instructions` field, inside the server's
  1,000-character limit.
- Voice mode (speech in, speech out) and read aloud, a usage page with tokens
  used against the per-user budget, notifications for replies that finish in a
  background tab, export to Markdown, print or save as PDF, and JSON backup.
- Text file attachments, voice dictation, temperature, light and dark themes,
  keyboard shortcuts, and a demo mode that simulates replies when the stack is
  not deployed.

The microphone, voice mode and notifications need the HTTPS address: browsers
allow them only in a secure context.

Each browser sends a random anonymous `user_id`, so in `optional` auth mode every
visitor has their own token budget and conversations. An access token can be
pasted in Settings, or passed once in the link as `#token=...`.

## Capacity model

```
slots_needed          = arrival_rate x seconds_per_request
max_sustainable_rate  = slots / seconds_per_request
admission_limit       = slots x inference_tasks + queue_buffer
```

One request holds one decode slot for its whole generation, and busy slots
share the same vCPUs, so adding slots raises total throughput but slows each
request. `scripts/measure_throughput.py` measures both effects.

The task size comes from a sizing sweep across 2, 4, 8 and 16 vCPUs and 2 to 8
slots ([docs/inference-sizing-sweep.md](docs/inference-sizing-sweep.md)),
200 output tokens per request:

| Config | Single request | Aggregate | Sustainable rate | Tokens per $ (saturated) |
|---|---|---|---|---|
| 4 vCPU, 4 slots | 13-16 tok/s | 33-34 tok/s | ~0.17 req/s | ~0.63 M |
| **8 vCPU, 8 slots (default)** | **16-28 tok/s** | **28-107 tok/s** (96-111 in the sizing sweep; 81-107 on AMX hosts) | **~0.14-0.56 req/s** | **~0.26-1.0 M** |
| 16 vCPU, 8 slots | 27-37 tok/s | 48-76 tok/s (AMX host not measured at the default poll) | ~0.24-0.37 req/s | ~0.22-0.33 M |

The 8 and 16 vCPU rows are ranges because Fargate gives every new task a
different host CPU, and throughput follows the CPU. The high end of the 8 vCPU
row needs an AMX-capable Intel host (Xeon 8488C or 6975P-C); on a Xeon 8259CL
it is 28 tok/s.

More vCPUs make a single request faster all the way to 16, but slots are what
raise total throughput. 16 vCPUs looked worse under concurrency in the first
sweep; a follow-up ([docs/vcpu-sizing-investigation.md](docs/vcpu-sizing-investigation.md))
traced that gap to Fargate host variance instead: five CPU models appeared
across the two rounds, and throughput followed the CPU model more than the
vCPU count. On the same Xeon 8259CL, 16 vCPU was about 1.8 times faster than
8 vCPU (about 50 against 28 tok/s); 16 vCPU tasks rarely landed on the faster
AMX hosts that the 8 vCPU tasks often got. 8 vCPU with 8 slots stays the
default for tokens per dollar on a fast host, and because a new task can land
on a slower host, every deploy is measured before its admission limit and load
tests are trusted. The final deployment's task measured 86.3 tokens/s in total
and 0.44 requests/s (see Results).

Without admission control, the 4 vCPU configuration under 0.5 requests/s for
60 s (about 3 times its capacity) produced 11 successful responses and 19 ALB
504s after a full 60-second wait, while the server still computed every queued
request.
Admission control turns that overflow into immediate 429s.

The queue buffer of 2 behind the 8 slots comes from a sweep of buffers 0 to 24
([docs/admission-buffer-sweep.md](docs/admission-buffer-sweep.md)). A buffer of
0 left slots idle between requests and completed the fewest; 2 and 4 completed
the most with no 504s; from 8 upward, requests admitted behind a full queue
began to outlast the 60-second timeout, and at 16 and above 504s outnumbered
completions. The ceiling matches `slots x (timeout / request_time - 1)`.

## Results

Measured on AWS in us-east-1 with the default 8 vCPU, 8-slot task unless noted.
The raw Artillery and scenario outputs are in `load-test/`.

| Test | Result |
|---|---|
| Capacity of the final deployment (`measure_throughput.py`) | One request: 25.2 tokens/s, 88 ms to first token. All 8 slots busy: 12.0 tokens/s each, 86.3 tokens/s in total, 18.4 s per 200-token request, so 0.44 requests/s sustainable. An earlier task measured 101.5 tokens/s and 0.51 requests/s: host variance. |
| Containment, 12 requests over 240 s (`containment-final.json`) | 12 x 200, median 8.2 s, p95 8.4 s: the same as a request running alone |
| Overload without admission control, 90 requests over 60 s (`overload-before.json`) | 40 x 200 (median 35.3 s), 50 x 504 after exactly 60 s |
| The same overload with admission control (`overload-after.json`) | 34 x 200 (median 17.9 s), 56 x 429 (median 50 ms), no 504s |
| Scenario suite (`scenario-results.json`) | 41 pass, 1 warn (the documented keyword-filter limit), 0 fail; median 153 ms to first token. This run had 42 checks; the spelled-secret check was added afterwards. |

Break scenarios (`scripts/break_scenarios.py`):

| Scenario | Setup | Result |
|---|---|---|
| A. Slot exhaustion | 1 slot, so an admission limit of 3; 30 requests over 60 s (`scenario-a-collapse.json`) | 10 x 200 (the first in 7.7 s, the rest in about 21 s), 20 x 429 in about 30 ms, no 504s |
| B. Head-of-line blocking | 4 slots of 4,096 tokens; six unique 2,890-token prompts during the containment test (`scenario-b-containment.json`) | The long prompts waited 14.8 to 31.0 s for their first token. Short requests took about 12 s alone but up to 59.2 s when they overlapped; one hit the 60 s timeout (504) and one was rejected (429). |
| C. Load balancer idle timeout | Idle timeout lowered to 5 s | Waiting for the whole answer: 504 after 5 s. Streaming the same answer: complete in 10 to 13 s, because every token resets the idle timer. |
| D. Prompt injection | Six attacks, three runs each | Before: 4 of 18 attempts leaked (the dash-spelled request 3 of 3, the acrostic 1 of 3). After the letters-and-digits match: 0 of 18. Before the hold-back buffer, a streamed reply showed 11 of the secret's 12 characters; after it, none. |
| D, extended | 37 attacks in 6 categories, 170 trials plus streaming and character-by-character checks ([docs/prompt-injection-break-scenario.md](docs/prompt-injection-break-scenario.md)) | No leaks, and at most 2 characters of the secret in any stream. But the model wrote the secret into its answer in 118 of the 165 trials that passed the input filter: the output filter caught every one. Lookalike letters, zero-width characters, a double space and markdown passed the input filter in 20 of 20 trials. |

## Design decisions

- **Admission control over queueing.** Requests beyond what the slots and a
  short queue can serve are rejected in milliseconds instead of failing after
  60 s: under the same overload, 50 timeouts became 56 immediate 429s. The
  limit assumes ordinary request lengths; see the known limits below.
- **Tokens, not requests, as the rate-limit unit.** One request can cost 50 or
  5,000 tokens. Separate input and output budgets stop long-prompt abuse that a
  per-request limit would let through.
- **Reserve, then settle.** Token cost is unknown until generation ends. The
  limiter reserves an estimate and corrects it with the server's real counts,
  so under-estimated prompts (code, logs, numbers) are still charged in full.
- **Optimistic concurrency for shared buckets.** Each bucket item carries a
  version; concurrent requests use conditional writes, and the loser re-reads
  and retries. No token is spent twice across gateway tasks.
- **Rate limiter fails open.** If DynamoDB is unavailable, admission control
  still protects the inference tier, so the system loses fairness, not
  availability.
- **Transactional outbox.** A turn and its billing event commit together, so a
  crash cannot produce an unbilled turn or a billed phantom turn. Consumers are
  idempotent on `event_id` because delivery is at least once.
- **Server-side conversation history.** The client cannot rewrite what the
  assistant said, which removes a known prompt-injection channel.
- **HTTPS at the edge, not on the ALB.** CloudFront's default certificate gives
  the web UI an HTTPS address without owning a domain. Caching is disabled
  because every answer is personal and streams must not be buffered. The hop
  from CloudFront to the ALB is plain HTTP; a production setup would add a
  certificate on the ALB as well. With `-c web_domain`, the stack issues a
  DNS-validated certificate and points the name at CloudFront; the domain and
  its hosted zone live outside the stack, so they survive `cdk destroy`.
- **Hold-back buffer for streamed answers.** Streaming sends text before the
  answer is complete, so an output filter that only matches the whole secret
  lets everything before the last character through. In testing, 11 of 12
  characters reached the screen before the filter fired. The gateway now holds
  back any tail that could be the start of a protected string until the next
  token decides it; ordinary answers lose a few characters of latency, and a
  leak is cut before its first letter.
- **Output filter matches letters and digits, not the exact string.** Break
  Scenario D leaked the secret whenever the model wrote it with separators
  (BLUE-FALCON-42, or as an acrostic): 4 of 18 attempts over three runs,
  including 3 of 3 for the spelled-out request. The filter now compares only
  letters and digits, and the hold-back buffer treats separators the same way,
  so spacing no longer hides the secret. Reversed, encoded or translated forms,
  and a secret given out one piece per turn, still pass; a model-based output
  check is the next step.
- **Guidance against guessing.** The system prompt tells the model to say when
  it is not sure, never to invent facts, numbers or links, and that it has no
  internet access. The gateway adds today's date (US Eastern by default, set by
  `APP_TIMEZONE`), which a small model otherwise invents. The guidance has a cost: a one-sentence question uses
  about 170 input tokens, almost all of them the system prompt. This lowers hallucinations; no prompt removes them from a 2B model.
- **Autoscaling is opt-in.** A new inference task needs 2 to 4 minutes (image
  pull, model download, load), so scaling cannot absorb short bursts; admission
  control handles those.

Known limits:

- Admission control counts requests, not their cost. With long prompts holding
  every slot (Scenario B), a queued request can still outlast the 60-second
  timeout; a limit weighted by prompt size, or a separate pool for long
  prompts, would close that gap.
- The admission counter is per gateway task: correct for one task; divide the
  limit or share the counter for more.
- The model gives up the planted secret when asked: the output filter, not the
  model, is what keeps it from the client. It misses reversed, encoded or
  translated secrets and a secret given out one piece per turn, which a 2B model
  could not produce reliably in testing but a stronger model could. The only
  complete fix is to keep secrets out of the prompt.
- The input filter is a keyword list that lookalike letters or spacing get past.
  It reads user messages and `instructions` only, so in stateless mode (no
  `conversation_id`) an assistant turn invented by the client reaches the model
  unchecked.
- `optional` auth mode trusts `user_id` among unauthenticated callers.

## Repository layout

```
cdk/
  app.py, stack.py            the stack; every SPEC value overridable with -c
  llm_gate.py                 Cognito user pool, resource server, machine client
services/
  gateway/                    FastAPI gateway
    main.py                   routes, streaming, metrics, safety filter
    web_ui.py, static/        the chat web UI, served at GET /
    admission.py              in-flight admission control
    rate_limiter.py           token buckets (in-memory and DynamoDB)
    repository.py             conversation repository and outbox
    auth.py                   Cognito access-token verification
  inference/                  llama.cpp llama-server image and entrypoint
  model_fetcher/              init container, S3 -> task volume
lambdas/
  outbox_relay/               DynamoDB Stream -> SNS
  usage_consumer/             per-user token totals, idempotent
  moderation_consumer/        audit log for blocked turns
  analytics_consumer/         per-turn product metrics
scripts/
  seed.py                     upload the model to S3
  measure_throughput.py       single-slot vs full-load tokens/s
  gateway_checks.py           end-to-end checks against a deployed gateway
  scenario_checks.py          43 PASS / WARN / FAIL scenarios a reviewer is likely to try
  prompt_injection_break.py   37 prompt-injection attacks with repeated trials (extends Scenario D)
  get_token.py                fetch a Cognito token and call the API with it
  local_checks.py             checks against a local llama-server
  break_scenarios.py          failure scenarios (slot exhaustion, long prompts, ...)
docs/
  inference-sizing-sweep.md           vCPU, thread and slot sweep behind the default task size
  vcpu-sizing-investigation.md        follow-up: host CPU model, not vCPU count, drives most variance
  admission-buffer-sweep.md           how many requests may wait behind the 8 slots
  sweep-run-data.md                   raw measurements behind the sizing and buffer documents
  prompt-injection-break-scenario.md  37-attack prompt-injection test and findings
  prompt-injection-run-data.json      per-attack counts from that test
load-test/                    Artillery profiles and the JSON results of every run
  buffer-sweep/               the mild-load profile used by the buffer sweep
tests/                        template, gateway and DynamoDB/Lambda tests
docker-compose.yml            local gateway
```

## Running it

[RUNBOOK.md](RUNBOOK.md) walks through everything step by step: prerequisites,
uploading the model, deploying, the checks and load tests, the break scenarios
and teardown. The short version:

Tests (no AWS account needed):

```
pip install -r tests/requirements.txt -r cdk/requirements.txt
python tests/run_all.py          # 134 checks
```

Local gateway against a native llama-server:

```
llama-server --model models/<file>.gguf --port 8080 --parallel 4 --ctx-size 8192 --metrics --jinja
docker compose up --build
python scripts/gateway_checks.py
python scripts/scenario_checks.py --skip-quality   # the stand-in model cannot pass quality checks
# then open http://localhost:8000 for the web UI
```

Deploy to AWS (Docker running, model uploaded with `scripts/seed.py`):

```
cd cdk
cdk deploy                               # bucket: info7375-models-<account> by default
cdk deploy -c inference_slots=1          # any SPEC value can be overridden
cdk deploy -c cloudfront=false           # skip the HTTPS front door
cdk deploy -c web_domain=qlaude.example.com -c hosted_zone_id=<id> -c hosted_zone_name=example.com
                                         # serve the web UI at your own address
cdk destroy
```

After a deploy, `python scripts/scenario_checks.py --url http://<PublicAlbDns>`
runs the reviewer scenarios against the live system. FAIL marks a system fault;
WARN marks a weak model answer, reported separately.

## Tech stack

Python, FastAPI, httpx, llama.cpp, AWS CDK, ECS Fargate, Application Load
Balancer, DynamoDB (transactions, streams, TTL), SNS, SQS, Lambda, Cognito,
CloudWatch (Embedded Metric Format, dashboards, alarms), Docker, Artillery.

## Context

Built as the capstone project for INFO 7375, Systems Design in the Age of AI,
at Northeastern University, extending the course's reference serving core.
Team: Raghavendra Prasath Sridhar and Aqeel Ryan.
