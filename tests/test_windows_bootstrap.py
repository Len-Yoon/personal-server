from contextlib import redirect_stderr, redirect_stdout
from tests.private_fixture import write_fixture
import hashlib
import io
import json
import os
import runpy
import shutil
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from pathlib import Path
from tests.n100_fixture import bootstrap_fixture
from unittest.mock import patch
from tests.test_homeops_auth_bootstrap import secret_reader_fixture


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "windows-bootstrap.ps1"
SCRIPT = SCRIPT_PATH.read_text(encoding="utf-8-sig")
WSL_SCRIPT = (ROOT / "scripts" / "windows-bootstrap.sh").read_text(encoding="utf-8-sig")


class WindowsBootstrapTests(unittest.TestCase):
    def test_windows_update_age_local_only_and_persistent(self):
        helper = ROOT / "infra/k8s/tools/windows-update-age.ps1"
        self.assertTrue(helper.read_bytes().startswith(b"\xef\xbb\xbf"))
        daemon = SCRIPT[SCRIPT.index("function Start-Daemon"):SCRIPT.index("if ($InstallTask)")]
        self.assertIn(r"infra\k8s\tools\windows-update-age.ps1", daemon)
        self.assertIn("Invoke-WindowsUpdateAgeCheck -StatePath", daemon)
        fixture = r"""
$ErrorActionPreference = 'Stop'
. ./infra/k8s/tools/windows-update-age.ps1
function Write-Info {}
function Get-BoundedWindowsUpdateAge { Get-WindowsUpdateAge -Now $Now }
function Get-WinEvent($FilterHashtable, $MaxEvents, $ErrorAction) {
    if ($FilterHashtable.Id -ne 19 -or $FilterHashtable.LogName -ne 'System' -or
        $FilterHashtable.ProviderName -ne 'Microsoft-Windows-WindowsUpdateClient') { throw 'bad filter' }
    $script:queries++
    if ($script:unavailable) { throw 'unavailable' }
    return $script:records
}
function New-Record($title, $days) {
    [pscustomobject]@{ TimeCreated = $start.AddDays(-$days); Properties = @([pscustomobject]@{ Value = $title }) }
}
$start = [datetime]::UtcNow
$path = Join-Path $env:AGE_TEST_DIR 'age.json'
$queries = 0
$records = @(
    New-Record '2026-12 .NET Framework 보안 업데이트 (KB1234567)' 1
    New-Record '2026-12 Cumulative Update Preview for Windows 11 (KB1234567)' 1
    New-Record 'Security Intelligence Update for Microsoft Defender Antivirus (KB1234567)' 1
    New-Record 'Update for Windows 11 (KB1234567)' 1
)
if ((Get-WindowsUpdateAge).Status -ne 'unknown') { throw 'non-OS update' }
$records += New-Record '2026-12 보안 업데이트 (KB1111111) (26300.12345)' 44
$messages = @()
$success = $true
function Test-Day($day, $expected) {
    Invoke-WindowsUpdateAgeCheck -StatePath $path -Now $start.AddDays($day) -Notify {
        param($message)
        $script:messages += $message
        return $script:success
    }
    if ($messages.Count -ne $expected) { throw "unexpected notification count on $day" }
}
Test-Day 0 0
Test-Day 0.99 0
if ($queries -ne 2) { throw 'schedule' }
$success = $false
Test-Day 1 1
if ($messages[0] -notmatch 'KB1111111.*45일') { throw 'stale threshold' }
$success = $true
Test-Day 2 2
Test-Day 3 2
$unavailable = $true
Test-Day 4 2
Test-Day 5 3
Test-Day 6 3
$unavailable = $false
$records = @(New-Record '2026-12 Cumulative Update for Windows 11 Version 24H2 for x64-based Systems (KB2222222)' 1)
Test-Day 7 3
Test-Day 44 4
if ($messages[3] -notmatch 'KB2222222') { throw 'reset' }
$records = @(New-Record '2026-12 x64 기반 시스템용 Windows 11용 누적 업데이트(KB3333333)' 2)
if ((Get-WindowsUpdateAge).Days -ne 2) { throw 'Korean cumulative update' }
$records = @(New-Record '2026-12 Security Update (KB1111111) (26300.12345)' -1)
if ((Get-WindowsUpdateAge).Status -ne 'unknown') { throw 'future timestamp' }
"""
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "age-test.ps1"
            script.write_text(fixture, encoding="utf-8-sig")
            result = subprocess.run(
                ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)], cwd=ROOT,
                env={**os.environ, "AGE_TEST_DIR": folder}, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_windows_update_age_timeout_in_child_process(self):
        helper = ROOT / "infra/k8s/tools/windows-update-age.ps1"
        mock = r"""
function Get-WinEvent {
    if ($env:AGE_TEST_HANG) { Start-Sleep -Seconds 30 }
    [pscustomobject]@{
        TimeCreated = [datetime]::UtcNow.AddHours(-1140)
        Properties = @([pscustomobject]@{ Value = '2026-12 Security Update (KB1111111) (26300.12345)' })
    }
}
"""
        fixture = r"""
$ErrorActionPreference = 'Stop'
. './age reader.ps1'
$age = Get-BoundedWindowsUpdateAge
if ($age.Status -ne 'stale' -or $age.Days -ne 47 -or $age.KB -ne 'KB1111111') { throw 'child output' }
$env:AGE_TEST_HANG = 'yes'
$timer = [Diagnostics.Stopwatch]::StartNew()
$age = Get-BoundedWindowsUpdateAge -TimeoutMs 1500
if ($age.Status -ne 'unknown' -or $timer.Elapsed.TotalSeconds -gt 6) { throw 'query timeout' }
"""
        with tempfile.TemporaryDirectory() as folder:
            source = helper.read_text(encoding="utf-8-sig")
            marker = "function Get-WindowsUpdateAge("
            self.assertIn(marker, source)
            (Path(folder) / "age reader.ps1").write_text(source.replace(marker, mock + marker), encoding="utf-8-sig")
            result = subprocess.run(
                ["pwsh", "-NoProfile", "-NonInteractive", "-Command", fixture], cwd=folder,
                capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_car_egress_hold_requires_private_marker_and_trusted_parent(self):
        read_hold = runpy.run_path(str(ROOT / "scripts/runtime-service-state-reader.py"))["read_car_egress_hold"]
        parent = "/var/lib/personal-server"
        marker = parent + "/car-care-egress-hold"
        directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        held = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0, st_nlink=1, st_size=0)
        cases = [
            ({}, 0, "clear"),
            ({parent: FileNotFoundError()}, 0, "clear"),
            ({marker: held}, 0, "held"),
            ({marker: SimpleNamespace(**(vars(held) | {"st_mode": stat.S_IFLNK | 0o600}))}, 1, ""),
            ({marker: SimpleNamespace(**(vars(held) | {"st_mode": stat.S_IFREG | 0o644}))}, 1, ""),
            ({marker: SimpleNamespace(**(vars(held) | {"st_nlink": 2}))}, 1, ""),
            ({marker: SimpleNamespace(**(vars(held) | {"st_uid": 1000}))}, 1, ""),
            ({marker: SimpleNamespace(**(vars(held) | {"st_size": 1}))}, 1, ""),
            ({parent: SimpleNamespace(st_mode=stat.S_IFDIR | 0o775, st_uid=0)}, 1, ""),
            ({parent: SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=0)}, 1, ""),
            ({parent: PermissionError()}, 1, ""),
        ]
        for overrides, expected_code, expected_output in cases:
            with self.subTest(overrides=overrides):
                facts = {"/var/lib": directory, parent: directory} | overrides

                def lstat(path):
                    result = facts.get(path, FileNotFoundError())
                    if isinstance(result, Exception):
                        raise result
                    return result

                system = SimpleNamespace(lstat=lstat, path=os.path, access=lambda *_: True,
                                         R_OK=os.R_OK, X_OK=os.X_OK)
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.dict(read_hold.__globals__, {"os": system}), redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(read_hold(marker), expected_code)
                self.assertEqual(stdout.getvalue().strip(), expected_output)
                self.assertEqual(bool(stderr.getvalue()), bool(expected_code))

    def test_legacy_car_boot_appends_egress_hold_override_after_other_compose_files(self):
        start = WSL_SCRIPT.index("start_runtime_services() {")
        function = WSL_SCRIPT[start:WSL_SCRIPT.index("\n}\n", start) + 3]
        overrides = ROOT / "infra/k8s/host/docker-compose.car-egress-hold.yml"
        stubs = """
load_portal_runtime_mode() { PORTAL_RUNTIME_MODE=$FIXTURE_MODE; }
require_portal_state_ready() { :; }
validate_docker_bridge_gateway() { :; }
all_crawler_services_compose() { return 0; }
resolve_crawler_worker_caddy_upstream() { :; }
resolve_book_memo_caddy_upstream() { :; }
resolve_youtube_memo_caddy_upstream() { :; }
docker() { printf '%s\n' "$*"; }
python3() { while [[ "$1" != -- ]]; do shift; done; shift; "$@"; }
PORTAL_BRIDGE_COMPOSE_FILE=bridge.yml
SCRIPT_DIR=.
"""
        for mode in ("compose", "cutover", "k3s"):
            for held in (True, False):
                with self.subTest(mode=mode, held=held):
                    result = subprocess.run(
                        ["bash", "-c", "set -eu\n" + stubs + function + "\nstart_runtime_services"],
                        env={**os.environ, "FIXTURE_MODE": mode,
                             "CAR_CARE_EGRESS_HOLD_OVERRIDE": str(overrides) if held else ""},
                        capture_output=True, text=True, timeout=5, check=True,
                    )
                    car_line, = (line for line in result.stdout.splitlines() if "car-care-worker" in line)
                    expected = "compose -f docker-compose.yml -f docker-compose.n100.yml"
                    if mode != "compose":
                        expected += " -f bridge.yml"
                    if held:
                        expected += f" -f {overrides}"
                    self.assertTrue(car_line.startswith(expected + " up "), car_line)

    def test_legacy_deploy_checks_owner_and_holds_bootstrap_lock_until_exit(self):
        import fcntl

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / 'data'
            state.mkdir()
            authority = root / 'N100HA-Cutover'
            authority.mkdir()
            lock = state / 'ha-legacy-bootstrap.lock'
            helper = ROOT / 'scripts' / 'runtime-service-state.sh'
            exclusive_probe = (
                'import fcntl,sys; '
                'lock=open(sys.argv[1],"ab"); '
                'fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)'
            )
            command = ['bash', '-ec', 'source "$1"; _lock_n100_legacy_deploy "$2" "$3"; '
                       'if python3 -c "$4" "$2/ha-legacy-bootstrap.lock" 2>/dev/null; then exit 2; fi',
                       'deploy-guard-test', str(helper), str(state), str(authority), exclusive_probe]
            self.assertEqual(subprocess.run(command, timeout=5).returncode, 0)
            with lock.open('ab') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(subprocess.run(command, timeout=5).returncode, 1)
            (authority / 'HA-CONTROLLER-OWNER.JSON').touch()
            self.assertEqual(subprocess.run(command, timeout=5).returncode, 1)
            (authority / 'HA-CONTROLLER-OWNER.JSON').unlink()
            authority.rmdir()
            self.assertEqual(subprocess.run(command, timeout=5).returncode, 0)
            (state / 'ha-controller-owner.json').symlink_to('missing-owner')
            self.assertEqual(subprocess.run(command, timeout=5).returncode, 1)

    def test_wsl_bootstrap_rejects_unexpected_root_before_creating_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = subprocess.run(
                ["bash", str(bootstrap_fixture(root, wsl=True)), str(root)],
                capture_output=True, text=True, timeout=5,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("legacy_bootstrap_root_rejected", result.stderr)
            self.assertFalse((root / "data").exists())

    def test_direct_bootstrap_refuses_owned_or_locked_runtime(self):
        import fcntl

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / 'data'
            data.mkdir()
            command = ['bash', str(bootstrap_fixture(root)), str(root)]
            marker = data / 'ha-controller-owner.json'
            marker.symlink_to(data / 'missing-owner')
            denied = subprocess.run(command, capture_output=True, text=True, timeout=5)
            self.assertEqual(denied.returncode, 1)
            self.assertIn('legacy_bootstrap_owned_by_ha', denied.stderr)
            marker.unlink()
            with (data / 'ha-legacy-bootstrap.lock').open('ab') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                denied = subprocess.run(command, capture_output=True, text=True, timeout=5)
                self.assertEqual(denied.returncode, 1)
                self.assertIn('legacy_bootstrap_admission_closed', denied.stderr)

    def test_direct_windows_bootstrap_holds_same_lock_as_recovery(self):
        admission = SCRIPT[SCRIPT.index('function Invoke-LegacyBootstrapAdmission'):
                           SCRIPT.index('function Invoke-RecoveryCycle')]
        self.assertLess(admission.index('Enter-RecoveryLock'), admission.index('& $Action'))
        self.assertGreater(admission.index('Exit-RecoveryLock'), admission.index('& $Action'))
        self.assertIn('Invoke-LegacyBootstrapAdmission { Install-ScheduledTask }', SCRIPT)
        supervisor = SCRIPT[SCRIPT.index("function Start-Supervisor") : SCRIPT.index("function Enter-DaemonLock")]
        self.assertIn("Invoke-LegacyBootstrapAdmission {", supervisor)
        self.assertLess(supervisor.index("Invoke-LegacyBootstrapAdmission"), supervisor.index("Start-InitialKeepAlive"))
        self.assertLess(supervisor.index("Start-InitialKeepAlive"), supervisor.index("Start-PersonalServerStack"))
        self.assertIn("Initial KeepAlive check failed; continuing startup.", supervisor)
        self.assertIn('if ($Start) {\n    Invoke-LegacyBootstrapAdmission {', SCRIPT)

    def test_install_task_registers_keepalive_at_boot_without_interactive_token(self):
        installer = SCRIPT[
            SCRIPT.index("function Install-KeepAliveTask")
            : SCRIPT.index("function Install-SupervisorTask")
        ]
        self.assertIn('$KeepAliveTaskName = "PersonalServer-WSL-KeepAlive"', SCRIPT)
        self.assertIn('$temporaryTaskXml = Join-Path $env:TEMP "$KeepAliveTaskName.xml"', installer)
        self.assertIn('$escapedRunAsUser = [System.Security.SecurityElement]::Escape($RunAsUser)', installer)
        self.assertIn('Set-Content -LiteralPath $temporaryTaskXml -Value $taskXml -Encoding unicode', installer)
        self.assertIn('schtasks.exe /Create /TN $KeepAliveTaskName /XML $temporaryTaskXml /RU $RunAsUser /RP * /F', installer)
        for token in (
            "<BootTrigger>",
            "<LogonType>Password</LogonType>",
            "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>",
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
            "<RestartOnFailure>",
            "<Interval>PT1M</Interval>",
            "<Count>3</Count>",
            "<Command>C:\\Windows\\System32\\wsl.exe</Command>",
            '<Arguments>-d Ubuntu-24.04 -u root --exec /bin/bash -lc "while true; do sleep 3600; done"</Arguments>',
            'Remove-Item -LiteralPath $temporaryTaskXml -Force -ErrorAction SilentlyContinue',
        ):
            self.assertIn(token, installer)
        self.assertNotIn("/SC ONSTART", installer)
        self.assertNotIn("/TR", installer)
        self.assertNotIn("InteractiveToken", installer)

    def test_keepalive_registration_failure_does_not_emit_native_output_or_account_identity(self):
        installer = SCRIPT[
            SCRIPT.index("function Install-KeepAliveTask")
            : SCRIPT.index("function Install-SupervisorTask")
        ]
        failure_path = installer[
            installer.index("if ($createExitCode -ne 0)")
            : installer.index("} finally", installer.index("if ($createExitCode -ne 0)"))
        ]

        self.assertIn(
            'throw "Failed to register scheduled task \'$KeepAliveTaskName\' (exit code $createExitCode)."',
            failure_path,
        )
        self.assertNotIn("$createOutput", failure_path)
        self.assertNotIn("$RunAsUser", failure_path)
        self.assertNotIn(".Trim()", failure_path)

    def test_keepalive_registration_keeps_the_password_prompt_interactive(self):
        installer = SCRIPT[
            SCRIPT.index("function Install-KeepAliveTask")
            : SCRIPT.index("function Install-SupervisorTask")
        ]

        self.assertIn(
            "& schtasks.exe /Create /TN $KeepAliveTaskName /XML $temporaryTaskXml /RU $RunAsUser /RP * /F",
            installer,
        )
        registration_call = next(
            line
            for line in installer.splitlines()
            if "schtasks.exe /Create /TN $KeepAliveTaskName" in line
        )
        self.assertNotIn("|", registration_call)
        self.assertNotIn("2>&1", registration_call)
        self.assertNotIn("Out-", registration_call)

    def test_install_task_registers_keepalive_before_supervisor(self):
        installer = SCRIPT[
            SCRIPT.index("function Install-ScheduledTask")
            : SCRIPT.index("\nLoad-RecoveryFailureState")
        ]
        self.assertIn("Install-KeepAliveTask", installer)
        self.assertLess(installer.index("Install-KeepAliveTask"), installer.index("Install-SupervisorTask"))

    def test_scheduled_task_runs_a_supervisor_that_restarts_the_daemon(self):
        self.assertIn("function Start-Supervisor", SCRIPT)
        installer = SCRIPT[
            SCRIPT.index("function Install-ScheduledTask")
            : SCRIPT.index("\nLoad-RecoveryFailureState")
        ]
        supervisor = SCRIPT[
            SCRIPT.index("function Start-Supervisor")
            : SCRIPT.index("if ($InstallTask)")
        ]

        self.assertIn("[switch]$Supervisor", SCRIPT)
        self.assertIn("-Supervisor", installer)
        self.assertIn("Start-Process", supervisor)
        self.assertIn("-Daemon", supervisor)
        self.assertIn("-Wait", supervisor)
        self.assertIn("Start-Sleep -Seconds $DaemonRestartDelaySeconds", supervisor)
        self.assertIn("Enter-SupervisorLock", supervisor)
        self.assertIn("Exit-SupervisorLock", supervisor)
        self.assertIn("$daemonLifetimeSeconds -lt $DaemonRapidFailureWindowSeconds", supervisor)
        self.assertIn("Start-Sleep -Seconds $DaemonFailureBackoffSeconds", supervisor)
        self.assertIn("if ($Supervisor)", SCRIPT)
        self.assertIn("Start-Supervisor", SCRIPT)

    def test_supervisor_bootstraps_once_while_daemon_restarts_without_bootstrap(self):
        self.assertIn("function Start-Supervisor", SCRIPT)
        supervisor = SCRIPT[
            SCRIPT.index("function Start-Supervisor")
            : SCRIPT.index("function Start-Daemon")
        ]
        daemon = SCRIPT[
            SCRIPT.index("function Start-Daemon")
            : SCRIPT.index("if ($InstallTask)")
        ]

        self.assertEqual(supervisor.count("Start-PersonalServerStack"), 1)
        self.assertNotIn("Start-PersonalServerStack", daemon)

    def test_supervisor_records_its_start_after_lock_before_bootstrap(self):
        supervisor = SCRIPT[
            SCRIPT.index("function Start-Supervisor") : SCRIPT.index("function Start-Daemon")
        ]
        supervisor_started = 'Write-RecoveryEvent -Component "system" -Event "supervisor_started" -Status "observed" -Action "supervisor_start"'

        self.assertIn(supervisor_started, supervisor)
        self.assertNotIn('Event "boot_observed"', supervisor)
        self.assertLess(
            supervisor.index("$lockStream = Enter-SupervisorLock"),
            supervisor.index(supervisor_started),
        )
        self.assertLess(
            supervisor.index(supervisor_started),
            supervisor.index("Start-PersonalServerStack"),
        )

    def test_supervisor_runs_one_post_boot_check_before_starting_daemon(self):
        supervisor = SCRIPT[
            SCRIPT.index("function Start-Supervisor") : SCRIPT.index("function Enter-DaemonLock")
        ]
        self.assertEqual(supervisor.count("Invoke-PostBootRecoveryCheck"), 1)
        self.assertLess(
            supervisor.index("Start-PersonalServerStack"),
            supervisor.index("Invoke-PostBootRecoveryCheck"),
        )
        self.assertLess(
            supervisor.index("Invoke-PostBootRecoveryCheck"),
            supervisor.index("Start-Process"),
        )

    def test_post_boot_public_health_requires_three_checks(self):
        health_check = SCRIPT[
            SCRIPT.index("function Test-PublicPortalHealthThreeTimes") : SCRIPT.index("function Invoke-PostBootRecoveryCheck")
        ]
        self.assertIn("for ($attempt = 1; $attempt -le 3; $attempt++)", health_check)
        self.assertEqual(health_check.count("(Test-PublicPortalHealth)"), 1)
        self.assertIn("if ($attempt -lt 3) { Start-Sleep -Seconds 10 }", health_check)
        self.assertIn("$allPassed = $true", health_check)
        self.assertIn("return $allPassed", health_check)
        self.assertNotIn("return $false", health_check)

    def test_post_boot_health_failure_forces_existing_tunnel_recovery_path(self):
        post_boot = SCRIPT[
            SCRIPT.index("function Invoke-PostBootRecoveryCheck") : SCRIPT.index("function Start-CloudflareTunnel")
        ]
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-EmergencyRebootTask")
        ]
        self.assertIn("Invoke-RecoveryCycle -RequirePublicPortalHealth", post_boot)
        self.assertNotIn("ForceTunnelUnhealthy", SCRIPT)
        self.assertIn("param([switch]$RequirePublicPortalHealth)", cycle)
        self.assertIn("Get-RecoveryHealth -RequirePublicPortalHealth:$RequirePublicPortalHealth", cycle)

    def test_post_boot_uses_one_recovery_cycle_and_requires_complete_health(self):
        post_boot = SCRIPT[
            SCRIPT.index("function Invoke-PostBootRecoveryCheck") : SCRIPT.index("function Start-CloudflareTunnel")
        ]
        self.assertEqual(post_boot.count("Invoke-RecoveryCycle"), 1)
        self.assertIn("$health = Invoke-RecoveryCycle -RequirePublicPortalHealth", post_boot)
        self.assertIn("$unhealthyComponents = @($RecoveryComponents | Where-Object", post_boot)
        self.assertNotIn("ForceTunnelUnhealthy", post_boot)

    def test_recovery_cycle_returns_null_when_skipped_or_dirty(self):
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-EmergencyRebootTask")
        ]
        self.assertIn("return $null", cycle)
        self.assertIn("return $health", cycle)

    def test_post_boot_requires_three_public_checks_only_after_healthy_nodeport(self):
        health = SCRIPT[
            SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Write-RecoveryEvent")
        ]
        self.assertIn("param([switch]$RequirePublicPortalHealth)", health)
        self.assertIn('if ($health.nodeport -eq "healthy") {', health)
        self.assertIn("Test-PublicPortalHealthThreeTimes", health)
        self.assertLess(health.index('if ($health.nodeport -eq "healthy") {'), health.index("Test-PublicPortalHealthThreeTimes"))
        self.assertNotIn("ForceTunnelUnhealthy", health)

    def test_post_boot_check_failure_is_caught_before_daemon_start(self):
        post_boot = SCRIPT[
            SCRIPT.index("function Invoke-PostBootRecoveryCheck") : SCRIPT.index("function Start-CloudflareTunnel")
        ]
        supervisor = SCRIPT[
            SCRIPT.index("function Start-Supervisor") : SCRIPT.index("function Enter-DaemonLock")
        ]
        self.assertIn("try {", post_boot)
        self.assertIn('Status "failed"', post_boot)
        self.assertIn("Invoke-PostBootRecoveryCheck", supervisor)
        self.assertLess(supervisor.index("Invoke-PostBootRecoveryCheck"), supervisor.index("Start-Process"))

    def test_supervisor_uses_a_distinct_lifetime_lock_to_prevent_duplicate_daemons(self):
        self.assertIn("function Enter-SupervisorLock", SCRIPT)
        lock = SCRIPT[
            SCRIPT.index("function Enter-SupervisorLock")
            : SCRIPT.index("function Start-Supervisor")
        ]

        self.assertIn('$SupervisorLockPath = Join-Path $RecoveryStateDirectory "supervisor.lock"', SCRIPT)
        self.assertIn("[System.IO.FileShare]::None", lock)
        self.assertIn("[System.IO.FileMode]::OpenOrCreate", lock)
        self.assertIn("Remove-Item -LiteralPath $SupervisorLockPath", lock)

    def test_daemon_uses_its_own_lifetime_lock_to_block_legacy_or_manual_duplicates(self):
        self.assertIn("function Enter-DaemonLock", SCRIPT)
        lock = SCRIPT[
            SCRIPT.index("function Enter-DaemonLock")
            : SCRIPT.index("function Start-Daemon")
        ]
        daemon = SCRIPT[
            SCRIPT.index("function Start-Daemon")
            : SCRIPT.index("if ($InstallTask)")
        ]

        self.assertIn('$DaemonLockPath = Join-Path $RecoveryStateDirectory "daemon.lock"', SCRIPT)
        self.assertIn("[System.IO.FileShare]::None", lock)
        self.assertIn("Enter-DaemonLock", daemon)
        self.assertIn("Exit-DaemonLock", daemon)
        self.assertIn("already running; skipping duplicate start", daemon)

    def test_bootstrap_script_uses_utf8_bom_for_windows_powershell_korean_literals(self):
        self.assertTrue(SCRIPT_PATH.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_tunnel_transition_alert_reads_only_windows_credential_manager(self):
        credential = SCRIPT[
            SCRIPT.index("function Get-TunnelTelegramConfiguration")
            : SCRIPT.index("function Test-CloudflareTunnelRunning")
        ]
        notifier = SCRIPT[
            SCRIPT.index("function Send-TunnelTelegramNotification")
            : SCRIPT.index("function Test-CloudflareTunnelRunning")
        ]

        self.assertIn('$TunnelTelegramCredentialTarget = "personal-server-tunnel-telegram"', SCRIPT)
        self.assertIn("CredRead", credential)
        self.assertIn("CredentialBlob", credential)
        self.assertIn("UserName", credential)
        self.assertIn("bot_token = [string]$credential.Password", credential)
        self.assertIn("chat_id = [string]$credential.UserName", credential)
        self.assertIn("ConvertFrom-Json", credential)
        self.assertIn('([string]$credential.Password).TrimStart().StartsWith("{")', credential)
        self.assertIn("https://api.telegram.org/bot", notifier)
        self.assertNotIn("Write-Info $credentialPayload", credential)
        self.assertNotIn("Write-Info $config", notifier)

    def test_tunnel_transition_alert_keeps_legacy_json_credential_compatibility(self):
        credential = SCRIPT[
            SCRIPT.index("function Get-TunnelTelegramConfiguration")
            : SCRIPT.index("function Send-TunnelTelegramNotification")
        ]

        self.assertIn('([string]$credential.Password).TrimStart().StartsWith("{")', credential)
        self.assertIn("$credential.Password | ConvertFrom-Json", credential)
        self.assertIn("$configuration.bot_token", credential)
        self.assertIn("$configuration.chat_id", credential)

    def test_tunnel_transition_alert_rejects_empty_or_malformed_credentials_without_logging_them(self):
        credential = SCRIPT[
            SCRIPT.index("function Get-TunnelTelegramConfiguration")
            : SCRIPT.index("function Send-TunnelTelegramNotification")
        ]

        self.assertIn("[string]::IsNullOrWhiteSpace([string]$credential.Password)", credential)
        self.assertIn("[string]::IsNullOrWhiteSpace([string]$credential.UserName)", credential)
        self.assertIn('Write-Info "Tunnel Telegram credential has an invalid format."', credential)
        self.assertNotIn("Write-Info $credential", credential)

    def test_tunnel_transition_alert_sends_korean_message_as_utf8_json(self):
        notifier = SCRIPT[
            SCRIPT.index("function Send-TunnelTelegramNotification")
            : SCRIPT.index("function Update-TunnelTelegramNotification")
        ]

        self.assertIn("$payload = @{", notifier)
        self.assertIn("ConvertTo-Json -Compress", notifier)
        self.assertIn("[System.Text.Encoding]::UTF8.GetBytes($payload)", notifier)
        self.assertIn('-ContentType "application/json; charset=utf-8"', notifier)
        self.assertIn("-Body $payloadBytes", notifier)

    def test_tunnel_transition_alerts_are_persisted_and_sent_once_per_transition(self):
        state = SCRIPT[
            SCRIPT.index("function Save-RecoveryFailureState")
            : SCRIPT.index("function Set-RecoveryStateInvalid")
        ]
        loader = SCRIPT[
            SCRIPT.index("function Load-RecoveryFailureState")
            : SCRIPT.index("function Register-RecoveryFailure")
        ]
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle")
            : SCRIPT.index("function Install-EmergencyRebootTask")
        ]

        self.assertIn("$TunnelAlertDownNotified", state)
        self.assertIn("tunnel_alert", state)
        self.assertIn('Properties["tunnel_alert"]', loader)
        self.assertIn("Update-TunnelTelegramNotification", cycle)
        self.assertGreater(cycle.index("Update-TunnelTelegramNotification"), cycle.index("foreach ($component in $RecoveryComponents)"))

    def test_tunnel_down_alert_waits_for_the_recovery_failure_threshold(self):
        """A one-cycle public Tunnel probe failure must not notify Telegram."""
        notifier = SCRIPT[
            SCRIPT.index("function Update-TunnelTelegramNotification")
            : SCRIPT.index("function Test-CloudflareTunnelRunning")
        ]
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle")
            : SCRIPT.index("function Install-EmergencyRebootTask")
        ]

        self.assertIn("[int]$TunnelFailureCount", notifier)
        self.assertIn("if ($TunnelFailureCount -lt $RecoveryFailureThreshold)", notifier)
        self.assertIn("Update-TunnelTelegramNotification $health.tunnel $failureCount", cycle)
        self.assertLess(cycle.index("Register-RecoveryFailure $component"), cycle.index("Update-TunnelTelegramNotification $health.tunnel $failureCount"))

    def test_tunnel_process_probe_accepts_http2_service_command(self):
        """The registered service command may put transport flags between tunnel and run."""
        probe = SCRIPT[
            SCRIPT.index("function Test-CloudflareTunnelRunning")
            : SCRIPT.index("function Test-CloudflareTunnelService")
        ]

        self.assertIn("$CloudflareTunnelProcessPattern", SCRIPT)
        self.assertIn("tunnel([[:space:]]+[^[:space:]]+)*[[:space:]]+run", SCRIPT)
        self.assertIn("personal-server", SCRIPT)
        self.assertIn("pgrep -af '$CloudflareTunnelProcessPattern'", probe)
        self.assertNotIn("pgrep -af '[c]loudflared.*tunnel run'", probe)

    def test_recovery_events_are_bounded_structured_and_secret_free(self):
        """Operator diagnostics need a compact history without credential or command leakage."""
        self.assertIn('$RecoveryEventLogPath = Join-Path $RecoveryStateDirectory "recovery-events.jsonl"', SCRIPT)
        self.assertIn("$RecoveryEventLogMaxEntries = 200", SCRIPT)
        event_log = SCRIPT[
            SCRIPT.index("function Write-RecoveryEvent")
            : SCRIPT.index("function Save-RecoveryFailureState")
        ]

        self.assertIn("ToUniversalTime().ToString(\"o\")", event_log)
        self.assertIn("component = $Component", event_log)
        self.assertIn("event = $Event", event_log)
        self.assertIn("status = $Status", event_log)
        self.assertIn("action = $Action", event_log)
        self.assertIn("ConvertTo-Json -Compress", event_log)
        self.assertIn("Select-Object -Last ($RecoveryEventLogMaxEntries - 1)", event_log)
        self.assertIn('Write-Info "Recovery event logging failed."', event_log)
        self.assertNotIn("bot_token", event_log)
        self.assertNotIn("chat_id", event_log)
        self.assertNotIn("CommandLine", event_log)

    def test_recovery_events_do_not_treat_action_dispatch_as_health_restoration(self):
        """A restart request is not evidence that the affected component is healthy."""
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle")
            : SCRIPT.index("function Install-EmergencyRebootTask")
        ]
        reset = SCRIPT[
            SCRIPT.index("function Reset-RecoveryFailure")
            : SCRIPT.index("function Test-RecoveryActionNeeded")
        ]

        self.assertIn('Event "recovery_dispatch" -Status "accepted"', cycle)
        self.assertIn('Event "recovery_dispatch" -Status "failed"', cycle)
        self.assertNotIn('Event "recovery_completed" -Status "succeeded"', cycle)
        self.assertIn('Event "health_restored" -Status "healthy"', reset)

    def test_emergency_reboot_task_uses_triggerless_system_xml_registration(self):
        reboot = SCRIPT[
            SCRIPT.index("function Install-EmergencyRebootTask")
            : SCRIPT.index("function Test-EmergencyRebootEligible")
        ]
        installer = SCRIPT[
            SCRIPT.index("function Install-ScheduledTask")
            : SCRIPT.index("\nLoad-RecoveryFailureState")
        ]

        self.assertIn("Join-Path $env:TEMP", reboot)
        self.assertIn("schtasks.exe /Create /TN $EmergencyRebootTaskName /XML $temporaryTaskXml /F", reboot)
        self.assertIn("<UserId>S-1-5-18</UserId>", reboot)
        self.assertIn("<RunLevel>HighestAvailable</RunLevel>", reboot)
        self.assertIn("<Command>shutdown.exe</Command>", reboot)
        self.assertIn("<Arguments>/r /f /t 60</Arguments>", reboot)
        self.assertNotIn("<Triggers>", reboot)
        self.assertNotIn("/SC ONCE", reboot)
        self.assertNotIn("/ST ", reboot)
        self.assertIn("finally {", reboot)
        self.assertIn("Remove-Item -LiteralPath $temporaryTaskXml", reboot)
        self.assertLess(installer.index("Install-EmergencyRebootTask"), installer.index("Install-SupervisorTask"))

    def test_emergency_reboot_xml_has_exported_schema_element_order_and_complete_settings(self):
        reboot = SCRIPT[
            SCRIPT.index("function Install-EmergencyRebootTask")
            : SCRIPT.index("function Test-EmergencyRebootEligible")
        ]

        required_elements = (
            "<RegistrationInfo>",
            "<URI>\\PersonalServer-EmergencyReboot</URI>",
            "<Description>Emergency reboot task for exhausted core recovery attempts.</Description>",
            "<Principals>",
            '<Principal id="SYSTEM">',
            "<UserId>S-1-5-18</UserId>",
            "<RunLevel>HighestAvailable</RunLevel>",
            "<Settings>",
            "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>",
            "<DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>",
            "<StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>",
            "<AllowHardTerminate>true</AllowHardTerminate>",
            "<StartWhenAvailable>false</StartWhenAvailable>",
            "<RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>",
            "<IdleSettings>",
            "<StopOnIdleEnd>true</StopOnIdleEnd>",
            "<RestartOnIdle>false</RestartOnIdle>",
            "<AllowStartOnDemand>true</AllowStartOnDemand>",
            "<Enabled>true</Enabled>",
            "<Hidden>true</Hidden>",
            "<RunOnlyIfIdle>false</RunOnlyIfIdle>",
            "<WakeToRun>false</WakeToRun>",
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
            "<Priority>7</Priority>",
            '<Actions Context="SYSTEM">',
            "<Command>shutdown.exe</Command>",
            "<Arguments>/r /f /t 60</Arguments>",
        )
        for element in required_elements:
            self.assertIn(element, reboot)
        self.assertNotIn("<Triggers>", reboot)
        self.assertEqual(
            [reboot.index(element) for element in required_elements],
            sorted(reboot.index(element) for element in required_elements),
        )

    def test_emergency_reboot_schtasks_capture_preserves_native_error_output(self):
        reboot = SCRIPT[
            SCRIPT.index("function Install-EmergencyRebootTask")
            : SCRIPT.index("function Test-EmergencyRebootEligible")
        ]

        self.assertIn('$previousErrorActionPreference = $ErrorActionPreference', reboot)
        self.assertIn('$ErrorActionPreference = "Continue"', reboot)
        self.assertIn('$createExitCode = $LASTEXITCODE', reboot)
        self.assertIn('$ErrorActionPreference = $previousErrorActionPreference', reboot)
        self.assertIn('exit code $createExitCode', reboot)
        self.assertIn('$result.Trim()', reboot)

    def test_emergency_request_save_failure_restores_declared_prior_memory_state(self):
        request = SCRIPT[
            SCRIPT.index("function Request-EmergencyReboot")
            : SCRIPT.index("function Install-KeepAliveTask")
        ]
        save_failure = request[
            request.index("if (-not (Save-RecoveryFailureState))")
            : request.index("try {", request.index("if (-not (Save-RecoveryFailureState))"))
        ]

        self.assertLess(
            request.index("$previousEmergencyRebootLastAt = $EmergencyRebootLastAt"),
            request.index("$script:EmergencyRebootLastAt = (Get-Date)"),
        )
        self.assertLess(
            request.index("$previousEmergencyRebootCauseComponent = $EmergencyRebootCauseComponent"),
            request.index("$script:EmergencyRebootCauseComponent = $Component"),
        )
        self.assertIn("$script:EmergencyRebootLastAt = $previousEmergencyRebootLastAt", save_failure)
        self.assertIn("$script:EmergencyRebootCauseComponent = $previousEmergencyRebootCauseComponent", save_failure)

    def test_failed_emergency_task_start_keeps_persisted_audit_and_cooldown_evidence(self):
        request = SCRIPT[
            SCRIPT.index("function Request-EmergencyReboot")
            : SCRIPT.index("function Install-KeepAliveTask")
        ]

        start_index = request.index("Start-ScheduledTask -TaskName $EmergencyRebootTaskName")
        failed_start = request[request.index("catch {", start_index) :]
        self.assertIn("Emergency reboot request was persisted but its scheduled task could not start.", failed_start)
        self.assertNotIn("$script:EmergencyRebootLastAt = $previousEmergencyRebootLastAt", failed_start)
        self.assertNotIn("$script:EmergencyRebootCauseComponent = $previousEmergencyRebootCauseComponent", failed_start)

    def test_failed_target_action_escalates_only_after_final_core_health_check(self):
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle")
            : SCRIPT.index("function Install-EmergencyRebootTask")
        ]

        failed_action = cycle[cycle.index("if (-not $targetedRecoverySucceeded)") :]
        self.assertIn("$finalHealth = Get-RecoveryHealth", failed_action)
        self.assertIn('if ($finalHealth[$component] -ne "unhealthy")', failed_action)
        self.assertLess(failed_action.index("$finalHealth = Get-RecoveryHealth"), failed_action.index("Test-EmergencyRebootEligible $component"))
        self.assertLess(failed_action.index('if ($finalHealth[$component] -ne "unhealthy")'), failed_action.index("Test-EmergencyRebootEligible $component"))

    def test_invalid_persisted_state_marks_recovery_dirty_before_any_recovery_save(self):
        invalid_state = SCRIPT[
            SCRIPT.index("function Set-RecoveryStateInvalid")
            : SCRIPT.index("function Register-RecoveryFailure")
        ]
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle")
            : SCRIPT.index("function Install-EmergencyRebootTask")
        ]

        self.assertIn('$script:EmergencyRebootCooldownStateValid = $false', invalid_state)
        self.assertIn('$script:RecoveryStateDirty = $true', invalid_state)
        self.assertIn("Set-RecoveryStateInvalid", invalid_state)
        dirty_check = cycle.index("if ($RecoveryStateDirty) {", cycle.index("$health = Get-RecoveryHealth"))
        self.assertLess(dirty_check, cycle.index("Register-RecoveryFailure $component"))

    def test_legacy_recovery_state_without_emergency_reboot_schema_is_migrated(self):
        loader = SCRIPT[
            SCRIPT.index("function Load-RecoveryFailureState")
            : SCRIPT.index("function Register-RecoveryFailure")
        ]

        self.assertIn('Properties["emergency_reboot"]', loader)
        self.assertIn('$null -eq $storedEmergencyReboot', loader)
        self.assertIn("Save-RecoveryFailureState", loader)
        self.assertIn("Legacy recovery state is missing emergency reboot metadata; migrating.", loader)
        self.assertIn('$null -eq $storedEmergencyReboot.Value', loader)
        self.assertIn('$null -eq $storedLastReboot', loader)
        self.assertIn('$null -eq $storedCauseComponent', loader)
        self.assertIn("[string]::IsNullOrWhiteSpace", loader)
        self.assertIn("Set-RecoveryStateInvalid", loader)

    def test_existing_recovery_state_requires_complete_component_counter_schema_for_reboot(self):
        loader = SCRIPT[
            SCRIPT.index("function Load-RecoveryFailureState")
            : SCRIPT.index("function Register-RecoveryFailure")
        ]

        self.assertIn("foreach ($component in $RecoveryComponents)", loader)
        self.assertIn('$storedComponent.Value -isnot [PSCustomObject]', loader)
        self.assertIn('$null -eq $storedFailureCount', loader)
        self.assertIn('$null -eq $storedAttemptCount', loader)
        self.assertIn('$failureCount -lt 0', loader)
        self.assertIn('$attemptCount -lt 0', loader)

    def test_corrupt_or_non_object_emergency_reboot_state_fails_closed_but_missing_file_remains_valid(self):
        loader = SCRIPT[
            SCRIPT.index("function Load-RecoveryFailureState")
            : SCRIPT.index("function Register-RecoveryFailure")
        ]

        self.assertIn("if (-not (Test-Path -LiteralPath $RecoveryStatePath)) {\n        return", loader)
        self.assertIn("$storedEmergencyReboot.Value -isnot [PSCustomObject]", loader)
        self.assertIn("Set-RecoveryStateInvalid", loader)
        catch_body = loader[loader.rindex("catch {") :]
        self.assertIn("Set-RecoveryStateInvalid", catch_body)

    def test_emergency_reboot_task_is_installed_and_failed_start_keeps_cooldown_state(self):
        installer = SCRIPT[
            SCRIPT.index("function Install-ScheduledTask")
            : SCRIPT.index("\nLoad-RecoveryFailureState")
        ]
        request = SCRIPT[
            SCRIPT.index("function Request-EmergencyReboot")
            : SCRIPT.index("function Install-KeepAliveTask")
        ]

        self.assertIn("Install-EmergencyRebootTask", installer)
        self.assertIn("Get-ScheduledTask -TaskName $EmergencyRebootTaskName -ErrorAction Stop", request)
        self.assertIn("Start-ScheduledTask -TaskName $EmergencyRebootTaskName", request)
        start_index = request.index("Start-ScheduledTask -TaskName $EmergencyRebootTaskName")
        failed_start = request[request.index("catch {", start_index) :]
        self.assertIn("Emergency reboot request was persisted but its scheduled task could not start.", failed_start)
        self.assertNotIn("$previousEmergencyRebootLastAt", failed_start)

    def test_core_targeted_recovery_rechecks_health_before_emergency_escalation(self):
        targeted = SCRIPT[
            SCRIPT.index("function Invoke-TargetedRecovery")
            : SCRIPT.index("function Enter-RecoveryLock")
        ]
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle")
            : SCRIPT.index("function Install-EmergencyRebootTask")
        ]

        self.assertGreaterEqual(targeted.count("Get-RecoveryHealth"), 2)
        self.assertIn('$health.keepalive -eq "healthy"', targeted)
        self.assertIn('$health.k3s -eq "healthy"', targeted)
        self.assertIn("$attemptCount -ne $RecoveryMaxAttempts", SCRIPT)
        self.assertLess(cycle.index("Invoke-TargetedRecovery $component"), cycle.index("Test-EmergencyRebootEligible $component"))
        self.assertIn("if (Request-EmergencyReboot $component)", cycle)

    def test_invalid_persisted_emergency_reboot_timestamp_blocks_reboot_without_erasing_it(self):
        loader = SCRIPT[
            SCRIPT.index("function Load-RecoveryFailureState")
            : SCRIPT.index("function Register-RecoveryFailure")
        ]
        eligible = SCRIPT[
            SCRIPT.index("function Test-EmergencyRebootEligible")
            : SCRIPT.index("function Request-EmergencyReboot")
        ]

        self.assertIn('$script:EmergencyRebootLastAt = [string]$storedLastReboot.Value', loader)
        self.assertIn("Set-RecoveryStateInvalid", loader)
        self.assertIn("if (-not $EmergencyRebootCooldownStateValid)", eligible)
        self.assertIn("persisted cooldown timestamp is invalid", eligible)

    def test_emergency_reboot_is_limited_to_exhausted_keepalive_or_k3s_recovery(self):
        reboot = SCRIPT[
            SCRIPT.index("function Install-EmergencyRebootTask")
            : SCRIPT.index("function Install-KeepAliveTask")
        ]

        self.assertIn('$EmergencyRebootTaskName = "PersonalServer-EmergencyReboot"', SCRIPT)
        self.assertIn('$EmergencyRebootGraceSeconds = 1200', SCRIPT)
        self.assertIn('$EmergencyRebootCooldownSeconds = 21600', SCRIPT)
        self.assertIn('"keepalive", "k3s"', reboot)
        self.assertNotIn('"tunnel", "portal", "nodeport"', reboot)
        self.assertIn('shutdown.exe /r /f /t 60', reboot)
        self.assertIn("<UserId>S-1-5-18</UserId>", reboot)
        self.assertIn("<RunLevel>HighestAvailable</RunLevel>", reboot)

    def test_uses_schtasks_when_scheduled_task_cmdlets_are_unavailable(self):
        self.assertIn("schtasks.exe /Create", SCRIPT)
        self.assertIn("<BootTrigger>", SCRIPT)
        self.assertIn("/XML $temporaryTaskXml", SCRIPT)
        self.assertIn("/RP *", SCRIPT)
        self.assertIn("/F", SCRIPT)
        self.assertNotIn("/SC ONSTART", SCRIPT)

    def test_schtasks_warning_stderr_does_not_terminate_install_task(self):
        installer = SCRIPT[
            SCRIPT.index("function Install-SupervisorTask") : SCRIPT.index("function Install-ScheduledTask")
        ]

        self.assertIn('$ErrorActionPreference = "Continue"', installer)
        self.assertIn("try {", installer)
        self.assertIn("finally {", installer)
        self.assertIn("$ErrorActionPreference = $previousErrorActionPreference", installer)

    def test_recovery_starts_the_car_care_worker_and_other_services(self):
        self.assertIn("docker-compose.yml", WSL_SCRIPT)
        self.assertIn("up -d", WSL_SCRIPT)
        self.assertIn("crawler-worker", WSL_SCRIPT)
        self.assertIn("car-care-worker", WSL_SCRIPT)
        self.assertNotIn("up -d --build portal-web system-agent", WSL_SCRIPT)

    def test_runs_daily_maintenance_once_after_stack_start(self):
        self.assertIn("run_daily_maintenance", WSL_SCRIPT)
        self.assertIn("scripts/maintenance.py all", WSL_SCRIPT)
        self.assertIn("personal-server-maintenance.last", WSL_SCRIPT)

    def test_loads_maintenance_settings_from_project_env(self):
        for key in (
            "DATA_ROOT",
            "BACKUP_PATH",
            "SECURITY_LOG_PATH",
            "NEWS_ARCHIVE_PATH",
            "BACKUP_RETENTION_DAYS",
            "SECURITY_LOG_RETENTION_DAYS",
            "NEWS_RETENTION_DAYS",
        ):
            self.assertIn(f"load_project_env_value {key}", WSL_SCRIPT)

    def test_normalizes_container_data_paths_for_wsl_maintenance(self):
        self.assertIn("normalize_project_path DATA_ROOT", WSL_SCRIPT)
        self.assertIn("normalize_project_path SECURITY_LOG_PATH", WSL_SCRIPT)

    def test_powershell_daemon_isolates_maintenance_failure(self):
        self.assertIn("bash scripts/windows-bootstrap.sh", SCRIPT)
        self.assertIn("Recovery check failed", SCRIPT)

    def test_tunnel_recovery_controls_the_registered_wsl_user_service(self):
        recovery = SCRIPT[
            SCRIPT.index("function Test-CloudflareTunnelService") : SCRIPT.index("function Update-HostMetrics")
        ]
        self.assertIn('$WslServiceUser = "window"', SCRIPT)
        self.assertIn('"bash", "-lc", "systemctl --user is-active --quiet \'$CloudflareTunnelService\'"', recovery)
        self.assertIn('"bash", "-lc", "systemctl --user start \'$CloudflareTunnelService\'"', recovery)
        self.assertNotIn("Start-Process -FilePath 'wsl.exe'", recovery)
        self.assertNotIn("'cloudflared', 'tunnel', 'run'", recovery)
        self.assertNotIn("nohup cloudflared tunnel run", WSL_SCRIPT)

    def test_tunnel_recovery_restarts_active_service_when_connection_process_is_missing(self):
        recovery = SCRIPT[
            SCRIPT.index("function Start-CloudflareTunnel") : SCRIPT.index("function Update-HostMetrics")
        ]
        self.assertIn("if (Test-CloudflareTunnelService) {", recovery)
        self.assertIn("if (Test-CloudflareTunnelRunning) {", recovery)
        self.assertIn('"bash", "-lc", "systemctl --user restart \'$CloudflareTunnelService\'"', recovery)
        self.assertIn("return ((Test-CloudflareTunnelService) -and (Test-CloudflareTunnelRunning))", recovery)

    def test_daemon_uses_three_minute_health_interval_and_two_failures_before_recovery(self):
        self.assertIn("$RecoveryIntervalSeconds = 180", SCRIPT)
        self.assertIn("$RecoveryFailureThreshold = 2", SCRIPT)
        self.assertIn("if ($failureCount -lt $RecoveryFailureThreshold)", SCRIPT)

    def test_supervisor_is_registered_with_restart_settings_in_the_task_xml(self):
        self.assertIn("function Install-SupervisorTask", SCRIPT)
        supervisor_task = SCRIPT[
            SCRIPT.index("function Install-SupervisorTask") : SCRIPT.index("function Install-ScheduledTask")
        ]
        installer = SCRIPT[
            SCRIPT.index("function Install-ScheduledTask") : SCRIPT.index("\nLoad-RecoveryFailureState\n\nfunction Enter-SupervisorLock")
        ]
        self.assertIn('$temporaryTaskXml = Join-Path $env:TEMP "$TaskName.xml"', supervisor_task)
        self.assertIn('$escapedRunAsUser = [System.Security.SecurityElement]::Escape($RunAsUser)', supervisor_task)
        self.assertIn('$escapedScriptPath = [System.Security.SecurityElement]::Escape($ScriptPath)', supervisor_task)
        self.assertIn('Set-Content -LiteralPath $temporaryTaskXml -Value $taskXml -Encoding unicode', supervisor_task)
        self.assertIn('schtasks.exe /Create /TN $TaskName /XML $temporaryTaskXml /RU $RunAsUser /RP * /F', supervisor_task)
        for token in (
            "<BootTrigger>",
            "<LogonType>Password</LogonType>",
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
            "<RestartOnFailure>",
            "<Interval>PT1M</Interval>",
            "<Count>3</Count>",
            "<Command>powershell.exe</Command>",
            "-Supervisor</Arguments>",
            'Remove-Item -LiteralPath $temporaryTaskXml -Force -ErrorAction SilentlyContinue',
        ):
            self.assertIn(token, supervisor_task)
        registration_call = next(
            line
            for line in supervisor_task.splitlines()
            if "schtasks.exe /Create /TN $TaskName" in line
        )
        self.assertNotIn("|", registration_call)
        self.assertNotIn("2>&1", registration_call)
        self.assertNotIn("Out-", registration_call)
        self.assertNotIn("/SC ONSTART", supervisor_task)
        self.assertNotIn("/TR", supervisor_task)
        self.assertNotIn("Set-ScheduledTask", supervisor_task)
        self.assertNotIn("Set-RecoveryTaskSettings", installer)
        supervisor = SCRIPT[SCRIPT.index("function Start-Supervisor") : SCRIPT.index("function Start-Daemon")]
        self.assertNotIn("Set-RecoveryTaskSettings", supervisor)

    def test_install_task_does_not_revalidate_credentials_after_task_registration(self):
        installer = SCRIPT[
            SCRIPT.index("function Install-ScheduledTask") : SCRIPT.index("\nLoad-RecoveryFailureState")
        ]
        self.assertIn("Install-SupervisorTask -RunAsUser $runAsUser", installer)
        self.assertNotIn("Set-RecoveryTaskSettings", installer)
        self.assertNotIn("Set-ScheduledTask", installer)
        self.assertNotIn("Could not update scheduled task recovery settings after registration", installer)

    def test_daemon_runs_targeted_recovery_cycle_without_periodic_stack_recreation(self):
        """A daemon-loop stack bootstrap would recreate normal services every interval."""
        daemon = SCRIPT[
            SCRIPT.index("function Start-Daemon") : SCRIPT.index("if ($InstallTask)")
        ]
        daemon_loop = daemon[daemon.index("while ($true)") :]
        supervisor = SCRIPT[
            SCRIPT.index("function Start-Supervisor") : SCRIPT.index("function Start-Daemon")
        ]
        self.assertEqual(daemon.count("Start-PersonalServerStack"), 0)
        self.assertEqual(supervisor.count("Start-PersonalServerStack"), 1)
        self.assertIn("Invoke-RecoveryCycle", daemon_loop)
        self.assertIn("Wait-RecoveryInterval $resumeState $RecoveryIntervalSeconds", daemon_loop)
        self.assertIn("$timer.Elapsed.TotalSeconds -lt $Seconds", SCRIPT)
        self.assertNotIn("Start-PersonalServerStack", daemon_loop)

    def test_boot_gate_and_audit_are_fail_closed_and_quiet_on_success(self):
        helpers = SCRIPT[SCRIPT.index("function Test-BootGate"):SCRIPT.index("function Test-EmergencyRebootEligible")]
        fixture = r"""
$ErrorActionPreference = 'Stop'
function Assert-HaLegacyAllowed {}
function Invoke-WslWithTimeout($Arguments,$Operation,[switch]$CaptureOutput) {
    if (-not $CaptureOutput -or $Arguments[-1] -notin @('--pre','--post')) {throw 'unexpected'}
    return $script:answer
}
function Get-Process { return $script:mt }
function Test-PublicPortalHealth { return $true }
function Write-RecoveryEvent {}
function Send-OperationalTelegram($Message) {
    if ($Message -notmatch 'MT4') {throw 'wrong alert'}
    $script:sent++
    return $true
}
$sent = 0
foreach ($answer in @($false,$true,'unknown','pass','PASS extra')) {
    if (Test-BootGate 'pre') {throw 'unsafe gate'}
}
$answer = 'PASS'
if (-not (Test-BootGate 'pre')) {throw 'good gate'}
$s = @{audit=2}
$mt=$true
Invoke-BootAudit $s
if ($sent -or $s.audit) {throw 'normal'}
$s.audit=2
$mt=$false
Invoke-BootAudit $s
if ($sent) {throw 'early'}
Invoke-BootAudit $s
Invoke-BootAudit $s
if ($sent -ne 1) {throw 'missing or duplicate'}
"""
        result = subprocess.run(["pwsh", "-NoProfile", "-Command", helpers + fixture],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        request = SCRIPT[SCRIPT.index("function Request-EmergencyReboot"):SCRIPT.index("function Install-KeepAliveTask")]
        self.assertLess(request.index('Test-BootGate "pre"'), request.index("$confirmed = Get-RecoveryHealth"))
        self.assertLess(request.index("$confirmed[$Component]"), request.index("Save-RecoveryFailureState"))

    def test_transition_keeps_full_window_and_startup_retry_budget(self):
        self.assertIn("$State.pending = 24", SCRIPT)
        self.assertIn("{ 5 } else { 15 }", SCRIPT)
        self.assertIn("@(5, 10, 15, 30, 30, 45, 45, 45, 45)[$attempt - 1]", SCRIPT)

    def test_guest_resume_only_starts_inactive_tunnel_after_recovery(self):
        helpers = SCRIPT[SCRIPT.index("function Invoke-GuestResumeProbe"):SCRIPT.index("function Wait-RecoveryInterval")]
        self.assertNotIn("restart", helpers.lower())
        self.assertNotIn("EmergencyReboot", helpers)
        self.assertIn("Invoke-LegacyBootstrapAdmission", helpers)
        fixture = r"""
$ErrorActionPreference = 'Stop'
$script:taskState = 'Running'
$script:keep = 0
$script:starts = 0
$script:node = $false
$script:inactive = $false
$script:RecoveryStateDirty = $false
$script:budget = $true
function Get-ScheduledTask { @{ State = $script:taskState } }
function Invoke-LegacyBootstrapAdmission($Action) { & $Action }
function Assert-HaLegacyAllowed {}
function Start-InitialKeepAlive([ref]$Dispatched) { $script:keep++; $Dispatched.Value = $allowStart }
$allowStart=$true
function Load-RecoveryFailureState {}
function Test-RecoveryAttemptAvailable { $script:budget }
function Register-RecoveryAttempt { $script:budget }
function Test-PortalNodePort { $script:node }
function Test-CloudflareTunnelService { $true }
function Test-CloudflareTunnelRunning { $true }
function Write-RecoveryEvent {}
function Invoke-WslWithTimeout($Arguments,$Operation,[switch]$CaptureOutput) {
    switch ($Operation) {
        'Resume Caddy check' { return '200' }
        'Confirm inactive tunnel' { return $script:inactive }
        'Resume tunnel' {
            if ($Arguments[-1] -notmatch 'inactive.*pgrep.*systemctl --user start') { throw 'unguarded' }
            $script:starts++
            return $true
        }
        default { throw 'unexpected command' }
    }
}
$s = @{wasRunning=$false;stopped=0;pending=0}
Invoke-GuestResumeProbe $s
$taskState='Ready'
Invoke-GuestResumeProbe $s
if ($keep) {throw 'early'}
Invoke-GuestResumeProbe $s
Invoke-GuestResumeProbe $s
if ($keep -ne 1) {throw 'keepalive'}
$taskState='Running'
Invoke-GuestResumeProbe $s
$node=$true
Invoke-GuestResumeProbe $s
$inactive=$true
$budget=$false
Invoke-GuestResumeProbe $s
$budget=$true
$RecoveryStateDirty=$true
Invoke-GuestResumeProbe $s
if ($starts) {throw 'unsafe'}
$RecoveryStateDirty=$false
Invoke-GuestResumeProbe $s
Invoke-GuestResumeProbe $s
if ($starts -ne 1) {throw 'start count'}
$taskState='Ready'
Invoke-GuestResumeProbe $s
$taskState='Running'
Invoke-GuestResumeProbe $s
if ($keep -ne 1 -or $starts -ne 2) {throw 'automatic return'}
$taskState='Ready'
$allowStart=$false
Invoke-GuestResumeProbe $s
Invoke-GuestResumeProbe $s
$taskState='Running'
Invoke-GuestResumeProbe $s
if ($starts -ne 2 -or $s.pending) {throw 'dispatch refused'}
"""
        result = subprocess.run(["pwsh", "-NoProfile", "-Command", helpers + fixture],
                                text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_daemon_continues_targeted_recovery_after_supervisor_bootstrap_failure(self):
        """An initial bootstrap exception must not prevent later targeted recovery cycles."""
        supervisor = SCRIPT[
            SCRIPT.index("function Start-Supervisor") : SCRIPT.index("function Start-Daemon")
        ]
        daemon = SCRIPT[
            SCRIPT.index("function Start-Daemon") : SCRIPT.index("if ($InstallTask)")
        ]
        startup = supervisor[: supervisor.index("while ($true)")]
        daemon_loop = daemon[daemon.index("while ($true)") :]
        self.assertIn("try {", startup)
        self.assertIn("Start-PersonalServerStack", startup)
        self.assertIn("Initial stack bootstrap failed", startup)
        self.assertIn("Update-HostMetrics", daemon_loop)
        self.assertIn("Invoke-RecoveryCycle", daemon_loop)
        self.assertNotIn("Start-PersonalServerStack", daemon_loop)

    def test_targeted_recovery_does_not_recreate_compose_portal_writer(self):
        recovery = SCRIPT[SCRIPT.index("function Invoke-TargetedRecovery") : SCRIPT.index("function Enter-RecoveryLock")]
        self.assertNotIn("Start-PersonalServerStack", recovery)
        self.assertNotIn("docker compose", recovery)

    def test_recovery_health_has_exact_five_component_contract(self):
        health = SCRIPT[SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Register-RecoveryFailure")]
        for component in ("keepalive", "k3s", "portal", "nodeport", "tunnel"):
            self.assertIn(f"{component} =", health)
        self.assertNotIn("wsl =", health)

    def test_recovery_failures_persist_only_counters_under_project_root(self):
        self.assertIn('Join-Path $ProjectRoot "data\\recovery-state.json"', SCRIPT)
        self.assertIn("ConvertTo-Json", SCRIPT)
        self.assertIn("ConvertFrom-Json", SCRIPT)
        self.assertIn("Set-Content", SCRIPT)
        self.assertIn("catch {", SCRIPT)
        self.assertIn("$RecoveryFailureCounts = @{}", SCRIPT)

    def test_targeted_recovery_has_single_run_lock_and_component_limits(self):
        self.assertIn("New-Item -ItemType Directory -Path $RecoveryStateDirectory -Force", SCRIPT)
        self.assertIn("$RecoveryLockPath", SCRIPT)
        self.assertIn("$RecoveryMaxAttempts = 3", SCRIPT)
        self.assertIn("Start-CloudflareTunnel", SCRIPT)

    def test_k3s_recovery_only_starts_inactive_service(self):
        action_needed = SCRIPT[SCRIPT.index("function Test-RecoveryActionNeeded") : SCRIPT.index("function Invoke-TargetedRecovery")]
        action = SCRIPT[SCRIPT.index("function Invoke-TargetedRecovery") : SCRIPT.index("function Enter-RecoveryLock")]
        self.assertIn('"systemctl", "show", "--property=ActiveState", "--value", "k3s"', action_needed)
        self.assertIn('return ($serviceState -in @("inactive", "failed"))', action_needed)
        self.assertIn('"systemctl", "start", "k3s"', action)
        self.assertNotIn("systemctl restart k3s", action_needed + action)

    def test_recovery_health_checks_all_five_components_without_stack_bootstrap(self):
        health = SCRIPT[SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Save-RecoveryFailureState")]
        self.assertIn('Get-ScheduledTask -TaskName "PersonalServer-WSL-KeepAlive"', health)
        self.assertIn('"systemctl", "is-active", "--quiet", "k3s"', health)
        self.assertIn("--raw=/readyz", health)
        self.assertIn("deployment/portal-web", health)
        self.assertIn("--for=condition=Available", health)
        self.assertIn('$CaddyContainerName = "personal-server-caddy-1"', SCRIPT)
        self.assertIn('"docker", "exec", $CaddyContainerName, "curl"', health)
        self.assertIn("host.docker.internal:30080/health", health)
        self.assertNotIn("127.0.0.1:30080/health", health)
        self.assertIn("Test-CloudflareTunnelRunning", health)
        self.assertIn("$CloudflareTunnelProcessPattern", SCRIPT)
        self.assertNotIn("Start-PersonalServerStack", health)

    def test_recovery_cycle_defers_nodeport_only_failure_without_portal_restart(self):
        recovery = SCRIPT[SCRIPT.index("function Invoke-TargetedRecovery") : SCRIPT.index("function Enter-RecoveryLock")]
        nodeport = recovery[recovery.index('"nodeport"') : recovery.index('"tunnel"')]
        self.assertIn("NodePort is unhealthy; deferring to the next recovery cycle.", nodeport)
        self.assertNotIn("rollout restart deployment/portal-web", nodeport)

    def test_recovery_lock_reuses_stale_file_but_keeps_exclusive_ownership(self):
        lock = SCRIPT[SCRIPT.index("function Enter-RecoveryLock") : SCRIPT.index("function Exit-RecoveryLock")]
        self.assertIn("[System.IO.FileMode]::OpenOrCreate", lock)
        self.assertIn("[System.IO.FileShare]::None", lock)
        self.assertNotIn("[System.IO.FileMode]::CreateNew", lock)

    def test_keepalive_health_requires_task_and_wsl_command(self):
        health = SCRIPT[SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Save-RecoveryFailureState")]
        self.assertIn("Get-ScheduledTask -TaskName \"PersonalServer-WSL-KeepAlive\"", health)
        self.assertIn("Test-WslGuestResponding", health)
        self.assertNotIn("& wsl.exe", health)

    def test_unreachable_wsl_defers_guest_probes_and_recovery_even_if_task_is_running(self):
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh, "PowerShell is required for the WSL recovery fixture")
        probes = SCRIPT[
            SCRIPT.index("function Test-WslGuestResponding") : SCRIPT.index("function Write-RecoveryEvent")
        ]
        action_needed = SCRIPT[
            SCRIPT.index("function Test-RecoveryActionNeeded") : SCRIPT.index("function Invoke-TargetedRecovery")
        ]
        fixture = r'''
$ErrorActionPreference = "Stop"
$WslDistribution = "Ubuntu-24.04"
function Get-ScheduledTask {
    param($TaskName)
    if ($TaskName -ne "PersonalServer-WSL-KeepAlive") { throw "unexpected task" }
    return @{State="Running"}
}
function Invoke-WslWithTimeout {
    param($Arguments, $Operation, [switch]$CaptureOutput)
    if (($Arguments -join " ") -eq "-d Ubuntu-24.04 --exec /bin/true") {
        $script:probes++
        return $script:guestResponding
    }
    if ($script:guestResponding -and $CaptureOutput -and $Operation -eq "K3s recovery service check") {
        return $script:serviceState
    }
    throw "unexpected dependent probe"
}
function Write-RecoveryEvent {
    param($Component, $Event, $Status)
    if ($Component -ne "keepalive" -or $Event -ne "wsl_guest_probe" -or $Status -ne "unavailable") {
        throw "unclassified WSL failure"
    }
}
$script:probes = 0
$script:guestResponding = $false
$health = Get-RecoveryHealth
if ($health.keepalive -ne "unhealthy") { throw "Running task hid an unreachable guest" }
foreach ($component in @("k3s", "portal", "nodeport", "tunnel")) {
    if ($health[$component] -ne "deferred") { throw "dependent health was not deferred" }
}
foreach ($component in @("k3s", "portal", "tunnel")) {
    if (Test-RecoveryActionNeeded $component) { throw "dependent recovery was not deferred" }
}
if ($probes -ne 4) { throw "unexpected number of guest probes" }
$script:guestResponding = $true
foreach ($state in @(
    @{value=$null; expected=$false},
    @{value="active"; expected=$false},
    @{value="activating"; expected=$false},
    @{value="inactive"; expected=$true},
    @{value="failed"; expected=$true}
)) {
    $script:serviceState = $state.value
    if ((Test-RecoveryActionNeeded "k3s") -ne $state.expected) {
        throw "K3s recovery did not require an explicitly inactive service"
    }
}
'''
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "wsl-guest-unreachable.ps1"
            script.write_text(probes + action_needed + fixture, encoding="utf-8")
            result = subprocess.run(
                [pwsh, "-NoProfile", "-File", str(script)], capture_output=True, text=True, timeout=20
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_wsl_health_and_recovery_commands_have_process_timeout(self):
        runner = SCRIPT
        recovery = SCRIPT[SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Install-ScheduledTask")]
        self.assertIn("$RecoveryCommandTimeoutSeconds = 20", SCRIPT)
        self.assertIn("WaitForExit($RecoveryCommandTimeoutSeconds * 1000)", runner)
        self.assertIn("$process.Kill()", runner)
        self.assertIn("return $false", runner)
        self.assertNotIn("& wsl.exe", recovery)

    def test_portal_health_is_deferred_without_changing_its_counters_when_k3s_is_unhealthy(self):
        health = SCRIPT[SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Save-RecoveryFailureState")]
        cycle = SCRIPT[SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-ScheduledTask")]
        self.assertIn('portal = "deferred"', health)
        self.assertIn('if ($health.k3s -eq "healthy")', health)
        self.assertIn('if ($health[$component] -eq "deferred")', cycle)
        self.assertLess(cycle.index('if ($health[$component] -eq "deferred")'), cycle.index("Register-RecoveryFailure $component"))
        self.assertNotIn("Reset-RecoveryFailure $component", cycle[cycle.index('if ($health[$component] -eq "deferred")') : cycle.index("Register-RecoveryFailure $component")])

    def test_recovery_attempt_budget_is_separate_from_health_failures_and_stops_after_three_attempts(self):
        state = SCRIPT[SCRIPT.index("function Save-RecoveryFailureState") : SCRIPT.index("function Invoke-TargetedRecovery")]
        targeted = SCRIPT[SCRIPT.index("function Invoke-TargetedRecovery") : SCRIPT.index("function Enter-RecoveryLock")]
        self.assertIn("$RecoveryAttemptCounts = @{}", SCRIPT)
        self.assertIn("health_failures", state)
        self.assertIn("recovery_attempts", state)
        self.assertIn("function Register-RecoveryAttempt", state)
        self.assertIn("if ($attemptCount -ge $RecoveryMaxAttempts)", state)
        self.assertIn("$RecoveryAttemptCounts[$Component] = 0", state)
        self.assertNotIn("Register-RecoveryAttempt", targeted)

    def test_alternating_daemons_reload_persisted_attempt_budget_before_recovery_actions(self):
        """Each lock owner must use the latest persisted budget, so actions stay capped at three."""
        loader = SCRIPT[
            SCRIPT.index("function Load-RecoveryFailureState") : SCRIPT.index("function Register-RecoveryFailure")
        ]
        attempt = SCRIPT[
            SCRIPT.index("function Register-RecoveryAttempt") : SCRIPT.index("function Test-RecoveryActionNeeded")
        ]
        cycle = SCRIPT[SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-ScheduledTask")]
        self.assertIn("$RecoveryMaxAttempts = 3", SCRIPT)
        self.assertIn("catch {", loader)
        self.assertIn("$RecoveryAttemptCounts = @{}", loader)
        self.assertIn("Load-RecoveryFailureState", cycle)
        self.assertLess(cycle.index("if ($null -eq $lockStream)"), cycle.index("Load-RecoveryFailureState"))
        self.assertLess(cycle.index("Load-RecoveryFailureState"), cycle.index("Get-RecoveryHealth"))
        self.assertLess(cycle.index("Register-RecoveryAttempt $component"), cycle.index("Invoke-TargetedRecovery $component"))
        self.assertLess(attempt.index("$RecoveryAttemptCounts[$Component] = $attemptCount + 1"), attempt.index("Save-RecoveryFailureState"))

    def test_unsaved_recovery_state_blocks_actions_and_retains_in_memory_attempt_budget(self):
        """A failed state save must not allow a stale reload to bypass the three-action limit."""
        save = SCRIPT[
            SCRIPT.index("function Save-RecoveryFailureState") : SCRIPT.index("function Load-RecoveryFailureState")
        ]
        cycle = SCRIPT[SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-ScheduledTask")]
        setup = cycle[: cycle.index("$health = Get-RecoveryHealth")]
        pre_actions = cycle[cycle.index("$health = Get-RecoveryHealth") : cycle.index("foreach ($component in $RecoveryComponents)")]
        self.assertIn("$RecoveryStateDirty = $false", SCRIPT)
        self.assertIn("return $true", save)
        self.assertIn("return $false", save)
        self.assertIn("$script:RecoveryStateDirty = $true", save)
        self.assertIn("$script:RecoveryStateDirty = $false", save)
        self.assertNotIn("Save-RecoveryFailureState", setup)
        self.assertIn("if ($RecoveryStateDirty)", pre_actions)
        self.assertIn("return", pre_actions)
        self.assertLess(
            cycle.index("if ($RecoveryStateDirty) {", cycle.index("$health = Get-RecoveryHealth")),
            cycle.index("Invoke-TargetedRecovery $component"),
        )

    def test_dirty_daemon_never_overwrites_newer_persisted_attempt_state(self):
        """A dirty daemon must fail closed rather than save stale counters over another daemon's state."""
        cycle = SCRIPT[SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-ScheduledTask")]
        health_index = cycle.index("$health = Get-RecoveryHealth")
        dirty_branch = cycle[
            cycle.index("if ($RecoveryStateDirty) {", health_index) : cycle.index("foreach ($component in $RecoveryComponents)")
        ]
        self.assertIn("retaining in-memory counters", dirty_branch)
        self.assertIn("return", dirty_branch)
        self.assertNotIn("Load-RecoveryFailureState", dirty_branch)
        self.assertNotIn("Save-RecoveryFailureState", dirty_branch)
        self.assertIn("skipping automated recovery actions this cycle", cycle)

    def test_bootstrap_path_keeps_its_original_unbounded_wsl_command(self):
        startup = SCRIPT[SCRIPT.index("function Invoke-WslCommand") : SCRIPT.index("function Test-CloudflareTunnelRunning")]
        self.assertIn("& wsl.exe -d $WslDistribution bash -lc", startup)
        self.assertNotIn("Invoke-WslWithTimeout", startup)

    def test_recovery_attempt_is_reserved_after_action_needed_check_and_before_targeted_action(self):
        needed = SCRIPT
        targeted = SCRIPT[SCRIPT.index("function Invoke-TargetedRecovery") : SCRIPT.index("function Enter-RecoveryLock")]
        cycle = SCRIPT[SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-ScheduledTask")]
        self.assertNotIn("Register-RecoveryAttempt", targeted)
        self.assertIn("function Test-RecoveryActionNeeded", needed)
        self.assertIn('Get-ScheduledTask -TaskName "PersonalServer-WSL-KeepAlive"', needed)
        self.assertIn('"systemctl", "is-active", "--quiet", "k3s"', needed)
        self.assertNotIn('Get-ScheduledTask -TaskName "PersonalServer-WSL-KeepAlive"', targeted)
        self.assertIn("if (-not (Test-RecoveryActionNeeded $component))", cycle)
        self.assertLess(cycle.index("if (-not (Test-RecoveryActionNeeded $component))"), cycle.index("Register-RecoveryAttempt $component"))
        self.assertLess(cycle.index("Register-RecoveryAttempt $component"), cycle.index("Invoke-TargetedRecovery $component"))

    def test_tunnel_probe_uses_timeout_runner_without_writing_process_command_line(self):
        tunnel = SCRIPT[SCRIPT.index("function Test-CloudflareTunnelRunning") : SCRIPT.index("function Test-CloudflareTunnelService")]
        health = SCRIPT[SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Save-RecoveryFailureState")]
        expected_probe = "pgrep -af '$CloudflareTunnelProcessPattern' >/dev/null"
        self.assertIn("Invoke-WslWithTimeout", tunnel)
        self.assertIn(expected_probe, tunnel)
        self.assertIn("Test-CloudflareTunnelRunning", health)

    def test_public_portal_health_probe_uses_a_bounded_wsl_curl_request(self):
        """A missing or unbounded public probe cannot detect an active disconnected Tunnel."""
        public_health = SCRIPT[
            SCRIPT.index("function Test-CloudflareTunnelRunning")
            : SCRIPT.index("function Get-RecoveryHealth")
        ]

        self.assertIn("function Test-PublicPortalHealth", public_health)
        self.assertIn("Invoke-WslWithTimeout", public_health)
        self.assertIn(
            '"curl", "--silent", "--show-error", "--output", "/dev/null", "--write-out", "%{http_code}", "--max-time", "15", "https://len.pe.kr/health"',
            public_health,
        )
        self.assertIn('$status -eq "200"', public_health)
        self.assertNotIn('"--location"', public_health)
        self.assertIn(' -Operation "Public Portal health probe"', public_health)

    def test_tunnel_health_requires_nodeport_and_public_health_after_local_tunnel_checks(self):
        """A healthy service/process alone must not hide a disconnected public Tunnel."""
        health = SCRIPT[
            SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Save-RecoveryFailureState")
        ]
        nodeport_gate = 'if ($health.nodeport -eq "healthy") {'
        tunnel_condition = (
            'if ((Test-CloudflareTunnelService) -and (Test-CloudflareTunnelRunning) '
            '-and $publicHealthPassed) {'
        )

        self.assertIn(nodeport_gate, health)
        self.assertIn(tunnel_condition, health)
        self.assertIn('$health.tunnel = "healthy"', health)
        self.assertLess(health.index('$health.nodeport = "healthy"'), health.index(nodeport_gate))
        self.assertLess(health.index(nodeport_gate), health.index(tunnel_condition))

    def test_nodeport_failure_defers_tunnel_without_alert_or_recovery_action(self):
        """A local NodePort fault must not consume the Tunnel alert or restart budget."""
        health = SCRIPT[
            SCRIPT.index("function Get-RecoveryHealth") : SCRIPT.index("function Save-RecoveryFailureState")
        ]
        notifier = SCRIPT[
            SCRIPT.index("function Update-TunnelTelegramNotification")
            : SCRIPT.index("function Test-CloudflareTunnelRunning")
        ]
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-EmergencyRebootTask")
        ]
        nodeport_gate = 'if ($health.nodeport -eq "healthy") {'

        self.assertIn('tunnel = "deferred"', health)
        self.assertIn(nodeport_gate, health)
        self.assertLess(health.index(nodeport_gate), health.index('$health.tunnel = "unhealthy"'))
        self.assertIn('if ($TunnelHealth -eq "deferred") {', notifier)
        self.assertLess(notifier.index('if ($TunnelHealth -eq "deferred") {'), notifier.index('if ($TunnelHealth -eq "healthy") {'))
        self.assertLess(cycle.index('if ($health[$component] -eq "deferred")'), cycle.index("Register-RecoveryFailure $component"))
        self.assertLess(cycle.index('if ($health[$component] -eq "deferred")'), cycle.index("Invoke-TargetedRecovery $component"))

    def test_recovery_cycle_rechecks_stale_failures_before_reserving_attempts(self):
        functions = (
            SCRIPT[SCRIPT.index("function Test-PortalNodePort") : SCRIPT.index("function Write-RecoveryEvent")]
            + SCRIPT[SCRIPT.index("function Register-RecoveryFailure") : SCRIPT.index("function Start-InitialKeepAlive")]
            + SCRIPT[SCRIPT.index("function Get-RecoveryActionName") : SCRIPT.index("function Enter-RecoveryLock")]
            + SCRIPT[SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-EmergencyRebootTask")]
        )
        fixture = r'''
$ErrorActionPreference = "Stop"
$RecoveryComponents = @("portal", "tunnel")
$RecoveryFailureThreshold = 2
$RecoveryMaxAttempts = 3
$RecoveryFailureCounts = @{}
$RecoveryAttemptCounts = @{}
$rollouts = $restarts = 0
function Enter-RecoveryLock { return $true }
function Exit-RecoveryLock {}
function Assert-HaLegacyAllowed {}
function Load-RecoveryFailureState {}
function Save-RecoveryFailureState { return $true }
function Write-Info {}
function Write-RecoveryEvent {
    param($Component, $Event, $Status, $Action)
    if ($Event -eq "recovery_dispatch") { $script:dispatch[$Component] = $Status }
}
function Update-TunnelTelegramNotification {}
function Get-RecoveryHealth { return @{k3s="healthy"; portal="unhealthy"; tunnel="unhealthy"} }
function Test-WslGuestResponding { return $true }
function Test-CloudflareTunnelService { return $service }
function Test-CloudflareTunnelRunning { return $processRunning }
function Test-PublicPortalHealth { return $public }
function Start-CloudflareTunnel {
    param([switch]$ForceRestart)
    if (-not $ForceRestart) { throw "expected bounded restart" }
    $script:restarts++
    return $true
}
function Invoke-WslWithTimeout {
    param($Arguments, $Operation, [switch]$CaptureOutput)
    switch ($Operation) {
        "Portal NodePort probe" { return $nodeport }
        "Portal recovery deployment check" {
            if (-not $CaptureOutput -or $Arguments[-1] -notlike "jsonpath=*") { throw "expected projection" }
            return $snapshot
        }
        "Portal rollout restart" { $script:rollouts++; return $false }
        default { throw "unexpected action $Operation" }
    }
}
$dispatch = @{}
$nodeport = $service = $processRunning = $public = $true
$down = '7|7|||1|1|1|||False|True|NewReplicaSetAvailable'
$snapshot = $down
[void](Invoke-RecoveryCycle)
if ($rollouts -or $restarts) { throw "first failure dispatched" }
foreach ($snapshot in @(
    $false, '', '7|7', '7|7|||0|1|1|||False|True|NewReplicaSetAvailable',
    '8|7|||1|1|1|||False|True|NewReplicaSetAvailable',
    '7|7|deleting||1|1|1|||False|True|NewReplicaSetAvailable',
    '7|7||true|1|1|1|||False|True|NewReplicaSetAvailable',
    '7|7|||1|1|0|||False|True|NewReplicaSetAvailable',
    '7|7|||1|1|1|||False|True|ReplicaSetUpdated',
    '7|7|||1|1|1|1|1|True|True|NewReplicaSetAvailable'
)) {
    [void](Invoke-RecoveryCycle)
    if ($dispatch.Count -or $RecoveryAttemptCounts.Count) { throw "stale failure dispatched: $snapshot" }
}
$nodeport = $public = $false
[void](Invoke-RecoveryCycle)
if ($dispatch.Count -or $RecoveryAttemptCounts.Count) { throw "dependency failure consumed budget" }
$nodeport = $true
$snapshot = $down
[void](Invoke-RecoveryCycle)
if ($dispatch.portal -ne "failed" -or $dispatch.tunnel -ne "accepted") { throw "incorrect dispatch status" }
$public = $true
$processRunning = $false
[void](Invoke-RecoveryCycle)
$service = $false
$processRunning = $true
[void](Invoke-RecoveryCycle)
[void](Invoke-RecoveryCycle)
if ($rollouts -ne 3 -or $restarts -ne 3) { throw "incorrect action counts $rollouts/$restarts" }
'''
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "recovery.ps1"
            script.write_text(functions + fixture, encoding="utf-8")
            result = subprocess.run(
                ["pwsh", "-NoProfile", "-File", str(script)], capture_output=True, text=True, timeout=20
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_public_only_tunnel_failure_uses_existing_threshold_then_forces_restart(self):
        """A disconnected public path must take the same bounded Tunnel restart path as a local failure."""
        action_needed = SCRIPT[
            SCRIPT.index("function Test-RecoveryActionNeeded") : SCRIPT.index("function Invoke-TargetedRecovery")
        ]
        targeted = SCRIPT[
            SCRIPT.index("function Invoke-TargetedRecovery") : SCRIPT.index("function Enter-RecoveryLock")
        ]
        start_tunnel = SCRIPT[
            SCRIPT.index("function Start-CloudflareTunnel") : SCRIPT.index("function Update-HostMetrics")
        ]
        cycle = SCRIPT[
            SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-EmergencyRebootTask")
        ]

        self.assertIn("if (-not (Test-PortalNodePort))", action_needed)
        self.assertIn("(Test-PublicPortalHealth)", action_needed)
        self.assertIn('return (Start-CloudflareTunnel -ForceRestart)', targeted)
        self.assertIn('function Start-CloudflareTunnel([switch]$ForceRestart)', start_tunnel)
        self.assertIn('if (-not $ForceRestart) {', start_tunnel)
        self.assertIn("Cloudflare Tunnel service restart", start_tunnel)
        self.assertLess(cycle.index("Register-RecoveryFailure $component"), cycle.index("Test-RecoveryActionNeeded $component"))
        self.assertLess(cycle.index("Test-RecoveryActionNeeded $component"), cycle.index("Register-RecoveryAttempt $component"))
        self.assertIn("$RecoveryFailureThreshold = 2", SCRIPT)
        self.assertIn("$RecoveryMaxAttempts = 3", SCRIPT)

    def test_supervisor_continues_startup_when_initial_host_metrics_update_fails(self):
        """Telemetry failure must not suppress boot delay, bootstrap, or Daemon supervision."""
        supervisor = SCRIPT[
            SCRIPT.index("function Start-Supervisor") : SCRIPT.index("function Enter-DaemonLock")
        ]
        metrics_isolation = (
            'try {\n'
            '            Update-HostMetrics\n'
            '        } catch {\n'
            '            Write-Info "Initial host metrics update failed; continuing startup."\n'
            '        }'
        )

        self.assertIn(metrics_isolation, supervisor)
        self.assertLess(supervisor.index(metrics_isolation), supervisor.index("Start-PersonalServerStack"))
        self.assertLess(supervisor.index("Start-PersonalServerStack"), supervisor.index("Start-Process"))

    def test_initial_keepalive_only_starts_ready_task_with_persisted_attempt(self):
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh)
        function = SCRIPT[SCRIPT.index("function Start-InitialKeepAlive") : SCRIPT.index("function Get-RecoveryActionName")]
        fixture = r'''
$ErrorActionPreference = "Stop"
$KeepAliveTaskName = "PersonalServer-WSL-KeepAlive"
function Get-ScheduledTask {
    param($TaskName)
    if ($TaskName -ne $KeepAliveTaskName) { throw "wrong task" }
    if ($case.state) { return @{State=$case.state} }
}
function Load-RecoveryFailureState {
    $script:events.Add("load")
    if ($case.loadDirty) { $script:RecoveryStateDirty = $true }
}
function Register-RecoveryAttempt {
    param($Component)
    if ($Component -ne "keepalive") { throw "wrong budget" }
    $script:events.Add("reserve")
    if ($case.saveDirty) { $script:RecoveryStateDirty = $true }
    return (-not $case.capped)
}
function Start-ScheduledTask {
    param($TaskName)
    if ($TaskName -ne $KeepAliveTaskName) { throw "wrong task" }
    $script:events.Add("start")
    if ($case.startFails) { throw "fixture scheduler error" }
}
function Write-RecoveryEvent {
    param($Component, $Event, $Status, $Action)
    $script:events.Add($Status)
}
$cases = @(
    @{state="Ready"; expected="load,reserve,requested,start,dispatched"},
    @{state="Ready"; loadDirty=$true; expected="load"},
    @{state="Ready"; saveDirty=$true; expected="load,reserve"},
    @{state="Ready"; capped=$true; expected="load,reserve"},
    @{state="Ready"; startFails=$true; expected="load,reserve,requested,start,failed"},
    @{state="Running"; expected=""},
    @{state="Queued"; expected=""},
    @{state="Disabled"; expected=""},
    @{state=$null; expected=""}
)
foreach ($case in $cases) {
    $script:RecoveryStateDirty = $false
    $script:events = [System.Collections.Generic.List[string]]::new()
    Start-InitialKeepAlive
    if (($events -join ",") -ne $case.expected) {
        throw "KeepAlive startup mismatch: $($events -join ',')"
    }
}
'''
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "startup-keepalive.ps1"
            script.write_text(function + fixture)
            result = subprocess.run(
                [pwsh, "-NoProfile", "-File", str(script)], capture_output=True, text=True, timeout=20
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_bootstrap_requires_docker_and_caddy_before_launching_tunnel(self):
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh, "PowerShell is required for startup readiness verification")
        startup = SCRIPT[SCRIPT.index("function Wait-StartupReadiness") : SCRIPT.index("function Get-RecoveryHealth")]
        fixture = r'''
$ErrorActionPreference = "Stop"
$StartupReadinessPollSeconds = 5
function Assert-HaLegacyAllowed {}
function Write-Info {}
function Write-RecoveryEvent {}
function Start-Sleep { $script:events.Add("wait") }
function Invoke-WslWithTimeout {
    param($Arguments, $Operation, [switch]$CaptureOutput)
    if ($CaptureOutput) {
        if (($Arguments[2..5] -join ",") -cne "--exec,curl,--noproxy,*" -or
            $Arguments -notcontains "len.pe.kr:443:127.0.0.1" -or
            $Arguments -notcontains "https://len.pe.kr/health") {
            throw "Caddy probe must directly execute curl with the literal proxy bypass and local Portal route"
        }
        $script:events.Add("caddy")
        if (++$script:caddyProbes -le $script:caddyFailures) { return "502" }
        return "200"
    }
    $script:events.Add("docker")
    return (++$script:dockerProbes -gt $script:dockerFailures)
}
function Invoke-WslCommand { $script:events.Add("stack") }
function Start-CloudflareTunnel { $script:events.Add("tunnel"); return $true }
$cases = @(
    @{ dockerFailures = 0; caddyFailures = 0; timeout = 120; expected = "docker,stack,caddy,tunnel" },
    @{ dockerFailures = 1; caddyFailures = 1; timeout = 120; expected = "docker,wait,docker,stack,caddy,wait,caddy,tunnel" },
    @{ dockerFailures = 1; caddyFailures = 0; timeout = 0; expected = "docker,blocked" },
    @{ dockerFailures = 0; caddyFailures = 1; timeout = 0; expected = "docker,stack,caddy,blocked" }
)
foreach ($case in $cases) {
    $script:events = [System.Collections.Generic.List[string]]::new()
    $script:dockerProbes = $script:caddyProbes = 0
    $script:dockerFailures = $case.dockerFailures
    $script:caddyFailures = $case.caddyFailures
    $StartupReadinessTimeoutSeconds = $case.timeout
    try { Start-PersonalServerStack } catch {
        if ($_.Exception.Message -notlike "*did not become ready during startup.") { throw }
        $script:events.Add("blocked")
    }
    if (($events -join ",") -ne $case.expected) {
        throw "Startup order mismatch: $($events -join ',')"
    }
}
'''
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "startup-readiness.ps1"
            script.write_text(startup + fixture)
            result = subprocess.run(
                [pwsh, "-NoProfile", "-File", str(script)], capture_output=True, text=True, timeout=20
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_bootstrap_suppresses_tunnel_recovery_boolean_result(self):
        startup = SCRIPT[SCRIPT.index("function Start-PersonalServerStack") : SCRIPT.index("function Get-RecoveryHealth")]
        self.assertIn("[void](Start-CloudflareTunnel)", startup)

    def test_recovery_cycle_skips_the_fourth_action_before_invoking_targeted_recovery(self):
        budget = SCRIPT
        cycle = SCRIPT[SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-ScheduledTask")]
        self.assertIn("function Test-RecoveryAttemptAvailable", budget)
        self.assertIn("if ($attemptCount -ge $RecoveryMaxAttempts)", budget)
        self.assertIn("if (-not (Test-RecoveryAttemptAvailable $component))", cycle)
        self.assertLess(
            cycle.index("if (-not (Test-RecoveryAttemptAvailable $component))"),
            cycle.index("Invoke-TargetedRecovery $component"),
        )

    def test_reserved_attempt_survives_targeted_action_exception_before_the_next_cycle(self):
        cycle = SCRIPT[SCRIPT.index("function Invoke-RecoveryCycle") : SCRIPT.index("function Install-ScheduledTask")]
        self.assertIn("Register-RecoveryAttempt $component", cycle)
        self.assertLess(cycle.index("Register-RecoveryAttempt $component"), cycle.index("Invoke-TargetedRecovery $component"))
        self.assertIn("finally {", cycle)
        self.assertIn("Exit-RecoveryLock $lockStream", cycle)

    def test_k3s_and_cutover_validate_and_preserve_the_opt_in_bridge_override(self):
        """Recovery must not recreate dependencies without their K3s bridge ports."""
        self.assertIn("validate_docker_bridge_gateway", WSL_SCRIPT)
        self.assertIn("DOCKER_BRIDGE_GATEWAY", WSL_SCRIPT)
        self.assertIn("docker network inspect bridge", WSL_SCRIPT)
        self.assertIn("docker-compose.portal-bridge.yml", WSL_SCRIPT)
        self.assertIn("-f \"$PORTAL_BRIDGE_COMPOSE_FILE\"", WSL_SCRIPT)
        self.assertIn("--no-deps --force-recreate $compose_services", WSL_SCRIPT)

    def test_compose_mode_does_not_require_or_export_the_bridge_override(self):
        """Ordinary Compose recovery stays independent of the cutover-only gateway."""
        runtime = WSL_SCRIPT[WSL_SCRIPT.index("start_runtime_services() {") :]
        compose_body = runtime[runtime.index("compose)") : runtime.index("cutover)")]
        self.assertNotIn("PORTAL_BRIDGE_COMPOSE_FILE", compose_body)
        self.assertNotIn("DOCKER_BRIDGE_GATEWAY", compose_body)

    def test_compose_bootstrap_builds_only_caddy_before_starting_the_full_stack(self):
        """A Caddyfile update must not rebuild every Compose service at Windows startup."""
        runtime = WSL_SCRIPT[WSL_SCRIPT.index("start_runtime_services() {") :]
        compose_body = runtime[runtime.index("compose)") : runtime.index("cutover)")]
        caddy_build = "docker compose -f docker-compose.yml -f docker-compose.n100.yml build caddy"
        full_stack_services = "portal-web homeops-executor system-agent crawler-worker youtube-memo book-memo car-care-worker caddy"

        self.assertIn(caddy_build, compose_body)
        self.assertLess(compose_body.index(caddy_build), compose_body.index(full_stack_services))
        self.assertNotIn("up -d --build " + "\\", compose_body)

    def test_k3s_bootstrap_recreates_dependencies_with_validated_bridge_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            (data / "portal-runtime.mode").write_text("k3s\n", encoding="utf-8")
            bridge = root / "docker-compose.portal-bridge.yml"
            bridge.write_text("services: {}\n", encoding="utf-8")
            calls = root / "calls"
            fake_bin = root / "bin"
            fake_bin.mkdir()
            (fake_bin / "docker").write_text(
                "#!/bin/sh\n"
                f"printf '%s|%s\\n' \"${{DOCKER_BRIDGE_GATEWAY:-unset}}\" \"$*\" >> '{calls}'\n"
                "if [ \"$1\" = network ] && [ \"$2\" = inspect ]; then echo 172.17.0.1; fi\n",
                encoding="utf-8",
            )
            write_fixture(fake_bin / "sudo", secret_reader_fixture(), executable=True)
            (fake_bin / "curl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            for tool in fake_bin.iterdir():
                tool.chmod(0o700)

            result = subprocess.run(
                ["bash", str(bootstrap_fixture(root)), str(root)],
                env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"], "HOME": str(root)},
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            recorded = calls.read_text(encoding="utf-8")
            self.assertIn(f"-f {bridge}", recorded)
            self.assertIn("172.17.0.1|compose", recorded)
            self.assertIn("up -d --no-build --pull never --no-deps caddy", recorded)
            self.assertNotIn("up -d --build", recorded)
            self.assertNotIn("portal-web", recorded)

    def test_k3s_book_memo_resolves_service_endpoint_before_caddy_recreation(self):
        """K3s Books must never recreate Caddy with the Docker rollback hostname."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data").mkdir()
            (root / "data" / "portal-web-state").mkdir()
            (root / "data" / "portal-web-state" / "homeops.sqlite3").write_text("fixture\n", encoding="utf-8")
            calls = root / "calls"
            fake_bin = root / "bin"
            fake_bin.mkdir()
            (fake_bin / "python3").write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' crawler-worker=compose youtube-memo=compose book-memo=k3s\n",
                encoding="utf-8",
            )
            (fake_bin / "docker").write_text(
                "#!/bin/sh\n"
                f"printf 'docker upstream=%s args=%s\\n' \"${{BOOK_MEMO_UPSTREAM:-unset}}\" \"$*\" >> '{calls}'\n",
                encoding="utf-8",
            )
            (fake_bin / "sudo").write_text(
                "#!/bin/sh\n"
                "case \"$*\" in\n"
                "  *'deployment/book-memo'*'.spec.replicas'*) printf '1\\n' ;;\n"
                "  *'deployment/book-memo'*'.status.readyReplicas'*) printf '1\\n' ;;\n"
                "  *'deployment/book-memo'*'.status.availableReplicas'*) printf '1\\n' ;;\n"
                "  *'rollout status deployment/book-memo'*) exit 0 ;;\n"
                "  *'service/book-memo'*'.spec.selector.app\\.kubernetes\\.io/name'*) printf 'book-memo\\n' ;;\n"
                "  *'service/book-memo'*'.spec.clusterIP'*) printf '192.0.2.10\\n' ;;\n"
                "  *'service/book-memo'*'.spec.ports[0].port'*) printf '8003\\n' ;;\n"
                "  *'service/book-memo'*'.spec.ports[0].targetPort'*) printf 'http\\n' ;;\n"
                "  *'endpoints/book-memo'*'.addresses[*].ip'*) printf '198.51.100.10\\n' ;;\n"
                "  *'endpoints/book-memo'*'.ports[*].port'*) printf '8003\\n' ;;\n"
                "  *'pvc/book-memo-data'*) printf 'Bound\\n' ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            (fake_bin / "curl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            for tool in fake_bin.iterdir():
                tool.chmod(0o755)

            result = subprocess.run(
                ["bash", str(bootstrap_fixture(root)), str(root)],
                env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"], "HOME": str(root)},
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(
                result.returncode,
                0,
                result.stderr + result.stdout + "\n" + calls.read_text(encoding="utf-8"),
            )
            caddy = [line for line in calls.read_text(encoding="utf-8").splitlines() if "caddy" in line]
            self.assertEqual(len(caddy), 1)
            self.assertIn("up -d --build --no-deps caddy", caddy[0])
            self.assertIn("upstream=192.0.2.10:8003", caddy[0])
            self.assertNotIn("book-memo", caddy[0])

    def test_bootstrap_resolves_both_memo_upstreams_before_caddy_recreation(self):
        runtime = WSL_SCRIPT[WSL_SCRIPT.index("start_runtime_services() {") :]

        self.assertIn("resolve_book_memo_caddy_upstream", WSL_SCRIPT)
        self.assertIn("resolve_youtube_memo_caddy_upstream", WSL_SCRIPT)
        self.assertLess(
            runtime.index("resolve_book_memo_caddy_upstream"),
            runtime.index("up -d --build --no-deps caddy"),
        )
        self.assertLess(
            runtime.index("resolve_youtube_memo_caddy_upstream"),
            runtime.index("up -d --build --no-deps caddy"),
        )


class WindowsVmBootTests(unittest.TestCase):
    def test_boot_only_starts_enrolled_guests_in_standby_first_order(self):
        pwsh = shutil.which('pwsh')
        self.assertIsNotNone(pwsh, 'PowerShell is required for the Windows boot script contract')
        startup = ROOT / 'infra/k8s/ha_control/windows-vm-boot.ps1'
        test_script = r'''
param([string]$Startup, [string]$PinA, [string]$PinB)
$ErrorActionPreference = 'Stop'
$first = [guid]'00000000-0000-0000-0000-000000000001'
$second = [guid]'00000000-0000-0000-0000-000000000002'
$unrelated = [guid]'00000000-0000-0000-0000-000000000003'
$inventory = @(
    [pscustomobject]@{Id=$first;Generation=2;AutomaticStartAction='Nothing';AutomaticStopAction='TurnOff';State='Off'}
    [pscustomobject]@{Id=$second;Generation=2;AutomaticStartAction='Nothing';AutomaticStopAction='TurnOff';State='Saved'}
    [pscustomobject]@{Id=$unrelated;Generation=2;AutomaticStartAction='Nothing';AutomaticStopAction='TurnOff';State='Off'}
)
$calls = [Collections.Generic.List[string]]::new()
function Get-VM {
    [CmdletBinding()] param([guid]$Id)
    if ($PSBoundParameters.ContainsKey('Id')) { $inventory | Where-Object Id -eq $Id }
    else { $inventory }
}
function Start-VM {
    [CmdletBinding()] param($VM)
    $calls.Add($VM.Id.ToString())
    $VM.State = 'Running'
}
$observed = & $Startup -VmAIdSha256 $PinA -VmBIdSha256 $PinB | ConvertFrom-Json
if ($observed.mode -ne 'observe' -or $calls.Count -ne 0) { throw 'observe_must_not_start' }
try {
    & $Startup -VmAIdSha256 $PinA -VmBIdSha256 ('0'*64) -StartGuests | Out-Null
    throw 'missing_guest_was_accepted'
} catch {
    if ($_.Exception.Message -ne 'n100_boot_vm_identity_unverified') { throw }
}
if ($calls.Count -ne 0) { throw 'started_before_validating_both_guests' }
$result = & $Startup -VmAIdSha256 $PinA -VmBIdSha256 $PinB -StartGuests | ConvertFrom-Json
& $Startup -VmAIdSha256 $PinA -VmBIdSha256 $PinB -StartGuests | Out-Null
@{calls=@($calls.ToArray()); unrelated=$inventory[2].State; result=$result}|ConvertTo-Json -Depth 4 -Compress
'''
        pins = [hashlib.sha256(f'00000000-0000-0000-0000-{i:012d}'.encode()).hexdigest()
                for i in (1, 2)]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'test-vm-boot.ps1'
            fixture.write_text(test_script)
            result = subprocess.run([pwsh, '-NoProfile', '-NonInteractive', '-File', str(fixture),
                                     str(startup), *pins], capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads(result.stdout)
        self.assertEqual([x[-1] for x in state['calls']], ['2', '1'])
        self.assertEqual(state['unrelated'], 'Off')
        self.assertEqual(state['result'], {'a':'Running','b':'Running','mode':'guests_started',
                                          'database_authority':'separate_admission_required'})


REBOOT_SCRIPT = ROOT / "infra/k8s/tools/windows-observation-reboots.ps1"

REBOOT_FIXTURE = """
$ErrorActionPreference = 'Stop'
function Get-WinEvent($FilterHashtable, [switch]$Oldest) {
    if ($FilterHashtable.EndTime.Kind -ne 'Local') { throw 'Expected host local time' }
    if (!$Oldest -or $FilterHashtable.LogName -ne 'System' -or
        ($FilterHashtable.EndTime - $FilterHashtable.StartTime).TotalDays -ne 4) {
        throw 'Unexpected log query'
    }
    $events
}
function Event($seconds, $id, $reason='0x81000000', $action='다시 시작') {
    $providers = @{1074='User32'; 6006='EventLog'; 12='Microsoft-Windows-Kernel-General';
                   41='Microsoft-Windows-Kernel-Power'; 6008='EventLog'}
    [pscustomobject]@{
        ProviderName=$providers[$id]
        Id=$id
        TimeCreated=([datetime]'2026-12-28T05:42:23Z').AddSeconds($seconds)
        Properties=@(0,0,0,@{Value=$reason},@{Value=$action})
    }
}
"""


class WindowsObservationRebootsTests(unittest.TestCase):
    def test_publisher_is_bounded_and_guarded_before_daemon(self):
        block = SCRIPT.split("        Invoke-PostBootRecoveryCheck\n", 1)[1].split("$rapidFailureCount = 0", 1)[0]
        self.assertIn("Invoke-LegacyBootstrapAdmission {", block)
        self.assertLess(block.index("Invoke-LegacyBootstrapAdmission"), block.index("-Publish"))
        self.assertIn("$publisher.WaitForExit(30000)", block)
        self.assertIn("$publisher.Kill()", block)
        self.assertIn("} catch {", block)
        self.assertNotIn("throw", block.split("} catch {")[-1])

    def test_publication_is_opt_in_and_scoped(self):
        source = REBOOT_SCRIPT.read_text(encoding="utf-8-sig")
        self.assertTrue(REBOOT_SCRIPT.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertIn("if ($Publish) { Publish-PlannedReboots $json }", source)
        self.assertIn("namespace = 'monitoring'; name = 'slo-planned-reboots'", source)
        self.assertIn("'events.json' = $Json", source)
        self.assertIn("timeout -k 2s 15s sudo -n k3s kubectl -n monitoring", source)
        self.assertIn("WaitForExit(20000)", source)

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell required")
    def test_system_log_sequences(self):
        triplet = "Event 0 1074; Event 3 6006; Event 23 12"
        first = ["2026-12-28T05:42:23Z", "2026-12-28T05:42:46Z"]
        second = ["2026-12-28T05:43:23Z", "2026-12-28T05:44:10Z"]
        cases = [
            ("", []),
            (triplet, [first]),
            (triplet + "; Event 60 1074 0x80020010 restart; Event 89 6006; Event 107 12",
             [first, second]),
            ("Event 0 1074; Event 3 6006; Event 120 12", [[first[0], "2026-12-28T05:44:23Z"]]),
            ("Event 0 1074; Event 3 6006; Event 121 12", []),
            ("Event 0 1074; Event 23 12", []),
            ("Event 0 1074; Event 3 6006; Event 2 12", []),
            ("Event 0 1074; Event 3 6006; Event 4 6006; Event 23 12", []),
            ("Event 0 1074; Event 3 6006; Event 4 41; Event 23 12", []),
            ("Event 0 1074; Event 1 1074 0x0; Event 3 6006; Event 23 12", []),
            (triplet + "; Event 34 6008", []),
            (triplet + "; Event 25 41", []),
        ]
        for detail in ("0x0", "0x8100000", "0x81000000x", "0x81000000 shutdown",
                       "0x81000000 unknown"):
            cases.append((f"Event 0 1074 {detail}; Event 3 6006; Event 23 12", []))
        commands = [REBOOT_FIXTURE]
        for events, _ in cases:
            commands.append(f"$events = @({events}); & ./infra/k8s/tools/windows-observation-reboots.ps1")
        output = subprocess.check_output(
            ["pwsh", "-NoProfile", "-Command", "\n".join(commands)], cwd=ROOT, text=True, timeout=30,
        )
        self.assertEqual([json.loads(line) for line in output.splitlines()], [case[1] for case in cases])


if __name__ == "__main__":
    unittest.main()
