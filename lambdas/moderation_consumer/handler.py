"""
ModerationConsumer Lambda
=========================
Triggered by: SQS moderation-queue, subscribed with the SNS filter policy
              blocked = "true" (Week 5 filter policies), so it only ever
              receives turns the safety filter blocked.
Does:
  1. Extracts the event from the SQS/SNS envelope
  2. Writes one structured audit line per blocked turn (who, which
     conversation, which request id), searchable in CloudWatch Logs Insights
  3. Emits a BlockedTurns metric per user (Embedded Metric Format), so one
     user probing the filter over and over stands out on a graph

Why a separate consumer: a human (or a stricter, slower classifier) reviews
blocked attempts. That work must never slow the chat path, and a failure here
must never lose a billing record; separate queues and DLQs give both.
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
    message = json.loads(body["Message"])
    if not message.get("blocked"):
        return  # the filter policy should make this impossible; tolerate it anyway
    audit = {
        "event": "blocked_turn",
        "event_id": message["event_id"],
        "user_id": message["user_id"],
        "verified": message.get("verified", False),
        "conversation_id": message.get("conversation_id"),
        "turn_id": message.get("turn_id"),
        "request_id": message.get("request_id"),
    }
    print(json.dumps(audit), flush=True)
    print(json.dumps({
        "_aws": {"Timestamp": int(time.time() * 1000),
                 "CloudWatchMetrics": [{"Namespace": METRIC_NAMESPACE,
                                        "Dimensions": [["Service"]],
                                        "Metrics": [{"Name": "BlockedTurns", "Unit": "Count"}]}]},
        "Service": "moderation",
        "BlockedTurns": 1,
        "user_id": message["user_id"],  # a property, searchable, not a dimension (no cost per user)
    }), flush=True)
