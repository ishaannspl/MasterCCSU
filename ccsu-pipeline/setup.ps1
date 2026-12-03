param([string]$PythonExe = 'python', [string]$NodeExe = 'node')
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $nodePath = (Get-Command $NodeExe -ErrorAction Stop).Source
    $npmPath = (Get-Command npm.cmd -ErrorAction Stop).Source
    & $PythonExe -c "import sys; assert sys.version_info >= (3,10), 'Python 3.10+ required'"
    if ($LASTEXITCODE -ne 0) { throw 'Python check failed.' }
    & $nodePath -e "if (+process.versions.node.split('.')[0] < 20) process.exit(1)"
    if ($LASTEXITCODE -ne 0) { throw 'Node.js 20+ required.' }
    if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
        & $PythonExe -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create Python environment.' }
    }
    & ./.venv/Scripts/python.exe -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
    & $npmPath install --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw 'OCR dependency installation failed.' }
    & ./.venv/Scripts/python.exe -m unittest discover -v
    if ($LASTEXITCODE -ne 0) { throw 'Extractor regression tests failed.' }
    @{ node = $nodePath } | ConvertTo-Json | Set-Content -LiteralPath '.runtime.json' -Encoding utf8
    Write-Host 'Setup complete. Run: .\run.cmd run'
    Write-Host 'Five Meerut adapters installed. Auth sessions must be configured privately. No schedule or group sender enabled.'
} finally { Pop-Location }
