# Create (or refresh) the "Orchestrator" shortcut on the Desktop and in the Start menu.
# It runs the app with pythonw.exe (no console window) from this repo's .venv.
param([switch]$NoStartMenu)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $repo '.venv\Scripts\pythonw.exe'
$icon = Join-Path $repo 'src\orch\ui\orch.ico'
if (-not (Test-Path -LiteralPath $pythonw)) { throw "Missing $pythonw. Create the venv first (see README)." }
if (-not (Test-Path -LiteralPath $icon)) { throw "Missing $icon. Run: .venv\Scripts\python scripts\make_icon.py" }

$targets = @([Environment]::GetFolderPath('Desktop'))
if (-not $NoStartMenu) { $targets += [Environment]::GetFolderPath('Programs') }

$shell = New-Object -ComObject WScript.Shell
foreach ($folder in $targets) {
    $path = Join-Path $folder 'Orchestrator.lnk'
    $lnk = $shell.CreateShortcut($path)
    $lnk.TargetPath = $pythonw
    $lnk.Arguments = '-m orch.cli app'
    $lnk.WorkingDirectory = $repo
    $lnk.IconLocation = "$icon,0"
    $lnk.Description = 'Orchestrator: run Claude Code, Codex and Kimi with review and approval'
    $lnk.Save()
    Write-Output "Shortcut: $path"
}
