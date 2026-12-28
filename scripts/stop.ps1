# Finishes the current game, then stops the bot. It stays stopped until start.ps1 or the next login.
Push-Location (Split-Path $PSScriptRoot -Parent)
python -m bot.supervisor stop
Pop-Location
