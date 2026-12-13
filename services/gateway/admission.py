"""Admission control: the required extension of Week 12.

llama-server's --parallel slots are the connection pool of Week 3 in a new
form. In Week 3, pool_timeout=5 made a request that could not get a database
connection FAIL FAST instead of waiting forever. This class does the same for
decode slots.

Little's Law sizes the limit: the inference tier can hold `slots` requests
that are generating plus a small buffer waiting. A request beyond that would
sit in llama-server's queue longer than the ALB idle timeout and come back
as a 504 after a full minute, while the server still did all the work
(baseline collapse test: 19 of 30 requests). Rejecting it with 429 in a few
milliseconds, before any compute is spent, is the honest answer.

The counter lives in the gateway process. That is correct for ONE gateway
task (the class default, and the Dockerfile runs ONE uvicorn worker on
purpose). With N gateway tasks, give each task the total limit divided by N,
or move the counter to a shared store (the Week 5 midterm DynamoDB counter).
"""
import random
from dataclasses import dataclass
from typing import Optional


@dataclass
class Ticket:
    """Proof of admission. release() is idempotent, so it is safe to call it
    from more than one place (the stream's finally block AND the response's
    background task), and a slot is never released twice."""

    controller: "AdmissionController"
    released: bool = False

    def release(self):
        if not self.released:
            self.released = True
            self.controller.in_flight -= 1


class AdmissionController:
    def __init__(self, limit: int):
        self.limit = limit  # 0 = admission control off (the class core)
        self.in_flight = 0
        self.admitted_total = 0
        self.rejected_total = 0

    def try_acquire(self) -> Optional[Ticket]:
        # One event loop, no await between the check and the increment, so
        # two requests can never both take the last place (no lock needed).
        if self.limit and self.in_flight >= self.limit:
            self.rejected_total += 1
            return None
        self.in_flight += 1
        self.admitted_total += 1
        return Ticket(self)

    @staticmethod
    def retry_after_s() -> int:
        """Week 10: if everyone is told "come back in 5 s", everyone comes back
        at the same instant. Add jitter so retries spread out."""
        return 2 + random.randint(0, 3)
