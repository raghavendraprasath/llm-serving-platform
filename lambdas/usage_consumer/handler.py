"""
UsageConsumer Lambda
====================
Triggered by: SQS usage-queue (batch_size=10, partial batch failures enabled)
Does:
  1. Extracts the TurnCompleted event from the SQS/SNS envelope
  2. In ONE DynamoDB transaction:
       - records event_id in the idempotency table (only if it is new)
       - adds input_tokens, output_tokens and 1 turn to the user's totals
  3. Returns batch item failures for any messages that failed processing

IDEMPOTENCY KEY: event_id
Week 5's InventoryConsumer checked the idempotency log, then decremented, then
wrote the log. A crash between the decrement and the log write would still
count twice. Here the check, the counter update and the log write are one
transaction (Week 6 atomic updates): either the event is counted exactly once,
or nothing happens and SQS retries it.

This is the table a billing system would read: tokens per user, the same unit
the rate limiter enforces.
"""
import json
import logging
import os
import time

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

dynamodb_client = boto3.client("dynamodb")

USAGE_TABLE = os.environ["USAGE_TABLE"]
USAGE_PROCESSED_TABLE = os.environ["USAGE_PROCESSED_TABLE"]
TTL_SECONDS = 7 * 24 * 3600  # idempotency log TTL: 7 days (longer than SQS retention)


def lambda_handler(event, context):
    """Returns {"batchItemFailures": [...]} for any messages that failed.
    SQS will redeliver ONLY those messages - not the whole batch."""
    batch_item_failures = []
    for record in event["Records"]:
        message_id = record["messageId"]
        try:
            _process_record(record)
        except Exception as exc:
            logger.error(json.dumps({"event": "record_processing_failed",
                                     "message_id": message_id, "error": str(exc)}))
            batch_item_failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": batch_item_failures}


def _process_record(record: dict):
    # -- Unwrap SNS -> SQS envelope -----------------------------------------
    body = json.loads(record["body"])
    message = json.loads(body["Message"])  # SNS wraps the payload in "Message"

    event_id = message["event_id"]
    user_id = message["user_id"]
    input_tokens = int(message.get("input_tokens") or 0)
    output_tokens = int(message.get("output_tokens") or 0)

    try:
        dynamodb_client.transact_write_items(TransactItems=[
            {"Put": {
                "TableName": USAGE_PROCESSED_TABLE,
                "Item": {"event_id": {"S": event_id},
                         "processed_at": {"N": str(int(time.time()))},
                         "ttl": {"N": str(int(time.time()) + TTL_SECONDS)}},
                "ConditionExpression": "attribute_not_exists(event_id)",
            }},
            {"Update": {
                "TableName": USAGE_TABLE,
                "Key": {"user_id": {"S": user_id}},
                "UpdateExpression": "ADD input_tokens :i, output_tokens :o, turns :one",
                "ExpressionAttributeValues": {":i": {"N": str(input_tokens)},
                                              ":o": {"N": str(output_tokens)},
                                              ":one": {"N": "1"}},
            }},
        ])
    except ClientError as e:
        reasons = e.response.get("CancellationReasons") or []
        if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
            logger.info(json.dumps({"event": "idempotency_hit", "event_id": event_id}))
            return  # already counted - skip cleanly
        raise  # let SQS retry

    logger.info(json.dumps({"event": "usage_recorded", "event_id": event_id, "user_id": user_id,
                            "input_tokens": input_tokens, "output_tokens": output_tokens}))
