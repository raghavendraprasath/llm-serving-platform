"""test_stack: what the synthesized CloudFormation template says. It proves the template is what we meant, not what AWS will do.   python tests/test_stack.py

Needs the pinned library (pip install -r cdk/requirements.txt). No AWS account and no network: it only generates the template and reads it.
WHAT IT GUARDS: the settings the design depends on (admission sizing, circuit breakers, every queue with a DLQ, the moderation
filter, the outbox stream), the ones that cost money if they drift (autoscaling off by default, DESTROY on every table), and the
outputs and log groups the class load-test procedure and info7375.env expect from the starter.
WHAT IT CANNOT SHOW: that AWS accepts the template. Only a real `cdk deploy` shows that.
"""
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "cdk"))

try:
    import aws_cdk as cdk
    from aws_cdk.assertions import Template
except ImportError:
    print("aws-cdk-lib is not installed: pip install -r cdk/requirements.txt")
    sys.exit(2)
from stack import LlmServingStack  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def template(**context):
    ctx = {"model_bucket": "test-bucket", "model_key": "models/test.gguf"}
    ctx.update({k: str(v) for k, v in context.items()})
    app = cdk.App(context=ctx)
    return Template.from_stack(LlmServingStack(app, "T", env=cdk.Environment(account="123456789012",
                                                                              region="us-east-1"))).to_json()


def of_type(t, kind):
    return {k: v for k, v in t["Resources"].items() if v["Type"] == kind}


def gateway_env(t):
    for td in of_type(t, "AWS::ECS::TaskDefinition").values():
        for c in td["Properties"]["ContainerDefinitions"]:
            if c["Name"] == "Gateway":
                return {e["Name"]: e["Value"] for e in c["Environment"]}
    return {}


def inference_env(t):
    for td in of_type(t, "AWS::ECS::TaskDefinition").values():
        for c in td["Properties"]["ContainerDefinitions"]:
            if c["Name"] == "Inference":
                return {e["Name"]: e["Value"] for e in c["Environment"]}
    return {}


print("DEFAULTS (what we deploy for the TA test)")
t = template()
env = gateway_env(t)
check("admission limit = slots x tasks + buffer = 8 x 1 + 2 = 10", env.get("ADMISSION_MAX_INFLIGHT") == "10"
      and t["Outputs"]["AdmissionMaxInflight"]["Value"] == "10")
check("8 vCPU / 16 GiB, 8 slots, 16384 context (2048 per slot), 8 threads (sizing sweep)",
      inference_env(t).get("LLAMA_PARALLEL") == "8" and inference_env(t).get("LLAMA_CTX") == "16384"
      and inference_env(t).get("LLAMA_THREADS") == "8" and any(
          td["Properties"].get("Cpu") == "8192" and td["Properties"].get("Memory") == "16384"
          for td in of_type(t, "AWS::ECS::TaskDefinition").values()))
check("output cap 256, ITPM 12000, OTPM 8000", env.get("MAX_TOKENS_CAP") == "256"
      and env.get("RATE_LIMIT_INPUT_TOKENS_PER_MIN") == "12000" and env.get("RATE_LIMIT_OUTPUT_TOKENS_PER_MIN") == "8000")
check("auth optional (Artillery sends no token), /debug/slots redacted, safety input_output",
      env.get("AUTH_MODE") == "optional" and env.get("DEBUG_SLOTS_MODE") == "redacted" and env.get("SAFETY_MODE") == "input_output")
check("the gateway knows every table it needs", all(k in env for k in ("RATE_LIMIT_TABLE", "CONVERSATIONS_TABLE", "OUTBOX_TABLE")))
check("the gateway has no SNS topic: it only writes the outbox", "TURN_TOPIC_ARN" not in env)
check("no autoscaling by default (a new task needs minutes; it doubles cost)",
      not of_type(t, "AWS::ApplicationAutoScaling::ScalableTarget"))
