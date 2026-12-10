"""Stage 1 checks: llama-server running natively on the laptop.

Runs the same tests as notebook sections 2.3 to 2.8, without curl, so JSON
quoting in PowerShell is not a problem.

Usage (llama-server must already be running on port 8080):
  python scripts/local_checks.py
  python scripts/local_checks.py --only stream
"""
import argparse
import asyncio
import json
import time

import httpx

BASE = "http://127.0.0.1:8080"


def line(title):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


async def check_health(c):
    line("1. Health")
    r = await c.get(BASE + "/health")
    print("status:", r.status_code, r.text)


async def check_chat(c):
    line("2. Chat completion, NO thinking override (server default)")
    body = {
        "messages": [{"role": "user", "content": "Explain a load balancer in one sentence."}],
        "max_tokens": 60,
    }
    r = await c.post(BASE + "/v1/chat/completions", json=body)
    d = r.json()
    msg = d["choices"][0]["message"]
    print("finish_reason    :", d["choices"][0]["finish_reason"])
    print("content          :", repr(msg.get("content")))
    print("reasoning_content:", "present" if msg.get("reasoning_content") else "none")
    print("prompt_tokens    :", d["usage"]["prompt_tokens"])
    print("completion_tokens:", d["usage"]["completion_tokens"])
    print("tokens/s         : {:.1f}".format(d["timings"]["predicted_per_second"]))
    print("build            :", d.get("system_fingerprint"))
    if not msg.get("content"):
        print("WARNING: empty content. Thinking is ON by default. Check --chat-template-kwargs.")


async def check_thinking(c):
    line("3. Thinking override: request turns thinking ON (Scenario F)")
    body = {
        "messages": [{"role": "user", "content": "Explain a load balancer in one sentence."}],
        "max_tokens": 60,
        "chat_template_kwargs": {"enable_thinking": True},
    }
    r = await c.post(BASE + "/v1/chat/completions", json=body)
    d = r.json()
    msg = d["choices"][0]["message"]
    print("finish_reason    :", d["choices"][0]["finish_reason"])
    print("content          :", repr(msg.get("content")))
    rc = msg.get("reasoning_content") or ""
    print("reasoning_content:", repr(rc[:120]) + ("..." if len(rc) > 120 else ""))


async def check_stream(c):
    line("4. Streaming (server-sent events)")
    body = {
        "messages": [{"role": "user", "content": "Count to five."}],
        "max_tokens": 40,
        "stream": True,
    }
    chunks = 0
    text = ""
    last = None
    async with c.stream("POST", BASE + "/v1/chat/completions", json=body) as r:
        async for raw in r.aiter_lines():
            if not raw.startswith("data: "):
                continue
            data = raw[6:].strip()
            if data == "[DONE]":
                print("[DONE]")
                break
            obj = json.loads(data)
            last = obj
            delta = (obj.get("choices") or [{}])[0].get("delta") or {}
            if delta.get("content"):
                chunks += 1
                text += delta["content"]
                print("data chunk {:>2}: {!r}".format(chunks, delta["content"]))
    print("assembled text   :", repr(text))
    if last and last.get("timings"):
        print("tokens/s         : {:.1f}".format(last["timings"]["predicted_per_second"]))


async def metrics(c):
    r = await c.get(BASE + "/metrics")
    out = {}
    for ln in r.text.splitlines():
        if ln.startswith("llamacpp:requests_processing") or ln.startswith("llamacpp:requests_deferred"):
            k, v = ln.split()
            out[k] = float(v)
    return out


async def check_metrics(c):
    line("5. Metrics the gateway reads")
    m = await metrics(c)
    for k in ("llamacpp:requests_processing", "llamacpp:requests_deferred"):
        print("{:32s}: {}".format(k, m.get(k, "MISSING (gateway will not see it)")))


async def check_slots(c):
    line("6. Slot state")
    r = await c.get(BASE + "/slots")
    for s in r.json():
        print("slot {}  {:5s}  n_ctx {}".format(
            s["id"], "busy" if s["is_processing"] else "idle", s["n_ctx"]))


async def check_overload(c):
    line("7. Six long requests at once, more than 4 slots (Scenario A in miniature)")
    body = {
        "messages": [{"role": "user", "content": "Write a long essay about the history of computing."}],
        "max_tokens": 400,
    }
    tasks = [asyncio.create_task(c.post(BASE + "/v1/chat/completions", json=body)) for _ in range(6)]
    start = time.time()
    peak = (0, 0)
    while not all(t.done() for t in tasks):
        await asyncio.sleep(0.5)
        m = await metrics(c)
        p = int(m.get("llamacpp:requests_processing", 0))
        d = int(m.get("llamacpp:requests_deferred", 0))
        print("t={:5.1f}s  processing {}  deferred {}".format(time.time() - start, p, d))
        if p + d > sum(peak):
            peak = (p, d)
    codes = [t.result().status_code for t in tasks]
    print("status codes     :", codes)
    print("peak             : processing {}  deferred {}".format(*peak))


async def check_parallel(c):
    line("8. Four requests at once, all answers should be coherent")
    body = {
        "messages": [{"role": "user", "content": "Name a planet and one fact about it."}],
        "max_tokens": 40,
    }
    rs = await asyncio.gather(*[c.post(BASE + "/v1/chat/completions", json=body) for _ in range(4)])
    for i, r in enumerate(rs, 1):
        content = r.json()["choices"][0]["message"].get("content") or ""
        print("request {}: {!r}".format(i, content[:80].replace("\n", " ")))


CHECKS = {
    "health": check_health,
    "chat": check_chat,
    "thinking": check_thinking,
    "stream": check_stream,
    "metrics": check_metrics,
    "slots": check_slots,
    "overload": check_overload,
    "parallel": check_parallel,
}


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--only", choices=list(CHECKS), help="run a single check")
    args = p.parse_args()
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0)) as c:
        for name, fn in CHECKS.items():
            if args.only and name != args.only:
                continue
            await fn(c)


if __name__ == "__main__":
    asyncio.run(main())
