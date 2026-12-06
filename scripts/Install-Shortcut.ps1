# Create (or refresh) the "Nexo" shortcut on the Desktop and in the Start menu.
# It runs the app with pythonw.exe (no console window) from this repo's .venv.
param([switch]$NoStartMenu)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $repo '.venv\Scripts\pythonw.exe'
$icon = Join-Path $repo 'src\nexo\ui\nexo.ico'
if (-not (Test-Path -LiteralPath $pythonw)) { throw "Missing $pythonw. Create the venv first (see README)." }
if (-not (Test-Path -LiteralPath $icon)) { throw "Missing $icon. Run: .venv\Scripts\python scripts\make_icon.py" }

$targets = @([Environment]::GetFolderPath('Desktop'))
if (-not $NoStartMenu) { $targets += [Environment]::GetFolderPath('Programs') }

$shell = New-Object -ComObject WScript.Shell
foreach ($folder in $targets) {
    # Replace the shortcut from before the rename, if it is still there.
    $old = Join-Path $folder 'Orchestrator.lnk'
    if ((Test-Path -LiteralPath $old) -and ($shell.CreateShortcut($old).TargetPath -eq $pythonw)) {
        Remove-Item -LiteralPath $old
        Write-Output "Removed old shortcut: $old"
    }
    $path = Join-Path $folder 'Nexo.lnk'
    $lnk = $shell.CreateShortcut($path)
    $lnk.TargetPath = $pythonw
    $lnk.Arguments = '-m nexo.cli app'
    $lnk.WorkingDirectory = $repo
    $lnk.IconLocation = "$icon,0"
    $lnk.Description = 'Nexo: run Claude Code, Codex and Kimi with review and approval'
    $lnk.Save()
    Write-Output "Shortcut: $path"
}
