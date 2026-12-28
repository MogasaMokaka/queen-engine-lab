# Registers two tasks for this user: start at login, and a check every 5 minutes that
# brings the bot back if the whole program crashed. Use -Remove to delete both.
param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$names = 'Queen Engine Bot', 'Queen Engine Bot Watch'
if ($Remove) {
    foreach ($n in $names) { Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue }
    'Removed.'; exit 0
}
$root = Split-Path $PSScriptRoot -Parent
$pythonw = Join-Path (Split-Path (Get-Command python).Source) 'pythonw.exe'
$user = "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 10 -RestartInterval (New-TimeSpan -Minutes 1)
$who = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$login = New-ScheduledTaskTrigger -AtLogOn -User $user
$every5 = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
$run = New-ScheduledTaskAction -Execute $pythonw -Argument '-m bot.supervisor' -WorkingDirectory $root
$watch = New-ScheduledTaskAction -Execute $pythonw -Argument '-m bot.supervisor watch' -WorkingDirectory $root
Register-ScheduledTask -TaskName $names[0] -Action $run -Trigger $login -Settings $settings -Principal $who -Force | Out-Null
Register-ScheduledTask -TaskName $names[1] -Action $watch -Trigger $every5 -Settings $settings -Principal $who -Force | Out-Null
Get-ScheduledTask -TaskName 'Queen Engine Bot*' | Select-Object TaskName, State
