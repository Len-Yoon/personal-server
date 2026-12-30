import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "public-uptime-monitor.yml"
EXTERNAL_MONITOR_PATH = ROOT / "infra" / "k8s" / "tools" / "external-uptime-monitor.py"
FUNCTIONAL_PROBE_PATH = ROOT / ".github" / "workflows" / "public-functional-probe.yml"
MONITOR_PATH_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "public-uptime-monitor-path.yml"
CI_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci.yml"
CI_TEST_MATRIX_PATH = ROOT / "tests" / "ci_test_matrix.json"
PUBLIC_HEALTH_TARGETS = {
    "portal": "https://len.pe.kr/health",
    "news": "https://news.len.pe.kr/health",
    "youtube_memo": "https://memo.len.pe.kr/health",
    "book_memo": "https://books.len.pe.kr/health",
}
SCHEDULED_HEALTH_TARGETS = {**PUBLIC_HEALTH_TARGETS, "trades": "https://trades.len.pe.kr/health"}


class ExternalUptimeMonitorTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("external_uptime_monitor", EXTERNAL_MONITOR_PATH)
        self.monitor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.monitor)

    def test_probe_requires_exact_status_and_service_identity(self):
        for reply, expected in (
            (b'{"service":"portal-web","status":"ok"}\n200', "ok"),
            (b'{"service":"book-memo","status":"ok"}\n200', "unexpected_response"),
            (b'{"service":"portal-web","status":"ok"}\n302', "unexpected_http_status"),
            (b'not-json\n200', "invalid_response"),
        ):
            with self.subTest(expected=expected), patch.object(
                self.monitor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, reply)
            ) as curl:
                result = self.monitor.probe("portal-web", self.monitor.TARGETS["portal-web"])
                self.assertEqual(result["result"], expected)
                self.assertNotIn("--location", curl.call_args.args[0])

    def test_heartbeat_can_pass_during_outage_without_exposing_url(self):
        heartbeat = "https://heartbeat.example.test/private-id"
        output = io.StringIO()
        pulse = subprocess.CompletedProcess([], 0, b"\n204")
        with patch.object(self.monitor, "probe", return_value={"result": "request_failed"}), patch.object(
            self.monitor.subprocess, "run", return_value=pulse
        ) as curl, redirect_stdout(output):
            self.assertFalse(self.monitor.run_round(heartbeat, 0, 0))
        args, kwargs = curl.call_args
        self.assertNotIn(heartbeat, args[0])
        self.assertIn(heartbeat.encode(), kwargs["input"])
        self.assertNotIn(heartbeat, output.getvalue())
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["heartbeat"], "ok")
        self.assertTrue(all(v["result"] == "request_failed" for v in evidence["targets"].values()))

    def test_monotonic_schedule_counts_skipped_slots_and_resumes(self):
        with patch.object(sys, "argv", ["monitor", "--heartbeat-url-file", "heartbeat"]), patch.object(
            self.monitor, "heartbeat_url", return_value="https://heartbeat.example.test/fixture"
        ), patch.object(self.monitor.time, "monotonic", side_effect=[100, 100, 225, 225, 280]), patch.object(
            self.monitor.time, "sleep"
        ) as sleep, patch.object(
            self.monitor, "run_round", side_effect=[True, InterruptedError("fixture complete")]
        ) as rounds, self.assertRaises(InterruptedError):
            self.monitor.main()
        self.assertEqual([call.args[1:] for call in rounds.call_args_list], [(2, 5), (0, 0)])
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0, 55])

    def test_heartbeat_file_must_be_private_regular_and_not_a_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            private = root / "credential"
            private.write_text("https://heartbeat.example.test/private-id", encoding="ascii")
            private.chmod(0o600)
            self.assertEqual(self.monitor.heartbeat_url(private), "https://heartbeat.example.test/private-id")
            symlink = root / "symlink"
            symlink.symlink_to(private)
            with self.assertRaises(OSError):
                self.monitor.heartbeat_url(symlink)
            fifo = root / "fifo"
            os.mkfifo(fifo, 0o600)
            with self.assertRaises(ValueError):
                self.monitor.heartbeat_url(fifo)
            private.chmod(0o640)
            with self.assertRaises(ValueError):
                self.monitor.heartbeat_url(private)


