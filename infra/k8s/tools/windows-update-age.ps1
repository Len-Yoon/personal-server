# Windows PowerShell 5.1. Read successful local installation events only.
param([switch]$ReadUpdateEvents)

function Get-WindowsUpdateAge([datetime]$Now = [datetime]::UtcNow) {
    $filter = @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-WindowsUpdateClient'; Id = 19 }
    $unknown = [pscustomobject]@{ Status = 'unknown'; Days = $null; KB = $null }
    $modern = '^\d{4}-\d{2}\s+(?:보안 업데이트|Security Update)\s*\((KB\d{6,8})\)\s*\(\d{5}\.\d+\)$'
    $legacy = '^\d{4}-\d{2}\s+(?:Cumulative Update for Windows (?:10|11)\b.*|.*Windows (?:10|11)(?!\d).*누적 업데이트)\s*\((KB\d{6,8})\)(?:\s*\(\d{5}\.\d+\))?$'
    try {
        $events = Get-WinEvent -FilterHashtable $filter -MaxEvents 2048 -ErrorAction Stop
        foreach ($record in $events) {
            # Newest first. Modern OS security titles include the build instead of the product.
            $title = [string]$record.Properties[0].Value
            if ($title -match 'Preview|미리 보기|미리보기|\.NET|Defender|WinRE|Dynamic|동적') { continue }
            if (($title -match $modern) -or ($title -match $legacy)) {
                if ($record.TimeCreated -isnot [datetime]) { return $unknown }
                $elapsed = $Now.ToUniversalTime() - $record.TimeCreated.ToUniversalTime()
                if ($elapsed.Ticks -lt 0) { return $unknown }
                $days = $elapsed.Days
                $status = if ($days -ge 45) { 'stale' } else { 'recent' }
                return [pscustomobject]@{ Status = $status; Days = $days; KB = $Matches[1] }
            }
        }
    } catch { return $unknown }
    return $unknown
}

function Get-BoundedWindowsUpdateAge([int]$TimeoutMs = 10000) {
    $unknown = [pscustomobject]@{ Status = 'unknown'; Days = $null; KB = $null }
    $process = New-Object System.Diagnostics.Process
    try {
        $exe = if ($PSVersionTable.PSEdition -eq 'Desktop') { 'powershell.exe' } else { 'pwsh' }
        $process.StartInfo.FileName = Join-Path $PSHOME $exe
        $process.StartInfo.Arguments = '-NoProfile -NonInteractive -File "' + $PSCommandPath + '" -ReadUpdateEvents'
        $process.StartInfo.UseShellExecute = $false
        $process.StartInfo.CreateNoWindow = $true
        $process.StartInfo.RedirectStandardOutput = $true
        $process.StartInfo.RedirectStandardError = $true
        if (-not $process.Start()) { return $unknown }
        if (-not $process.WaitForExit($TimeoutMs)) {
            $process.Kill()
            return $unknown
        }
        if ($process.ExitCode -ne 0) { return $unknown }
        $result = $process.StandardOutput.ReadToEnd() | ConvertFrom-Json -ErrorAction Stop
        if ($result.Status -in @('recent', 'stale') -and $result.KB -match '^KB\d{6,8}$' -and
            $result.Days -match '^\d+$') { return $result }
        return $unknown
    } catch { return $unknown }
    finally { $process.Dispose() }
}

function Invoke-WindowsUpdateAgeCheck([string]$StatePath, [scriptblock]$Notify, [datetime]$Now = [datetime]::UtcNow) {
    $ticks = $Now.ToUniversalTime().Ticks
    $state = [pscustomobject]@{ CheckedTicks = 0; UnknownCount = 0; Notified = '' }
    if (Test-Path -LiteralPath $StatePath) {
        try {
            $saved = Get-Content -LiteralPath $StatePath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
            if ($saved.CheckedTicks -gt 0 -and $saved.CheckedTicks -le $ticks -and
                $saved.UnknownCount -in @(0, 1, 2) -and $saved.Notified -in @('', 'unknown', 'stale')) {
                $state = $saved
            }
        } catch { Write-Info 'Windows update age state unreadable.' }
    }
    if (($ticks - $state.CheckedTicks) -lt [timespan]::TicksPerDay) { return }
    $state.CheckedTicks = $ticks
    $age = Get-BoundedWindowsUpdateAge
    $message = $null
    if ($age.Status -eq 'unknown') {
        $state.UnknownCount = [Math]::Min(2, [int]$state.UnknownCount + 1)
        if ($state.UnknownCount -eq 2) {
            $message = '[N100 Windows] 보안 업데이트 설치 기록을 두 번 연속 확인하지 못했습니다. 업데이트 기록을 수동으로 확인하세요.'
        }
    } else {
        $state.UnknownCount = 0
        if ($age.Status -eq 'stale') {
            $message = "[N100 Windows] 마지막 누적·보안 업데이트 기록($($age.KB)) 이후 $($age.Days)일 경과. 수동 업데이트 일정을 확인하세요."
        } else {
            $state.Notified = ''
        }
    }
    # Persist the daily gate before sending so a failed disk write cannot cause a notification loop.
    Save-WindowsUpdateAgeState $StatePath $state
    if ($message -and $state.Notified -ne $age.Status -and (& $Notify $message)) {
        $state.Notified = $age.Status
        Save-WindowsUpdateAgeState $StatePath $state
    }
}

function Save-WindowsUpdateAgeState($StatePath, $state) {
    $state | ConvertTo-Json -Compress | Set-Content -LiteralPath "$StatePath.tmp" -Encoding UTF8 -ErrorAction Stop
    Move-Item -LiteralPath "$StatePath.tmp" -Destination $StatePath -Force -ErrorAction Stop
}

if ($ReadUpdateEvents) {
    Get-WindowsUpdateAge | ConvertTo-Json -Compress
}
