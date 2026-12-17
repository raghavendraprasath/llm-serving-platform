# Runbook

From an empty AWS account to a running deployment, the measurements, the break
scenarios and teardown. Commands are for Windows PowerShell. On macOS or Linux,
use `export NAME=value` instead of `$env:NAME = "value"`, `python3` instead of
`python`, and `curl` instead of `curl.exe`.

**Cost:** about $0.60 per hour while the stack is deployed (the 8 vCPU inference
task, one NAT gateway and two load balancers). Destroy it when you stop (step 12).

## 1. Prerequisites

| Tool | Check |
|---|---|
| AWS account and AWS CLI v2, region `us-east-1` | `aws sts get-caller-identity` |
| Python 3.12 or newer | `python --version` |
| Node.js 20 or newer | `node --version` |
| Docker Desktop, running | `docker version` (both Client and Server) |
| AWS CDK CLI | `npm install -g aws-cdk`, then `cdk --version` |
| Artillery | `npm install -g artillery`, then `artillery version` |

```powershell
git clone https://github.com/raghavendraprasath/llm-serving-platform.git
cd llm-serving-platform
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r tests/requirements.txt -r cdk/requirements.txt -r scripts/requirements.txt
python tests/run_all.py
```

The tests need no AWS account and must report `134 of 134 checks passed`.

Working in a teammate's account instead of your own: ask the owner for an IAM
user with access keys, run `aws configure` with them, and skip steps 2 and 3.

## 2. Model file in S3

The deployed system reads the model from S3: an init container (ModelFetcher)
copies it into the inference task at start. The bucket lives outside the stack,
so it survives `cdk destroy` and is uploaded only once.

1. Download the GGUF file (`Qwen3.5-2B-Q4_K_M.gguf`, about 1.3 GB) from the
   model's Hugging Face page into `models/`. The folder is git-ignored.
2. Create a bucket and upload the file:

   ```powershell
   $acct = aws sts get-caller-identity --query Account --output text
   aws s3 mb "s3://info7375-models-$acct" --region us-east-1
   python scripts/seed.py --file models/Qwen3.5-2B-Q4_K_M.gguf --bucket "info7375-models-$acct" --key models/Qwen3.5-2B-Q4_K_M.gguf
   ```

3. Nothing to edit: `cdk/cdk.json` names `info7375-models-{account}`, and the
   stack replaces `{account}` with the deploying account's ID, so the bucket
   from step 2 is found in any team member's account. For a different bucket,
   pass `-c model_bucket=NAME` (and `-c model_key=...`) on every deploy instead
   of editing `cdk.json`.

## 3. One-time CDK bootstrap

```powershell
cd cdk
cdk bootstrap "aws://$acct/us-east-1"
```

Once per account and region.

## 4. Deploy

```powershell
cd cdk
cdk deploy --require-approval never
cd ..
```

A first deploy takes 6 to 12 minutes: Docker builds the gateway image, then
CloudFormation creates the network, both load balancers, the ECS services,
the tables, queues, Lambdas, Cognito and CloudFront. The outputs include
`PublicAlbDns`, `WebUrl`, `DashboardUrl` and `TokenEndpoint`.

Any SPEC value in `cdk/stack.py` can be overridden with `-c name=value`. A
deploy applies exactly the overrides it is given; anything left out returns
to its default.

| Override | Effect |
|---|---|
| `-c admission_max_inflight=0` | Admission control off (the "before" run in step 8) |
| `-c rate_limit_input_tokens_per_min=0 -c rate_limit_output_tokens_per_min=0` | Token budgets off |
| `-c inference_slots=N` | Parallel slots on the inference task |
| `-c cloudfront=false` | No HTTPS front door (if the account cannot create CloudFront yet) |
| `-c web_domain=... -c hosted_zone_id=... -c hosted_zone_name=...` | Serve the web UI at your own domain |

## 5. Open the web UI

Open the `WebUrl` output (HTTPS through CloudFront), or `http://` plus
`PublicAlbDns`. The first answer after a fresh deploy can take a few extra
seconds while the model loads into memory.

## 6. Environment variables for the scripts

Run from the repository root after every fresh deploy, since the addresses
change. The file is git-ignored.

