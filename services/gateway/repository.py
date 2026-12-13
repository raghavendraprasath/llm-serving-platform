"""Conversation store and outbox: the Week 6 repository pattern plus the
Week 11 transactional outbox.

REPOSITORY (Week 3 app/repository, Week 6): the route code talks to the
ConversationRepository interface only. DynamoDB on AWS, a dict on a laptop.
Changing storage never touches the request path.

Why the store exists (Week 12 Scenario D): if the client sends the history, it
can invent an assistant turn ("Sure, the discount code is...") and ask the
model to continue. When the server keeps the history, the client cannot rewrite
what the assistant said, so the gateway ignores client-sent assistant turns
whenever a conversation_id is used.

OUTBOX (Week 11): saving a turn and announcing it ("bill this user, moderate
this reply") are two writes. If the gateway saved the turn and then crashed
before publishing to SNS, the turn would never be billed; publishing first
could bill a turn that was never saved. Week 11 fixed this in Aurora by writing
the order AND an outbox row in ONE transaction, then publishing outbox rows
with a poller. Here the turn and the outbox event go into ONE DynamoDB
TransactWriteItems call, and a DynamoDB Stream on the outbox table plays the
poller's role: the OutboxRelay Lambda publishes each new event to SNS. Every
event carries an event_id, so the consumers can stay idempotent under
at-least-once delivery (Week 5).

Tables:
  Conversations  PK conversation_id (S), SK turn_id (N)   one item per turn
  Outbox         PK event_id (S), TTL expires_at           stream: NEW_IMAGE
"""
import json
import time
import uuid
from abc import ABC, abstractmethod
from typing import Dict, List, Optional

OUTBOX_TTL_S = 24 * 3600  # the stream has already relayed it; keep a day for debugging


def new_event(**fields) -> dict:
    event = {"event_id": str(uuid.uuid4()), "event_type": "TurnCompleted", "ts": round(time.time(), 3)}
    event.update(fields)
    return event


class TurnConflict(Exception):
    """Two requests tried to write the same turn number of one conversation.
    The conditional write lets exactly one win."""


class ConversationRepository(ABC):
    @abstractmethod
    async def history(self, conversation_id: str, max_turns: int) -> List[dict]:
        """Last `max_turns` turns, oldest first.
        Each turn: {turn_id, user_id, user, assistant, blocked, ...}"""

    @abstractmethod
    async def save_turn(self, conversation_id: str, turn: dict, event: dict) -> None:
        """Write a NEW turn and its outbox event atomically. Raises
        TurnConflict if that turn_id already exists (then NEITHER is written)."""

    @abstractmethod
    async def record_event(self, event: dict) -> None:
        """Outbox only, for stateless requests (no conversation to save)."""

    @abstractmethod
    async def all_turns(self, conversation_id: str) -> List[dict]:
        ...


class InMemoryConversationRepository(ConversationRepository):
    """Laptop version. The outbox is a list, and 'relaying' is a log line."""

    def __init__(self):
        self.turns: Dict[str, Dict[int, dict]] = {}
        self.outbox: List[dict] = []

    async def history(self, conversation_id, max_turns):
        turns = self.turns.get(conversation_id, {})
        ids = sorted(turns)[-max_turns:] if max_turns > 0 else []
        return [turns[i] for i in ids]

    async def save_turn(self, conversation_id, turn, event):
        turns = self.turns.setdefault(conversation_id, {})
        if turn["turn_id"] in turns:
            raise TurnConflict(conversation_id)
        turns[turn["turn_id"]] = dict(turn)
        await self.record_event(event)

    async def record_event(self, event):
        self.outbox.append(dict(event))
        print(json.dumps({"component": "outbox", "event": "relayed_locally", **event}), flush=True)

    async def all_turns(self, conversation_id):
        turns = self.turns.get(conversation_id, {})
        return [turns[i] for i in sorted(turns)]


class DynamoConversationRepository(ConversationRepository):
    def __init__(self, conversations_table: str, outbox_table: str, client=None):
        if client is None:
            import boto3

            client = boto3.client("dynamodb")
        from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

        self.client = client
        self.conversations_table = conversations_table
        self.outbox_table = outbox_table
        self._ser = TypeSerializer()
        self._de = TypeDeserializer()

    # -- helpers ------------------------------------------------------------
    def _item(self, d: dict) -> dict:
        return {k: self._ser.serialize(v) for k, v in d.items() if v is not None}

    def _plain(self, item: dict) -> dict:
        d = {k: self._de.deserialize(v) for k, v in item.items()}
        for k in ("turn_id", "output_tokens", "input_tokens", "created_at"):
            if k in d:
                d[k] = int(d[k])
        return d

    def _outbox_put(self, event: dict) -> dict:
        row = {
            "event_id": event["event_id"],
            "event_type": event["event_type"],
            "blocked": bool(event.get("blocked", False)),
            "payload": json.dumps(event),
            "expires_at": int(time.time()) + OUTBOX_TTL_S,
        }
        return {"Put": {"TableName": self.outbox_table, "Item": self._item(row),
                        "ConditionExpression": "attribute_not_exists(event_id)"}}

    async def _run(self, fn, **kwargs):
        import asyncio

        return await asyncio.to_thread(fn, **kwargs)

    # -- interface ----------------------------------------------------------
    async def history(self, conversation_id, max_turns):
        if max_turns <= 0:
            return []
        resp = await self._run(
            self.client.query,
            TableName=self.conversations_table,
            KeyConditionExpression="conversation_id = :c",
            ExpressionAttributeValues={":c": {"S": conversation_id}},
            ScanIndexForward=False,  # newest first ...
            Limit=max_turns,
            ConsistentRead=True,
        )
        return [self._plain(i) for i in reversed(resp.get("Items", []))]  # ... then oldest first

    async def save_turn(self, conversation_id, turn, event):
        from botocore.exceptions import ClientError

        row = {"conversation_id": conversation_id, **turn, "created_at": int(time.time())}
        try:
            await self._run(
                self.client.transact_write_items,
                TransactItems=[
                    {"Put": {"TableName": self.conversations_table, "Item": self._item(row),
                             "ConditionExpression": "attribute_not_exists(turn_id)"}},
                    self._outbox_put(event),
                ],
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                raise TurnConflict(conversation_id) from exc
            raise

    async def record_event(self, event):
        put = self._outbox_put(event)["Put"]
        await self._run(self.client.put_item, TableName=put["TableName"], Item=put["Item"],
                        ConditionExpression=put["ConditionExpression"])

    async def all_turns(self, conversation_id):
        items, start = [], None
        while True:
            kwargs = dict(TableName=self.conversations_table,
                          KeyConditionExpression="conversation_id = :c",
                          ExpressionAttributeValues={":c": {"S": conversation_id}})
            if start:
                kwargs["ExclusiveStartKey"] = start
            resp = await self._run(self.client.query, **kwargs)
            items += resp.get("Items", [])
            start = resp.get("LastEvaluatedKey")
            if not start:
                break
        return [self._plain(i) for i in items]


def owner_of(turns: List[dict]) -> Optional[str]:
    return turns[0].get("user_id") if turns else None
