[CmdletBinding()]
param([switch]$Publish)

$ErrorActionPreference = 'Stop'

function Get-PlannedReboots {
    $now = [DateTime]::Now
    $filter = @{
        LogName = 'System'
        StartTime = $now.AddDays(-4)
        EndTime = $now
        Id = @(1074, 6006, 12, 41, 6008)
    }
    try {
        $records = Get-WinEvent -FilterHashtable $filter -Oldest -ErrorAction Stop
    } catch {
        if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound,*') { return }
        throw
    }

    # Keep System log order. A dirty shutdown can be reported after the boot.
    $request = $stop = $pending = $null
    foreach ($record in $records) {
        $time = $record.TimeCreated
        if ($time -isnot [datetime]) { throw 'Invalid System event timestamp.' }
        $time = $time.ToUniversalTime()
        switch ("$($record.ProviderName)/$($record.Id)") {
            'User32/1074' {
                $request = $stop = $null
                $fields = $record.Properties
                if ($fields.Count -ge 5 -and
                    $fields[3].Value -match '\A0x[89a-f][0-9a-f]{7}\z' -and
                    $fields[4].Value -in @('다시 시작', 'restart')) {
                    $request = $time
                }
            }
            'EventLog/6006' {
                if ($null -eq $stop -and $null -ne $request -and $time -gt $request) {
                    $stop = $time
                } else {
                    $request = $stop = $null
                }
            }
            'Microsoft-Windows-Kernel-General/12' {
                if ($pending) { ,$pending }
                $pending = $null
                if ($null -ne $stop -and $time -gt $stop -and ($time - $request).TotalSeconds -le 120) {
                    $pending = @($request.ToString('u').Replace(' ', 'T'), $time.ToString('u').Replace(' ', 'T'))
                }
                $request = $stop = $null
            }
            'Microsoft-Windows-Kernel-Power/41' { $pending = $request = $stop = $null }
            'EventLog/6008' { $pending = $request = $stop = $null }
        }
    }
    if ($pending) { ,$pending }
}

function Publish-PlannedReboots([string]$Json) {
    $manifest = @{
        apiVersion = 'v1'
        kind = 'ConfigMap'
        metadata = @{ namespace = 'monitoring'; name = 'slo-planned-reboots' }
        data = @{ 'events.json' = $Json }
    } | ConvertTo-Json -Compress

    $process = New-Object System.Diagnostics.Process
    try {
        $process.StartInfo.FileName = 'wsl.exe'
        $process.StartInfo.Arguments = '-d Ubuntu-24.04 --exec timeout -k 2s 15s sudo -n k3s kubectl -n monitoring --request-timeout=10s apply -f -'
        $process.StartInfo.UseShellExecute = $false
        $process.StartInfo.RedirectStandardInput = $true
        $process.StartInfo.RedirectStandardOutput = $true
        $process.StartInfo.RedirectStandardError = $true
        if (-not $process.Start()) { throw 'Unable to start WSL.' }
        $process.BeginOutputReadLine()
        $process.BeginErrorReadLine()
        $write = $process.StandardInput.WriteLineAsync($manifest)
        if (-not $write.Wait(3000)) {
            $process.Kill()
            throw 'Reboot evidence input timed out.'
        }
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(20000)) {
            $process.Kill()
            throw 'Reboot evidence publication timed out.'
        }
        if ($process.ExitCode -ne 0) { throw 'Reboot evidence publication failed.' }
    } finally {
        $process.Dispose()
    }
}

$json = ConvertTo-Json -InputObject @(Get-PlannedReboots) -Compress
if ($Publish) { Publish-PlannedReboots $json }
$json
