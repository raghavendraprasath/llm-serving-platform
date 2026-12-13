"""Get a Cognito access token for the gateway (Week 10 client-credentials flow).

    python scripts/get_token.py                 # prints the token
    python scripts/get_token.py --chat "Hello"  # and sends one chat with it

Reads UserPoolId, ChatClientId, TokenEndpoint and PublicAlbDns from the stack
outputs, fetches the client secret with the AWS CLI credentials you already
use, and asks Cognito for a token with scope llm/chat.

Windows PowerShell, to keep the token for later commands:
    $env:TOKEN = python scripts/get_token.py
"""
import argparse
import base64
import sys

import boto3
import httpx

STACK = "LlmServingStack"


def outputs():
    stack = boto3.client("cloudformation").describe_stacks(StackName=STACK)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def get_token(out: dict) -> str:
    client = boto3.client("cognito-idp").describe_user_pool_client(
        UserPoolId=out["UserPoolId"], ClientId=out["ChatClientId"]
    )["UserPoolClient"]
    basic = base64.b64encode("{}:{}".format(client["ClientId"], client["ClientSecret"]).encode()).decode()
    resp = httpx.post(
        out["TokenEndpoint"],
        headers={"Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "client_credentials", "scope": "llm/chat"},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--chat", help="also send this message with the token")
    args = p.parse_args()
    out = outputs()
    token = get_token(out)
    if not args.chat:
        print(token)
        return
    url = "http://{}/v1/chat".format(out["PublicAlbDns"])
    body = {"messages": [{"role": "user", "content": args.chat}], "max_tokens": 60,
            "user_id": "someone-else"}  # ignored: the token decides who you are
    r = httpx.post(url, json=body, headers={"Authorization": "Bearer " + token}, timeout=120)
    print(r.status_code, r.text[:400])
    bad = httpx.post(url, json=body, headers={"Authorization": "Bearer " + token[:-4] + "AAAA"}, timeout=30)
    print("tampered token ->", bad.status_code, bad.text[:200])


if __name__ == "__main__":
    sys.exit(main())
