"""INFO7375 capstone: LLM serving stack (Qlaude), built on the class core.

Architecture:
  Internet -> public ALB :80 -> Gateway (FastAPI, Fargate)
                                  |  1. identity: Cognito access token (LlmGate)
                                  |  2. output budget (max_tokens cap)
                                  |  3. admission control (429 when slots are full)
                                  |  4. conversation repository (DynamoDB)
                                  |  5. token buckets per user, input + output (DynamoDB)
                                  |  6. safety filter (input + output)
                                  |  7. turn + outbox event in ONE transaction
                                  v
                          internal ALB :8080 (least outstanding requests)
                                  v
              Inference tasks (llama.cpp llama-server, Fargate, CPU only)

  Outbox table --DynamoDB Stream--> Lambda: OutboxRelay --> SNS: turn-events
                                     ------------------------------------------
                                SQS: usage        SQS: moderation      SQS: analytics
                                (all turns)       (blocked = "true")   (all turns)
                                    |                  |                   |
                                Lambda:            Lambda:             Lambda:
                             UsageConsumer    ModerationConsumer   AnalyticsConsumer
                                    |
                             DynamoDB Usage (+ idempotency log)

  Each queue has its own DLQ. Every DLQ and queue age alarms to an alert topic.

The model file (GGUF) lives in an S3 bucket that is NOT managed by this stack,
so it survives cdk destroy. An init container (ModelFetcher) copies it into a
task-local volume before llama-server starts.

Where each piece comes from in the course:
  - Strategy / Factory in the gateway, Lambda per folder         (Weeks 1-3, Week 5)
  - Admission limit sized by Little's Law (fail fast)           (Week 3 pool exhaustion)
  - Public ALB -> gateway -> internal ALB -> backend service    (Week 4 microservices)
  - Least-outstanding-requests routing for long requests        (Week 4)
  - SNS -> SQS (+DLQ) -> Lambda fan-out, filter policies,
    partial batch response, idempotency log, alarm helpers      (Week 5 event-driven)
  - Conversation store behind a repository class                (Week 6 repository pattern)
  - Atomic conditional writes, transactions                     (Week 6, midterm gate)
  - X-Request-ID, Server-Timing, Cache-Control, Retry-After     (Week 7 headers)
  - Token bucket per user, in DynamoDB, counting LLM tokens     (Week 10 rate limiting)
  - Cognito machine clients and scopes (LlmGate = MailGate)     (Week 10 Cognito)
  - Transactional outbox, relayed from a DynamoDB Stream        (Week 11 outbox)
  - Deployment circuit breaker: a failing deploy rolls back
    in minutes instead of hanging for hours                     (circuit breaker pattern)
  - CloudWatch dashboard fed by Embedded Metric Format          (every week)

Every value marked SPEC: is a design decision. Override any of them at deploy
time without editing this file, for example:
  cdk deploy -c inference_slots=1 -c alb_idle_timeout_s=5
"""
import os

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_certificatemanager as acm,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_cloudwatch as cw,
    aws_cloudwatch_actions as cw_actions,
    aws_dynamodb as dynamodb,
    aws_ec2 as ec2,
    aws_ecr_assets as ecr_assets,
    aws_ecs as ecs,
    aws_elasticloadbalancingv2 as elbv2,
    aws_lambda as _lambda,
    aws_lambda_event_sources as event_sources,
    aws_logs as logs,
    aws_route53 as route53,
    aws_route53_targets as r53_targets,
    aws_s3 as s3,
    aws_sns as sns,
    aws_sns_subscriptions as subs,
    aws_sqs as sqs,
)
from constructs import Construct

from llm_gate import LlmGate

# Explicit mapping: CDK construct name -> services/ directory.
# Do not derive directory names with string manipulation (see Week 4 notes).
SERVICE_DIRS = {
    "Gateway": "gateway",
    "Inference": "inference",
    "ModelFetcher": "model_fetcher",
}
SERVICES_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "services")
LAMBDAS_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lambdas")

METRIC_NAMESPACE = "INFO7375/LLM"

