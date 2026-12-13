"""
OutboxRelay Lambda
==================
Triggered by: DynamoDB Stream on the Outbox table (INSERT events only, via an
              event-source filter; TTL deletions are ignored)
Does:
  1. Reads each new outbox row (the gateway wrote it in the SAME transaction
     as the conversation turn)
  2. Publishes its payload to the TurnEvents SNS topic, with message
     attributes the subscriptions filter on (Week 5 filter policies)
  3. Returns batch item failures, so only failed records are retried

This is Week 11's outbox poller, replaced by the stream: DynamoDB delivers
every committed outbox row to this function, in order per key, so there is no
"published" flag to maintain and no polling loop to keep alive.

DELIVERY: at least once. If this Lambda publishes and then crashes before the
stream checkpoint moves, the record is relayed again. That is why every event
carries an event_id and every consumer is idempotent on it.
"""
import json
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

sns_client = boto3.client("sns")
TURN_TOPIC_ARN = os.environ["TURN_TOPIC_ARN"]


def lambda_handler(event, context):
    batch_item_failures = []
    for record in event["Records"]:
        try:
            _relay(record)
        except Exception as exc:
            logger.error(json.dumps({"event": "relay_failed", "error": str(exc),
                                     "sequence": record["dynamodb"].get("SequenceNumber")}))
            # Stream sources use the sequence number as the item identifier
            batch_item_failures.append({"itemIdentifier": record["dynamodb"]["SequenceNumber"]})
    return {"batchItemFailures": batch_item_failures}


def _relay(record: dict):
    if record.get("eventName") != "INSERT":
        return  # the event-source filter should already have removed these
    image = record["dynamodb"]["NewImage"]
    payload = image["payload"]["S"]
    message = json.loads(payload)
    sns_client.publish(
        TopicArn=TURN_TOPIC_ARN,
        Message=payload,
        MessageAttributes={
            "event_type": {"DataType": "String", "StringValue": message.get("event_type", "TurnCompleted")},
            "blocked": {"DataType": "String", "StringValue": "true" if message.get("blocked") else "false"},
        },
    )
    logger.info(json.dumps({"event": "relayed", "event_id": message.get("event_id"),
                            "blocked": message.get("blocked")}))