services = of_type(t, "AWS::ECS::Service")
check("both services roll back a failed deployment (circuit breaker)", len(services) == 2 and all(
    s["Properties"]["DeploymentConfiguration"]["DeploymentCircuitBreaker"] == {"Enable": True, "Rollback": True}
    for s in services.values()))
tgs = of_type(t, "AWS::ElasticLoadBalancingV2::TargetGroup")
check("the inference target group routes to the least busy task", any(
    {"Key": "load_balancing.algorithm.type", "Value": "least_outstanding_requests"} in tg["Properties"].get("TargetGroupAttributes", [])
    for tg in tgs.values()))
lbs = of_type(t, "AWS::ElasticLoadBalancingV2::LoadBalancer")
check("both ALBs use the 60 s idle timeout", all(
    {"Key": "idle_timeout.timeout_seconds", "Value": "60"} in lb["Properties"]["LoadBalancerAttributes"] for lb in lbs.values()))
endpoints = of_type(t, "AWS::EC2::VPCEndpoint")
check("free gateway endpoints for S3 and DynamoDB", len(endpoints) == 2)

print("\nDATA")
tables = of_type(t, "AWS::DynamoDB::Table")
check("5 tables: conversations, rate limits, outbox, usage, usage idempotency log", len(tables) == 5)
check("every table is on-demand and deleted with the stack", all(
    v["Properties"]["BillingMode"] == "PAY_PER_REQUEST" and v["DeletionPolicy"] == "Delete" for v in tables.values()))
conv = [v for v in tables.values() if len(v["Properties"]["KeySchema"]) == 2]
check("conversations: conversation_id + turn_id", len(conv) == 1 and [a["AttributeName"] for a in conv[0]["Properties"]["KeySchema"]]
      == ["conversation_id", "turn_id"])
streams = [v for v in tables.values() if "StreamSpecification" in v["Properties"]]
check("exactly one table has a stream (the outbox), with NEW_IMAGE", len(streams) == 1 and
      streams[0]["Properties"]["StreamSpecification"]["StreamViewType"] == "NEW_IMAGE")
ttls = [v["Properties"].get("TimeToLiveSpecification", {}).get("AttributeName") for v in tables.values()]
check("rate limits, outbox and the idempotency log expire by TTL", sorted(a for a in ttls if a) == ["expires_at", "expires_at", "ttl"])

print("\nFAN-OUT (Week 5)")
queues = of_type(t, "AWS::SQS::Queue")
main_queues = [q for q in queues.values() if "RedrivePolicy" in q["Properties"]]
check("3 consumer queues, each with a DLQ after 3 receives", len(main_queues) == 3 and all(
    q["Properties"]["RedrivePolicy"]["maxReceiveCount"] == 3 for q in main_queues))
check("visibility timeout 180 s = 6 x the 29 s Lambda timeout", all(q["Properties"]["VisibilityTimeout"] == 180 for q in main_queues))
subs = of_type(t, "AWS::SNS::Subscription")
filters = [s["Properties"].get("FilterPolicy") for s in subs.values()]
check("3 subscriptions; only moderation is filtered, to blocked = true",
      len(subs) == 3 and filters.count(None) == 2 and {"blocked": ["true"]} in filters)
fns = of_type(t, "AWS::Lambda::Function")
app_fns = {k: v for k, v in fns.items() if v["Properties"].get("Handler") == "handler.lambda_handler"}
check("4 Lambdas from lambdas/<name>/handler.py (relay + 3 consumers)", len(app_fns) == 4)
check("all on Python 3.12 with a 29 s timeout", all(v["Properties"]["Runtime"] == "python3.12" and v["Properties"]["Timeout"] == 29
                                                   for v in app_fns.values()))
esms = list(of_type(t, "AWS::Lambda::EventSourceMapping").values())
check("every event source reports partial batch failures", len(esms) == 4 and all(
    e["Properties"].get("FunctionResponseTypes") == ["ReportBatchItemFailures"] for e in esms))
