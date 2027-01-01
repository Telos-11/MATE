param(
  [string]$Python = "python",
  [string]$Destination = "$PSScriptRoot\dist",
  [string]$BuildPath = "$PSScriptRoot\build"
)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python -m PyInstaller --noconfirm --clean --name MATE --onefile --windowed --icon mate.ico `
      --add-data 'web:web' --add-data 'skills:skills' --add-data 'library:library' --add-data 'mate/records.py:mate' --add-data 'mate/app_shell.html:mate' --hidden-import win32crypt `
      --hidden-import uvicorn.loops.asyncio --hidden-import uvicorn.protocols.http.h11_impl `
      --hidden-import uvicorn.lifespan.on --distpath $Destination --workpath $BuildPath launch.py
    if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
    Copy-Item -LiteralPath 'Pair browser.cmd','MATE_Start.bat','Open Connections.cmd','README.md' -Destination $Destination
    Copy-Item -LiteralPath 'licenses' -Destination $Destination -Recurse -Force
} finally {
    Pop-Location
}
