import codecs
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WATCHDOG = ROOT / "scripts/windows-mt4-watchdog.ps1"


class Mt4WatchdogTests(unittest.TestCase):
    def run_fixture(self, commands):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "check.ps1"
            fixture.write_text(
                "$ErrorActionPreference = 'Stop'\n. ./scripts/windows-mt4-watchdog.ps1\n"
                + commands, encoding="utf-8-sig"
            )
            result = subprocess.run(
                ["pwsh", "-NoProfile", "-File", str(fixture)], cwd=ROOT,
                text=True, capture_output=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")

    def test_process_and_profile_matching(self):
        self.assertTrue(WATCHDOG.read_bytes().startswith(codecs.BOM_UTF8))
        self.run_fixture(r"""
$env:APPDATA = $PSScriptRoot
function Get-Process { $script:terminals }
$action = @{ Execute = '/fixture/terminal.exe' }
function Get-ScheduledTask { @{ Actions = @($script:action) } }
function Get-Date { [datetime]'2026-01-01T12:00:00' }
function Assert-Observation($expected) {
    $s = Get-Mt4Observation
    if ("$($s.process) $($s.broker) $($s.trading)" -ne $expected) { throw "Expected $expected got $($s.process) $($s.broker) $($s.trading)" }
}
Assert-Observation 'down unknown unknown'
$terminal = @{ ProcessName = 'terminal'; Path = '/fixture/terminal.exe'; StartTime = [datetime]'2026-01-01T11:55:00' }
$terminals = @($terminal, $terminal)
Assert-Observation 'unknown unknown unknown'
$terminals = @($terminal, @{ ProcessName = 'terminal'; Path = '/other/terminal.exe' })
Assert-Observation 'up unknown unknown'
$action.Execute = '/absent/terminal.exe'
Assert-Observation 'down unknown unknown'
$action.Execute = '/wrapper'
Assert-Observation 'unknown unknown unknown'
$terminals = @($terminal)
Assert-Observation 'unknown unknown unknown'
$action.Execute = '/fixture/terminal.exe'
Assert-Observation 'up unknown unknown'
$profileDir = Join-Path $env:APPDATA ('MetaQuotes/Terminal/' + ('a' * 32))
$null = New-Item -ItemType Directory -Path "$profileDir/logs" -Force
Set-Content "$profileDir/origin.txt" '/other' -Encoding Unicode
Set-Content "$profileDir/logs/20260101.log" @(
    "0 11:54:59.123 Automated trading disabled"
    "0 11:56:00.001 '123': connect failed [No connection]"
    "0 11:57:00.054 Expert sample: Automated trading enabled"
    "0 12:01:00.000 Automated trading disabled"
) -Encoding Unicode
Assert-Observation 'up unknown unknown'
Set-Content "$profileDir/origin.txt" '/fixture' -Encoding Unicode
Assert-Observation 'up down unknown'
Add-Content "$profileDir/logs/20260101.log" @(
    "0 11:58:00.000 '123': login on Demo through Access"
    "0 11:59:00.000 Automated trading disabled"
) -Encoding Unicode
Assert-Observation 'up up down'
$noBom = [Text.Encoding]::Unicode.GetBytes("0 11:58:00.000 '123': disconnected`n0 11:59:00.000 '456': authorized on Demo`n0 11:59:30.000 Automated trading enabled`n")
[IO.File]::WriteAllBytes("$profileDir/logs/20260101.log", $noBom)
Assert-Observation 'up unknown up'
$duplicate = Join-Path $env:APPDATA ('MetaQuotes/Terminal/' + ('b' * 32))
$null = New-Item -ItemType Directory -Path $duplicate
Set-Content "$duplicate/origin.txt" '/fixture' -Encoding Unicode
Assert-Observation 'up unknown unknown'
function Get-Process { throw 'inaccessible' }
Assert-Observation 'unknown unknown unknown'
""")

    def test_alert_retry_deduplication_and_explicit_recovery(self):
        self.run_fixture(r"""
$now = [datetime]'2026-01-01T12:00:00'
function Get-Mt4Observation {
    $s = Read-Mt4Journal $script:lines $now.AddHours(-1) $now
    $s.process = $script:processState
    return $s
}
$messages = @()
$notify = {
    param($message)
    $script:messages += $message
    return ($script:messages.Count -ne 1)
}
function Check($expected) {
    Invoke-Mt4Watchdog -Notify $notify
    if ($script:messages.Count -ne $expected) { throw "Expected $expected sends" }
}
$processState = 'down'
Check 0
Check 1
Check 2
Check 2
$processState = 'up'
$lines = @("11:59:00 '123': connection lost", "11:58:00 Automated trading disabled")
Check 2
Check 5
Check 5
$lines = @("11:40:00 '123': authorized on Demo", "11:42:00 Automated trading enabled")
Check 5
Check 5
$lines = @("11:59:00 '123': authorized on Demo", "11:59:01 Automated trading enabled")
Check 5
Check 7
Check 7
if ($messages -match '123|Demo|11:59') { throw 'Private data leaked' }
if ($messages[0] -ne $messages[1]) { throw 'Retry missing' }
""")


class LogonLockTests(unittest.TestCase):
    def test_preview_only_and_fixed_interactive_lock_action(self):
        path = ROOT / "infra/k8s/host/lock-after-logon.ps1"
        source = path.read_text()
        self.assertIn("$trigger.Delay = 'PT2M'", source)
        self.assertIn("-LogonType Interactive -RunLevel Limited", source)
        self.assertNotIn("Start-ScheduledTask", source)
        self.assertNotIn("-Force", source)
        self.assertNotIn("-Password", source)
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-Command",
             "$a = & ./infra/k8s/host/lock-after-logon.ps1; "
             "if ($a -notmatch ' -Command \"([^\"]+)\"$') {exit 1}; "
             "[void][scriptblock]::Create($Matches[1]); $a"],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::LockWorkStation()", result.stdout)
        self.assertNotIn("terminal.exe", result.stdout)
