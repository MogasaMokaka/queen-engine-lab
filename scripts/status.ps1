# Shows whether the bot is online and what it is playing.
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Push-Location (Split-Path $PSScriptRoot -Parent)
python -m bot.supervisor status
Pop-Location
