import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
import yaml
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_WORKFLOW_ACTIONS = {
    "aquasecurity/trivy-action": ("57a97c7e7821a5776cebc9bb87c984fa69cba8f1", "v0.35.0"),
    "actions/checkout": ("11d5960a326750d5838078e36cf38b85af677262", "v4"),
    "actions/setup-python": ("a26af69be951a213d495a4c3e4e4022e16d87065", "v5"),
    "actions/upload-artifact": ("ea165f8d65b6e75b540449e92b4886f43607fa02", "v4"),
    "actions/download-artifact": ("d3f86a106a0bac45b974a628896c90dbdf5c8093", "v4"),
    "actions/github-script": ("f28e40c7f34bde8b3046d885e986cb6290c5673b", "v7"),
}
SECURITY_CANDIDATE_DIRECTORY = "infra/k8s/monitoring/security-candidates"
EXPECTED_SECURITY_CANDIDATE_BASES = {
    f"{SECURITY_CANDIDATE_DIRECTORY}/alertmanager/Dockerfile": (
        "golang:1.27.4@sha256:6c84d962396dfb090cedb41e7ec9e9f979888641bb159a317a2bcb11c4f99bd5",
        "quay.io/prometheus/alertmanager:v0.35.1@sha256:03d4e362b9948eee910802ddac55f9175b320862a2de1fdef5206c3213875a09",
    ),
    f"{SECURITY_CANDIDATE_DIRECTORY}/alloy/Dockerfile": (
        "golang:1.27.4@sha256:6c84d962396dfb090cedb41e7ec9e9f979888641bb159a317a2bcb11c4f99bd5",
        "grafana/alloy-build-image:v0.1.37@sha256:716ebb596222e7d046384e7bcc908ad8db8e1eaf5efb89bef3183d8c9fdf6c54",
        "docker.io/grafana/alloy:v1.22.0@sha256:9acc2529bc1edb7f5b2bd801dd8334ebc80c158e3a9e5526ecd7c9a273d43189",
        "scratch",
        "alloy-runtime",
    ),
    f"{SECURITY_CANDIDATE_DIRECTORY}/coredns/Dockerfile": (
        "golang:1.27.4@sha256:6c84d962396dfb090cedb41e7ec9e9f979888641bb159a317a2bcb11c4f99bd5",
        "rancher/mirrored-coredns-coredns:1.15.0@sha256:0a9d8c8ddf34347eb59aad9a8784f0710de88d6d112726d11d271f9bc6daca26",
    ),
    f"{SECURITY_CANDIDATE_DIRECTORY}/grafana/Dockerfile": (
        "grafana/grafana:13.2.7@sha256:6a18782a9a4b67d468f98775c0e8ef6074c1f9f6e2556c3e21f15f326d4bcd79",
        "upstream",
        "golang:1.26.11-alpine@sha256:f496f8c537ed506626ee1a6913afb32c45068a48697163c088f604cc775a0c38",
        "upstream",
        "upstream",
        "grafana-runtime",
    ),
    f"{SECURITY_CANDIDATE_DIRECTORY}/kube-state-metrics/Dockerfile": (
        "golang:1.26.11@sha256:dd1390438221f8eeb6ac8d2c298a22a55a7212a09d2e66bee100f6103e036d62",
        "registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.20.0@sha256:42cfe3723a5f058171c627537fb57a3ea0f26e4380fa18555a95cb1a1b4cfc5b",
    ),
    f"{SECURITY_CANDIDATE_DIRECTORY}/local-path-helper/Dockerfile": (
        "alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6",
    ),
    f"{SECURITY_CANDIDATE_DIRECTORY}/loki/Dockerfile": (
        "golang:1.26.12@sha256:805f66418d40714e1e2d270cf9f67d6e5e058bb059f0a39d3e51e924b27e33a8",
        "docker.io/grafana/loki:3.7.11@sha256:4c86f2ad5003304c8da84d29da2279b04eb999d716f8089c88e4fa4a44b0781e",
    ),
    f"{SECURITY_CANDIDATE_DIRECTORY}/prometheus-operator/Dockerfile": (
        "golang:1.26.12@sha256:805f66418d40714e1e2d270cf9f67d6e5e058bb059f0a39d3e51e924b27e33a8",
        "quay.io/prometheus-operator/prometheus-operator:v0.95.2@sha256:7986c2afa118c9dea07d01c5e1a29555824582e92f6ee8607591d1a7178acf29",
        "quay.io/prometheus-operator/prometheus-config-reloader:v0.95.2@sha256:cc74ddedad4ab1c49446971f6d51302ad4303d8660a2018af925c7f62c114304",
    ),
    f"{SECURITY_CANDIDATE_DIRECTORY}/prometheus/Dockerfile": (
        "golang:1.27.4@sha256:6c84d962396dfb090cedb41e7ec9e9f979888641bb159a317a2bcb11c4f99bd5",
        "quay.io/prometheus/prometheus:v3.16.0-distroless@sha256:9764044e09eb2c9e1abdb12d0f0188d4efb7384b0262d3c080f0fc59045c89ba",
    ),
}
EXPECTED_DOCKERFILE_BASE_IMAGES = {
    **EXPECTED_SECURITY_CANDIDATE_BASES,
    "infra/k8s/observability-lab/sample/Dockerfile": (
        "alpine:3.23.8@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2",
    ),
    "infra/k8s/monitoring/metrics-server/Dockerfile": (
        "golang:1.26.11@sha256:dd1390438221f8eeb6ac8d2c298a22a55a7212a09d2e66bee100f6103e036d62",
        "rancher/mirrored-metrics-server:v0.9.1@sha256:9b0ba1926e1d3089673f45461c3c1416109dea33b3ba3434048defd380df329b",
    ),
    "infra/k8s/monitoring/sidecar/Dockerfile": (
        "quay.io/kiwigrid/k8s-sidecar:2.14.3@sha256:52d311dcedd587421a236c4d6c621f05614c40a51386e955e0699dca97ec0880",
    ),
    "infra/k8s/slo-evidence/archive/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "infra/k8s/backup-automation/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "infra/k8s/backup-automation/book-memo/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "infra/k8s/backup-automation/crawler-worker/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "infra/k8s/backup-automation/trade-results/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "infra/k8s/backup-automation/youtube-memo/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "infra/k8s/slo-evidence/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "infra/k8s/sre-audit-automation/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "book-memo/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "car-care-worker/Dockerfile": (
        "python:3.12-alpine3.24@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4",
    ),
    "crawler-worker/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "homeops-executor/Dockerfile": (
        "python:3.12-alpine3.24@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4",
    ),
    "portal-web/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "sre-telegram-relay/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "system-agent/Dockerfile": (
        "python:3.12-alpine3.24@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4",
    ),
    "trade-results/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
    "youtube-memo/Dockerfile": (
        "python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929",
    ),
}
ALPINE_APP_SERVICES = frozenset({"portal-web", "book-memo", "youtube-memo", "crawler-worker", "homeops-executor", "system-agent", "car-care-worker", "trade-results"})
DOCKERFILE_DIGEST_TARGETS = frozenset(
    {
        *EXPECTED_SECURITY_CANDIDATE_BASES,
        "infra/k8s/observability-lab/sample/Dockerfile",
        "infra/k8s/monitoring/metrics-server/Dockerfile",
        "infra/k8s/monitoring/sidecar/Dockerfile",
        "infra/k8s/slo-evidence/archive/Dockerfile",
        "book-memo/Dockerfile",
        "car-care-worker/Dockerfile",
        "crawler-worker/Dockerfile",
        "homeops-executor/Dockerfile",
        "infra/k8s/backup-automation/Dockerfile",
        "infra/k8s/backup-automation/book-memo/Dockerfile",
        "infra/k8s/backup-automation/crawler-worker/Dockerfile",
        "infra/k8s/backup-automation/trade-results/Dockerfile",
        "infra/k8s/backup-automation/youtube-memo/Dockerfile",
        "infra/k8s/slo-evidence/Dockerfile",
        "infra/k8s/sre-audit-automation/Dockerfile",
        "portal-web/Dockerfile",
        "trade-results/Dockerfile",
        "sre-telegram-relay/Dockerfile",
        "system-agent/Dockerfile",
        "youtube-memo/Dockerfile",
    }
)
DOCKERFILE_DIGEST_POLICY_EXCLUSIONS = frozenset({"caddy/Dockerfile"})
DOCKERFILE_FROM_PATTERN = re.compile(
    r"^FROM\s+(?:--platform=\S+\s+)?(?P<image>\S+)(?:\s+AS\s+\S+)?\s*$",
    re.MULTILINE | re.IGNORECASE,
)
PYTHON_SLIM_IMAGE_DIGEST_PATTERN = re.compile(
    r"^python:\d+\.\d+-slim@sha256:[0-9a-f]{64}$"
)
PYTHON_SLIM_FROM_PATTERN = re.compile(
    r"^FROM python:(?P<version>\d+\.\d+)-(?:slim|alpine3\.24)@sha256:[0-9a-f]{64}$",
    re.MULTILINE,
)
USES_LINE_PATTERN = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<value>.*?)\s*$")
NONCANONICAL_USES_KEY_PATTERN = re.compile(
    r"^\s*(?:-\s+)?(?:[\"']uses[\"']\s*:.*|uses\s+:.*|\?\s*(?:uses|[\"']uses[\"'])(?:\s*:.*)?)$"
)
ONE_LINE_USES_SCALAR_PATTERN = re.compile(
    r"(?P<quote>['\"]?)(?P<reference>[^\s#'\"]+)(?P=quote)"
    r"\s*(?:#\s*(?P<version>v\d+(?:\.\d+){0,2}))?"
)


