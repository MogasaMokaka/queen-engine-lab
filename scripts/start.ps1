# Starts the bot in the background. Safe to run twice: only one copy can run.
$root = Split-Path $PSScriptRoot -Parent
$python = (Get-Command python).Source
Start-Process (Join-Path (Split-Path $python) 'pythonw.exe') -ArgumentList '-m', 'bot.supervisor' -WorkingDirectory $root
Start-Sleep 12
& "$PSScriptRoot\status.ps1"
