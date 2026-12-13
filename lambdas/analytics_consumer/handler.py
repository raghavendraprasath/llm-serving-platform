"""
AnalyticsConsumer Lambda
========================
Triggered by: SQS analytics-queue (unfiltered: every turn, blocked or not)
Does:
  1. Extracts the event from the SQS/SNS envelope (tolerates any event shape
     with .get() defaults, like Week 5's AnalyticsConsumer)
  2. Emits per-turn product metrics with Embedded Metric Format:
       TurnTokens        input + output tokens of the turn
       ConversationTurns 1 per stored turn, 0 for stateless requests
       VerifiedTurns     1 when the caller used a Cognito token
  3. Never fails a record for a missing field: analytics tolerates gaps,
     billing (UsageConsumer) does not.

Week 5 sent analytics to a Kinesis stream for Week 8's windowed aggregation.
Here CloudWatch metrics are the sink, which keeps the capstone stack small and
free when idle; Kinesis is the upgrade path if per-user windows are needed.
"""
import json
import logging
import os
import time

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

METRIC_NAMESPACE = os.getenv("METRIC_NAMESPACE", "INFO7375/LLM")


def lambda_handler(event, context):
    batch_item_failures = []
    for record in event["Records"]:
        try:
            _process_record(record)
        except Exception as exc:
            logger.error(json.dumps({"event": "record_processing_failed",
                                     "message_id": record["messageId"], "error": str(exc)}))
            batch_item_failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": batch_item_failures}


def _process_record(record: dict):
    body = json.loads(record["body"])
    message = json.loads(body.get("Message", "{}"))
    tokens = int(message.get("input_tokens") or 0) + int(message.get("output_tokens") or 0)
    stored = message.get("conversation_id") not in (None, "stateless")
    print(json.dumps({
        "_aws": {"Timestamp": int(time.time() * 1000),
                 "CloudWatchMetrics": [{"Namespace": METRIC_NAMESPACE,
                                        "Dimensions": [["Service"]],
                                        "Metrics": [{"Name": "TurnTokens", "Unit": "Count"},
                                                    {"Name": "ConversationTurns", "Unit": "Count"},
                                                    {"Name": "VerifiedTurns", "Unit": "Count"}]}]},
        "Service": "analytics",
        "TurnTokens": tokens,
        "ConversationTurns": 1 if stored else 0,
        "VerifiedTurns": 1 if message.get("verified") else 0,
        "event_id": message.get("event_id"),
    }), flush=True)