def _service_block(compose: str, service_name: str) -> str:
    match = re.search(
        rf"^  {re.escape(service_name)}:\n(?P<body>.*?)(?=^  \S|\Z)",
        compose,
        flags=re.MULTILINE | re.DOTALL,
    )
    if match is None:
        raise AssertionError(f"Missing service: {service_name}")
    return match.group("body")


def _workflow_action_references(workflow_dir: Path) -> list[tuple[Path, str, str, str | None]]:
    references = []
    workflow_paths = sorted(
        [*workflow_dir.glob("*.yml"), *workflow_dir.glob("*.yaml")]
    )
    for workflow_path in workflow_paths:
        for line_number, line in enumerate(
            workflow_path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if NONCANONICAL_USES_KEY_PATTERN.fullmatch(line):
                raise AssertionError(
                    f"{workflow_path}:{line_number}: uses key must be the unquoted exact uses: key"
                )

            uses_line = USES_LINE_PATTERN.fullmatch(line)
            if uses_line is None:
                continue

            value = uses_line.group("value")
            if not value or value.startswith((">", "|", "&", "*", "{", "[", "!")):
                raise AssertionError(
                    f"{workflow_path}:{line_number}: uses must use a one-line scalar"
                )

            scalar = ONE_LINE_USES_SCALAR_PATTERN.fullmatch(value)
            if scalar is None:
                raise AssertionError(
                    f"{workflow_path}:{line_number}: uses must use a one-line scalar"
                )

            reference = scalar.group("reference")
            if reference.startswith("./"):
                continue

            action, separator, ref = reference.partition("@")
            if not separator or not action or not ref:
                raise AssertionError(
                    f"{workflow_path}:{line_number}: external uses must include an action ref"
                )
            references.append((workflow_path, action, ref, scalar.group("version")))
    return references


class ComposeConfigTests(unittest.TestCase):
    def test_pinned_dockerfile_base_images_exclude_caddy_by_policy(self):
        """Fails if a governed Dockerfile is omitted or Caddy enters this supply-chain scope."""
        dockerfile_paths = {
            path.relative_to(ROOT).as_posix()
            for path in ROOT.rglob("Dockerfile")
            if ".worktrees" not in path.relative_to(ROOT).parts
        }
        self.assertEqual(DOCKERFILE_DIGEST_POLICY_EXCLUSIONS, {"caddy/Dockerfile"})
        self.assertEqual(len(DOCKERFILE_DIGEST_TARGETS), 29)
        self.assertIn("sre-telegram-relay/Dockerfile", DOCKERFILE_DIGEST_TARGETS)
        self.assertEqual(set(EXPECTED_DOCKERFILE_BASE_IMAGES), DOCKERFILE_DIGEST_TARGETS)
        self.assertEqual(
            dockerfile_paths,
            DOCKERFILE_DIGEST_TARGETS | DOCKERFILE_DIGEST_POLICY_EXCLUSIONS,
        )

        actual = {
            relative_path: tuple(
                match.group("image")
                for match in DOCKERFILE_FROM_PATTERN.finditer(
                    (ROOT / relative_path).read_text(encoding="utf-8")
                )
            )
            for relative_path in DOCKERFILE_DIGEST_TARGETS
        }

        for relative_path, images in actual.items():
            with self.subTest(dockerfile=relative_path):
                if relative_path in EXPECTED_SECURITY_CANDIDATE_BASES:
                    self.assertEqual(images, EXPECTED_SECURITY_CANDIDATE_BASES[relative_path])
                    continue
                if relative_path == "infra/k8s/monitoring/metrics-server/Dockerfile":
                    self.assertEqual(len(images), 2)
                    self.assertRegex(images[0], r"^golang:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")
                    self.assertRegex(images[1], r"^rancher/mirrored-metrics-server:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")
                    continue
                self.assertEqual(len(images), 1)
                if relative_path == "infra/k8s/observability-lab/sample/Dockerfile":
                    self.assertRegex(images[0], r"^alpine:3\.\d+\.\d+@sha256:[a-f0-9]{64}$")
                    continue
                if (relative_path.split('/')[0] in ALPINE_APP_SERVICES
                        or relative_path in {
                            'infra/k8s/backup-automation/Dockerfile',
                            'infra/k8s/backup-automation/book-memo/Dockerfile',
                            'infra/k8s/backup-automation/crawler-worker/Dockerfile',
                            'infra/k8s/backup-automation/trade-results/Dockerfile',
                            'infra/k8s/backup-automation/youtube-memo/Dockerfile',
                            'infra/k8s/sre-audit-automation/Dockerfile',
                            'infra/k8s/slo-evidence/Dockerfile',
                            'infra/k8s/slo-evidence/archive/Dockerfile',
                            'sre-telegram-relay/Dockerfile',
                        }):
                    self.assertRegex(images[0], r"^python:\d+\.\d+-alpine3\.24@sha256:[0-9a-f]{64}$")
                elif relative_path == "infra/k8s/monitoring/sidecar/Dockerfile":
                    self.assertRegex(images[0], r"^quay\.io/kiwigrid/k8s-sidecar:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")
                else:
                    self.assertRegex(images[0], PYTHON_SLIM_IMAGE_DIGEST_PATTERN)

        self.assertEqual(actual, EXPECTED_DOCKERFILE_BASE_IMAGES)

    def test_compose_defines_isolated_car_care_worker(self):
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        worker = _service_block(compose, "car-care-worker")
        volumes = re.search(r"^    volumes:\n(?P<items>(?:      - .+\n?)*)", worker, re.MULTILINE)
        environment = re.search(
            r"^    environment:\n(?P<items>(?:      - .+\n?)*)", worker, re.MULTILINE
        )

        self.assertIn("build: ./car-care-worker", worker)
        self.assertIn("restart: unless-stopped", worker)
        self.assertIn("stop_grace_period: 15s", worker)
        self.assertNotIn("env_file:", worker)
        self.assertIsNotNone(environment)
        self.assertEqual(
            environment.group("items").splitlines(),
            [
                "      - CAR_CARE_TELEGRAM_BOT_TOKEN=${CAR_CARE_TELEGRAM_BOT_TOKEN:-}",
                "      - CAR_CARE_TELEGRAM_CHAT_ID=${CAR_CARE_TELEGRAM_CHAT_ID:-}",
                "      - CAR_CARE_DB_PATH=/data/car-care/car-care.sqlite3",
                "      - HYUNDAI_CLIENT_ID=${HYUNDAI_CLIENT_ID:-}",
                "      - HYUNDAI_CLIENT_SECRET=${HYUNDAI_CLIENT_SECRET:-}",
                "      - HYUNDAI_VEHICLE_ID=${HYUNDAI_VEHICLE_ID:-}",
                "      - HYUNDAI_REDIRECT_URI=${HYUNDAI_REDIRECT_URI:-}",
                "      - HYUNDAI_TOKEN_STORE_PATH=/data/oauth/hyundai-token.json",
            ],
        )
        self.assertIn("      - \"127.0.0.1:8015:8015\"", worker)
        self.assertIsNotNone(volumes)
        self.assertEqual(
            volumes.group("items").splitlines(),
            ["      - ./data/car-care:/data/car-care", "      - car-care-oauth:/data/oauth"],
        )

    def test_n100_car_care_worker_remains_read_only_with_loopback_callback_port(self):
        compose = (ROOT / "docker-compose.n100.yml").read_text(encoding="utf-8")
        worker = _service_block(compose, "car-care-worker")

        self.assertIn("read_only: true", worker)
        self.assertIn("      - \"127.0.0.1:8015:8015\"", worker)
        self.assertIn("http://127.0.0.1:8015/health", worker)

    def test_non_root_service_images_define_the_dedicated_runtime_identity(self):
        """Fails if a DS-0002 target can fall back to a root runtime user."""
        for service in ("crawler-worker", "youtube-memo", "book-memo"):
            with self.subTest(service=service):
                dockerfile = (ROOT / service / "Dockerfile").read_text(encoding="utf-8")
                self.assertIn("addgroup -S -g 10001 app" if service in ALPINE_APP_SERVICES else "addgroup --system --gid 10001 app", dockerfile)
                self.assertIn(
                    "adduser -S -u 10001 -G app app" if service in ALPINE_APP_SERVICES else "adduser --system --uid 10001 --ingroup app app", dockerfile
                )
                self.assertIn(
                    "mkdir -p /app/data/logs && chown -R 10001:10001 /app/data",
                    dockerfile,
                )
                self.assertIn("COPY --chown=10001:10001", dockerfile)
                self.assertIn("USER 10001:10001", dockerfile)
                self.assertTrue(
                    (ROOT / service / "app" / "data" / "logs" / ".gitkeep").is_file(),
                    "safe deployment's read-only app bind mount requires the nested log mountpoint",
                )

        for service in (
            "car-care-worker",
            "homeops-executor",
            "portal-web",
            "system-agent",
        ):
            with self.subTest(service=service):
                dockerfile = (ROOT / service / "Dockerfile").read_text(encoding="utf-8")
                self.assertIn("addgroup -S -g 10001 app" if service in ALPINE_APP_SERVICES else "addgroup --system --gid 10001 app", dockerfile)
                self.assertIn(
                    "adduser -S -u 10001 -G app app" if service in ALPINE_APP_SERVICES else "adduser --system --uid 10001 --ingroup app app", dockerfile
                )
                self.assertIn("COPY --chown=10001:10001", dockerfile)
                self.assertIn("USER 10001:10001", dockerfile)

        car_care = (ROOT / "car-care-worker" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("mkdir -p /data/car-care /data/oauth", car_care)
        self.assertIn("chown -R 10001:10001 /data", car_care)

    def test_caddy_uses_non_root_identity_with_only_bind_capability(self):
        """Fails if Caddy needs root or gains a capability beyond low-port binding."""
        dockerfile = (ROOT / "caddy" / "Dockerfile").read_text(encoding="utf-8")
        compose = (ROOT / "docker-compose.n100.yml").read_text(encoding="utf-8")
        caddy = _service_block(compose, "caddy")

        self.assertRegex(dockerfile, r"addgroup\s+-S\s+-g\s+10001\s+app")
        self.assertRegex(
            dockerfile,
            r"adduser\s+-S\s+-D\s+-H\s+-u\s+10001\s+-G\s+app\s+app",
        )
        self.assertIn("COPY --chown=10001:10001 Caddyfile /etc/caddy/Caddyfile", dockerfile)
        self.assertIn("mkdir -p /data /config", dockerfile)
        self.assertIn("chown -R 10001:10001 /data /config /etc/caddy", dockerfile)
        self.assertIn("USER 10001:10001", dockerfile)
        self.assertIn("cap_drop:\n      - ALL", caddy)
        self.assertIn("cap_add:\n      - NET_BIND_SERVICE", caddy)
        self.assertEqual(caddy.count("NET_BIND_SERVICE"), 1)
        self.assertIn("      - caddy_data:/data", caddy)
        self.assertIn("      - caddy_config:/config", caddy)
        self.assertRegex(compose, r"\nvolumes:\n  caddy_data:\n  caddy_config:\n")

    def test_docker_socket_proxy_remains_the_only_root_socket_consumer(self):
        """Fails if non-root services regain Docker socket access or proxy loses its root exception."""
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        executor = _service_block(compose, "homeops-executor")
        proxy = _service_block(compose, "docker-socket-proxy")

        self.assertNotIn("/var/run/docker.sock", executor)
        self.assertIn('user: "0:0"', proxy)
        self.assertEqual(compose.count("/var/run/docker.sock:/var/run/docker.sock:ro"), 1)

    def test_n100_docker_socket_proxy_keeps_nginx_temp_paths_on_existing_tmpfs(self):
        """Fails when nginx falls back to its read-only cache directory at startup."""
        compose = (ROOT / "docker-compose.n100.yml").read_text(encoding="utf-8")
        proxy = _service_block(compose, "docker-socket-proxy")
        nginx_config = (ROOT / "homeops-executor" / "docker-api-proxy-nginx.conf").read_text(
            encoding="utf-8"
        )

        self.assertIn("read_only: true", proxy)
        self.assertNotIn("/var/cache/nginx", proxy)
        self.assertIn("/tmp:size=8m,mode=1777", proxy)
        self.assertIn("cap_drop:\n      - ALL", proxy)
        self.assertIn("no-new-privileges:true", proxy)
        for directive in (
            "client_body_temp_path /tmp/client_temp;",
            "proxy_temp_path /tmp/proxy_temp;",
            "fastcgi_temp_path /tmp/fastcgi_temp;",
            "uwsgi_temp_path /tmp/uwsgi_temp;",
            "scgi_temp_path /tmp/scgi_temp;",
        ):
            self.assertIn(directive, nginx_config)

    def test_agent_loop_documents_require_branch_cleanup_after_merge(self):
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        work_loop = (ROOT / "docs" / "codex-work-loop.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")

        for document in (agents, claude, work_loop, readme):
            self.assertIn("브랜치", document)
            self.assertIn("병합", document)

    def test_agent_loop_documents_state_artifact_retention_and_archive_policy(self):
        evidence = (ROOT / "docs" / "agent-loop-evidence.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")

        self.assertIn("90일", evidence)
        self.assertIn("별도 증적 저장소", evidence)
        self.assertIn("90일", readme)
        self.assertIn("장기 보관", readme)

    def test_claude_instructions_reference_the_codex_work_loop(self):
        instructions = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")

        self.assertIn("## Codex 작업 완료 루프", instructions)
        self.assertIn("docs/codex-work-loop.md", instructions)
        self.assertIn("## Skill routing", instructions)

    def test_reliability_validation_keeps_hosted_source_and_credential_boundaries(self):
        import ast

        text = (ROOT / '.github/workflows/reliability-validation.yml').read_text()
        workflow = yaml.safe_load(text)
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        events = workflow.get('on', workflow.get(True))
        self.assertEqual(set(events), {'pull_request', 'push'})
        self.assertEqual(events['push']['branches'], ['main'])
        dependencies = {'portal-web/**', 'book-memo/app/**', 'book-memo/tools/**',
                        'book-memo/Dockerfile', 'book-memo/requirements.txt',
                        'infra/k8s/tools/slo-observation-archive.py',
                        'infra/k8s/tools/slo-sample-summary.py',
                        'infra/k8s/slo-evidence/archive/**'}
        for event in events.values():
            self.assertTrue(dependencies <= set(event['paths']))
        job = workflow['jobs']['isolated-release-validation']
        self.assertEqual(job['runs-on'], 'ubuntu-latest')
        self.assertLessEqual(job['timeout-minutes'], 45)
        self.assertIn('head.repo.full_name == github.repository', job['if'])
        checkout = next(step for step in job['steps'] if step.get('uses', '').startswith('actions/checkout@'))
        self.assertIs(checkout['with']['persist-credentials'], False)
        self.assertEqual(checkout['with']['ref'], '${{ env.SOURCE_SHA }}')
        self.assertEqual(job['env']['SOURCE_SHA'], '${{ github.event.pull_request.head.sha || github.sha }}')
        self.assertNotIn('secrets.', text)
        self.assertNotIn('self-hosted', text)
        self.assertNotIn('ignore-unfixed', text)
        self.assertNotIn('skip-db-update', text)
        self.assertRegex(text, r'moby/buildkit:[^\s]+@sha256:[0-9a-f]{64}')
        build = next(step['run'] for step in job['steps'] if step['name'].startswith('Build source-bound'))
        embedded = build.split("<<'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0]
        ast.parse(embedded)
        scanner = next(step for step in job['steps'] if step['name'].startswith('Scan the exact'))
        self.assertRegex(scanner['env']['TRIVY_SHA256'], r'^[0-9a-f]{64}$')
        self.assertIn('--severity HIGH,CRITICAL', scanner['run'])
        self.assertIn('--exit-code 1', scanner['run'])
        self.assertIn('images/$app.oci-layout', scanner['run'])

    def test_reliability_oci_layout_preserves_bytes_and_rejects_unsafe_archives(self):
        import ast
        import hashlib
        import io
        import shutil
        import tarfile

        workflow = yaml.safe_load((ROOT / '.github/workflows/reliability-validation.yml').read_text())
        step = next(step for step in workflow['jobs']['isolated-release-validation']['steps']
                    if step['name'].startswith('Build source-bound'))
        tree = ast.parse(step['run'].split("<<'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0])
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in {'sha_file', 'prepare_oci_layout'}]
        self.assertEqual(len(functions), 2)
        namespace = {'hashlib': hashlib, 're': re, 'shutil': shutil}
        exec(compile(ast.Module(body=functions, type_ignores=[]), '<oci-layout>', 'exec'), namespace)
        blob = b'original layer bytes'
        digest = hashlib.sha256(blob).hexdigest()
        cases = [('valid', 'blobs/sha256/' + digest, blob, None),
                 ('traversal', '../outside', b'x', None),
                 ('absolute', '/outside', b'x', None),
                 ('link', 'index.json', b'', tarfile.SYMTYPE),
                 ('hardlink', 'index.json', b'', tarfile.LNKTYPE),
                 ('bad_digest', 'blobs/sha256/' + '0' * 64, blob, None)]
        for label, name, payload, kind in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory:
                archive_bytes = io.BytesIO()
                with tarfile.open(fileobj=archive_bytes, mode='w') as archive:
                    member = tarfile.TarInfo(name)
                    member.size = len(payload)
                    if kind:
                        member.type = kind
                        member.linkname = '../outside'
                    archive.addfile(member, io.BytesIO(payload))
                archive_bytes.seek(0)
                destination = Path(directory) / 'layout'
                with tarfile.open(fileobj=archive_bytes) as archive:
                    if label == 'valid':
                        namespace['prepare_oci_layout'](archive, destination)
                        self.assertEqual((destination / name).read_bytes(), blob)
                    else:
                        with self.assertRaises(AssertionError):
                            namespace['prepare_oci_layout'](archive, destination)
                self.assertFalse((Path(directory) / 'outside').exists())

    def test_agent_review_workflow_enforces_pull_request_policy(self):
        workflow = (ROOT / ".github" / "workflows" / "agent-review.yml").read_text(encoding="utf-8")

        self.assertIn("pull_request:", workflow)
        self.assertIn("fetch-depth: 0", workflow)
        self.assertIn("git diff --name-status -z --find-renames", workflow)
        self.assertNotIn("git diff --name-only", workflow)
        self.assertIn("--input-format git-name-status-z", workflow)
        self.assertIn("--executed-checks", workflow)
        self.assertIn("portal system-agent crawler-worker homeops-executor youtube-memo book-memo car-care-worker maintenance", workflow)
        self.assertIn("agent-review-scope", workflow)
        self.assertIn("policy_status", workflow)

    def test_workflow_actions_use_approved_full_shas_and_version_comments(self):
        actual_refs = {}

        for workflow_path, action, ref, version in _workflow_action_references(
            ROOT / ".github" / "workflows"
        ):
            expected_ref, expected_version = EXPECTED_WORKFLOW_ACTIONS.get(
                action, (None, None)
            )
            self.assertIsNotNone(expected_ref, f"Unexpected action in {workflow_path}")
            self.assertEqual(expected_ref, ref)
            self.assertRegex(ref, r"^[0-9a-f]{40}$")
            self.assertEqual(expected_version, version, f"Invalid version comment for {action}")
            actual_refs.setdefault(action, set()).add(ref)

        self.assertEqual(
            {
                action: {ref_version[0]}
                for action, ref_version in EXPECTED_WORKFLOW_ACTIONS.items()
            },
            actual_refs,
        )

    def test_workflow_action_reference_extractor_covers_yaml_and_quoted_values(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            workflow_path = Path(temporary_directory) / "quoted-action.yaml"
            workflow_path.write_text(
                "jobs:\n"
                "  check:\n"
                "    steps:\n"
                "      - uses: \"actions/checkout@11d5960a326750d5838078e36cf38b85af677262\" # v4\n"
                "      - uses: 'actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065' # v5\n"
                "      - uses: \"./.github/actions/verify\"\n",
                encoding="utf-8",
            )

            self.assertEqual(
                [
                    (
                        workflow_path,
                        "actions/checkout",
                        "11d5960a326750d5838078e36cf38b85af677262",
                        "v4",
                    ),
                    (
                        workflow_path,
                        "actions/setup-python",
                        "a26af69be951a213d495a4c3e4e4022e16d87065",
                        "v5",
                    ),
                ],
                _workflow_action_references(Path(temporary_directory)),
            )

    def test_workflow_action_reference_extractor_rejects_non_scalar_uses_values(self):
        invalid_uses_values = {
            "block-scalar": "uses: >-\n        actions/checkout@v4\n",
            "literal-scalar": "uses: |\n        actions/checkout@v4\n",
            "anchor": "uses: &checkout actions/checkout@v4\n",
            "alias": "uses: *checkout\n",
            "mapping": "uses: { action: actions/checkout@v4 }\n",
        }

        for label, uses_value in invalid_uses_values.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temporary_directory:
                workflow_path = Path(temporary_directory) / f"{label}.yaml"
                workflow_path.write_text(
                    "jobs:\n"
                    "  check:\n"
                    "    steps:\n"
                    f"      - {uses_value}",
                    encoding="utf-8",
                )

                with self.assertRaisesRegex(AssertionError, "one-line scalar"):
                    _workflow_action_references(Path(temporary_directory))

    def test_workflow_action_reference_extractor_rejects_noncanonical_uses_keys(self):
        invalid_uses_keys = {
            "double-quoted-key": '"uses": actions/checkout@v4\n',
            "single-quoted-key": "'uses': actions/checkout@v4\n",
            "space-before-colon": "uses : actions/checkout@v4\n",
            "explicit-key": "? uses\n        : actions/checkout@v4\n",
        }

        for label, uses_key in invalid_uses_keys.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temporary_directory:
                workflow_path = Path(temporary_directory) / f"{label}.yaml"
                workflow_path.write_text(
                    "jobs:\n"
                    "  check:\n"
                    "    steps:\n"
                    f"      - {uses_key}",
                    encoding="utf-8",
                )

                with self.assertRaisesRegex(AssertionError, "unquoted exact uses"):
                    _workflow_action_references(Path(temporary_directory))

    def test_ci_collects_and_enforces_agent_loop_evidence(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

        self.assertIn("  scope:\n", workflow)
        self.assertIn("fetch-depth: 0", workflow)
        self.assertIn("git diff --name-status -z --find-renames", workflow)
        self.assertIn("git diff-tree --no-commit-id --name-status -z --find-renames", workflow)
        self.assertNotIn("git diff --name-only", workflow)
        self.assertIn("--input-format git-name-status-z", workflow)
        self.assertIn("agent-loop-evidence", workflow)
        self.assertNotIn("\n  matrix:\n", workflow)
        self.assertIn("python3 tests/run_service_tests.py --github-matrix", workflow)
        self.assertIn("include: ${{ steps.generate.outputs.include }}", workflow)
        self.assertIn("  test:\n    needs: scope\n    if: always()", workflow)
        self.assertIn("matrix: ${{ fromJSON(needs.scope.outputs.include) }}", workflow)
        self.assertIn('json.dumps({"include": include}, separators=(",", ":"))', workflow)
        self.assertIn("  summary:\n    needs: [scope, test, browser, quality]\n    if: always()", workflow)
        self.assertIn("--test-result \"${{ needs.test.result }}\"", workflow)
        self.assertIn("--executed-checks", workflow)
        self.assertIn("mapfile -t executed_checks < selected-checks.txt", workflow)
        self.assertIn("Missing checks", workflow)
        self.assertIn("scripts/run_change_harness.py", workflow)
        self.assertIn("agent-loop-harness.json", workflow)
        self.assertIn("agent-loop-harness-context.md", workflow)
        self.assertEqual(workflow.count("python3 scripts/run_change_harness.py"), 1)
        self.assertIn("print(format_agent_context(evidence))", workflow)
        self.assertIn('test "${{ steps.evidence.outputs.harness_status }}" -eq 0', workflow)
        self.assertIn('test "${{ steps.evidence.outputs.context_status }}" -eq 0', workflow)
        self.assertIn('test "${{ needs.test.result }}" = "success"', workflow)

        generated = json.loads(
            subprocess.check_output(
                ["python3", "tests/run_service_tests.py", "--github-matrix"],
                cwd=ROOT,
                text=True,
            )
        )
        matrix = generated["include"]
        self.assertEqual(len(matrix), 9)
        self.assertEqual(
            {entry["name"] for entry in matrix},
            {
                "portal", "system-agent", "crawler-worker", "homeops-executor",
                "youtube-memo", "book-memo", "car-care-worker", "k8s-contracts",
                "maintenance",
            },
        )
        k8s_contracts = next(entry for entry in matrix if entry["name"] == "k8s-contracts")
        self.assertIn("tests.test_monthly_recovery_drill", k8s_contracts["test_command"])
        maintenance = next(entry for entry in matrix if entry["name"] == "maintenance")
        self.assertIn("tests.test_documentation_index", maintenance["test_command"])

    def test_ci_runs_browser_and_enforces_its_failure_without_dropping_suites(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("python3 tests/run_ci_shards.py --workers 4 --evidence k8s-shards.json", workflow)
        self.assertIn('python3 tests/run_ci_tests.py --suite "${{ matrix.name }}" --evidence unit-test-results.json --fail-on-skip', workflow)
        self.assertIn("python3 tests/browser/run_smoke.py", workflow)
        self.assertIn('"tests/browser/run_memo_smoke.py", "--artifacts", "browser-artifacts"', workflow)
        self.assertIn("if: needs.scope.outputs.browser_required == 'true'", workflow)
        self.assertIn('test "${{ needs.browser.result }}" = "success"', workflow)
        self.assertIn('test "${{ needs.browser.result }}" = "skipped"', workflow)
        browser = yaml.safe_load(workflow)["jobs"]["browser"]
        requirements = (ROOT / "tests/browser/requirements.browser.txt").read_text(encoding="utf-8")
        version = re.search(r"^playwright==([0-9.]+)$", requirements, re.MULTILINE)
        self.assertIsNotNone(version)
        self.assertRegex(browser["container"]["image"],
                         rf"^mcr\.microsoft\.com/playwright/python:v{re.escape(version.group(1))}-noble@sha256:[0-9a-f]{{64}}$")
        dependencies = next(step["run"] for step in browser["steps"]
                            if step["name"] == "Install isolated browser dependencies")
        self.assertIn("tests/browser/requirements.browser.txt", dependencies)
        self.assertNotIn("--with-deps", dependencies)

    def test_ci_enforces_strict_test_results_and_verification_quality(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        unit = next(step for step in jobs["test"]["steps"] if step["name"] == "Run unit tests")
        self.assertIn("--evidence k8s-shards.json --fail-on-skip", unit["run"])
        self.assertIn('--evidence unit-test-results.json --fail-on-skip', unit["run"])
        self.assertNotIn("continue-on-error", unit)
        quality = jobs["quality"]
        self.assertEqual(quality["if"], "needs.scope.outputs.quality_required == 'true'")
        self.assertIn("quality", jobs["summary"]["needs"])
        step = next(step for step in quality["steps"] if step["name"] == "Check branch coverage and mutation detection")
        self.assertEqual(step["run"], "python3 scripts/run_verification_quality.py --output-dir verification-quality-artifacts")
        self.assertNotIn("continue-on-error", step)
        self.assertNotIn("continue-on-error", quality)
        summary = next(step["run"] for step in jobs["summary"]["steps"] if step["name"] == "Enforce policy and service test results")
        self.assertIn('test "${{ needs.quality.result }}" = "success"', summary)
        self.assertIn('test "${{ needs.quality.result }}" = "skipped"', summary)

    def test_ci_has_dedicated_k8s_contract_check(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("if: join(matrix.extra_packages, '') != ''", workflow)
        self.assertIn("python3 -m pip install ${{ join(matrix.extra_packages, ' ') }}", workflow)
        self.assertNotIn("Install K3s contract dependencies", workflow)

    def test_ci_installs_verified_promtool_before_required_promql_tests(self):
        job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["test"]
        steps = job["steps"]
        install = next(step for step in steps if step["name"] == "Install pinned promtool")
        run = next(step for step in steps if step["name"] == "Run unit tests")
        self.assertEqual(install["if"], "matrix.name == 'k8s-contracts'")
        self.assertLess(steps.index(install), steps.index(run))
        self.assertEqual(install["env"]["PROMETHEUS_VERSION"], "3.15.0")
        self.assertEqual(install["env"]["PROMTOOL_ARCHIVE_SHA256"], "2a542df32eac02ee17b9d844fb2aa1de00dafa5476579ba8a3ba862e9d572ea0")
        script = install["run"]
        self.assertIn("https://github.com/prometheus/prometheus/releases/download/v${PROMETHEUS_VERSION}/${archive}", script)
        self.assertIn("set -euo pipefail", script)
        self.assertIn("sha256sum --check --strict -", script)
        self.assertLess(script.index("sha256sum"), script.index("tar -xzf"))
        self.assertIn('echo "$RUNNER_TEMP" >> "$GITHUB_PATH"', script)
        self.assertIn('"$RUNNER_TEMP/promtool" --version', script)
        self.assertNotIn("continue-on-error", install)
        self.assertNotIn("continue-on-error", run)
        self.assertNotIn("continue-on-error", job)
        self.assertEqual(run["env"]["REQUIRE_PROMTOOL"], "${{ matrix.name == 'k8s-contracts' && '1' || '0' }}")

    def test_ci_promtool_install_stops_before_extraction_on_download_or_checksum_failure(self):
        steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["test"]["steps"]
        step = next(step for step in steps if step["name"] == "Install pinned promtool")
        for failure, expected in (("curl", ["curl"]), ("sha256sum", ["curl", "sha256sum"])):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                commands = base / "bin"
                commands.mkdir()
                for name in ("curl", "sha256sum", "tar", "install"):
                    stub = commands / name
                    stub.write_text(f'#!/bin/sh\necho {name} >> "$EXEC_TRACE"\n[ "$FAIL_STAGE" != "{name}" ]\n')
                    stub.chmod(0o755)
                trace = base / "trace"
                env = {**os.environ, **step["env"], "PATH": str(commands) + os.pathsep + os.environ["PATH"],
                       "FAIL_STAGE": failure, "EXEC_TRACE": str(trace), "RUNNER_TEMP": str(base),
                       "GITHUB_PATH": str(base / "github-path")}
                result = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(trace.read_text().splitlines(), expected)
                self.assertFalse((base / "promtool").exists())
                self.assertFalse((base / "github-path").exists())

    def test_ci_selects_suites_and_records_only_executed_checks(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("--scope-evidence agent-loop-scope.json", workflow)
        self.assertIn('Path("ci-selection.json").read_text(encoding="utf-8")', workflow)
        self.assertIn("selected_checks: ${{ steps.generate.outputs.selected_checks }}", workflow)
        self.assertIn("CI_SELECTED_CHECKS_JSON: ${{ needs.scope.outputs.selected_checks }}", workflow)
        self.assertIn('check_results+=(--check-result "$check=success")', workflow)
        self.assertNotIn("--check-result portal=success", workflow)

    def test_ci_matrix_output_is_a_github_matrix_object(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        generate = workflow.split("      - name: Generate CI test matrix\n", 1)[1].split("\n  test:", 1)[0]
        script = textwrap.dedent(generate.split("        run: |\n", 1)[1])
        selection = {
            "include": [{"name": "documentation"}],
            "selected_checks": ["documentation"],
            "mode": "documentation",
        }
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            (Path(directory) / "ci-selection.json").write_text(json.dumps(selection))
            env = {**os.environ, "GITHUB_OUTPUT": str(output), "PYTHONPATH": str(ROOT)}
            completed = subprocess.run(["bash", "-e"], input=script, text=True, capture_output=True, env=env, cwd=directory)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
        self.assertEqual(json.loads(values["include"]), {"include": selection["include"]})
        self.assertEqual(json.loads(values["selected_checks"]), ["documentation"])

    def test_ci_matrix_rejects_empty_inconsistent_and_malformed_selection(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        step = next(s for s in jobs["scope"]["steps"] if s["name"] == "Generate CI test matrix")
        for value in ('{', json.dumps({"include": [], "selected_checks": []}),
                      json.dumps({"include": [{"name": "portal"}], "selected_checks": ["maintenance"]})):
            with self.subTest(selection=value), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                (base / "ci-selection.json").write_text(value)
                output = base / "output"
                result = subprocess.run(["bash", "-e"], input=step["run"], text=True,
                                        capture_output=True, cwd=base,
                                        env={**os.environ, "GITHUB_OUTPUT": str(output), "PYTHONPATH": str(ROOT)})
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output.read_text(), "")

    def test_ci_matrix_outputs_match_required_auxiliary_jobs(self):
        from tests import run_service_tests as runner
        from scripts.verify_change_scope import classify_paths

        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        step = next(s for s in jobs["scope"]["steps"] if s["name"] == "Generate CI test matrix")
        matrix = runner.load_matrix()
        for path, quality, browsers in (
            ("README.md", False, []),
            ("portal-web/app/main.py", True, ["portal", "trade-results"]),
            ("trade-results/app/main.py", True, ["portal", "trade-results"]),
            ("book-memo/app/main.py", False, ["book-memo"]),
            ("youtube-memo/app/main.py", False, ["youtube-memo"]),
            ("crawler-worker/app/main.py", False, []),
            ("system-agent/app/main.py", False, []),
            ("crawler-worker/requirements.txt", True, ["portal", "book-memo", "youtube-memo", "trade-results"]),
            ("unclassified-file", True, ["portal", "book-memo", "youtube-memo", "trade-results"]),
        ):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                mode, selected = runner.select_ci_suites(classify_paths([path]), matrix)
                selection = {"mode": mode, "selected_checks": selected,
                             "include": [{"name": name} for name in selected]}
                base = Path(directory)
                (base / "ci-selection.json").write_text(json.dumps(selection))
                output = base / "output"
                result = subprocess.run(["bash", "-e"], input=step["run"], text=True,
                                        capture_output=True, cwd=base,
                                        env={**os.environ, "GITHUB_OUTPUT": str(output), "PYTHONPATH": str(ROOT)})
                self.assertEqual(result.returncode, 0, result.stderr)
                values = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual(json.loads(values["quality_required"]), quality)
                self.assertEqual(json.loads(values["browser_required"]), bool(browsers))
                self.assertEqual(json.loads(values["browser_services"]), browsers)

    def test_ci_renders_context_from_the_same_json_without_rechecking_policy(self):
        from scripts.run_change_harness import format_agent_context, run_harness
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        build = next(s["run"] for s in jobs["summary"]["steps"] if s["name"] == "Build agent-loop evidence")
        renderer = build[build.index("python3 - <<'PY' > agent-loop-harness-context.md"):]
        for _, evidence in (run_harness(["README.md"]), run_harness(["unknown-file.xyz"])):
            with self.subTest(status=evidence["work_status"]), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                (base / "agent-loop-harness.json").write_text(json.dumps(evidence))
                env = {**os.environ, "PYTHONPATH": str(ROOT), "GITHUB_OUTPUT": str(base / "output")}
                result = subprocess.run(["bash", "-e"], input=renderer, text=True,
                                        capture_output=True, cwd=base, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((base / "agent-loop-harness-context.md").read_text(),
                                 format_agent_context(evidence) + "\n")
                self.assertIn("context_status=0", (base / "output").read_text())
        for broken_output in (False, True):
            with self.subTest(broken_output=broken_output), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                (base / "agent-loop-harness.json").write_text("invalid JSON")
                if broken_output:
                    (base / "agent-loop-harness-context.md").mkdir()
                env = {**os.environ, "PYTHONPATH": str(ROOT), "GITHUB_OUTPUT": str(base / "output")}
                result = subprocess.run(["bash", "-e"], input="set +e\n" + renderer,
                                        text=True, capture_output=True, cwd=base, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                status = dict(line.split("=", 1) for line in (base / "output").read_text().splitlines())
                self.assertNotEqual(status["context_status"], "0")

    def test_ci_final_gate_rejects_dependency_and_artifact_failures(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        script = next(s["run"] for s in jobs["summary"]["steps"] if s["name"] == "Enforce policy and service test results")
        healthy = {"steps.evidence.outputs.policy_status": "0", "steps.evidence.outputs.harness_status": "0",
                   "steps.evidence.outputs.context_status": "0", "needs.scope.result": "success",
                   "needs.test.result": "success", "needs.scope.outputs.browser_required": "true",
                   "needs.scope.outputs.quality_required": "true",
                   "needs.browser.result": "success", "needs.quality.result": "success"}
        scenarios = [({**healthy}, True), ({**healthy, "needs.scope.outputs.browser_required": "false",
                      "needs.scope.outputs.quality_required": "false",
                      "needs.browser.result": "skipped", "needs.quality.result": "skipped"}, True),
                     ({**healthy, "needs.scope.outputs.quality_required": "false",
                       "needs.quality.result": "skipped"}, True)]
        for key in ("needs.browser.result", "needs.quality.result"):
            scenarios.append(({**scenarios[1][0], key: "success"}, False))
        for key in healthy:
            for value in (("1", "2", "") if key.startswith("steps.") else ("failure", "cancelled", "skipped", "")):
                scenarios.append(({**healthy, key: value}, False))
        for values, expected in scenarios:
            rendered = script
            for key, value in values.items():
                rendered = rendered.replace("${{ " + key + " }}", value)
            with self.subTest(values=values):
                result = subprocess.run(["bash", "-e"], input=rendered, text=True, capture_output=True)
                self.assertEqual(result.returncode == 0, expected, result.stderr)

    def test_ci_matrix_matches_service_docker_python_versions(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        test_job = workflow.split("  test:\n", 1)[1].split("\n  summary:", 1)[0]
        dockerfiles = {
            "portal": ROOT / "portal-web" / "Dockerfile",
            "system-agent": ROOT / "system-agent" / "Dockerfile",
            "crawler-worker": ROOT / "crawler-worker" / "Dockerfile",
            "homeops-executor": ROOT / "homeops-executor" / "Dockerfile",
            "youtube-memo": ROOT / "youtube-memo" / "Dockerfile",
            "book-memo": ROOT / "book-memo" / "Dockerfile",
            "car-care-worker": ROOT / "car-care-worker" / "Dockerfile",
        }
        expected_versions = {
            name: re.search(
                PYTHON_SLIM_FROM_PATTERN,
                path.read_text(encoding="utf-8"),
            ).group("version")
            for name, path in dockerfiles.items()
        }
        expected_versions.update({"k8s-contracts": "3.11", "maintenance": "3.11"})

        generated = json.loads(
            subprocess.check_output(
                ["python3", "tests/run_service_tests.py", "--github-matrix"],
                cwd=ROOT,
                text=True,
            )
        )
        versions = {entry["name"]: entry["python_version"] for entry in generated["include"]}
        self.assertEqual(versions, expected_versions)
        self.assertNotIn("        include:", test_job)

        setup_python = re.search(
            r"(?ms)^      - name: Set up Python\n(?P<body>.*?)(?=^      - name:|^\n  summary:)",
            test_job,
        )
        self.assertIsNotNone(setup_python)
        self.assertIn("python-version: ${{ matrix.python_version }}", setup_python.group("body"))

    def test_runtime_services_define_healthchecks(self):
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        for port in (8000, 8010, 8001, 8002, 8003):
            self.assertIn("healthcheck:", compose)
            self.assertIn(f"127.0.0.1:{port}", compose)

    def test_system_agent_backup_evidence_mount_is_read_only_and_directory_based(self):
        compose = (ROOT / "docker-compose.n100.yml").read_text(encoding="utf-8")
        service = _service_block(compose, "system-agent")
        self.assertIn("BACKUP_EVIDENCE_PATH=/run/backup-evidence/portal-backup.evidence", service)
        self.assertIn("source: ${BACKUP_EVIDENCE_DIRECTORY:-./data/system/backup-evidence}", service)
        self.assertIn("target: /run/backup-evidence", service)
        self.assertIn("read_only: true", service)
        self.assertIn("create_host_path: false", service)
        self.assertNotIn(".kube", service)
        self.assertNotIn("portal-pvc-backup-runtime", service)

    def test_n100_override_removes_service_code_mounts_and_reload(self):
        development_compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        n100_compose = (ROOT / "docker-compose.n100.yml").read_text(encoding="utf-8")

        expected_data_mounts = {
            "portal-web": ("./data/files:/data/files", "./data/portal-web-state:/var/lib/portal"),
            "crawler-worker": ("./data/crawler-worker:/data/crawler-worker", "./data/logs:/app/data/logs"),
            "youtube-memo": ("./data/youtube-memo:/data/youtube-memo", "./data/logs:/app/data/logs"),
            "book-memo": ("./data/book-memo:/data/book-memo", "./data/logs:/app/data/logs"),
        }
        for service, data_mounts in expected_data_mounts.items():
            with self.subTest(service=service):
                development_service = _service_block(development_compose, service)
                n100_service = _service_block(n100_compose, service)

                self.assertIn(f"./{service}:/app", development_service)
                self.assertIn("volumes: !override", n100_service)
                self.assertNotIn(f"./{service}:/app", n100_service)
                self.assertNotIn("--reload", n100_service)
                for mount in data_mounts:
                    self.assertIn(mount, n100_service)

    def test_homeops_executor_uses_restart_only_docker_api_proxy(self):
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        executor = _service_block(compose, "homeops-executor")
        proxy = _service_block(compose, "docker-socket-proxy")
        proxy_config = (ROOT / "homeops-executor" / "docker-api-proxy.conf").read_text(
            encoding="utf-8"
        )
        nginx_config = (ROOT / "homeops-executor" / "docker-api-proxy-nginx.conf").read_text(
            encoding="utf-8"
        )

        self.assertNotIn("/var/run/docker.sock", executor)
        self.assertIn("HOMEOPS_DOCKER_HOST=tcp://docker-socket-proxy:2375", executor)
        self.assertIn("condition: service_started", executor)
        self.assertEqual(compose.count("/var/run/docker.sock:/var/run/docker.sock:ro"), 1)

        self.assertIn("context: ./homeops-executor", proxy)
        self.assertIn("dockerfile: Dockerfile.socket-proxy", proxy)
        dockerfile = (ROOT / "homeops-executor/Dockerfile.socket-proxy").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"nginx/nginx-unprivileged:1\.30\.8-alpine3\.24-slim@sha256:[0-9a-f]{64}")
        self.assertIn('user: "0:0"', proxy)
        self.assertIn("docker-api-proxy-nginx.conf:/etc/nginx/nginx.conf:ro", proxy)
        self.assertIn("docker-api-proxy.conf:/etc/nginx/conf.d/default.conf:ro", proxy)
        self.assertIn("docker-api", executor)
        self.assertIn("internal: true", compose)
        self.assertNotIn("ports:", executor)
        self.assertNotIn("ports:", proxy)

        self.assertIn("location ~ ^/(?:v[0-9.]+/)?containers/[^/]+/restart$", proxy_config)
        self.assertIn("limit_except POST", proxy_config)
        self.assertIn("location ~ ^/(?:v[0-9.]+/)?containers/[^/]+/(?:json|logs|stats)$", proxy_config)
        self.assertIn("limit_except GET", proxy_config)
        self.assertIn("location /", proxy_config)
        self.assertIn("return 403", proxy_config)
        self.assertNotIn("/stop", proxy_config)
        self.assertNotIn("/kill", proxy_config)
        self.assertIn("user root", nginx_config)
        self.assertIn("pid /tmp/nginx.pid", nginx_config)

    def test_caddy_limits_file_upload_request_body_before_portal_parsing(self):
        caddyfile = (ROOT / "caddy" / "Caddyfile").read_text(encoding="utf-8")

        self.assertIn("(portal_file_upload_limit) {", caddyfile)
        self.assertIn("@file_uploads path /files/uploads", caddyfile)
        self.assertIn("request_body @file_uploads {", caddyfile)
        self.assertIn("max_size 30MB", caddyfile)
        for hostname in ("len.pe.kr", "portfolio.len.pe.kr", "file.len.pe.kr", "admin.len.pe.kr"):
            with self.subTest(hostname=hostname):
                self.assertIn(
                    f"{hostname} {{\n    import common_tls\n    import portal_file_upload_limit",
                    caddyfile,
                )

    def test_caddy_keeps_portal_readiness_out_of_public_hosts(self):
        caddyfile = (ROOT / "caddy" / "Caddyfile").read_text(encoding="utf-8")
        self.assertIn("@portal_readiness path /ready /ready/", caddyfile)
        self.assertIn("respond @portal_readiness 404", caddyfile)
        for hostname in ("len.pe.kr", "portfolio.len.pe.kr", "file.len.pe.kr", "admin.len.pe.kr"):
            with self.subTest(hostname=hostname):
                self.assertIn(
                    f"{hostname} {{\n    import common_tls\n    import portal_file_upload_limit\n    import portal_internal_readiness",
                    caddyfile,
                )

    def test_caddy_waits_for_runtime_services_to_be_healthy(self):
        compose = (ROOT / "docker-compose.n100.yml").read_text(encoding="utf-8")
        self.assertIn("condition: service_healthy", compose)
        self.assertIn("portal-web:", compose)
        self.assertIn("crawler-worker:", compose)


if __name__ == "__main__":
    unittest.main()