class PublicFunctionalProbeTests(unittest.TestCase):
    def setUp(self):
        self.workflow = FUNCTIONAL_PROBE_PATH.read_text(encoding="utf-8")

    def test_workflow_is_manual_only_and_has_no_authenticated_side_effects(self):
        self.assertIn("on:\n  workflow_dispatch:\n", self.workflow)
        self.assertIn("permissions: {}", self.workflow)
        self.assertNotIn("schedule:", self.workflow)
        self.assertNotIn("secrets.", self.workflow)
        self.assertNotIn("uses:", self.workflow)
        self.assertNotIn("--location", self.workflow)
        self.assertIn("--max-time 10 --max-filesize 16384", self.workflow)
        rows = re.findall(
            r"- service: (\S+)\n +origin: (\S+)\n +secondary: (\S+)", self.workflow
        )
        self.assertEqual(rows, [
            ("portal-web", "https://len.pe.kr", "portal-login"),
            ("crawler-worker", "https://news.len.pe.kr", "ready"),
            ("youtube-memo", "https://memo.len.pe.kr", "ready"),
            ("book-memo", "https://books.len.pe.kr", "ready"),
            ("trade-results", "https://trades.len.pe.kr", "trades-login"),
        ])
        self.assertIn("PROBE_SECONDARY: ${{ matrix.secondary }}", self.workflow)

    def run_probe(self, *, service, secondary, health_code="200", health_body=None,
                  ready_code="404", ready_body="", home_code="303",
                  redirect="https://example.test/auth/login", login_body=None):
        login_path = "/admin/status" if secondary == "portal-login" else "/auth/login"
        if login_body is None:
            login_body = f'<form method="post" action="{login_path}"><input type="password"></form>'
        if health_body is None:
            health_body = json.dumps({"service": service, "status": "ok"})
        stub = textwrap.dedent('''
            curl() {
              [[ "$1" == --disable ]] || return 99
              while [[ "$1" != --output ]]; do shift; done
              local file="$2"
              case "${!#}" in
                https://example.test/health)
                  [[ "$HEALTH_CODE" != timeout ]] || return 28
                  printf '%s' "$HEALTH_BODY" > "$file"
                  printf '%s' "$HEALTH_CODE"
                  ;;
                https://example.test/ready)
                  printf '%s' "$READY_BODY" > "$file"
                  printf '%s' "$READY_CODE"
                  ;;
                https://example.test/)
                  printf '' > "$file"
                  printf '%s %s' "$HOME_CODE" "$REDIRECT"
                  ;;
                "https://example.test$LOGIN_PATH")
                  printf '%s' "$LOGIN_BODY" > "$file"
                  printf '200'
                  ;;
                *) return 99 ;;
              esac
            }
        ''')
        script = textwrap.dedent(self.workflow.split("        run: |\n", 1)[1])
        return subprocess.run(
            ["bash", "-c", stub + script],
            env={**os.environ, "PROBE_ORIGIN": "https://example.test", "PROBE_SERVICE": service,
                 "PROBE_SECONDARY": secondary,
                 "HEALTH_CODE": health_code, "HEALTH_BODY": health_body,
                 "READY_CODE": ready_code, "READY_BODY": ready_body,
                 "HOME_CODE": home_code, "REDIRECT": redirect,
                 "LOGIN_PATH": login_path, "LOGIN_BODY": login_body},
            text=True, capture_output=True, timeout=10,
        )

    def test_probe_requires_exact_http_status_service_and_readiness(self):
        service = "crawler-worker"
        health = '{"service":"crawler-worker","status":"ok"}'
        ready = '{"service":"crawler-worker","status":"ready","extra":"private-data"}'
        result = self.run_probe(service=service, secondary="ready", ready_code="200", ready_body=ready)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [f"{service} health passed", f"{service} ready passed"])

        cases = (
            ("timeout", health, "200", ready, "health transport_failed"),
            ("301", health, "200", ready, "health unexpected_http_status"),
            ("200", health.replace(service, "book-memo"), "200", ready, "health unexpected_response"),
            ("200", health, "503", ready, "ready unexpected_http_status"),
            ("200", health, "200", ready.replace('"ready"', '"not_ready"'), "ready unexpected_response"),
            ("200", health, "200", "private-data invalid JSON", "ready unexpected_response"),
            ("200", health, "200", "{} " + ready, "ready unexpected_response"),
        )
        for health_code, health_body, ready_code, ready_body, failure in cases:
            with self.subTest(failure=failure):
                result = self.run_probe(service=service, secondary="ready", health_code=health_code,
                                        health_body=health_body, ready_code=ready_code, ready_body=ready_body)
                self.assertEqual(result.returncode, 1)
                self.assertIn(failure, result.stderr)
                if failure.startswith("health"):
                    self.assertIn(f"{service} ready passed", result.stdout)
                self.assertNotIn("private-data", result.stdout + result.stderr)

    def test_portal_and_trades_check_login_instead_of_internal_readiness(self):
        for service, secondary, expected in (
            ("portal-web", "portal-login", ["portal-web health passed", "portal-web admin/status passed"]),
            ("trade-results", "trades-login", ["trade-results health passed", "trade-results home passed",
                                               "trade-results auth/login passed"]),
        ):
            with self.subTest(service=service):
                result = self.run_probe(service=service, secondary=secondary)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), expected)

    def test_login_checks_reject_wrong_form_and_wrong_trade_home_redirect(self):
        for service, secondary, fixture, failure in (
            ("portal-web", "portal-login", {"login_body": '<form action="/admin/status">private-data</form>'},
             "admin/status unexpected_response"),
            ("trade-results", "trades-login", {"login_body": '<input type="password">private-data'},
             "auth/login unexpected_response"),
            ("trade-results", "trades-login", {"login_body": 'action="/auth/login" type="password"'},
             "auth/login unexpected_response"),
            ("trade-results", "trades-login", {"home_code": "200"}, "home unexpected_http_status"),
            ("trade-results", "trades-login", {"redirect": "https://elsewhere.test/auth/login"},
             "home unexpected_response"),
        ):
            with self.subTest(service=service, failure=failure):
                result = self.run_probe(service=service, secondary=secondary, **fixture)
                self.assertEqual(result.returncode, 1)
                self.assertIn(failure, result.stderr)
                self.assertNotIn("private-data", result.stdout + result.stderr)
                self.assertNotIn("elsewhere.test", result.stdout + result.stderr)