stream_esm = [e for e in esms if "StartingPosition" in e["Properties"]]
check("the outbox relay reads INSERT events only, bisects bad batches, and has an on-failure DLQ",
      len(stream_esm) == 1 and "INSERT" in json.dumps(stream_esm[0]["Properties"].get("FilterCriteria"))
      and stream_esm[0]["Properties"]["BisectBatchOnFunctionError"] is True
      and "OnFailure" in stream_esm[0]["Properties"]["DestinationConfig"])
alarms = of_type(t, "AWS::CloudWatch::Alarm")
check("alarms: 4 DLQs + 3 queue ages + 4 Lambda error rates, all to the alert topic",
      len(alarms) == 11 and all(a["Properties"].get("AlarmActions") for a in alarms.values()))

print("\nIDENTITY (Week 10 LlmGate)")
check("one user pool, no self sign-up", len(of_type(t, "AWS::Cognito::UserPool")) == 1 and
      list(of_type(t, "AWS::Cognito::UserPool").values())[0]["Properties"]["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"])
rs = list(of_type(t, "AWS::Cognito::UserPoolResourceServer").values())
check("resource server 'llm' with exactly one scope, chat", len(rs) == 1 and rs[0]["Properties"]["Identifier"] == "llm"
      and [s["ScopeName"] for s in rs[0]["Properties"]["Scopes"]] == ["chat"])
cl = list(of_type(t, "AWS::Cognito::UserPoolClient").values())
check("one machine client: client_credentials only, with a secret", len(cl) == 1 and
      cl[0]["Properties"]["AllowedOAuthFlows"] == ["client_credentials"] and cl[0]["Properties"]["GenerateSecret"] is True)
check("the gateway checks tokens against this pool's issuer", "cognito-idp" in json.dumps(env.get("COGNITO_ISSUER")))
check("access tokens last 12 hours, long enough for a graded load test",
      cl[0]["Properties"].get("AccessTokenValidity") == 720 and cl[0]["Properties"].get("TokenValidityUnits", {}).get("AccessToken") == "minutes",
      "{} {}".format(cl[0]["Properties"].get("AccessTokenValidity"), cl[0]["Properties"].get("TokenValidityUnits")))

print("\nSTARTER CONTRACT (the class procedure and info7375.env depend on these)")
for name in ("PublicAlbDns", "ClusterName", "GatewayServiceName", "InferenceServiceName", "DashboardUrl"):
    check("output {} is still there".format(name), name in t["Outputs"])
check("dashboard name unchanged: info7375-llm-serving", any(
    d["Properties"]["DashboardName"] == "info7375-llm-serving" for d in of_type(t, "AWS::CloudWatch::Dashboard").values()))

print("\nSCENARIO OVERRIDES (-c)")
t = template(inference_slots=1)
check("Scenario A, -c inference_slots=1: admission follows, 1 + 2 = 3", gateway_env(t).get("ADMISSION_MAX_INFLIGHT") == "3")
t = template(inference_max_count=2, admission_max_inflight=10)
check("Scenario E, -c inference_max_count=2: autoscaling on SlotsBusy appears",
      len(of_type(t, "AWS::ApplicationAutoScaling::ScalableTarget")) == 1 and
      len(of_type(t, "AWS::ApplicationAutoScaling::ScalingPolicy")) == 1)
check("and -c admission_max_inflight=10 overrides the computed limit", gateway_env(t).get("ADMISSION_MAX_INFLIGHT") == "10")
t = template(model_bucket="info7375-models-{account}")
bucket_vars = [e["Value"] for td in of_type(t, "AWS::ECS::TaskDefinition").values()
               for c in td["Properties"]["ContainerDefinitions"] for e in c.get("Environment", []) if e["Name"] == "MODEL_BUCKET"]
check("{account} in model_bucket becomes the deploying account's ID", bucket_vars == ["info7375-models-123456789012"], str(bucket_vars))

