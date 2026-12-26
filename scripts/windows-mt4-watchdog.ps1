# Dot-source once in the daemon. Never retain or send journal text.
$script:Mt4Alerted = @{}
$script:Mt4Previous = @{}

function Read-Mt4Journal([string[]]$Lines, [datetime]$Started, [datetime]$Now) {
    $signals = @{ broker = 'unknown'; trading = 'unknown' }
    $account = $null
    $ambiguous = $false
    foreach ($line in $Lines) {
        if ($line -notmatch '^(?:\d+\s+)?(?<time>\d\d:\d\d:\d\d(?:\.\d{3})?)\s+(?<event>.+?)\s*$') { continue }
        $eventText = $Matches.event
        $time = [timespan]::Zero
        if (-not [timespan]::TryParse($Matches.time, [cultureinfo]::InvariantCulture, [ref]$time)) { continue }
        $at = $Now.Date.Add($time)
        if ($at -lt $Started -or $at -gt $Now -or $at -lt $Now.AddMinutes(-15)) { continue }

        if ($eventText -match '^Automated trading disabled(?:$|\s+because\b)') {
            $signals.trading = 'down'
        } elseif ($eventText -eq 'Automated trading enabled') {
            $signals.trading = 'up'
        } elseif ($eventText -match '^Automated trading\b') {
            $signals.trading = 'unknown'
        } elseif ($eventText -match "^'(\d+)':\s+(.+)$") {
            if ($account -and $account -ne $Matches[1]) { $ambiguous = $true }
            $account = $Matches[1]
            $detail = $Matches[2]
            if ($detail -match '^(connection (?:to .+ )?lost|disconnected|no connection|connect failed|login failed|login on .+ failed|authorization failed)\b') {
                $signals.broker = 'down'
            } elseif ($detail -match '^(authorized on \S+|login on \S+ through \S+)' -and $detail -notmatch '\b(failed|error)\b') {
                $signals.broker = 'up'
            } elseif ($detail -match '^(login|authorization|connect)\b') {
                $signals.broker = 'unknown'
            }
        }
    }
    if ($ambiguous) { $signals.broker = 'unknown' }
    return $signals
}

function Get-Mt4Observation {
    $state = @{ process = 'unknown'; broker = 'unknown'; trading = 'unknown' }
    try {
        $terminals = @(Get-Process -ErrorAction Stop | Where-Object { $_.ProcessName -eq 'terminal' })
        if ($terminals.Count -eq 0) { $state.process = 'down'; return $state }
        # Prefer a direct launch action. Never evaluate a wrapper or its arguments.
        $actions = @((Get-ScheduledTask -TaskName 'MT4-LaunchAtLogon' -ErrorAction Stop).Actions)
        if ($actions.Count -eq 1 -and $actions[0].Execute) {
            $exe = [Environment]::ExpandEnvironmentVariables($actions[0].Execute.Trim('"'))
            if ([IO.Path]::IsPathRooted($exe) -and [IO.Path]::GetFileName($exe) -eq 'terminal.exe') {
                $matched = @($terminals | Where-Object { $_.Path -eq $exe })
                if ($matched.Count -eq 0 -and -not ($terminals | Where-Object { -not $_.Path })) {
                    $state.process = 'down'
                    return $state
                }
                $terminals = $matched
                if ($matched.Count -eq 1) { $state.process = 'up' }
            }
        }
        if ($terminals.Count -ne 1 -or -not $terminals[0].Path) { return $state }
        $installation = [IO.Path]::GetDirectoryName($terminals[0].Path)
        $root = Join-Path $env:APPDATA 'MetaQuotes/Terminal'
        $profiles = @(Get-ChildItem -LiteralPath $root -Directory -ErrorAction Stop | Where-Object {
            if ($_.Name -match '^[a-f0-9]{32}$') {
                $origin = Join-Path $_.FullName 'origin.txt'
                if ([IO.File]::Exists($origin)) {
                    [IO.File]::ReadAllText($origin, [Text.Encoding]::Unicode).Trim() -eq $installation
                }
            }
        })
        if ($profiles.Count -ne 1) { return $state }
        $state.process = 'up'
        $now = Get-Date
        $journal = Join-Path $profiles[0].FullName ('logs/{0:yyyyMMdd}.log' -f $now)
        $lines = Get-Content -LiteralPath $journal -Tail 500 -ErrorAction Stop
        if ($lines -match '\x00') {
            $lines = Get-Content -LiteralPath $journal -Tail 500 -Encoding Unicode -ErrorAction Stop
        }
        $signals = Read-Mt4Journal $lines $terminals[0].StartTime $now
        $state.broker = $signals.broker
        $state.trading = $signals.trading
    } catch {
        # A missing/locked journal or inaccessible process is not recovery evidence.
        return $state
    }
    return $state
}

function Invoke-Mt4Watchdog([scriptblock]$Notify) {
    $state = Get-Mt4Observation
    $messages = @{
        process = @{ down = '프로세스 미실행. Windows 로그인과 MT4 실행 여부를 확인하세요.'; up = '프로세스 실행 확인' }
        broker = @{ down = '브로커 연결 끊김 또는 접속 실패 기록 확인'; up = '브로커 접속 기록 확인' }
        trading = @{ down = '자동매매 비활성화 기록 확인'; up = '자동매매 활성화 기록 확인' }
    }
    foreach ($signal in 'process', 'broker', 'trading') {
        $value = $state[$signal]
        $confirmed = $script:Mt4Previous[$signal] -eq $value
        $script:Mt4Previous[$signal] = $value
        if ($value -eq 'unknown' -or -not $confirmed) { continue }
        $down = $value -eq 'down'
        if ([bool]$script:Mt4Alerted[$signal] -eq $down) { continue }
        try {
            $sent = & $Notify "[N100 MT4] $($messages[$signal][$value])"
            if ($sent -is [bool] -and $sent) { $script:Mt4Alerted[$signal] = $down }
        } catch {
            # Retry on the next confirmed observation. Do not log transport errors.
        }
    }
}
