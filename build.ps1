param(
  [string]$Python = "python",
  [string]$Destination = "$PSScriptRoot\dist",
  [string]$BuildPath = "$PSScriptRoot\build"
)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $BuildPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($BuildPath)
    $versionInfo = Join-Path $BuildPath 'windows-version.txt'
    & $Python scripts/windows_metadata.py $versionInfo
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare Windows version information' }
    & $Python -m PyInstaller --noconfirm --clean --name MATE --onefile --windowed --icon "$PSScriptRoot/mate.ico" `
      --version-file $versionInfo --specpath $BuildPath `
      --add-data "$PSScriptRoot/web:web" --add-data "$PSScriptRoot/skills:skills" --add-data "$PSScriptRoot/library:library" --add-data "$PSScriptRoot/mate/records.py:mate" --add-data "$PSScriptRoot/mate/app_shell.html:mate" --hidden-import win32crypt `
      --hidden-import uvicorn.loops.asyncio --hidden-import uvicorn.protocols.http.h11_impl `
      --hidden-import uvicorn.lifespan.on --distpath $Destination --workpath $BuildPath launch.py
    if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
    Copy-Item -LiteralPath 'Pair browser.cmd','MATE_Start.bat','Open Connections.cmd','LICENSE','SECURITY.md','docs/START-HERE.txt' -Destination $Destination
    & $Python scripts/windows_metadata.py $versionInfo --notices (Join-Path $Destination 'licenses')
    if ($LASTEXITCODE -ne 0) { throw 'Could not collect license notices' }
} finally {
    Pop-Location
}
