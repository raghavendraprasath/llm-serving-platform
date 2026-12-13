"""Token-based rate limiting: the Week 10 token bucket, counting LLM tokens.

Why tokens and not requests (Week 12, Break Scenario B): by request count the
long-prompt run was 6 requests against 12; by tokens it was about 17,300
input tokens against roughly 700. A requests-per-minute limit lets the long
prompts straight through. So, like the Claude API, every user has TWO buckets:

  ITPM  input tokens per minute   (what the prompt costs: prefill)
  OTPM  output tokens per minute  (what the reply costs: decode)

A bucket holds up to `burst` tokens (one minute of budget) and refills at
limit/60 tokens per second. Idle time is banked, up to the burst size.

Reserve, then settle (the Week 12 Defend question): before the request we do
not know the real cost, so we RESERVE an estimate of the input tokens plus
max_tokens of output. After the reply we SETTLE with llama.cpp's real counts:
unused output tokens are refunded, and if our input estimate was too low the
difference is charged (a bucket may go negative, and the user then waits
longer). A limiter that never settles lets digit-heavy users through at about
twice their limit. Reserve and settle are a tiny saga: settle is the
compensating step (Week 11).

Where the state lives (Week 10 homework: "design a token bucket in
DynamoDB"): one item per user:

    key | in_tokens | out_tokens | last | ver | expires_at

Two requests at the same instant: both read ver=7, both compute, both try to
write with the condition `ver = 7`. DynamoDB lets exactly one win (the same
atomic conditional write as the Week 5 counters and the midterm gate). The
loser re-reads the new state and tries again, so no tokens are spent twice.

Fails OPEN, unlike the midterm waiting-room gate, which failed CLOSED: here
admission control still protects the servers if DynamoDB is unreachable, so
a limiter outage costs fairness, not availability.
"""
import json
import math
import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, Optional, Tuple


def log(**fields):
    fields["component"] = "rate_limiter"
    print(json.dumps(fields), flush=True)


class TokenBucket:
    """The Week 10 algorithm (scripts/standin/limiters.py), unchanged: an
    explicit clock t, `rate` tokens per second, at most `burst` tokens, and a
    request needs `cost` tokens. Added: tokens may be given back (refund) or
    taken after the fact (charge), which an LLM needs because the real cost is
    only known at the end."""

    def __init__(self, rate, burst, tokens=None, last=None):
        self.rate, self.burst = rate, burst
        self.tokens = burst if tokens is None else tokens
        self.last = last

    def _refill(self, t):
        if self.last is not None:
            # a clock that steps BACKWARDS must never take tokens away
            self.tokens = min(self.burst, self.tokens + max(0, t - self.last) * self.rate)
        self.last = t if self.last is None else max(self.last, t)

    def allow(self, t, cost=1):
        self._refill(t)
        if self.tokens >= cost:
            self.tokens -= cost
            return True
        return False

    def retry_after(self, t, cost=1):
        """Seconds until a request of this cost would be accepted. Exact, so it
        can go in a Retry-After header."""
        self._refill(t)
        if cost > self.burst:
            return math.inf  # can never fit: the request itself is too big
        return max(0, (cost - self.tokens) / self.rate)

    def adjust(self, delta):
        """Give back (delta > 0) or charge (delta < 0) after the fact."""
        self.tokens = min(self.burst, self.tokens + delta)


@dataclass
class Reservation:
    key: str
    input_tokens: int
    output_tokens: int


@dataclass
class Decision:
    allowed: bool
    reservation: Optional[Reservation] = None
    retry_after_s: float = 0.0
    bucket: str = ""  # which budget ran out: "input" or "output"
    detail: Dict = field(default_factory=dict)


def with_jitter(seconds: float) -> int:
    """Exact wait from the bucket, plus up to 1 s of jitter (Week 10)."""
    return int(math.ceil(seconds + random.random()))


class RateLimiter(ABC):
    """Hook from the class core. Strategy pattern: the route calls reserve()
    and settle() and never knows which implementation it has."""

    @abstractmethod
    async def reserve(self, key: str, input_tokens: int, output_tokens: int) -> Decision:
        ...

    async def settle(self, reservation: Optional[Reservation], actual_input: int, actual_output: int):
        return None

    def describe(self) -> dict:
        return {"type": type(self).__name__}


class NoopRateLimiter(RateLimiter):
    async def reserve(self, key, input_tokens, output_tokens):
        return Decision(True)


class _Limits:
    def __init__(self, itpm: int, otpm: int):
        self.itpm, self.otpm = itpm, otpm

    def buckets(self, in_tokens=None, out_tokens=None, last=None):
        b_in = TokenBucket(self.itpm / 60.0, self.itpm, in_tokens, last) if self.itpm else None
        b_out = TokenBucket(self.otpm / 60.0, self.otpm, out_tokens, last) if self.otpm else None
        return b_in, b_out

    def check(self, b_in, b_out, now, cost_in, cost_out) -> Tuple[bool, float, str]:
        """Both buckets must have room. Nothing is spent unless both do."""
        waits = []
        if b_in is not None:
            waits.append((b_in.retry_after(now, cost_in), "input"))
        if b_out is not None:
            waits.append((b_out.retry_after(now, cost_out), "output"))
        worst = max(waits, default=(0, ""))
        if worst[0] > 0:
            return False, worst[0], worst[1]
        if b_in is not None:
            b_in.allow(now, cost_in)
        if b_out is not None:
            b_out.allow(now, cost_out)
        return True, 0.0, ""


