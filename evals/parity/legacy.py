"""Run only the reviewed synthetic quote handler. Never import a customer checkout."""

import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import patch

import yaml
from fastapi.testclient import TestClient

PIN = "6234995ebc07b5eb35c664f3a0bf27424d18a890d8730d1295f67ed755398400"


def source(path):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != PIN:
        raise ValueError("Use the pinned synthetic python-pricing.yaml")
    return yaml.safe_load(raw)["files"]["pricing/api.py"]


def run():
    scope = {"__name__": "pricing.api"}
    exec(compile(source(sys.argv[1]), "pricing/api.py", "exec"), scope)  # noqa: S102 - digest checked above
    case = json.load(sys.stdin)
    with patch("requests.get") as stub, TestClient(scope["app"], raise_server_exceptions=False) as client:
        stub.return_value.json.return_value = case.pop("provider")
        response = client.post("/quotes", params=case)
        print(
            json.dumps(
                {
                    "status": response.status_code,
                    "trace": [["GET", c.args[0]] for c in stub.call_args_list],
                    "headers": {"content-type": response.headers["content-type"]},
                    "body": response.text,
                }
            )
        )


if __name__ == "__main__":
    run()
