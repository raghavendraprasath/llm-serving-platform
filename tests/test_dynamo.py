"""test_dynamo: the DynamoDB token bucket, the repository + outbox, and the four Lambdas.   python tests/test_dynamo.py

Uses moto, an in-process fake of DynamoDB, SNS and SQS (pip install -r tests/requirements.txt). No AWS account.
It checks the parts that only exist on AWS: conditional writes, transactions, the outbox -> relay -> SNS -> SQS
path with the moderation filter policy, and consumer idempotency, including requests that arrive at the same instant.
WHAT IT CANNOT SHOW: IAM permissions, the real DynamoDB Stream trigger, and timing. Only a deploy shows those.
"""
import asyncio
import importlib.util
import json
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "services", "gateway"))
os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test",
                  AWS_SESSION_TOKEN="test")

try:
    import boto3
    from moto import mock_aws
except ImportError:
    print("moto is not installed: pip install -r tests/requirements.txt")
    sys.exit(2)

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def make_table(name, pk, sk=None, stream=False):
    keys = [{"AttributeName": pk, "KeyType": "HASH"}]
    attrs = [{"AttributeName": pk, "AttributeType": "S"}]
    if sk:
        keys.append({"AttributeName": sk, "KeyType": "RANGE"})
        attrs.append({"AttributeName": sk, "AttributeType": "N"})
    kw = {}
    if stream:
        kw["StreamSpecification"] = {"StreamEnabled": True, "StreamViewType": "NEW_IMAGE"}
    boto3.client("dynamodb").create_table(TableName=name, KeySchema=keys, AttributeDefinitions=attrs,
                                          BillingMode="PAY_PER_REQUEST", **kw)