class InMemoryTokenBucketLimiter(RateLimiter):
    """Local docker compose version: the same buckets, kept in this process."""

    def __init__(self, itpm: int, otpm: int, clock=time.time):
        self.limits = _Limits(itpm, otpm)
        self.clock = clock
        self.state: Dict[str, Tuple[Optional[TokenBucket], Optional[TokenBucket]]] = {}

    async def reserve(self, key, input_tokens, output_tokens):
        now = self.clock()
        if key not in self.state:
            self.state[key] = self.limits.buckets()
        b_in, b_out = self.state[key]
        ok, wait, which = self.limits.check(b_in, b_out, now, input_tokens, output_tokens)
        if not ok:
            return Decision(False, retry_after_s=wait, bucket=which)
        return Decision(True, Reservation(key, input_tokens, output_tokens))

    async def settle(self, reservation, actual_input, actual_output):
        if reservation is None or reservation.key not in self.state:
            return
        b_in, b_out = self.state[reservation.key]
        if b_in is not None:
            b_in.adjust(reservation.input_tokens - actual_input)
        if b_out is not None:
            b_out.adjust(reservation.output_tokens - actual_output)

    def describe(self):
        return {"type": type(self).__name__, "itpm": self.limits.itpm, "otpm": self.limits.otpm}


class DynamoTokenBucketLimiter(RateLimiter):
    """The same buckets, shared by every gateway task, in one DynamoDB item per
    user. Optimistic concurrency on `ver` (see the module docstring)."""

    MAX_ATTEMPTS = 4
    TTL_S = 3600  # an idle user's item disappears after an hour (a full bucket)

    def __init__(self, table_name: str, itpm: int, otpm: int, table=None, clock=time.time):
        if table is None:
            import boto3

            table = boto3.resource("dynamodb").Table(table_name)
        self.table = table
        self.limits = _Limits(itpm, otpm)
        self.clock = clock

    def _reserve_sync(self, key, cost_in, cost_out) -> Decision:
        from botocore.exceptions import ClientError

        for attempt in range(self.MAX_ATTEMPTS):
            item = self.table.get_item(Key={"key": key}, ConsistentRead=True).get("Item")
            now = self.clock()
            if item:
                b_in, b_out = self.limits.buckets(
                    float(item.get("in_tokens", self.limits.itpm)),
                    float(item.get("out_tokens", self.limits.otpm)),
                    float(item["last"]),
                )
                version = int(item["ver"])
            else:
                b_in, b_out = self.limits.buckets()
                version = None
            ok, wait, which = self.limits.check(b_in, b_out, now, cost_in, cost_out)
            if not ok:
                return Decision(False, retry_after_s=wait, bucket=which)
            item = {
                "key": key,
                "in_tokens": Decimal(str(round(b_in.tokens, 3))) if b_in else Decimal(0),
                "out_tokens": Decimal(str(round(b_out.tokens, 3))) if b_out else Decimal(0),
                "last": Decimal(str(round(now, 3))),
                "ver": (version or 0) + 1,
                "expires_at": int(now) + self.TTL_S,
            }
            if version is None:  # first request of this user: nobody may create it first
                condition = {"ConditionExpression": "attribute_not_exists(#k)",
                             "ExpressionAttributeNames": {"#k": "key"}}
            else:                # nobody may have written since we read
                condition = {"ConditionExpression": "ver = :v",
                             "ExpressionAttributeValues": {":v": version}}
            try:
                self.table.put_item(Item=item, **condition)
                return Decision(True, Reservation(key, cost_in, cost_out), detail={"attempts": attempt + 1})
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                # Someone else wrote first: re-read and try again.
        # Still losing races after several attempts: extreme contention on ONE
        # user. Reject rather than spend unchecked.
        return Decision(False, retry_after_s=1.0, bucket="contention")

    async def reserve(self, key, input_tokens, output_tokens):
        import asyncio

        from botocore.exceptions import BotoCoreError, ClientError

        try:
            # boto3 blocks: run it in a thread so token streaming never stalls
            return await asyncio.to_thread(self._reserve_sync, key, input_tokens, output_tokens)
        except (BotoCoreError, ClientError) as exc:
            log(event="rate_limit_fail_open", error=type(exc).__name__)
            return Decision(True, detail={"fail_open": True})

    def _settle_sync(self, reservation, actual_input, actual_output):
        d_in = reservation.input_tokens - actual_input
        d_out = reservation.output_tokens - actual_output
        if d_in == 0 and d_out == 0:
            return
        # ADD is atomic; bumping `ver` makes any reserve that read the old
        # state retry, so a refund is never overwritten. The refill caps the
        # bucket at `burst` on the next read.
        self.table.update_item(
            Key={"key": reservation.key},
            UpdateExpression="ADD in_tokens :i, out_tokens :o, ver :one",
            ConditionExpression="attribute_exists(#k)",
            ExpressionAttributeNames={"#k": "key"},
            ExpressionAttributeValues={":i": d_in, ":o": d_out, ":one": 1},
        )

    async def settle(self, reservation, actual_input, actual_output):
        import asyncio

        if reservation is None:
            return
        try:
            await asyncio.to_thread(self._settle_sync, reservation, actual_input, actual_output)
        except Exception as exc:  # a lost settlement only affects fairness
            log(event="rate_limit_settle_failed", error=type(exc).__name__)

    def describe(self):
        return {"type": type(self).__name__, "itpm": self.limits.itpm, "otpm": self.limits.otpm}


def estimate_input_tokens(texts) -> int:
    """Up-front estimate of prompt tokens. About 4 characters per token for
    English, plus the chat template's marker tokens per message (Week 12: an
    8-word question cost 20 prompt tokens). Code, logs and numbers tokenize
    worse, so the estimate runs LOW for them: that is why we settle with
    llama.cpp's real count afterwards."""
    texts = list(texts)
    chars = sum(len(t) for t in texts)
    return int(math.ceil(chars / 4)) + 6 * len(texts) + 4
