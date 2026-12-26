# Optional, per-user task. No password, service restart or current-session lock.
[CmdletBinding(SupportsShouldProcess)]
param([switch]$Install)

$ErrorActionPreference = 'Stop'
$name = 'PersonalServer-LockAfterLogon'
$command = @'
$ErrorActionPreference='Stop'
if ([Diagnostics.Process]::GetCurrentProcess().SessionId -eq 0) { exit 2 }
$member='[System.Runtime.InteropServices.DllImport('+[char]34+'user32.dll'+[char]34+')] public static extern bool LockWorkStation();'
Add-Type -Namespace PersonalServer -Name Session -MemberDefinition $member
if (-not [PersonalServer.Session]::LockWorkStation()) { exit 1 }
'@
$arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -Command "' + ($command.Trim() -replace '\r?\n','; ') + '"'
if (-not $Install) {
    return $arguments
}
$account = [Security.Principal.WindowsIdentity]::GetCurrent()
$mt = Get-ScheduledTask -TaskPath '\' -TaskName 'MT4-LaunchAtLogon'
if ($mt.Principal.LogonType -ne 'Interactive' -or
    $mt.Principal.UserId -notin @($account.Name, $account.User.Value, $env:USERNAME)) { throw 'Unexpected MT4 principal' }
if (Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq $name) { throw 'Task already exists' }
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account.Name
$trigger.Delay = 'PT2M'
$principal = New-ScheduledTaskPrincipal -UserId $account.Name -LogonType Interactive -RunLevel Limited
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument $arguments
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 1)
if ($PSCmdlet.ShouldProcess($name, 'Register delayed per-user screen lock')) {
    Register-ScheduledTask -TaskName $name -TaskPath '\' -Trigger $trigger -Principal $principal -Action $action -Settings $settings
}