t = template(alb_idle_timeout_s=5)
check("Scenario C, -c alb_idle_timeout_s=5 reaches both ALBs", all(
    {"Key": "idle_timeout.timeout_seconds", "Value": "5"} in lb["Properties"]["LoadBalancerAttributes"]
    for lb in of_type(t, "AWS::ElasticLoadBalancingV2::LoadBalancer").values()))
t = template(rate_limit_input_tokens_per_min=0, auth_mode="required")
check("-c rate_limit_input_tokens_per_min=0 turns the input bucket off (Scenario B without the limiter)",
      gateway_env(t).get("RATE_LIMIT_INPUT_TOKENS_PER_MIN") == "0")
check("-c auth_mode=required reaches the gateway", gateway_env(t).get("AUTH_MODE") == "required")

print("\nHTTPS FRONT DOOR (Week 7 CloudFront)")
from aws_cdk import aws_cloudfront as _cf  # noqa: E402
t = template()
dists = list(of_type(t, "AWS::CloudFront::Distribution").values())
cfg = dists[0]["Properties"]["DistributionConfig"] if dists else {}
beh = cfg.get("DefaultCacheBehavior", {})
origin = (cfg.get("Origins") or [{}])[0].get("CustomOriginConfig", {})
check("one CloudFront distribution in front of the public ALB", len(dists) == 1 and "PublicAlb" in json.dumps(cfg.get("Origins")))
check("viewers are redirected to HTTPS and every HTTP method passes through",
      beh.get("ViewerProtocolPolicy") == "redirect-to-https" and len(beh.get("AllowedMethods", [])) == 7)
check("caching is disabled, so personal answers and SSE streams are never cached or buffered",
      beh.get("CachePolicyId") == _cf.CachePolicy.CACHING_DISABLED.cache_policy_id and beh.get("Compress") is False)
check("the origin is the ALB over HTTP with a 60 s read timeout",
      origin.get("OriginProtocolPolicy") == "http-only" and origin.get("OriginReadTimeout") == 60)
check("output WebUrl gives the https address", "WebUrl" in t["Outputs"])
check("no certificate or DNS records unless a domain is given",
      not of_type(t, "AWS::CertificateManager::Certificate") and not of_type(t, "AWS::Route53::RecordSet"))
t = template(web_domain="qlaude.example.com", hosted_zone_id="Z0123456789ABC", hosted_zone_name="example.com")
cfg = list(of_type(t, "AWS::CloudFront::Distribution").values())[0]["Properties"]["DistributionConfig"]
certs = list(of_type(t, "AWS::CertificateManager::Certificate").values())
records = list(of_type(t, "AWS::Route53::RecordSet").values())
check("-c web_domain: a DNS-validated certificate for that name, used by CloudFront (SNI)",
      len(certs) == 1 and certs[0]["Properties"]["DomainName"] == "qlaude.example.com"
      and certs[0]["Properties"]["ValidationMethod"] == "DNS" and cfg.get("Aliases") == ["qlaude.example.com"]
      and cfg.get("ViewerCertificate", {}).get("SslSupportMethod") == "sni-only")
check("-c web_domain: A and AAAA alias records in the given zone, and WebUrl uses the name",
      sorted(r["Properties"]["Type"] for r in records) == ["A", "AAAA"]
      and all(r["Properties"]["HostedZoneId"] == "Z0123456789ABC" for r in records)
      and t["Outputs"]["WebUrl"]["Value"] == "https://qlaude.example.com")
t = template(cloudfront="false")
check("-c cloudfront=false removes it (fallback if the account cannot create CloudFront yet)",
      not of_type(t, "AWS::CloudFront::Distribution") and "WebUrl" not in t["Outputs"])

print("\n{} of {} checks passed".format(sum(RESULTS), len(RESULTS)))
raise SystemExit(0 if all(RESULTS) else 1)