def load_handler(folder):
    path = os.path.join(ROOT, "lambdas", folder, "handler.py")
    spec = importlib.util.spec_from_file_location(folder + "_handler", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_token_bucket():
    from rate_limiter import TokenBucket

    print("THE TOKEN BUCKET (Week 10 algorithm, explicit clock)")
    b = TokenBucket(rate=10, burst=100)
    check("a new bucket is full: a 100-token request passes", b.allow(0, 100))
    check("an empty bucket refuses", not b.allow(0, 1))
    check("retry_after is exact: 50 tokens at 10/s = 5 s", abs(b.retry_after(0, 50) - 5) < 1e-9)
    check("after 5 s the 50-token request passes", b.allow(5, 50))
    check("a clock that steps backwards never takes tokens away", (b.allow(3, 1) is False) and b.tokens >= 0)
    b = TokenBucket(rate=10, burst=100)
    b.allow(0, 100)
    b.adjust(-30)
    check("settle can charge after the fact: the bucket goes negative", b.tokens == -30)
    check("and the wait grows to match: 10 tokens now need 4 s", abs(b.retry_after(0, 10) - 4) < 1e-9)
    check("a request bigger than the burst can never fit", TokenBucket(10, 100).retry_after(0, 101) == float("inf"))


def test_dynamo_limiter():
    from rate_limiter import DynamoTokenBucketLimiter

    print("\nTOKEN BUCKETS IN DYNAMODB (Week 10 homework design)")
    make_table("rl", "key")
    clock = Clock()
    lim = DynamoTokenBucketLimiter("rl", itpm=1000, otpm=600, clock=clock)

    async def seq():
        out = []
        for _ in range(4):
            d = await lim.reserve("alice", 50, 200)
            out.append(d.allowed)
        return out, d
    out, last = asyncio.run(seq())
    check("OTPM 600, 200 per request: 3 pass, the 4th is refused", out == [True, True, True, False], str(out))
    check("the refusal names the output bucket with an exact wait (200 tokens at 10/s = 20 s)",
          last.bucket == "output" and abs(last.retry_after_s - 20) < 0.01, "{} {:.2f}".format(last.bucket, last.retry_after_s))
    item = boto3.resource("dynamodb").Table("rl").get_item(Key={"key": "alice"})["Item"]
    check("one item per user, with a version and a TTL", int(item["ver"]) == 3 and "expires_at" in item)
    clock.t += 20
    check("20 s later the bucket has refilled enough", asyncio.run(lim.reserve("alice", 50, 200)).allowed)

    # settle: charge more input than estimated, refund unused output
    d = asyncio.run(lim.reserve("bob", 100, 300))
    asyncio.run(lim.settle(d.reservation, actual_input=400, actual_output=20))
    item = boto3.resource("dynamodb").Table("rl").get_item(Key={"key": "bob"})["Item"]
    check("settle charges the input under-estimate (1000-100-300 = 600 left)", float(item["in_tokens"]) == 600)
    check("settle refunds unused output (600-300+280 = 580 left)", float(item["out_tokens"]) == 580)

    print("\nREQUESTS AT THE SAME INSTANT (optimistic concurrency on `ver`)")
    class SlowReads:
        """Wraps the table so every thread reads BEFORE any thread writes: a real race on `ver`."""
        def __init__(self, table):
            self.table = table

        def get_item(self, **kw):
            item = self.table.get_item(**kw)
            time.sleep(0.05)
            return item

        def put_item(self, **kw):
            return self.table.put_item(**kw)
    lim2 = DynamoTokenBucketLimiter("rl", itpm=0, otpm=1000, clock=Clock(5000.0),
                                    table=SlowReads(boto3.resource("dynamodb").Table("rl")))
    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()  # all 8 threads call DynamoDB together
        results.append(lim2._reserve_sync("carol", 0, 200))
    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    allowed = sum(r.allowed for r in results)
    retried = sum(r.detail.get("attempts", 1) > 1 for r in results if r.allowed)
    item = boto3.resource("dynamodb").Table("rl").get_item(Key={"key": "carol"})["Item"]
    check("8 threads, OTPM 1000, 200 each: never more than 5 pass", allowed <= 5, "{} passed".format(allowed))
    check("the writes really collided: some threads lost the race, re-read, and tried again", retried > 0,
          "{} retried".format(retried))
    check("no token is spent twice: what is left equals 1000 - 200 x passed",
          abs(float(item["out_tokens"]) - (1000 - 200 * allowed)) < 0.01,
          "left {} with {} passed, {} needed a retry".format(item["out_tokens"], allowed, retried))

    bad = DynamoTokenBucketLimiter("no-such-table", 1000, 1000)
    d = asyncio.run(bad.reserve("dave", 10, 10))
    check("DynamoDB unreachable: the limiter fails OPEN (admission control still protects the servers)",
          d.allowed and d.detail.get("fail_open"))


def test_repository():
    from repository import DynamoConversationRepository, TurnConflict, new_event

    print("\nCONVERSATION REPOSITORY + OUTBOX (Week 6 + Week 11)")
    make_table("conv", "conversation_id", sk="turn_id")
    make_table("outbox", "event_id", stream=True)
    repo = DynamoConversationRepository("conv", "outbox")
    ddb = boto3.resource("dynamodb")

    async def scenario():
        for t in range(1, 7):
            turn = {"turn_id": t, "user_id": "alice", "user": "q{}".format(t), "assistant": "a{}".format(t),
                    "blocked": False, "input_tokens": 10, "output_tokens": 3}
            await repo.save_turn("c1", turn, new_event(conversation_id="c1", turn_id=t, user_id="alice",
                                                       input_tokens=10, output_tokens=3))
        hist = await repo.history("c1", 4)
        try:
            await repo.save_turn("c1", {"turn_id": 6, "user_id": "mallory", "user": "x", "assistant": "y",
                                        "blocked": False}, new_event(conversation_id="c1", turn_id=6, user_id="mallory"))
            conflict = False
        except TurnConflict:
            conflict = True
        await repo.record_event(new_event(conversation_id="stateless", turn_id=0, user_id="bob"))
        return hist, conflict
    hist, conflict = asyncio.run(scenario())
    outbox_rows = ddb.Table("outbox").scan()["Items"]
    check("history returns the last 4 turns, oldest first", [h["turn_id"] for h in hist] == [3, 4, 5, 6])
    check("a second write of turn 6 is refused (TurnConflict)", conflict)
    check("and the transaction wrote NEITHER its turn NOR its event (6 turn events + 1 stateless = 7)",
          len(outbox_rows) == 7 and ddb.Table("conv").get_item(Key={"conversation_id": "c1", "turn_id": 6})["Item"]["user_id"] == "alice",
          "{} outbox rows".format(len(outbox_rows)))
    check("every outbox row has a TTL and the full event as payload",
          all("expires_at" in r and json.loads(r["payload"])["event_id"] == r["event_id"] for r in outbox_rows))
    return outbox_rows


def test_lambdas(outbox_rows):
    print("\nFAN-OUT: relay -> SNS -> SQS with the moderation filter (Week 5)")
    sns, sqs = boto3.client("sns"), boto3.client("sqs")
    topic = sns.create_topic(Name="turn-events")["TopicArn"]
    queues = {}
    for name in ("usage", "moderation", "analytics"):
        url = sqs.create_queue(QueueName=name)["QueueUrl"]
        arn = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        attrs = {"FilterPolicy": json.dumps({"blocked": ["true"]})} if name == "moderation" else {}
        sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint=arn, Attributes=attrs)
        queues[name] = url
    os.environ.update(TURN_TOPIC_ARN=topic, USAGE_TABLE="usage", USAGE_PROCESSED_TABLE="usage-processed")
    make_table("usage", "user_id")
    make_table("usage-processed", "event_id")

    relay = load_handler("outbox_relay")
    blocked_row = dict(outbox_rows[0])
    payload = json.loads(blocked_row["payload"])
    payload.update(blocked=True, event_id="blocked-1")
    blocked_row.update(event_id="blocked-1", payload=json.dumps(payload), blocked=True)

    def stream_record(row, seq, name="INSERT"):
        return {"eventName": name, "dynamodb": {"SequenceNumber": str(seq), "NewImage": {
            "event_id": {"S": row["event_id"]}, "payload": {"S": row["payload"]}}}}
    records = [stream_record(r, i) for i, r in enumerate(outbox_rows[:3])] + [stream_record(blocked_row, 99)]
    records.append(stream_record(outbox_rows[0], 100, name="REMOVE"))  # a TTL deletion
    out = relay.lambda_handler({"Records": records}, None)
    check("the relay publishes every INSERT and reports no failures", out == {"batchItemFailures": []})

    def drain(name):
        msgs = sqs.receive_message(QueueUrl=queues[name], MaxNumberOfMessages=10).get("Messages", [])
        return [{"messageId": m["MessageId"], "body": m["Body"]} for m in msgs]
    usage_msgs, mod_msgs, ana_msgs = drain("usage"), drain("moderation"), drain("analytics")
    check("usage and analytics receive all 4 events; the TTL deletion was not relayed",
          len(usage_msgs) == 4 and len(ana_msgs) == 4, "{} / {}".format(len(usage_msgs), len(ana_msgs)))
    check("moderation receives ONLY the blocked turn (SNS filter policy)",
          len(mod_msgs) == 1 and json.loads(json.loads(mod_msgs[0]["body"])["Message"])["event_id"] == "blocked-1")

    print("\nCONSUMERS: idempotency and partial batch failures")
    usage = load_handler("usage_consumer")
    poison = {"messageId": "poison", "body": "not json"}
    out = usage.lambda_handler({"Records": usage_msgs + [poison]}, None)
    check("a poison message fails alone (partial batch response); the other 4 are counted",
          out == {"batchItemFailures": [{"itemIdentifier": "poison"}]})
    out = usage.lambda_handler({"Records": usage_msgs[:2]}, None)  # SQS redelivers two of them
    alice = boto3.resource("dynamodb").Table("usage").get_item(Key={"user_id": "alice"})["Item"]
    check("a redelivered event is not counted twice (idempotency log)", out == {"batchItemFailures": []}
          and int(alice["turns"]) == sum(1 for m in usage_msgs
                                         if json.loads(json.loads(m["body"])["Message"])["user_id"] == "alice"))
    sent = [json.loads(json.loads(m["body"])["Message"]) for m in usage_msgs]
    expect_in = sum(int(e.get("input_tokens") or 0) for e in sent if e["user_id"] == "alice")
    expect_turns = sum(1 for e in sent if e["user_id"] == "alice")
    check("input tokens and turns are totalled per user, each event once",
          int(alice["input_tokens"]) == expect_in and int(alice["turns"]) == expect_turns,
          "{} tokens over {} turns".format(alice["input_tokens"], alice["turns"]))
    mod = load_handler("moderation_consumer")
    check("moderation processes the blocked turn", mod.lambda_handler({"Records": mod_msgs}, None) == {"batchItemFailures": []})
    ana = load_handler("analytics_consumer")
    check("analytics tolerates odd shapes (an empty event)",
          ana.lambda_handler({"Records": ana_msgs + [{"messageId": "x", "body": "{}"}]}, None) == {"batchItemFailures": []})


def main():
    with mock_aws():
        test_token_bucket()
        test_dynamo_limiter()
        rows = test_repository()
        test_lambdas(rows)
    print("\n{} of {} checks passed".format(sum(RESULTS), len(RESULTS)))
    raise SystemExit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