class PublicUptimeMonitorTests(unittest.TestCase):
    def test_workflow_checks_the_public_health_endpoint_on_a_schedule(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("schedule:", workflow)
        self.assertIn("2-59/5 * * * *", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("https://len.pe.kr/health", workflow)
        self.assertIn("--max-time", workflow)

    def test_workflow_aggregates_all_fixed_public_service_health_checks(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        for identifier, url in SCHEDULED_HEALTH_TARGETS.items():
            self.assertIn(f'check_health "{identifier}" "{url}"', workflow)
        self.assertIn('failed_services+=("$service")', workflow)
        self.assertIn('(IFS=,; printf \'failed_services=%s\\n\' "${failed_services[*]}")', workflow)
        self.assertIn('if ((${#failed_services[@]} > 0)); then', workflow)
        self.assertIn('const failedServices = "${{ steps.health.outputs.failed_services }}";', workflow)
        self.assertIn("const affectedServiceSet = new Set([", workflow)
        self.assertIn("...failedServices.split(\",\"),", workflow)
        self.assertIn('`외부 건강 점검에서 실패한 서비스: ${affectedServices}.`,', workflow)
        self.assertIn("const affectedServicesEvidence = `${affectedServicesMarker}${affectedServices} -->`;", workflow)
        self.assertIn("(incident.body || \"\").replace(/<!-- uptime-affected-services: [a-z_,]+ -->/", workflow)
        self.assertIn("`${incident.body || \"\"}\\n${affectedServicesEvidence}`", workflow)
        self.assertIn("if (currentBody !== incidentBody)", workflow)

    def test_workflow_sends_human_readable_affected_service_names_to_telegram(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("FAILED_SERVICES: ${{ steps.incident.outputs.affected_services }}", workflow)
        self.assertIn('portal) printf "%s" "Portal (len.pe.kr)" ;;', workflow)
        self.assertIn('news) printf "%s" "News Hub (news.len.pe.kr)" ;;', workflow)
        self.assertIn('youtube_memo) printf "%s" "YouTube Memo (memo.len.pe.kr)" ;;', workflow)
        self.assertIn('book_memo) printf "%s" "Book Memo (books.len.pe.kr)" ;;', workflow)
        self.assertIn('trades) printf "%s" "자동매매 결과지 (trades.len.pe.kr)" ;;', workflow)
        self.assertIn("[외부 장애]", workflow)
        self.assertIn("[외부 복구]", workflow)
        self.assertIn("[전체 공개 접속 장애]", workflow)
        self.assertIn("[전체 공개 접속 복구]", workflow)
        self.assertIn("대상: ${affected_services}", workflow)

    def test_workflow_recovers_only_after_all_public_service_health_checks_succeed(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        health_step = workflow[workflow.index("- id: health"):workflow.index("- id: incident")]
        self.assertIn('if ((${#failed_services[@]} > 0)); then', health_step)
        self.assertIn("exit 1", health_step)
        self.assertNotIn("exit 1\n          done", health_step)

    def test_workflow_notifies_only_when_an_incident_opens_or_recovers(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn('const incidentTitle = "[SRE] len.pe.kr 공개 상태 장애";', workflow)
        self.assertIn('const downSentMarker = "<!-- uptime-down-telegram:sent -->";', workflow)
        self.assertIn('issue.user?.login === "github-actions[bot]"', workflow)
        self.assertIn("state: \"open\"", workflow)
        self.assertIn("notification', 'down'", workflow)
        self.assertIn("notification', 'recovered'", workflow)
        self.assertIn("github.rest.issues.create", workflow)
        self.assertIn("github.rest.issues.update", workflow)
        self.assertIn("Confirm Telegram delivery before committing transition", workflow)
        self.assertIn('const affectedMatch = (incident.body || "").match(/<!-- uptime-affected-services: ([a-z_,]+) -->/);', workflow)
        self.assertIn("core.setOutput('affected_services', affectedMatch ? affectedMatch[1] : 'unknown');", workflow)
        self.assertIn("core.setOutput('notification', 'recovered');", workflow)

    def test_health_marks_all_unreachable_only_when_every_target_fails_in_one_round(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        step = workflow.split("- id: health", 1)[1].split("- id: incident", 1)[0]
        script = textwrap.dedent(step.split("        run: |\n", 1)[1])
        curl = textwrap.dedent('''\
            curl() {
              [[ "${!#}" != "$FAILED_URL" ]] || { printf 302; return; }
              if [[ "$DEFAULT_CODE" == 530 ]]; then printf 530; return; fi
              case "${!#}" in
                */health|*/ready)
                  state=ok
                  [[ "${!#}" != */ready ]] || state=ready
                  [[ "$DEFAULT_CODE" != bad ]] || state=wrong
                  printf '{"service":"%s","status":"%s"}' "$PROBE_SERVICE" "$state" > "$body" ;;
                */) printf '303 %s/auth/login' "$PROBE_ORIGIN"; return ;;
                *) printf '<form action="/%s"><input type="password">' "${!#}" | sed "s|/$PROBE_ORIGIN/|/|" > "$body" ;;
              esac
              printf '200'
            }
        ''')
        for failed_url, code, expected in (
            ("", "200", {}),
            (SCHEDULED_HEALTH_TARGETS["trades"], "200", {"failed_services": "trades"}),
            ("https://books.len.pe.kr/ready", "200", {"failed_services": "book_memo"}),
            ("https://len.pe.kr/admin/status", "200", {"failed_services": "portal"}),
            ("", "bad", {"failed_services": ",".join(SCHEDULED_HEALTH_TARGETS)}),
            ("", "530", {
                "all_unreachable": "true",
                "failed_services": ",".join(SCHEDULED_HEALTH_TARGETS),
            }),
        ):
            with self.subTest(failed_url=failed_url, code=code), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "github-output"
                output.touch()
                result = subprocess.run(
                    ["bash", "-c", curl + script],
                    env={**os.environ, "GITHUB_OUTPUT": str(output), "FAILED_URL": failed_url, "DEFAULT_CODE": code},
                    text=True, capture_output=True, timeout=10,
                )
                self.assertEqual(result.returncode, int(bool(expected)), result.stderr)
                self.assertEqual(dict(row.split("=", 1) for row in output.read_text().splitlines()), expected)

    def test_incident_escalates_once_and_confirms_recovery_only_when_all_checks_pass(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        incident = textwrap.dedent(workflow.split("          script: |\n")[1].split("      - id: telegram")[0])
        confirm = textwrap.dedent(workflow.split("          script: |\n")[2])
        harness = """
            const assert = require('node:assert/strict');
            const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
            const AsyncFunction = Object.getPrototypeOf(async function() {}).constructor;
            const context = {repo: {owner: 'owner', repo: 'repo'}};
            let issue;
            let outputs = {};
            const store = async ({title, body, state = 'open'}) => {
              issue = {...issue, ...(title ? {title} : {}), body, state, number: 1,
                       user: {login: 'github-actions[bot]'}};
              return {data: issue};
            };
            const github = {
              paginate: async () => issue?.state === 'open' ? [issue] : [],
              rest: {issues: {listForRepo() {}, update: store, create: store, get: async () => ({data: issue})}},
            };
            const run = (script, variables) => {
              const render = script.replace(/\\$\\{\\{ steps\\.([a-z_.]+) \\}\\}/g, (_, key) => variables[key] || '');
              return new AsyncFunction('github', 'context', 'core', render)(
                github, context, {setOutput: (key, value) => { outputs[key] = value; }},
              );
            };
            const round = async (failed, all = false) => {
              outputs = {};
              await run(input.incident, {'health.outcome': failed ? 'failure' : 'success',
                'health.outputs.failed_services': failed, 'health.outputs.all_unreachable': all ? 'true' : ''});
              return outputs.notification;
            };
            const deliver = (state) => run(input.confirm, {'incident.outputs.notification': outputs.notification,
              'incident.outputs.issue_number': outputs.issue_number, 'telegram.outputs.delivery': state});
            (async () => {
              assert.equal(await round('news'), 'down');
              await deliver('accepted');
              assert.equal(await round('portal,youtube_memo,book_memo,trades'), undefined); // accumulated 5 != all down
              const all = 'portal,news,youtube_memo,book_memo,trades';
              assert.equal(await round(all, true), 'all_down');
              await deliver('failed');
              assert.equal(await round(all, true), 'all_down');
              await deliver('accepted');
              assert.equal(await round(all, true), undefined);
              assert.equal(await round('news'), undefined);
              assert.equal(await round(''), 'recovered');
              assert.equal(outputs.affected_services, 'all_public_services');
              await deliver('accepted');
              assert.equal(issue.state, 'closed');
              assert.equal(await round(''), undefined);
            })().catch((error) => { console.error(error); process.exitCode = 1; });
        """
        result = subprocess.run(
            ["node", "-e", harness], input=json.dumps({"incident": incident, "confirm": confirm}),
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_workflow_keeps_telegram_values_in_github_secrets(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("secrets.UPTIME_TELEGRAM_BOT_TOKEN", workflow)
        self.assertIn("secrets.UPTIME_TELEGRAM_CHAT_ID", workflow)
        self.assertNotIn("914421", workflow)
        self.assertNotIn("telegram_bot_token=", workflow)
        self.assertIn("permissions:\n  issues: write", workflow)

    def test_workflow_bounds_runtime_and_pins_its_new_action_dependency(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("timeout-minutes: 5", workflow)
        self.assertIn(
            "actions/github-script@3a2844b7e9c422d3c10d287c895573f7108da1b3",
            workflow,
        )

    def test_workflow_classifies_telegram_delivery_failures_without_logging_responses(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("--write-out '%{http_code}'", workflow)
        self.assertIn('case "$telegram_status" in', workflow)
        self.assertIn("Telegram rejected chat configuration.", workflow)
        self.assertIn("Telegram rejected bot credentials.", workflow)
        self.assertIn("Telegram blocked bot delivery.", workflow)
        self.assertIn('--output "$telegram_response"', workflow)
        self.assertNotIn("response_body", workflow)
        self.assertNotIn("description", workflow)

    def test_workflow_verifies_telegram_success_and_records_safe_delivery_evidence(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("telegram_response", workflow)
        self.assertIn("jq -e '.ok == true and (.result.message_id | numbers)'", workflow)
        self.assertIn("accepted=true", workflow)
        self.assertIn('const delivery = "${{ steps.telegram.outputs.delivery }}";', workflow)
        self.assertIn('if (delivery !== "accepted") {', workflow)
        self.assertIn("복구 Telegram API 요청 수락 확인됨", workflow)
        self.assertIn("<!-- uptime-recovered-telegram:accepted -->", workflow)
        self.assertIn("state: \"closed\"", workflow)
        self.assertNotIn("TELEGRAM_CHAT_ID: ${{ steps.telegram.outputs", workflow)

    def test_health_and_incident_lifecycle_do_not_exit_early_when_telegram_secrets_are_missing(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertNotIn("name: Check notification secrets", workflow)
        health_start = workflow.index("- id: health")
        telegram_start = workflow.index("- id: telegram")
        self.assertLess(health_start, telegram_start)
        telegram_step = workflow[telegram_start:]
        self.assertIn('if [[ -z "$TELEGRAM_BOT_TOKEN" || -z "$TELEGRAM_CHAT_ID" ]]; then', telegram_step)
        self.assertIn("Telegram notification secrets are not configured; skipping delivery.", telegram_step)

    def test_recovery_closes_an_unnotified_incident_with_safe_evidence(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        branch_start = workflow.index(
            'if (state === "success" && incident && !(incident.body || "").includes(downSentMarker)) {'
        )
        branch_end = workflow.index("- id: telegram", branch_start)
        unnotified_recovery_branch = workflow[branch_start:branch_end]
        self.assertIn("github.rest.issues.update", unnotified_recovery_branch)
        self.assertIn("알림 미전송", unnotified_recovery_branch)
        self.assertIn('state: "closed"', unnotified_recovery_branch)

    def test_source_workflow_records_secret_or_delivery_failure_on_the_public_incident(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn('const deliveryFailureMarker = "<!-- uptime-telegram-delivery:failed -->";', workflow)
        self.assertIn("delivery=unavailable", workflow)
        self.assertIn("delivery=failed", workflow)
        self.assertIn("if: always() && steps.incident.outputs.notification != ''", workflow)
        self.assertIn('if (delivery === "failed" || delivery === "unavailable") {', workflow)
        self.assertIn("알림 미전송: 상태 전환 Telegram 전송 증적이 없음", workflow)
        self.assertIn("steps.telegram.outputs.delivery", workflow)

    def test_monitor_path_workflow_observes_only_completed_uptime_runs_with_minimum_permissions(self):
        workflow = MONITOR_PATH_WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("workflow_run:", workflow)
        self.assertIn('workflows: ["Public Portal Uptime Monitor"]', workflow)
        self.assertIn("types: [completed]", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("issues: write", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertNotIn("actions/checkout", workflow)
        self.assertNotIn("download-artifact", workflow)
        self.assertNotIn("github.event.workflow_run.head", workflow)

    def test_monitor_path_workflow_classifies_only_fixed_monitor_job_and_telegram_step(self):
        workflow = MONITOR_PATH_WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("github.rest.actions.listJobsForWorkflowRun", workflow)
        self.assertIn('if (runConclusion !== "failure") {', workflow)
        self.assertIn('job.name === "monitor"', workflow)
        self.assertIn('step.name === "Send Telegram status transition"', workflow)
        self.assertIn("const sourceDeliveryFailed =", workflow)
        self.assertIn('telegramStep?.conclusion === "failure"', workflow)
        self.assertNotIn("workflow_run.display_title", workflow)
        self.assertNotIn("workflow_run.head_commit", workflow)
        self.assertNotIn("workflow_run.path", workflow)

    def test_monitor_path_workflow_records_delivery_and_execution_failure_separately(self):
        workflow = MONITOR_PATH_WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn('const incidentTitle = "[SRE] 공개 감시 경로 장애";', workflow)
        self.assertIn('<!-- uptime-monitor-path:execution-failure:sent -->', workflow)
        self.assertIn('<!-- uptime-monitor-path:telegram-delivery-failure:sent -->', workflow)
        self.assertIn('<!-- uptime-monitor-path:recovered:accepted -->', workflow)
        self.assertIn("[감시 실행 실패]", workflow)
        self.assertIn("[감시 알림 전송 실패]", workflow)
        self.assertIn("[감시 경로 복구]", workflow)
        self.assertIn("state: \"closed\"", workflow)

    def test_monitor_path_workflow_closes_unnotified_path_issue_without_false_recovery(self):
        workflow = MONITOR_PATH_WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn('const sourceIncidentTitle = "[SRE] len.pe.kr 공개 상태 장애";', workflow)
        self.assertIn('const sourceDeliveryFailureMarker = "<!-- uptime-telegram-delivery:failed -->";', workflow)
        self.assertIn('const sourceObserverUnavailableMarker = "<!-- uptime-telegram-delivery:observer-unavailable -->";', workflow)
        self.assertIn('const notificationUnavailableMarker = "<!-- uptime-monitor-path:notification-unavailable -->";', workflow)
        self.assertIn("if: always() && steps.incident.outputs.notification != ''", workflow)
        self.assertIn("알림 미전송: 감시 경로 Telegram 전송 증적이 없어 복구 알림을 생략함", workflow)
        self.assertIn('if (!accepted) {', workflow)
        self.assertIn("source_issue_number", workflow)

    def test_monitor_path_workflow_uses_existing_secrets_without_recording_delivery_response(self):
        workflow = MONITOR_PATH_WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn("secrets.UPTIME_TELEGRAM_BOT_TOKEN", workflow)
        self.assertIn("secrets.UPTIME_TELEGRAM_CHAT_ID", workflow)
        self.assertIn("jq -e '.ok == true and (.result.message_id | numbers)'", workflow)
        self.assertIn('--output "$telegram_response"', workflow)
        self.assertNotIn("response_body", workflow)
        self.assertNotIn("telegram_response_contents", workflow)
        self.assertNotIn("UPTIME_TELEGRAM_BOT_TOKEN=", workflow)

    def test_ci_runs_the_uptime_monitor_contract(self):
        ci_workflow = CI_WORKFLOW_PATH.read_text(encoding="utf-8")
        matrix = json.loads(CI_TEST_MATRIX_PATH.read_text(encoding="utf-8"))
        commands = "\n".join(entry["test_command"] for entry in matrix)

        self.assertIn("tests/run_service_tests.py --github-matrix", ci_workflow)
        self.assertIn("tests.test_public_uptime_monitor", commands)


class PublicWatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / "sre-telegram-relay" / "app" / "public_watch.py"
        spec = importlib.util.spec_from_file_location("public_watch", path)
        cls.watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.watch)

    def setUp(self):
        self.data = {}
        self.messages = []

    def get_config_map(self, namespace, name):
        return {"data": self.data}

    def patch_config_map(self, namespace, name, data):
        self.assertEqual(list(data), [self.watch.KEY])
        self.data.update(data)

    def tick(self, age, bad=False, deliver=True):
        def check(host, service):
            return not bad or service != "book-memo"

        def send(message):
            self.messages.append(message)
            return deliver

        with patch.object(self.watch, "schedule_age", return_value=age), patch.object(
                self.watch, "probe", side_effect=check) as probe:
            self.watch.check_once(self, "monitoring", "state", send, None)
            return probe.call_count

    def test_always_on_and_recovery_require_two_matching_probes(self):
        self.assertEqual(self.tick(1200), 5)
        self.assertEqual(self.tick(1201, True), 5)
        self.assertFalse(self.messages)
        self.tick(1500, True)
        self.tick(1800, True)
        self.assertEqual(len(self.messages), 1)
        self.assertIn("book-memo", self.messages[0])
        self.assertEqual(self.tick(10), 5)
        self.assertEqual(self.tick(20), 5)
        self.assertEqual(self.tick(30), 5)
        self.assertEqual(len(self.messages), 2)

    def test_missing_api_and_long_gap_dedup_and_retry(self):
        self.tick(None)
        self.tick(None)
        self.assertFalse(self.messages)
        with self.assertRaises(RuntimeError):
            self.tick(None, deliver=False)
        self.tick(None)
        self.tick(43200)
        self.assertEqual(len(self.messages), 2)
        self.tick(0)
        self.assertEqual(len(self.messages), 3)
        self.tick(43200)
        self.assertEqual(len(self.messages), 4)

    def test_scheduled_success_only_and_no_body_disclosure(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
        good = dict(event="schedule", head_branch="main", status="completed", conclusion="success",
                    created_at="2026-12-25T11:45:00Z")
        for change, seconds in (({}, 900), ({"event": "workflow_dispatch"}, None),
                                ({"conclusion": "failure"}, None), ({"created_at": "bad"}, None),
                                ({"created_at": "2026-12-26T11:45:00Z"}, None)):
            body = json.dumps({"workflow_runs": [dict(good, **change)]})
            with patch.object(self.watch, "fetch", return_value=(200, body, None)):
                self.assertEqual(self.watch.schedule_age(now), seconds)
        with patch.object(self.watch, "fetch", return_value=(200, "private response", None)):
            self.assertFalse(self.watch.probe("len.pe.kr", "portal-web"))

    def test_trades_rejects_foreign_redirect(self):
        replies = [(200, '{"service":"trade-results","status":"ok"}', None),
                   (303, "", "https://example.org/auth/login")]
        with patch.object(self.watch, "fetch", side_effect=replies) as fetch:
            self.assertFalse(self.watch.probe("trades.len.pe.kr", "trade-results"))
            self.assertEqual(fetch.call_count, 2)

    def test_github_recovery_does_not_interrupt_local_retry(self):
        self.tick(1800, True)
        self.assertEqual(self.tick(0, True), 5)
        self.assertEqual(len(self.messages), 1)

    def test_stuck_origin_does_not_block_next_host_or_spawn_unbounded_workers(self):
        import threading
        release = threading.Event()
        origin = "api.github.com"
        def delayed(host, path, limit):
            if host == origin:
                release.wait(3)
            return 200, "ok", None
        try:
            with patch.object(self.watch, "_DEADLINE", .2), patch.object(
                    self.watch, "_fetch", side_effect=delayed) as requests:
                with self.assertRaises(TimeoutError):
                    self.watch.fetch(origin, "/")
                with self.assertRaises(self.watch.OriginBusy):
                    self.watch.fetch(origin, "/")
                self.assertEqual(self.watch.fetch("len.pe.kr", "/health")[0], 200)
                self.assertEqual(requests.call_count, 2)
        finally:
            release.set()
            slot = self.watch._SLOTS[origin]
            self.assertTrue(slot.acquire(timeout=2))
            slot.release()

    def test_stalled_origin_is_not_reported_as_second_endpoint_failure(self):
        self.tick(1800, True)
        with patch.object(self.watch, "schedule_age", return_value=0), patch.object(
                self.watch, "probe", return_value=None):
            self.watch.check_once(self, "monitoring", "state", lambda m: self.messages.append(m) or True, None)
        self.assertIn("점검 불가", self.messages[0])
        self.assertNotIn("두 차례", self.messages[0])