# SPEC defaults. Each one can be overridden with -c name=value.
DEFAULTS = {
    # Inference tier sizing
    "inference_cpu": "8192",          # SPEC: Fargate vCPU units (8192 = 8 vCPU). Best tokens per
                                      #       dollar in the sizing sweep, but throughput depends on
                                      #       the host CPU Fargate picks: 8 slots gave 81-107 tok/s
                                      #       on AMX hosts (Xeon 8488C/6975P-C), 28 on a Xeon 8259CL.
                                      #       See docs/vcpu-sizing-investigation.md
    "inference_memory": "16384",      # SPEC: MiB. Model + KV cache must fit.
    "inference_count": "1",           # SPEC: number of inference tasks (minimum)
    "inference_max_count": "1",       # SPEC: autoscaling ceiling. 1 = autoscaling off.
                                      #       Scenario E: -c inference_max_count=2
    "inference_slots": "8",           # SPEC: llama-server --parallel (decode slots)
    "inference_ctx": "16384",         # SPEC: total --ctx-size, SPLIT across slots (2048 each)
    "inference_threads": "8",         # SPEC: --threads, usually = vCPU count
    "inference_extra_args": "",       # extra llama-server flags (e.g. "--poll 0"); benchmarking only
    "scale_target_slots_busy": "3",   # SPEC: add a task when avg busy slots > this
    # Gateway tier sizing and behavior
    "gateway_cpu": "512",             # SPEC
    "gateway_memory": "1024",         # SPEC
    "gateway_count": "1",             # SPEC: admission counter is per task, see below
    "inference_read_timeout_s": "60", # SPEC: max silence between upstream chunks
    "safety_mode": "input_output",    # SPEC: off | input | input_output
    "enable_thinking": "false",       # SPEC: Qwen3.5 thinking mode (Break bonus F)
    "max_tokens_cap": "256",          # SPEC: hard ceiling on max_tokens per request
    "admission_queue_buffer": "2",    # SPEC: requests allowed to wait in llama-server
    "rate_limit_input_tokens_per_min": "12000",   # SPEC: ITPM per user (0 = off). Scenario B's
                                      #       long prompts (~3,000 tokens) hit this after 4.
    "rate_limit_output_tokens_per_min": "8000",   # SPEC: OTPM per user (0 = off). Above the
                                      #       ~6,000 tokens/min one 8-slot task can generate, so
                                      #       the TAs' single-user Artillery test meets admission
                                      #       control first, not this limit.
    "history_turns": "4",             # SPEC: stored turns replayed into the prompt
    "debug_slots_mode": "redacted",   # SPEC: full | redacted | off. Full output leaks other
                                      #       users' prompts; redacted keeps is_processing/n_ctx.
    "auth_mode": "optional",          # SPEC: off | optional | required (Cognito access tokens)
    "access_token_hours": "12",       # SPEC: Cognito access-token lifetime (1 to 24 hours)
    # Network / lifecycle
    "alb_idle_timeout_s": "60",       # SPEC: applies to BOTH ALBs
    "health_grace_s": "240",          # SPEC: seconds before ECS trusts health checks
    "cloudfront": "true",             # SPEC: HTTPS front door for the web UI (Week 7). "false"
                                      #       skips it if the account cannot create CloudFront yet.
    "web_domain": "",                 # SPEC: optional own address for the web UI, e.g. qlaude.example.com.
    "hosted_zone_id": "",             #       Needs the Route 53 hosted zone that owns it (its ID
    "hosted_zone_name": "",           #       and name). The certificate is issued in us-east-1.
    # Fan-out
    "queue_age_alarm_s": "300",       # SPEC: alarm when oldest message is older than this
}

class LlmServingStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        def ctx(name: str) -> str:
            value = self.node.try_get_context(name)
            return str(value) if value is not None else DEFAULTS[name]

        def ctx_int(name: str) -> int:
            return int(ctx(name))

        model_bucket_name = self.node.try_get_context("model_bucket")
        model_key = self.node.try_get_context("model_key")
        if not model_bucket_name or model_bucket_name.startswith("REPLACE"):
            raise ValueError(
                "Set model_bucket in cdk.json or pass -c model_bucket=NAME. "
                "See RUNBOOK.md step 2."
            )
        # "{account}" becomes the deploying account's ID, so one cdk.json works
        # in every team member's account (RUNBOOK step 2 creates the bucket
        # info7375-models-<account>).
        model_bucket_name = model_bucket_name.replace("{account}", self.account)

        # Admission limit, from Little's Law: the server can hold `slots`
        # requests generating plus a small buffer waiting. Anything beyond
        # that would wait longer than the ALB idle timeout and turn into a
        # 504 after a full minute, so the gateway rejects it immediately.
        # Can be set directly with -c admission_max_inflight=N.
        admission_max_inflight = self.node.try_get_context("admission_max_inflight")
        if admission_max_inflight is None:
            admission_max_inflight = (
                ctx_int("inference_slots") * ctx_int("inference_count")
                + ctx_int("admission_queue_buffer")
            )

        # ------------------------------------------------------------------
        # Network
        # ------------------------------------------------------------------
        vpc = ec2.Vpc(self, "Vpc", max_azs=2, nat_gateways=1)
        # Gateway endpoints are free: S3 (model download) and DynamoDB
        # (every chat request) stay off the NAT gateway.
        vpc.add_gateway_endpoint("S3Endpoint", service=ec2.GatewayVpcEndpointAwsService.S3)
        vpc.add_gateway_endpoint(
            "DynamoDbEndpoint", service=ec2.GatewayVpcEndpointAwsService.DYNAMODB
        )
        cluster = ecs.Cluster(self, "Cluster", vpc=vpc, container_insights=True)

        x86 = ecs.RuntimePlatform(
            cpu_architecture=ecs.CpuArchitecture.X86_64,
            operating_system_family=ecs.OperatingSystemFamily.LINUX,
        )

        def image_for(service: str) -> ecs.ContainerImage:
            return ecs.ContainerImage.from_asset(
                os.path.join(SERVICES_ROOT, SERVICE_DIRS[service]),
                platform=ecr_assets.Platform.LINUX_AMD64,
            )

        def log_group(name: str) -> logs.LogGroup:
            return logs.LogGroup(
                self,
                name + "Logs",
                retention=logs.RetentionDays.ONE_WEEK,
                removal_policy=RemovalPolicy.DESTROY,
            )

        def llm_metric(name, stat, label):
            return cw.Metric(
                namespace=METRIC_NAMESPACE,
                metric_name=name,
                dimensions_map={"Service": "gateway"},
                statistic=stat,
                period=Duration.minutes(1),
                label=label,
            )

        idle_timeout = Duration.seconds(ctx_int("alb_idle_timeout_s"))

        # A failing deployment rolls back after a few failed task starts
        # instead of waiting up to 3 hours.
        circuit_breaker = ecs.DeploymentCircuitBreaker(enable=True, rollback=True)

        # ------------------------------------------------------------------
        # Inference tier: ModelFetcher (init) + llama-server
        # ------------------------------------------------------------------
        model_bucket = s3.Bucket.from_bucket_name(self, "ModelBucket", model_bucket_name)

        inf_task = ecs.FargateTaskDefinition(
            self,
            "InferenceTask",
            cpu=ctx_int("inference_cpu"),
            memory_limit_mib=ctx_int("inference_memory"),
            runtime_platform=x86,
        )
        # Task-local scratch volume (Fargate ephemeral storage, 20 GiB default).
        inf_task.add_volume(name="models")
        model_bucket.grant_read(inf_task.task_role)

        inf_logs = log_group("Inference")

        fetcher = inf_task.add_container(
            "ModelFetcher",
            image=image_for("ModelFetcher"),
            essential=False,
            environment={
                "MODEL_BUCKET": model_bucket_name,
                "MODEL_KEY": model_key,
                "MODEL_PATH": "/models/model.gguf",
            },
            logging=ecs.LogDrivers.aws_logs(stream_prefix="fetcher", log_group=inf_logs),
        )
        fetcher.add_mount_points(
            ecs.MountPoint(container_path="/models", source_volume="models", read_only=False)
        )

        server = inf_task.add_container(
            "Inference",
            image=image_for("Inference"),
            essential=True,
            environment={
                "MODEL_PATH": "/models/model.gguf",
                "LLAMA_PARALLEL": ctx("inference_slots"),
                "LLAMA_CTX": ctx("inference_ctx"),
                "LLAMA_THREADS": ctx("inference_threads"),
                "LLAMA_EXTRA_ARGS": ctx("inference_extra_args"),
                "LLAMA_PORT": "8080",
            },
            port_mappings=[ecs.PortMapping(container_port=8080)],
            logging=ecs.LogDrivers.aws_logs(stream_prefix="inference", log_group=inf_logs),
        )
        server.add_mount_points(
            ecs.MountPoint(container_path="/models", source_volume="models", read_only=True)
        )
        server.add_container_dependencies(
            ecs.ContainerDependency(
                container=fetcher,
                condition=ecs.ContainerDependencyCondition.SUCCESS,
            )
        )

        inf_sg = ec2.SecurityGroup(
            self, "InferenceSg", vpc=vpc, description="Inference tasks", allow_all_outbound=True
        )
        inf_service = ecs.FargateService(
            self,
            "InferenceService",
            cluster=cluster,
            task_definition=inf_task,
            desired_count=ctx_int("inference_count"),
            security_groups=[inf_sg],
            enable_execute_command=True,
            health_check_grace_period=Duration.seconds(ctx_int("health_grace_s")),
            circuit_breaker=circuit_breaker,
            min_healthy_percent=100,
        )

        internal_alb = elbv2.ApplicationLoadBalancer(
            self,
            "InternalAlb",
            vpc=vpc,
            internet_facing=False,
            idle_timeout=idle_timeout,
        )
        inf_listener = internal_alb.add_listener(
            "InferenceListener",
            port=8080,
            protocol=elbv2.ApplicationProtocol.HTTP,  # explicit: non-standard port
            open=False,
        )
        inf_listener.add_targets(
            "InferenceTargets",
            port=8080,
            protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[
                inf_service.load_balancer_target(
                    container_name="Inference", container_port=8080
                )
            ],
            # Requests last 5-30 s, so round robin would stack work on a busy
            # task while another sits idle. Send to the least busy target.
            load_balancing_algorithm_type=elbv2.TargetGroupLoadBalancingAlgorithmType.LEAST_OUTSTANDING_REQUESTS,
            health_check=elbv2.HealthCheck(
                path="/health",  # llama-server returns 503 while the model loads
                interval=Duration.seconds(15),
                timeout=Duration.seconds(5),
                healthy_threshold_count=2,
                unhealthy_threshold_count=3,
            ),
            deregistration_delay=Duration.seconds(30),
        )

        # Horizontal scale-out (Scenario E). Off by default (max = min = 1)
        # because a new task needs 2-4 minutes (image pull, S3 fetch, model
        # load, two health checks): longer than a 60 s load test, and it
        # doubles the inference cost while it runs. Turn on with
        # -c inference_max_count=2 and redeploy with a matching
        # -c admission_max_inflight so the gateway admits the extra slots.
        # CAVEAT: the gateway reads SlotsBusy through the internal ALB, so each
        # reading describes one task, not the average across tasks.
        if ctx_int("inference_max_count") > ctx_int("inference_count"):
            scaling = inf_service.auto_scale_task_count(
                min_capacity=ctx_int("inference_count"),
                max_capacity=ctx_int("inference_max_count"),
            )
            scaling.scale_to_track_custom_metric(
                "SlotsBusyTracking",
                metric=llm_metric("SlotsBusy", "Average", "slots busy"),
                target_value=float(ctx("scale_target_slots_busy")),
                scale_out_cooldown=Duration.seconds(60),
                scale_in_cooldown=Duration.seconds(300),
            )

        # ------------------------------------------------------------------
        # Identity: Cognito machine tokens (Week 10 MailGate pattern)
        # ------------------------------------------------------------------
        gate = LlmGate(self, "LlmGate", token_hours=ctx_int("access_token_hours"))

        # ------------------------------------------------------------------
        # Data (all on-demand, all DESTROY: lab data)
        # ------------------------------------------------------------------
        def table(name, pk, sk=None, ttl=None, stream=None):
            return dynamodb.Table(
                self, name,
                partition_key=dynamodb.Attribute(name=pk, type=dynamodb.AttributeType.STRING),
                sort_key=dynamodb.Attribute(name=sk, type=dynamodb.AttributeType.NUMBER) if sk else None,
                billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
                time_to_live_attribute=ttl,
                stream=stream,
                removal_policy=RemovalPolicy.DESTROY,
            )

        # One item per turn. Written with attribute_not_exists(turn_id), and
        # the history is replayed from here, so a client cannot invent
        # earlier assistant turns (Scenario D, fake history).
        conversations = table("Conversations", "conversation_id", sk="turn_id")
        # One token-bucket item per user (Week 10 homework). TTL removes idle users.
        rate_limits = table("RateLimits", "key", ttl="expires_at")
        # Transactional outbox (Week 11). Its stream replaces Week 11's poller.
        outbox = table("Outbox", "event_id", ttl="expires_at",
                       stream=dynamodb.StreamViewType.NEW_IMAGE)
        # Running totals per user, and the consumer's idempotency log (Week 5).
        usage = table("Usage", "user_id")
        usage_processed = table("UsageProcessed", "event_id", ttl="ttl")

        # ------------------------------------------------------------------
        # Fan-out: outbox stream -> relay -> SNS -> SQS (+DLQ) -> Lambda (Week 5)
        # ------------------------------------------------------------------
        turn_topic = sns.Topic(self, "TurnEventsTopic", display_name="Info7375 LLM turn events")
        alert_topic = sns.Topic(self, "AlertTopic", display_name="Info7375-LLM-Alerts")

        # -- Helper: build a queue + its DLQ (same signature as Week 5) --------
        def make_queue(name: str, visibility_timeout_s: int = 180,
                       max_receive_count: int = 3,
                       retention_days: int = 4) -> tuple:
            dlq = sqs.Queue(
                self, f"{name}Dlq",
                retention_period=Duration.days(14),
                # DLQ messages kept 14 days - long enough to investigate and replay
            )
            queue = sqs.Queue(
                self, f"{name}Queue",
                visibility_timeout=Duration.seconds(visibility_timeout_s),
                retention_period=Duration.days(retention_days),
                dead_letter_queue=sqs.DeadLetterQueue(max_receive_count=max_receive_count, queue=dlq),
            )
            return queue, dlq

        # Visibility timeout = 6 x Lambda timeout (29 s) per AWS recommendation
        usage_queue, usage_dlq = make_queue("Usage", 180, 3)
        moderation_queue, moderation_dlq = make_queue("Moderation", 180, 3)
        analytics_queue, analytics_dlq = make_queue("Analytics", 180, 3)

        # Usage and analytics see every turn. Moderation only sees blocked
        # turns: the filter runs in SNS, so the moderation Lambda is never
        # invoked for the normal case.
        turn_topic.add_subscription(subs.SqsSubscription(usage_queue))
        turn_topic.add_subscription(subs.SqsSubscription(
            moderation_queue,
            filter_policy={"blocked": sns.SubscriptionFilter.string_filter(allowlist=["true"])},
        ))
        turn_topic.add_subscription(subs.SqsSubscription(analytics_queue))

        common_env = {
            "TURN_TOPIC_ARN": turn_topic.topic_arn,
            "USAGE_TABLE": usage.table_name,
            "USAGE_PROCESSED_TABLE": usage_processed.table_name,
            "METRIC_NAMESPACE": METRIC_NAMESPACE,
            "LOG_LEVEL": "INFO",
        }

        def make_lambda(name: str, folder: str, memory_mb: int = 128) -> _lambda.Function:
            return _lambda.Function(
                self, name,
                runtime=_lambda.Runtime.PYTHON_3_12,
                handler="handler.lambda_handler",
                code=_lambda.Code.from_asset(os.path.join(LAMBDAS_ROOT, folder)),
                timeout=Duration.seconds(29),
                memory_size=memory_mb,
                environment=common_env,
                log_retention=logs.RetentionDays.ONE_WEEK,
            )

        # -- Lambda: OutboxRelay (DynamoDB Stream -> SNS) -------------------
        relay_fn = make_lambda("OutboxRelay", "outbox_relay")
        relay_dlq = sqs.Queue(self, "OutboxRelayDlq", retention_period=Duration.days(14))
        relay_fn.add_event_source(event_sources.DynamoEventSource(
            outbox,
            starting_position=_lambda.StartingPosition.TRIM_HORIZON,
            batch_size=25,
            retry_attempts=3,
            bisect_batch_on_error=True,       # isolate a poison record instead of retrying the batch
            report_batch_item_failures=True,
            on_failure=event_sources.SqsDlq(relay_dlq),
            # TTL deletions also appear on the stream: relay new rows only
            filters=[_lambda.FilterCriteria.filter({"eventName": _lambda.FilterRule.is_equal("INSERT")})],
        ))
        turn_topic.grant_publish(relay_fn)

        # -- Lambda: consumers ----------------------------------------------
        usage_fn = make_lambda("UsageConsumer", "usage_consumer", 256)
        usage_fn.add_event_source(event_sources.SqsEventSource(
            usage_queue,
            batch_size=10,
            # Partial batch response: if 3 of 10 messages fail,
            # only those 3 are retried - not the whole batch
            report_batch_item_failures=True,
        ))
        usage.grant_read_write_data(usage_fn)
        usage_processed.grant_read_write_data(usage_fn)

        moderation_fn = make_lambda("ModerationConsumer", "moderation_consumer")
        moderation_fn.add_event_source(event_sources.SqsEventSource(
            moderation_queue, batch_size=1, report_batch_item_failures=True,
        ))

        analytics_fn = make_lambda("AnalyticsConsumer", "analytics_consumer")
        analytics_fn.add_event_source(event_sources.SqsEventSource(
            analytics_queue,
            batch_size=25,                     # analytics tolerates higher batching
            max_batching_window=Duration.seconds(30),  # required by Lambda when batch_size > 10
            report_batch_item_failures=True,
        ))

        # -- CloudWatch alarms (Week 5 helpers) -----------------------------
        def dlq_alarm(name: str, dlq: sqs.Queue, threshold: int = 0, critical: bool = True):
            alarm = cw.Alarm(
                self, f"{name}DlqAlarm",
                alarm_description=f"{name} DLQ depth > {threshold} - "
                                  f"{'CRITICAL: lost business outcomes' if critical else 'analytics lag'}",
                metric=dlq.metric_approximate_number_of_messages_visible(
                    period=Duration.minutes(1), statistic="Maximum"),
                threshold=threshold,
                evaluation_periods=1,
                comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            )
            alarm.add_alarm_action(cw_actions.SnsAction(alert_topic))
            return alarm

        def queue_age_alarm(name: str, queue: sqs.Queue, threshold_s: int = 300):
            alarm = cw.Alarm(
                self, f"{name}AgeAlarm",
                alarm_description=f"{name} oldest message > {threshold_s}s - consumer lagging",
                metric=queue.metric_approximate_age_of_oldest_message(
                    period=Duration.minutes(1), statistic="Maximum"),
                threshold=threshold_s,
                evaluation_periods=3,
                comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            )
            alarm.add_alarm_action(cw_actions.SnsAction(alert_topic))
            return alarm

        age_limit = ctx_int("queue_age_alarm_s")
        # Usage = billing and the relay = every event: any loss is critical
        dlq_alarm("Usage", usage_dlq, threshold=0, critical=True)
        dlq_alarm("OutboxRelay", relay_dlq, threshold=0, critical=True)
        dlq_alarm("Moderation", moderation_dlq, threshold=0, critical=True)
        dlq_alarm("Analytics", analytics_dlq, threshold=10, critical=False)
        queue_age_alarm("Usage", usage_queue, age_limit)
        queue_age_alarm("Moderation", moderation_queue, age_limit)
        queue_age_alarm("Analytics", analytics_queue, 2 * age_limit)

        consumer_fns = [("relay", relay_fn), ("usage", usage_fn),
                        ("moderation", moderation_fn), ("analytics", analytics_fn)]
        for fn_name, fn in consumer_fns:
            cw.Alarm(
                self, f"{fn_name.capitalize()}ErrorAlarm",
                alarm_description=f"{fn_name} Lambda errors > 5 in 5 minutes",
                metric=fn.metric_errors(period=Duration.minutes(5), statistic="Sum"),
                threshold=5,
                evaluation_periods=2,
                comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        # ------------------------------------------------------------------
        # Gateway tier
        # ------------------------------------------------------------------
        gw_task = ecs.FargateTaskDefinition(
            self,
            "GatewayTask",
            cpu=ctx_int("gateway_cpu"),
            memory_limit_mib=ctx_int("gateway_memory"),
            runtime_platform=x86,
        )
        conversations.grant_read_write_data(gw_task.task_role)
        rate_limits.grant_read_write_data(gw_task.task_role)
        outbox.grant_write_data(gw_task.task_role)  # the gateway never talks to SNS

        gw_task.add_container(
            "Gateway",
            image=image_for("Gateway"),
            essential=True,
            environment={
                "INFERENCE_URL": "http://{}:8080".format(internal_alb.load_balancer_dns_name),
                "INFERENCE_READ_TIMEOUT_S": ctx("inference_read_timeout_s"),
                "SAFETY_MODE": ctx("safety_mode"),
                "ENABLE_THINKING": ctx("enable_thinking"),
                "METRIC_NAMESPACE": METRIC_NAMESPACE,
                "EXPOSE_DEBUG": "true",  # /debug/metrics and /debug/config: the TAs use them
                "DEBUG_SLOTS_MODE": ctx("debug_slots_mode"),
                # Design features implemented in services/gateway/
                "AUTH_MODE": ctx("auth_mode"),
                "COGNITO_ISSUER": gate.issuer,
                "AUTH_SCOPE": LlmGate.SCOPE,
                "MAX_TOKENS_CAP": ctx("max_tokens_cap"),
                "ADMISSION_MAX_INFLIGHT": str(admission_max_inflight),
                "RATE_LIMIT_TABLE": rate_limits.table_name,
                "RATE_LIMIT_INPUT_TOKENS_PER_MIN": ctx("rate_limit_input_tokens_per_min"),
                "RATE_LIMIT_OUTPUT_TOKENS_PER_MIN": ctx("rate_limit_output_tokens_per_min"),
                "CONVERSATIONS_TABLE": conversations.table_name,
                "OUTBOX_TABLE": outbox.table_name,
                "HISTORY_TURNS": ctx("history_turns"),
            },
            port_mappings=[ecs.PortMapping(container_port=8000)],
            logging=ecs.LogDrivers.aws_logs(stream_prefix="gateway", log_group=log_group("Gateway")),
        )
        gw_sg = ec2.SecurityGroup(
            self, "GatewaySg", vpc=vpc, description="Gateway tasks", allow_all_outbound=True
        )
        gw_service = ecs.FargateService(
            self,
            "GatewayService",
            cluster=cluster,
            task_definition=gw_task,
            desired_count=ctx_int("gateway_count"),
            security_groups=[gw_sg],
            enable_execute_command=True,
            health_check_grace_period=Duration.seconds(60),
            circuit_breaker=circuit_breaker,
            min_healthy_percent=100,
        )
        internal_alb.connections.allow_from(
            gw_sg, ec2.Port.tcp(8080), "Gateway to internal ALB"
        )

        public_alb = elbv2.ApplicationLoadBalancer(
            self,
            "PublicAlb",
            vpc=vpc,
            internet_facing=True,
            idle_timeout=idle_timeout,
        )
        public_listener = public_alb.add_listener(
            "PublicListener", port=80, protocol=elbv2.ApplicationProtocol.HTTP, open=True
        )
        public_listener.add_targets(
            "GatewayTargets",
            port=8000,
            protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[gw_service.load_balancer_target(container_name="Gateway", container_port=8000)],
            health_check=elbv2.HealthCheck(path="/health", interval=Duration.seconds(15)),
            deregistration_delay=Duration.seconds(30),
        )

        # ------------------------------------------------------------------
        # HTTPS front door (Week 7 CDN pattern). The public ALB serves plain
        # HTTP: browsers warn on HTTP pages and refuse the microphone there.
        # CloudFront gives the web UI an https:// address with its default
        # certificate, so no domain is needed. Caching is OFF: every answer is
        # personal, and server-sent events must pass through unbuffered.
        # POST requests keep their Authorization header. Artillery and the
        # scripts still call the ALB directly, so measurements are unchanged.
        # ------------------------------------------------------------------
        web_cdn = None
        web_domain = ctx("web_domain").strip().lower().rstrip(".")
        if ctx("cloudfront") == "true":
            zone = cert = None
            if web_domain:
                # Own address: a DNS-validated certificate (Route 53 writes the
                # validation record itself) and alias records to CloudFront.
                if not (ctx("hosted_zone_id") and ctx("hosted_zone_name")):
                    raise ValueError("web_domain needs -c hosted_zone_id=... and -c hosted_zone_name=...")
                zone = route53.HostedZone.from_hosted_zone_attributes(
                    self, "WebZone", hosted_zone_id=ctx("hosted_zone_id"), zone_name=ctx("hosted_zone_name"))
                cert = acm.Certificate(self, "WebCert", domain_name=web_domain,
                                       validation=acm.CertificateValidation.from_dns(zone))
            web_cdn = cloudfront.Distribution(
                self,
                "WebCdn",
                comment="HTTPS front door for the LLM gateway and its web UI",
                domain_names=[web_domain] if web_domain else None,
                certificate=cert,
                price_class=cloudfront.PriceClass.PRICE_CLASS_100,
                default_behavior=cloudfront.BehaviorOptions(
                    origin=origins.LoadBalancerV2Origin(
                        public_alb,
                        protocol_policy=cloudfront.OriginProtocolPolicy.HTTP_ONLY,
                        read_timeout=Duration.seconds(60),     # the ALB idle timeout; replies stream in well under it
                        keepalive_timeout=Duration.seconds(60),
                    ),
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                    cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                    origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
                    compress=False,
                ),
            )
            if web_domain:
                alias = route53.RecordTarget.from_alias(r53_targets.CloudFrontTarget(web_cdn))
                route53.ARecord(self, "WebAlias", zone=zone, record_name=web_domain + ".", target=alias)
                route53.AaaaRecord(self, "WebAliasV6", zone=zone, record_name=web_domain + ".", target=alias)

        # ------------------------------------------------------------------
        # Dashboard
        # ------------------------------------------------------------------
        def alb_metric(alb, name, stat, label):
            return cw.Metric(
                namespace="AWS/ApplicationELB",
                metric_name=name,
                dimensions_map={"LoadBalancer": alb.load_balancer_full_name},
                statistic=stat,
                period=Duration.minutes(1),
                label=label,
            )

        dashboard = cw.Dashboard(self, "Dashboard", dashboard_name="info7375-llm-serving")
        dashboard.add_widgets(
            cw.GraphWidget(
                title="Slots: busy vs queued, and gateway in-flight (primary instrument)",
                left=[
                    llm_metric("SlotsBusy", "Maximum", "slots busy"),
                    llm_metric("RequestsQueued", "Maximum", "requests queued in llama-server"),
                    llm_metric("InFlight", "Maximum", "admitted in-flight (gateway)"),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Time to first token (ms)",
                left=[
                    llm_metric("TTFTms", "p50", "TTFT p50"),
                    llm_metric("TTFTms", "p99", "TTFT p99"),
                ],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cw.GraphWidget(
                title="Output tokens/s per request (avg) and inference CPU",
                left=[llm_metric("OutputTokensPerSecond", "Average", "tok/s per request")],
                right=[inf_service.metric_cpu_utilization(period=Duration.minutes(1))],
                width=12,
            ),
            cw.GraphWidget(
                title="Fast rejections (429) vs slow failures (504)",
                left=[
                    llm_metric("AdmissionRejects", "Sum", "429 overloaded (admission)"),
                    llm_metric("RateLimitRejects", "Sum", "429 token budget (per user)"),
                    llm_metric("SafetyBlocks", "Sum", "safety blocks"),
                    llm_metric("UpstreamErrors", "Sum", "upstream errors"),
                    alb_metric(public_alb, "HTTPCode_ELB_504_Count", "Sum", "public ALB 504"),
                    alb_metric(public_alb, "HTTPCode_ELB_502_Count", "Sum", "public ALB 502"),
                ],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cw.GraphWidget(
                title="ALB target response time p99 (s)",
                left=[
                    alb_metric(public_alb, "TargetResponseTime", "p99", "public ALB (gateway)"),
                    alb_metric(internal_alb, "TargetResponseTime", "p99", "internal ALB (inference)"),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Inference tasks running (autoscaling)",
                left=[
                    cw.Metric(
                        namespace="ECS/ContainerInsights",
                        metric_name="RunningTaskCount",
                        dimensions_map={
                            "ClusterName": cluster.cluster_name,
                            "ServiceName": inf_service.service_name,
                        },
                        statistic="Average",
                        period=Duration.minutes(1),
                        label="inference tasks",
                    )
                ],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cw.GraphWidget(
                title="Token budgets and identity",
                left=[
                    llm_metric("InputTokens", "Sum", "input tokens (real, llama.cpp)"),
                    llm_metric("OutputTokens", "Sum", "output tokens"),
                ],
                right=[
                    llm_metric("MaxTokensCapped", "Sum", "max_tokens capped"),
                    llm_metric("AuthRejects", "Sum", "401/403 auth"),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Fan-out: outbox relay lag (ms) and oldest message age (s)",
                left=[relay_fn.metric("IteratorAge", period=Duration.minutes(1),
                                      statistic="Maximum", label="outbox stream lag (ms)")],
                right=[
                    q.metric_approximate_age_of_oldest_message(
                        period=Duration.minutes(1), statistic="Maximum", label=n)
                    for n, q in [("usage", usage_queue), ("moderation", moderation_queue),
                                 ("analytics", analytics_queue)]
                ],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cw.GraphWidget(
                title="DLQ depths - non-zero = action required",
                left=[
                    d.metric_approximate_number_of_messages_visible(
                        period=Duration.minutes(1), statistic="Maximum", label=n)
                    for n, d in [("relay-dlq", relay_dlq), ("usage-dlq", usage_dlq),
                                 ("moderation-dlq", moderation_dlq), ("analytics-dlq", analytics_dlq)]
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Lambda invocations and errors",
                left=[fn.metric_invocations(period=Duration.minutes(1), statistic="Sum", label=n)
                      for n, fn in consumer_fns],
                right=[fn.metric_errors(period=Duration.minutes(1), statistic="Sum", label=n + " errors")
                       for n, fn in consumer_fns],
                width=12,
            ),
        )

        # ------------------------------------------------------------------
        # Outputs
        # ------------------------------------------------------------------
        CfnOutput(self, "PublicAlbDns", value=public_alb.load_balancer_dns_name)
        if web_cdn is not None:
            CfnOutput(self, "WebUrl", value="https://" + (web_domain or web_cdn.distribution_domain_name),
                      description="The chat web UI over HTTPS (CloudFront in front of the public ALB)")
        CfnOutput(self, "ClusterName", value=cluster.cluster_name)
        CfnOutput(self, "GatewayServiceName", value=gw_service.service_name)
        CfnOutput(self, "InferenceServiceName", value=inf_service.service_name)
        CfnOutput(self, "ConversationsTable", value=conversations.table_name)
        CfnOutput(self, "RateLimitTable", value=rate_limits.table_name)
        CfnOutput(self, "UsageTable", value=usage.table_name)
        CfnOutput(self, "OutboxTable", value=outbox.table_name)
        CfnOutput(self, "TurnTopicArn", value=turn_topic.topic_arn)
        CfnOutput(self, "AlertTopicArn", value=alert_topic.topic_arn,
                  description="Subscribe your email to receive DLQ and lag alarms")
        CfnOutput(self, "UserPoolId", value=gate.pool.user_pool_id)
        CfnOutput(self, "ChatClientId", value=gate.client.user_pool_client_id)
        CfnOutput(self, "TokenEndpoint", value=gate.token_endpoint,
                  description="POST client_credentials here for an llm/chat access token (scripts/get_token.py)")
        CfnOutput(self, "AdmissionMaxInflight", value=str(admission_max_inflight))
        CfnOutput(
            self,
            "DashboardUrl",
            value="https://{}.console.aws.amazon.com/cloudwatch/home?region={}#dashboards:name=info7375-llm-serving".format(
                self.region, self.region
            ),
        )
