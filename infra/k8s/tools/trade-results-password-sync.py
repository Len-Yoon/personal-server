#!/usr/bin/env python3
"""Apply only TRADE_RESULTS_PASSWORD from this checkout's .env on N100."""
import argparse
import base64
import copy
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from uuid import uuid4

KEY = "TRADE_RESULTS_PASSWORD"
APP = "trade-results"
NAMESPACE = "personal-server"
PREFIX = "trade-results-env-password-"
KEY_PATTERN = re.compile(rb"(?m)^[ \t]*(?:export[ \t]+)?" + KEY.encode() + rb"[ \t]*=(.*)$")
KUBE = ["sudo", "-n", "k3s", "kubectl", "-n", NAMESPACE, "--request-timeout=15s"]


def read_password(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as env_file:
        metadata = os.fstat(env_file.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError("일반 .env 파일을 사용하세요.")
        matches = KEY_PATTERN.findall(env_file.read())
    if len(matches) != 1 or not re.fullmatch(rb"[A-Za-z0-9_@.-]{1,128}", matches[0].strip()):
        raise ValueError(f".env에 {KEY}를 한 줄로 지정하세요. 영문, 숫자 및 _ @ . - 를 사용할 수 있습니다.")
    return matches[0].strip()


def kubectl(*args, data=None, timeout=30):
    process = subprocess.run(KUBE + list(args), input=json.dumps(data) if data is not None else None,
                             capture_output=True, text=True, timeout=timeout)
    if process.returncode:
        raise RuntimeError(f"Kubernetes 작업 실패 ({args[0]})")
    return process.stdout


def resource(kind, name):
    return json.loads(kubectl("get", kind, name, "-o", "json"))


def apply_password(password):
    baseline = resource("deployment", APP)
    uid = baseline["metadata"]["uid"]
    spec = baseline["spec"]
    container, = spec["template"]["spec"]["containers"]
    if container["name"] != APP or spec["strategy"]["type"] != "Recreate" or spec["replicas"] != 1:
        raise ValueError("거래 결과지 단일 배포 구성을 확인할 수 없습니다.")
    index, = (i for i, v in enumerate(container["env"]) if v["name"] == KEY)
    previous = container["env"][index]["valueFrom"]["secretKeyRef"]
    current_name = previous["name"]
    if previous["key"] != KEY or not (current_name == "trade-results-view-password-v2"
                                     or current_name.startswith(PREFIX)):
        raise ValueError("기존 거래 결과지 비밀번호 참조를 확인할 수 없습니다.")
    old = resource("secret", current_name)
    if set(old["data"]) != {KEY}:
        raise ValueError("비밀번호 전용 Secret을 확인할 수 없습니다.")
    encoded = base64.b64encode(password).decode("ascii")
    if old["data"][KEY] == encoded:
        print("거래 결과지 비밀번호가 .env 값과 일치합니다.")
        return

    destination = PREFIX + uuid4().hex[:12]
    desired = {"name": destination, "key": KEY}
    next_spec = copy.deepcopy(spec)
    next_spec["template"]["spec"]["containers"][0]["env"][index]["valueFrom"]["secretKeyRef"] = desired
    path = f"/spec/template/spec/containers/0/env/{index}/valueFrom/secretKeyRef"

    def switch(expected_spec, old_ref, new_ref):
        current = resource("deployment", APP)
        if current["metadata"]["uid"] != uid or current["spec"] != expected_spec:
            raise RuntimeError("Deployment가 변경되어 적용을 멈췄습니다.")
        kubectl("patch", "deployment", APP, "--type=json", "--patch-file=/dev/stdin", "-o", "name",
                data=[
                    {"op": "test", "path": "/metadata/uid", "value": uid},
                    {"op": "test", "path": "/metadata/resourceVersion",
                     "value": current["metadata"]["resourceVersion"]},
                    {"op": "test", "path": path, "value": old_ref},
                    {"op": "replace", "path": path, "value": new_ref},
                ])

    def wait_ready(expected_spec):
        kubectl("rollout", "status", "deployment/" + APP, "--timeout=85s", "--request-timeout=95s", timeout=100)
        updated = resource("deployment", APP)
        if updated["metadata"]["uid"] != uid or updated["spec"] != expected_spec or updated["status"].get("readyReplicas") != 1:
            raise RuntimeError("거래 결과지 준비 상태 확인 실패")

    kubectl("create", "-f", "-", "-o", "name", data={
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque", "immutable": True,
        "metadata": {"name": destination, "namespace": NAMESPACE}, "data": {KEY: encoded},
    })
    try:
        switch(spec, previous, desired)
        wait_ready(next_spec)
    except (RuntimeError, subprocess.TimeoutExpired):
        current = resource("deployment", APP)
        if current["metadata"]["uid"] == uid and current["spec"] == next_spec:
            switch(next_spec, desired, previous)
            wait_ready(spec)
            raise RuntimeError("거래 결과지 배포 실패로 기존 비밀번호 참조를 복구했습니다.") from None
        raise
    print("거래 결과지에 .env 비밀번호를 반영했습니다.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--go", action="store_true", help="거래 결과지에 실제 반영")
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[3]
        password = read_password(root / ".env")
        if args.go:
            apply_password(password)
        else:
            print(".env 비밀번호 항목 형식이 올바릅니다. 실제 반영은 --go를 사용하세요.")
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, RuntimeError, KeyError, subprocess.TimeoutExpired):
        parser.exit(1, "거래 결과지 비밀번호 반영에 실패했습니다. 현재 배포 상태를 확인한 뒤 다시 시도하세요.\n")


if __name__ == "__main__":
    main()
