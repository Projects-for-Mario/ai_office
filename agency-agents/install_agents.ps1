# Установка агентов The Agency (github.com/msitarzewski/agency-agents, версия b37b5bb, лицензия MIT) в Claude Code.
# Копирует агентов в %USERPROFILE%\.claude\agents (или %CLAUDE_CONFIG_DIR%\agents). Твоих собственных агентов не трогает.
$ErrorActionPreference = 'Stop'
$root = if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { Join-Path $env:USERPROFILE '.claude' }
$dest = Join-Path $root 'agents'
New-Item -ItemType Directory -Force -Path $dest | Out-Null
$tmp = Join-Path $env:TEMP 'agency-agents-install'
if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
Expand-Archive -Path (Join-Path $PSScriptRoot 'agents.zip') -DestinationPath $tmp -Force
$files = Get-ChildItem $tmp -Filter *.md
Copy-Item $files.FullName -Destination $dest -Force
Remove-Item -Recurse -Force $tmp
$missing = $files | Where-Object { -not (Test-Path (Join-Path $dest $_.Name)) }
Write-Host ''
if ($missing) { Write-Host ('ВНИМАНИЕ: не скопировались ' + $missing.Count + ' файлов') -ForegroundColor Red }
else { Write-Host ('Готово: ' + $files.Count + ' агентов установлено в ' + $dest) -ForegroundColor Green }
Write-Host ('Всего агентов в папке: ' + (Get-ChildItem $dest -Filter *.md).Count)
Write-Host 'Перезапусти Claude Code и набери /agents — они появятся в списке.'