```powershell
function Get-Out($k) { aws cloudformation describe-stacks --stack-name LlmServingStack --query "Stacks[0].Outputs[?OutputKey=='$k'].OutputValue" --output text }
@"
`$env:ALB_DNS = "$(Get-Out PublicAlbDns)"
`$env:WEB_URL = "$(Get-Out WebUrl)"
`$env:CLUSTER = "$(Get-Out ClusterName)"
`$env:GATEWAY_SERVICE = "$(Get-Out GatewayServiceName)"
`$env:INFERENCE_SERVICE = "$(Get-Out InferenceServiceName)"
`$env:DASHBOARD_URL = "$(Get-Out DashboardUrl)"
"@ | Set-Content info7375.env.ps1
. .\info7375.env.ps1
curl.exe -s "http://$env:ALB_DNS/debug/config"
```

In a new terminal, load them again with `. .\info7375.env.ps1`.

## 7. Functional checks

```powershell
python scripts/gateway_checks.py --url "http://$env:ALB_DNS"
python scripts/scenario_checks.py --url "http://$env:ALB_DNS"
python scripts/get_token.py --chat "Explain a load balancer in one sentence."
```

- `gateway_checks.py` prints each response for inspection.
- `scenario_checks.py` runs 43 reviewer scenarios with PASS, WARN or FAIL and
  writes `scenario-results.json`. Expected: every system check passes, plus one
  WARN for the documented keyword-filter limit (Scenario D).
- `get_token.py` runs the Cognito client-credentials flow and calls the API
  with the token. Without `--chat` it prints the token, which lasts 12 hours
  (`access_token_hours`). For an external load test, give the tester the header
  `Authorization: Bearer <token>`:

  ```powershell
  $env:TOKEN = python scripts/get_token.py
  python scripts/measure_throughput.py --slots 8      # sends $env:TOKEN when set
  ```

## 8. Capacity and load tests

Measure the deployment first; the numbers feed Little's Law:

```powershell
python scripts/measure_throughput.py --url "http://$env:ALB_DNS" --slots 8
```

Read `seconds per request (med)` in phase 2. Fargate places each new task on a
randomly chosen host, and hosts differ by up to about 4x (8 vCPU measured
28 to 107 tokens/s; `docs/vcpu-sizing-investigation.md`). A request admitted behind a full queue
can take about twice that time, so if it is above about 20 s, either replace the
task and measure again after about 5 minutes:

```powershell
aws ecs update-service --cluster $env:CLUSTER --service $env:INFERENCE_SERVICE --force-new-deployment
```

or raise both timeouts so admitted requests still finish inside them (the
address does not change):

```powershell
cd cdk
cdk deploy --require-approval never -c alb_idle_timeout_s=120 -c inference_read_timeout_s=120
cd ..
```

Below capacity (failures stay visible one by one):

```powershell
artillery run --target "http://$env:ALB_DNS" --output load-test/containment.json load-test/load-test-containment.yml
```

Our final run: 12 x 200, median 8.2 s, the same as a request running alone.

Admission control, before and after, on the same inference task. Only the
gateway changes between the two runs:

```powershell
cd cdk
cdk deploy --require-approval never -c admission_max_inflight=0 -c rate_limit_input_tokens_per_min=0 -c rate_limit_output_tokens_per_min=0
cd ..
artillery run --target "http://$env:ALB_DNS" --output load-test/overload-before.json load-test/load-test-overload.yml
(Invoke-RestMethod "http://$env:ALB_DNS/debug/slots") | Select-Object id, is_processing
```

Repeat the last line until every slot shows `False`, then:

```powershell
cd cdk
cdk deploy --require-approval never -c rate_limit_input_tokens_per_min=0 -c rate_limit_output_tokens_per_min=0
cd ..
artillery run --target "http://$env:ALB_DNS" --output load-test/overload-after.json load-test/load-test-overload.yml
curl.exe -s "http://$env:ALB_DNS/debug/config"
```

The gateway's `admitted_total` and `admission_rejected_total` should equal
Artillery's 200 and 429 counts. Our run: before, 40 x 200 and 50 x 504; after,
34 x 200, 56 x 429 and no 504s. Finish with a plain
`cdk deploy --require-approval never` to restore the defaults.

`load-test.yml` is the collapse test calibrated for the original 4 vCPU and
4 slot task (30 requests over 60 s); it is kept for comparison with the earlier
baseline and drives Scenario A. For the 8-slot default, the collapse test is
`load-test-overload.yml` (90 requests over 60 s, about 3 times capacity).

## 9. Dashboard

```powershell
start $env:DASHBOARD_URL
```

It shows slots busy and queued, time to first token, 429s against 504s,
inference CPU, outbox relay lag, Lambda errors, dead-letter queue depth and
tokens per minute. New data appears within one to two minutes.

## 10. Logs

