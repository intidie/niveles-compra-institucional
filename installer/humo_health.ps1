# Prueba de humo: lanza el exe con PORT=<n> (modo servidor, sin ventana), espera GET /health -> {"status":"ok"},
# comprueba que "/" responde 200 y detiene el proceso. Lo usa .github/workflows/release-windows.yml dos veces:
# sobre dist\NivelesInstitucionales\NivelesInstitucionales.exe y sobre el exe instalado por el instalador.
param(
  [Parameter(Mandatory = $true)][string]$Exe,
  [int]$Port = 18080,
  [int]$TimeoutSec = 180,
  [string]$DataDir = ""
)
$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $Exe)) { throw "No existe el ejecutable: $Exe" }

$env:PORT = "$Port"
if ($DataDir) { $env:NIVELES_DATA_DIR = $DataDir }
$nombre = [IO.Path]::GetFileNameWithoutExtension($Exe)
$p = Start-Process -FilePath $Exe -WorkingDirectory (Split-Path -Parent $Exe) -PassThru
$ok = $false
$limite = (Get-Date).AddSeconds($TimeoutSec)
try {
  while ((Get-Date) -lt $limite) {
    Start-Sleep -Seconds 2
    if ($p.HasExited) {
      # Diagnostico: el exe sin consola escribe su log en <DataDir>\cachepp.log (o %LOCALAPPDATA%).
      $logs = @()
      if ($DataDir) { $logs += (Join-Path $DataDir "cachepp.log") }
      $logs += (Join-Path $env:LOCALAPPDATA "NivelesInstitucionales\cachepp.log")
      foreach ($l in $logs) {
        if (Test-Path -LiteralPath $l) { Write-Host "--- $l (ultimas 80 lineas) ---"; Get-Content -LiteralPath $l -Tail 80 }
      }
      throw "El proceso termino antes de responder (codigo $($p.ExitCode))"
    }
    try {
      $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 5
      if ($r.StatusCode -eq 200 -and $r.Content -match '"status"\s*:\s*"ok"') { $ok = $true; break }
    } catch { }
  }
  if ($ok) {
    $pagina = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 60
    if ($pagina.StatusCode -ne 200) { $ok = $false; Write-Host "GET / devolvio $($pagina.StatusCode)" }
  }
} finally {
  Get-Process -Name $nombre -ErrorAction SilentlyContinue | Stop-Process -Force
  Get-Process -Name $nombre -ErrorAction SilentlyContinue | Wait-Process -Timeout 30 -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 2  # libera los bloqueos de archivos antes de desinstalar
}
if (-not $ok) { throw "$Exe no respondio en /health en $TimeoutSec s" }
Write-Host "Humo OK: $Exe"
