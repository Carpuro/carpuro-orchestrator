param(
    [switch]$Desktop,
    [switch]$NoOpen
)
$ErrorActionPreference = 'Stop'
$repoPath = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$designPath = Join-Path $repoPath 'design/nexo.pen'
$cliPackage = '@pen.dev/cli@0.3.23'

function Assert-Exit([string]$operation) {
    if ($LASTEXITCODE -ne 0) { throw "$operation failed (exit $LASTEXITCODE). Check network access and retry from a normal Windows terminal." }
}

$nodeCommand = Get-Command node.exe -ErrorAction Stop
$nodeVersion = [version]((& $nodeCommand.Source --version).TrimStart('v'))
if ($nodeVersion -lt [version]'22.19.0') { throw 'Install Node.js 22.19 or newer, then rerun this script.' }
$codeCommand = Get-Command code.cmd -ErrorAction Stop
$npmCommand = Get-Command npm.cmd -ErrorAction Stop

Write-Host 'Installing the official Pencil VS Code extension...'
& $codeCommand.Source --install-extension highagency.pencildev
Assert-Exit 'VS Code extension installation'
Write-Host "Installing $cliPackage..."
& $npmCommand.Source install --global $cliPackage --no-audit --no-fund --fetch-retries=0
Assert-Exit 'Pencil CLI installation'
$npmPrefix = (& $npmCommand.Source prefix --global).Trim()
Assert-Exit 'Reading npm global prefix'
$penCommand = Join-Path $npmPrefix 'pen.cmd'
if (-not (Test-Path -LiteralPath $penCommand)) { throw "CLI launcher not found at $penCommand" }
& $penCommand version
Assert-Exit 'Pencil CLI version check'

if ($Desktop) {
    $installerPath = Join-Path ([IO.Path]::GetTempPath()) 'Nexo-Pen-win-x64.exe'
    Invoke-WebRequest -Uri 'https://www.pen.dev/download/Pen-win-x64.exe' -OutFile $installerPath
    # The owner requested the design editor; show its interactive installer.
    Start-Process -FilePath $installerPath -Wait
}

if (-not $NoOpen) {
    & $codeCommand.Source --reuse-window $repoPath $designPath
    Assert-Exit 'Opening the design'
}
Write-Host 'Editor and CLI installed. If authentication is requested, run pen login interactively.'
Write-Host 'For agent editing: open nexo.pen, enable the client in Pencil Settings > MCP, then confirm the connection in that client.'
Write-Host 'Design review: open design/index.html. Workflow: design/README.md.'
