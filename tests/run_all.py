#!/usr/bin/env python3
"""Run every test of the capstone and print one total.   python tests/run_all.py   (about a minute)

  test_stack.py     the CloudFormation template (no AWS account)
  test_gateway.py   the gateway against a fake llama-server (no AWS account)
  test_dynamo.py    DynamoDB, SNS, SQS and the Lambdas, with moto (no AWS account)
"""
import os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))
total = passed = 0
for name in ("test_stack.py", "test_gateway.py", "test_dynamo.py"):
    done = subprocess.run([sys.executable, os.path.join(HERE, name)], capture_output=True, text=True)
    last = [l for l in done.stdout.splitlines() if "checks passed" in l]
    n_ok, n_all = (int(last[-1].split()[0]), int(last[-1].split()[2])) if last else (0, 0)
    total, passed = total + n_all, passed + n_ok
    print(f"{name:18s} {last[-1].strip() if last else 'NO RESULT: ' + done.stderr.strip()[-300:]}")
    for line in done.stdout.splitlines():
        if "[FAIL]" in line:
            print("   " + line.strip())
print(f"\nTOTAL: {passed} of {total} checks passed")
raise SystemExit(0 if passed == total and total > 0 else 1)