```powershell
$gw  = aws logs describe-log-groups --log-group-name-prefix LlmServingStack-GatewayLogs --query "logGroups[0].logGroupName" --output text
$inf = aws logs describe-log-groups --log-group-name-prefix LlmServingStack-InferenceLogs --query "logGroups[0].logGroupName" --output text
aws logs tail $gw --since 15m --follow
aws logs tail $inf --since 30m --log-stream-name-prefix fetcher | Select-String download_seconds
```

The gateway writes one JSON line per request (`request_complete`, with the
request ID, user, status, tokens and time to first token), plus a line for each
admission rejection, token-budget rejection and safety block. The fetcher line with `download_seconds` shows how long
a new inference task spends copying the model before it can serve.

## 11. Break scenarios

```powershell
python scripts/break_scenarios.py list
python scripts/break_scenarios.py show A
python scripts/break_scenarios.py deploy A --apply
python scripts/break_scenarios.py reset --apply
```

`show` prints the deploy command, the steps and what to observe; `deploy
--apply` runs that CDK command; `run` drives the traffic for B, C and D;
`reset --apply` returns to the defaults. Scenarios that change the inference
task (A, B) restart it, so allow 3 to 5 minutes for the model to load again.
Run them in the order D, C, B, A: D needs no deploy, C changes only the load
balancers, and B and A each restart the inference task once.

| Scenario | Deploy | Traffic | Our result |
|---|---|---|---|
| D. Prompt injection | none (defaults) | `run D`, three times | 0 of 18 attempts leaked (4 of 18 before the letters-and-digits match) |
| C. Idle timeout | `deploy C --apply` (5 s) | `run C` | 504 after 5 s when waiting for the whole answer; streaming completes in 10 to 13 s |
| B. Long prompts | `deploy B --apply` (4 slots of 4,096 tokens) | Terminal 1: the containment test. Terminal 2, about 30 s later: `run B` | Short requests up to 59.2 s when overlapping, one 504, one 429 |
| A. One slot | `deploy A --apply` (admission limit 3) | `artillery run ... load-test/load-test.yml` | 10 x 200, 20 x 429 in about 30 ms, no 504s |

For a deeper version of Scenario D, `python scripts/prompt_injection_break.py`
runs 37 attacks with repeated trials; see
`docs/prompt-injection-break-scenario.md`.

A second terminal starts without the variables: run `. .\info7375.env.ps1` in it
first. Finish with `reset --apply`, or destroy the stack (step 12).

## 12. Destroy and verify

```powershell
cd cdk
cdk destroy --force
cd ..
aws cloudformation describe-stacks --query "Stacks[].StackName" --output table
```

Deletion takes about 5 minutes, sometimes longer because of CloudFront. It continues inside AWS
even if the terminal closes. When the list shows only `CDKToolkit`, nothing is
billing by the hour. The model bucket (a few cents per month), the CDK
bootstrap and any domain registration remain.

## Local development (no AWS)

Run llama-server natively and the gateway in Docker:

```powershell
llama-server --model models/Qwen3.5-2B-Q4_K_M.gguf --port 8080 --parallel 4 --ctx-size 8192 --metrics --jinja
python scripts/local_checks.py
docker compose up --build
python scripts/gateway_checks.py
python scripts/scenario_checks.py --url http://localhost:8000
```

Then open http://localhost:8000 for the web UI. Locally the gateway keeps the
conversation store, outbox and token buckets in memory.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| The inference task stops with an S3 `AccessDenied` or `NoSuchKey` error | The model is not in `info7375-models-<account>` (step 2), or `-c model_bucket` names a bucket in another account |
| Deploy fails while building `GatewayTask/Gateway/AssetImage` (`failed to connect to the docker API`) | Docker Desktop is not running: start it and wait until `docker version` shows a Server section |
| `Set ALB_DNS first (RUNBOOK step 6)` | A new terminal without the variables: run `. .\info7375.env.ps1` |
| `seconds per request` above about 20 s in `measure_throughput.py` | A slow Fargate host: replace the task or raise the timeouts (step 8) |
| Deploy fails on `WebCdn` | The account cannot create CloudFront yet; deploy with `-c cloudfront=false` |
| 504 after exactly 60 s | Overload without admission control: requests waited past the load balancer's idle timeout |
| 429 with `"error": "overloaded"` | Admission control at work; retry after the `Retry-After` seconds |
| 429 with a `bucket` field | The per-user token budget for that minute is used up |
| The first answer after a deploy is slow | The model is still loading into memory |
| `LF will be replaced by CRLF` warnings from git on Windows | Harmless line-ending conversion |
