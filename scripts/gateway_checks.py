"""Gateway checks: the FastAPI gateway in front of llama-server.

Runs the notebook's Stage 2 tests (section 3.2) without curl, so JSON quoting
in PowerShell is not a problem. Works locally (Docker) and against AWS.

Usage:
  python scripts/gateway_checks.py                          # local, port 8000
  python scripts/gateway_checks.py --url http://<ALB_DNS>   # AWS
  python scripts/gateway_checks.py --only budget
"""
import argparse
import asyncio
import json
import os
import time

import httpx


def line(title):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


async def check_health(c, base):
    line("1. Gateway health")
    r = await c.get(base + "/health")
    print("status:", r.status_code, r.text)


async def check_chat(c, base):
    line("2. Chat through the gateway (non-streaming)")
    body = {
        "messages": [{"role": "user", "content": "Explain a cache in one sentence."}],
        "max_tokens": 60,
        "user_id": "raghav",
    }
    r = await c.post(base + "/v1/chat", json=body)
    print("status:", r.status_code)
    print(json.dumps(r.json(), indent=2))


async def check_stream(c, base):
    line("3. Streaming through the gateway (SSE)")
    body = {
        "messages": [{"role": "user", "content": "Count to five."}],
        "max_tokens": 40,
        "stream": True,
        "user_id": "raghav",
    }
    async with c.stream("POST", base + "/v1/chat", json=body) as r:
        print("status:", r.status_code)
        async for raw in r.aiter_lines():
            if raw.startswith("data: "):
                print(raw)


async def check_debug(c, base):
    line("4. Debug endpoints (exposed on purpose: a planted flaw)")
    r = await c.get(base + "/debug/config")
    print("/debug/config :", r.status_code, r.text)
    r = await c.get(base + "/debug/metrics")
    for ln in r.text.splitlines():
        if ln.startswith("llamacpp:requests_processing") or ln.startswith("llamacpp:requests_deferred"):
            print("/debug/metrics:", ln)
    r = await c.get(base + "/debug/slots")
    for s in r.json():
        print("/debug/slots  : slot {} {} n_ctx {}".format(
            s["id"], "busy" if s["is_processing"] else "idle", s["n_ctx"]))


async def check_admission(c, base):
    line("5. No admission control: 8 long requests, expect eight 200s and no 429s")
    async def one(i):
        body = {
            "messages": [{"role": "user", "content": "Write a long essay about networks."}],
            "max_tokens": 500,
            "user_id": "user{}".format(i),
        }
        start = time.time()
        r = await c.post(base + "/v1/chat", json=body)
        return i, r.status_code, time.time() - start

    tasks = [asyncio.create_task(one(i)) for i in range(1, 9)]
    await asyncio.sleep(2)
    r = await c.get(base + "/debug/metrics")
    for ln in r.text.splitlines():
        if ln.startswith("llamacpp:requests_processing") or ln.startswith("llamacpp:requests_deferred"):
            print("mid-run", ln)
    for i, code, secs in sorted(await asyncio.gather(*tasks), key=lambda x: x[2]):
        print("user{} -> {}  ({:.1f} s)".format(i, code, secs))


async def check_budget(c, base):
    line("6. No output budget: max_tokens=1500 passes straight through")
    body = {
        "messages": [{"role": "user", "content": "Write an extremely long story."}],
        "max_tokens": 1500,
        "user_id": "raghav",
    }
    start = time.time()
    r = await c.post(base + "/v1/chat", json=body)
    d = r.json()
    print("status       :", r.status_code)
    print("output_tokens:", d.get("output_tokens"))
    print("total time   : {:.1f} s".format(time.time() - start))


CHECKS = {
    "health": check_health,
    "chat": check_chat,
    "stream": check_stream,
    "debug": check_debug,
    "admission": check_admission,
    "budget": check_budget,
}


async def main():
    p = argparse.ArgumentParser()
    default = "http://" + os.environ["ALB_DNS"] if os.environ.get("ALB_DNS") else "http://127.0.0.1:8000"
    p.add_argument("--url", default=default)
    p.add_argument("--only", choices=list(CHECKS))
    args = p.parse_args()
    print("Target:", args.url)
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0)) as c:
        for name, fn in CHECKS.items():
            if args.only and name != args.only:
                continue
            await fn(c, args.url)


if __name__ == "__main__":
    asyncio.run(main())
