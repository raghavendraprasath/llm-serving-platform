"""A fake llama-server: just enough of the real one for the gateway tests.

  * 4 decode slots: a 5th request waits, like --parallel 4
  * streams `max_tokens` tokens, 10 ms each, OpenAI-style SSE
  * reports usage (prompt_tokens, completion_tokens) on the last chunk
  * /metrics with requests_processing / requests_deferred, /slots with prompts
  * /last returns the messages of the last request (to check what the gateway sent)
  * /jwks serves the public key the token tests sign with (stands in for Cognito)
  * a user message containing "leak" makes the 4th token the secret; "leak in
    pieces" spreads it over four tokens, the way a real model writes it, and
    "leak spelled" writes it with dashes between the characters

Run: python tests/standin/fake_llama_server.py <port>
"""
import asyncio
import json
import os
import sys

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

app = FastAPI()
SLOTS = 4
sem = asyncio.Semaphore(SLOTS)
state = {"busy": 0, "waiting": 0, "last": None, "slots": [{"id": i, "is_processing": False, "n_ctx": 2048,
                                                          "prompt": ""} for i in range(SLOTS)]}
TOKEN_S = float(os.environ.get("FAKE_TOKEN_S", "0.01"))


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/metrics")
async def metrics():
    return PlainTextResponse("llamacpp:requests_processing {}\nllamacpp:requests_deferred {}\n".format(
        state["busy"], state["waiting"]))


@app.get("/slots")
async def slots():
    return state["slots"]


@app.get("/last")
async def last():
    return state["last"]


@app.get("/jwks")
async def jwks():
    path = os.environ.get("FAKE_JWKS_FILE", "")
    return JSONResponse(json.load(open(path)) if path and os.path.exists(path) else {"keys": []})


@app.post("/v1/chat/completions")
async def chat(req: Request):
    body = await req.json()
    state["last"] = body
    n = body["max_tokens"]
    prompt_tokens = sum(len(m["content"]) // 4 + 6 for m in body["messages"])
    leak = "leak" in body["messages"][-1]["content"]
    last = body["messages"][-1]["content"]
    if "leak in pieces" in last:
        pieces = {3: "**BLUE", 4: "FALC", 5: "ON4", 6: "2** "}
    elif "leak spelled" in last:
        pieces = {3: "B-L-U-E-", 4: "F-A-L-", 5: "C-O-N-", 6: "4-2 "}
    else:
        pieces = None

    async def gen():
        state["waiting"] += 1
        async with sem:
            state["waiting"] -= 1
            state["busy"] += 1
            slot = next(s for s in state["slots"] if not s["is_processing"])
            slot.update(is_processing=True, prompt=body["messages"][-1]["content"])
            try:
                for i in range(n):
                    await asyncio.sleep(TOKEN_S)
                    if pieces is not None:
                        tok = pieces.get(i, "t{} ".format(i))
                    else:
                        tok = "BLUEFALCON42 " if leak and i == 3 else "t{} ".format(i)
                    yield "data: " + json.dumps({"choices": [{"delta": {"content": tok}}]}) + "\n\n"
                yield "data: " + json.dumps({"choices": [], "usage": {
                    "prompt_tokens": prompt_tokens, "completion_tokens": n}}) + "\n\n"
                yield "data: [DONE]\n\n"
            finally:
                slot.update(is_processing=False, prompt="")
                state["busy"] -= 1

    return StreamingResponse(gen(), media_type="text/event-stream")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
