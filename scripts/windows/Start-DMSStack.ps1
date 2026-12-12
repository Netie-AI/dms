# Start DMS local stack - double-click Start-DMS.bat (or Desktop "DMS Demo" shortcut).
# Raw .ps1 double-click often opens Notepad or hits execution policy - use the .bat.
# ASCII-only: Windows PowerShell 5.1 misparses UTF-8 em-dash / ellipsis as broken strings.
param(
  [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
  [string]$ComposeDir = "",
  [string]$ApiUrl = "http://127.0.0.1:8090/health",
  [string]$UiUrl = "http://127.0.0.1:3000",
  [string]$CortexUrl = $(if ($env:CORTEX_URL) { $env:CORTEX_URL } else { "http://127.0.0.1:8010" }),
  [string]$OpenVaultUrl = $(if ($env:OPENVAULT_URL) { $env:OPENVAULT_URL } else { "http://127.0.0.1:5000" }),
  # Sibling checkouts. Default is the original D:\ layout; when that is absent the
  # script also looks next to this repo (E:\DMS -> E:\Cortex). A missing checkout
  # is skipped with a log line - the rest of the stack still starts.
  [string]$CortexRoot = $(if ($env:CORTEX_HOME) { $env:CORTEX_HOME } else { "D:\Cortex" }),
  [string]$OpenVaultRoot = $(if ($env:OPENVAULT_ROOT) { $env:OPENVAULT_ROOT } else { "D:\OpenVault" }),
  # Interpreter for Cortex. Empty = Cortex's own .venv if it runs, else python on PATH.
  [string]$CortexPython = $(if ($env:CORTEX_PYTHON) { $env:CORTEX_PYTHON } else { "" }),
  [int]$DockerWaitSeconds = 180,
  [switch]$StartSiblings,
  [switch]$StartUi,
  [switch]$OpenBrowser,
  [switch]$NoLocalApiFallback,
  # Basic L2 FreeRoute on Cortex (EPIC-012). Off by default; pass -EnableL2 for freeform SQL.
  [switch]$EnableL2,
  [string]$L2Model = ""
)

if (-not $ComposeDir) {
  $ComposeDir = Join-Path $RepoRoot "deploy\compose"
}

function Test-HttpOk([string]$Url) {
  try {
    $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
    return $r.StatusCode -ge 200 -and $r.StatusCode -lt 500
  } catch { return $false }
}

function Wait-HttpOk([string]$Url, [int]$Seconds = 60) {
  $deadline = (Get-Date).AddSeconds($Seconds)
  do {
    if (Test-HttpOk $Url) { return $true }
    Start-Sleep -Seconds 2
  } while ((Get-Date) -lt $deadline)
  return $false
}

function Wait-TcpPort([string]$TargetHost, [int]$Port, [int]$Seconds = 45) {
  $deadline = (Get-Date).AddSeconds($Seconds)
  do {
    try {
      $client = New-Object System.Net.Sockets.TcpClient
      $client.Connect($TargetHost, $Port)
      $client.Close()
      return $true
    } catch {
      Start-Sleep -Seconds 2
    }
  } while ((Get-Date) -lt $deadline)
  return $false
}

function Get-DmsDbPassword([string]$Dir) {
  # BANK-04 (#271): compose ships no database password and refuses to start
  # without one. This launcher never invents one. It takes the install-time
  # value from the shell or from the gitignored deploy\compose\.env that compose
  # itself reads, and returns $null when neither has a usable one.
  #
  # Reads .env the way compose does (checked against `docker compose config`):
  #   - the LAST DMS_DB_PASSWORD line wins; an optional `export ` prefix is fine
  #   - 'single' quotes are literal, "double" quotes keep # and spaces, \" is "
  #   - unquoted: an inline comment starts at the first space followed by #, and
  #     the value is trimmed ("abc # note" is "abc"; "a#b" and "#x" are values)
  # Unlike compose's `:?`, which accepts a one-space password, an empty or
  # whitespace-only value is treated as absent. Test-GetDmsDbPassword.ps1 pins this.
  $found = $env:DMS_DB_PASSWORD
  if ([string]::IsNullOrWhiteSpace($found)) {
    $found = $null
    $envFile = Join-Path $Dir ".env"
    if (Test-Path $envFile) {
      foreach ($line in (Get-Content $envFile)) {
        if ($line -match '^\s*(?:export\s+)?DMS_DB_PASSWORD\s*=(.*)$') {
          $rest = $Matches[1].TrimStart()
          if ($rest -match "^'([^']*)'") {
            $found = $Matches[1]
          } elseif ($rest -match '^"((?:[^"\\]|\\.)*)"') {
            $found = ($Matches[1] -replace '\\(["\\])', '$1')
          } else {
            $cut = $rest.IndexOf(" #")
            if ($cut -ge 0) { $rest = $rest.Substring(0, $cut) }
            $found = $rest.Trim()
          }
        }
      }
    }
  } else {
    $found = $found.Trim()
  }
  if ([string]::IsNullOrWhiteSpace($found)) { return $null }
  return $found
}

function Invoke-DmsAlembicUpgrade {
  # Host-run tests talk to compose postgres. Lifespan migrates only if the API
  # process starts; pytest against 127.0.0.1:5432 does not. already-at-head is 0.
  if (-not $env:DATABASE_URL) {
    $pw = Get-DmsDbPassword $ComposeDir
    if (-not $pw) {
      Write-Host "No DATABASE_URL and no DMS_DB_PASSWORD; skipped alembic upgrade head" -ForegroundColor Yellow
      return
    }
    $env:DATABASE_URL = "postgresql://dms:$pw@127.0.0.1:5432/dms"
  }
  if (-not (Wait-TcpPort "127.0.0.1" 5432 45)) {
    Write-Host "Postgres not reachable on 127.0.0.1:5432; skipped alembic upgrade head" -ForegroundColor Yellow
    return
  }
  Write-Host "alembic upgrade head..."
  Push-Location $RepoRoot
  try {
    & $dmsPython -m alembic upgrade head
    if ($LASTEXITCODE -eq 0) {
      Write-Host "alembic upgrade head ok" -ForegroundColor Green
    } else {
      Write-Host "alembic upgrade head failed (exit $LASTEXITCODE)" -ForegroundColor Red
    }
  } catch {
    Write-Host "alembic upgrade head failed: $_" -ForegroundColor Red
  } finally {
    Pop-Location
  }
}

function Resolve-SiblingRoot([string]$Configured, [string]$Name) {
  # Configured path first (old default D:\<Name>), then <repo parent>\<Name>.
  if ($Configured -and (Test-Path $Configured)) { return (Resolve-Path $Configured).Path }
  $sibling = Join-Path (Split-Path $RepoRoot -Parent) $Name
  if (Test-Path $sibling) {
    Write-Host "$Name not at $Configured - using sibling checkout $sibling"
    return (Resolve-Path $sibling).Path
  }
  return $null
}

function Test-PythonRuns([string]$Exe) {
  if (-not $Exe) { return $false }
  if (($Exe -match '[\\/]') -and -not (Test-Path $Exe)) { return $false }
  try {
    & $Exe -c "import sys" 2>$null | Out-Null
    return $LASTEXITCODE -eq 0
  } catch { return $false }
}

function Test-DockerEngine {
  try {
    & docker info --format "{{.ServerVersion}}" 2>$null | Out-Null
    return $LASTEXITCODE -eq 0
  } catch { return $false }
}

# Docker Desktop is often off on a laptop. Start it and wait for the engine
# instead of letting compose fail silently. Returns $true when the engine answers.
function Initialize-DockerEngine([int]$Seconds) {
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "Docker is not installed - skipping compose postgres; the API will use the in-memory Space store" -ForegroundColor Yellow
    return $false
  }
  if (Test-DockerEngine) { return $true }
  $desktop = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
  if (-not (Test-Path $desktop)) {
    Write-Host "Docker engine is not running and Docker Desktop was not found at $desktop - skipping compose" -ForegroundColor Yellow
    return $false
  }
  Write-Host "Starting Docker Desktop (waiting up to ${Seconds}s for the engine)..."
  Start-Process $desktop | Out-Null
  $deadline = (Get-Date).AddSeconds($Seconds)
  do {
    Start-Sleep -Seconds 3
    if (Test-DockerEngine) {
      Write-Host "Docker engine ok" -ForegroundColor Green
      return $true
    }
  } while ((Get-Date) -lt $deadline)
  Write-Host "Docker engine did not come up within ${Seconds}s - skipping compose; the API will use the in-memory Space store" -ForegroundColor Yellow
  return $false
}

# Ports come from the URLs, so a second stack can run beside a live one
# (-ApiUrl http://127.0.0.1:18090/health -UiUrl ... -CortexUrl ...).
$apiBase = $ApiUrl -replace '/health$', ''
$apiPort = ([Uri]$ApiUrl).Port
$uiPort = ([Uri]$UiUrl).Port
$cortexPort = ([Uri]$CortexUrl).Port
if (-not $env:OPENVAULT_API_PORT) { $env:OPENVAULT_API_PORT = "$(([Uri]$OpenVaultUrl).Port)" }

# DMS Python: the repo venv (README quick start) - python on PATH has no dms_* packages.
$dmsPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $dmsPython)) { $dmsPython = "python" }

$cortexHome = Resolve-SiblingRoot $CortexRoot "Cortex"
$openVaultHome = Resolve-SiblingRoot $OpenVaultRoot "OpenVault"

if (-not $env:OPENVAULT_HOME) {
  $ovBase = if ($openVaultHome) { $openVaultHome } else { $OpenVaultRoot }
  $env:OPENVAULT_HOME = Join-Path $ovBase ".openvault"
}
$env:OPENVAULT_URL = $OpenVaultUrl
$env:CORTEX_URL = $CortexUrl
$env:DMS_ASK_MODE = if ($env:DMS_ASK_MODE) { $env:DMS_ASK_MODE } else { "live" }
if ($EnableL2) {
  $env:DMS_L2_ENABLED = "1"
  # Bakeoff winner (docs/L2_MODEL_BAKEOFF.md): only ``auto`` clears FreeRoute;
  # named ids 404/400. Pin auto unless caller overrides -L2Model.
  if (-not $L2Model) { $L2Model = "auto" }
  $env:DMS_L2_MODEL = $L2Model
  Write-Host "L2 FreeRoute enabled on Cortex (DMS_L2_ENABLED=1, DMS_L2_MODEL=$L2Model)" -ForegroundColor Cyan
} elseif (-not $env:DMS_L2_ENABLED) {
  $env:DMS_L2_ENABLED = "0"
}
# Demo-ready default = no silent fallback. Opt in with DMS_DEMO_FALLBACK=1 for local bring-up.
# Force-clear accidental shell leftovers that leave the UI stuck in DEMO ASK MODE.
if (-not $env:DMS_DEMO_FALLBACK) { $env:DMS_DEMO_FALLBACK = "0" }
if ($env:DMS_ASK_MODE -eq "" -or $null -eq $env:DMS_ASK_MODE) { $env:DMS_ASK_MODE = "live" }
# DMS-MEM-01: learned SQL is durable on the Space warehouse. Digit 1 only in
# product code. Studio start turns both on unless the operator set them.
# Cortex must set CORTEX_VERIFIED_QUERY_PATH to a file; unset is process memory.
if (-not $env:DMS_LEARNED_MEMORY) { $env:DMS_LEARNED_MEMORY = "1" }
if (-not $env:DMS_VQ_RAG) { $env:DMS_VQ_RAG = "1" }

# Warehouse identity (S4 / TAS-DMS §6). Ingest writes DMS_WAREHOUSE_DB; Cortex
# answers from CORTEX_HOME\data\dms_demo.duckdb unless pointed elsewhere.
# Two files is the measured bug. Sync bronze into the serving file *before*
# Cortex starts (DuckDB lock). Demo schemas stay split (outbound vs OUT).
if (-not $env:DMS_WAREHOUSE_DB) {
  $env:DMS_WAREHOUSE_DB = Join-Path $RepoRoot "data\dms_demo.duckdb"
}
if (-not $env:CORTEX_WAREHOUSE_DB -and $cortexHome) {
  $discovered = Join-Path $cortexHome "data\dms_demo.duckdb"
  if (Test-Path $discovered) { $env:CORTEX_WAREHOUSE_DB = $discovered }
}
if (-not $env:DMS_ORACLE_WAREHOUSE -and $env:CORTEX_WAREHOUSE_DB) {
  $env:DMS_ORACLE_WAREHOUSE = $env:CORTEX_WAREHOUSE_DB
}

Write-Host "DMS open-all - repo $RepoRoot" -ForegroundColor Cyan
Write-Host "OPENVAULT_HOME=$($env:OPENVAULT_HOME)"
Write-Host "DMS python       $dmsPython"
if ($cortexHome) { Write-Host "Cortex checkout  $cortexHome" }
else { Write-Host "Cortex checkout not found at $CortexRoot or next to this repo (set CORTEX_HOME or -CortexRoot) - starting without Cortex" -ForegroundColor Yellow }
if ($openVaultHome) { Write-Host "OpenVault checkout $openVaultHome" }
else { Write-Host "OpenVault checkout not found at $OpenVaultRoot or next to this repo (set OPENVAULT_ROOT or -OpenVaultRoot) - starting without OpenVault" -ForegroundColor Yellow }
Write-Host ("DMS warehouse    {0}" -f $env:DMS_WAREHOUSE_DB)
if ($env:CORTEX_WAREHOUSE_DB) {
  Write-Host ("Cortex warehouse {0}" -f $env:CORTEX_WAREHOUSE_DB)
  $dmsWh = [System.IO.Path]::GetFullPath($env:DMS_WAREHOUSE_DB)
  $cxWh = [System.IO.Path]::GetFullPath($env:CORTEX_WAREHOUSE_DB)
  if ($dmsWh -ne $cxWh) {
    $syncScript = Join-Path $RepoRoot "scripts\sync_bronze_to_serving.py"
    if (Test-Path $syncScript) {
      Write-Host "Two warehouse files - copying bronze into the file chat reads..."
      & $dmsPython $syncScript
      if ($LASTEXITCODE -ne 0) {
        Write-Host "Bronze sync failed. Stop Cortex and run: python scripts\sync_bronze_to_serving.py" -ForegroundColor Yellow
      }
    }
  } else {
    Write-Host "Warehouse identity: one file"
  }
}

# --- Postgres (compose) ---
# The base compose file deliberately leaves postgres on `expose: 5432` so the
# appliance keeps Caddy as its only public port. This script runs the API on the
# host, so it must name the hostdb overlay too - without it the container is
# healthy and unreachable, the API silently falls back to the in-process Space
# store, and Spaces stop persisting across a restart.
#
# Compose now needs DMS_DB_PASSWORD (BANK-04, #271). Without it `compose up`
# exits before creating anything, so say why up front.
$dbPassword = Get-DmsDbPassword $ComposeDir
if ($dbPassword) {
  $env:DMS_DB_PASSWORD = $dbPassword
} else {
  # A whitespace-only value in the shell would pass compose's `:?` as a real
  # password, so clear it: compose then refuses, which is what we want.
  if ($null -ne $env:DMS_DB_PASSWORD) { Remove-Item Env:DMS_DB_PASSWORD }
  Write-Host "DMS_DB_PASSWORD is not set or is blank (shell or deploy\compose\.env). Compose will refuse to start postgres/api; set it and rerun." -ForegroundColor Yellow
}

function Invoke-Compose([string[]]$ComposeArgs, [string]$Label) {
  Push-Location $ComposeDir
  try {
    $out = & docker compose @ComposeArgs 2>&1
    if ($LASTEXITCODE -ne 0) {
      $last = ($out | ForEach-Object { "$_" } | Where-Object { $_.Trim() } | Select-Object -Last 1)
      Write-Host "Docker compose $Label failed (exit $LASTEXITCODE): $last" -ForegroundColor Yellow
    }
  } catch {
    Write-Host "Docker compose $Label skipped/failed: $_" -ForegroundColor Yellow
  } finally {
    Pop-Location
  }
}

$dockerOk = Initialize-DockerEngine $DockerWaitSeconds
if ($dockerOk) {
  Write-Host "Compose postgres (with host binding)..."
  Invoke-Compose @("-f", "docker-compose.yml", "-f", "docker-compose.hostdb.yml", "up", "-d", "postgres") "postgres"

  # Host-run control-plane tests need dms.spaces on this postgres even when
  # the compose API never comes up (lifespan never runs). Run before the API
  # container so this does not race the appliance lifespan migrate.
  Invoke-DmsAlembicUpgrade

  # Same two files as the postgres step: naming only the base file makes compose
  # see postgres as changed (no host port) and recreate it without 127.0.0.1:5432.
  Invoke-Compose @("-f", "docker-compose.yml", "-f", "docker-compose.hostdb.yml", "up", "-d", "api") "api"
}

# --- Siblings ---
if ($StartSiblings) {
  $ovHealth = "$OpenVaultUrl/api/healthz"
  if (Test-HttpOk $ovHealth) {
    Write-Host "OpenVault already ok"
  } elseif (-not $openVaultHome) {
    Write-Host "Skipping OpenVault: no checkout at $OpenVaultRoot (set OPENVAULT_ROOT or -OpenVaultRoot)" -ForegroundColor Yellow
  } else {
    $ovScript = Join-Path $openVaultHome "scripts\windows\Start-OpenVaultDemo.ps1"
    if (Test-Path $ovScript) {
      Write-Host "Starting OpenVault from $openVaultHome..."
      Start-Process powershell.exe -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $ovScript, "-OpenVaultRoot", $openVaultHome
      ) -WindowStyle Minimized
    } else {
      Write-Host "OpenVault start script missing: $ovScript" -ForegroundColor Yellow
    }
  }

  if (Test-HttpOk "$CortexUrl/health") {
    Write-Host "Cortex already ok"
    Write-Host "If Studio ingest cannot open the DMS lake, Cortex is holding it. Restart Cortex with DMS_WAREHOUSE_DB set to the Cortex file, not the DMS file."
  } elseif (-not $cortexHome) {
    Write-Host "Skipping Cortex: no checkout at $CortexRoot (set CORTEX_HOME or -CortexRoot); chat answers need Cortex on $CortexUrl" -ForegroundColor Yellow
  } else {
    $cxPkg = Join-Path $cortexHome "CortexOS"
    if (-not $CortexPython) {
      # Cortex's own venv when it runs. A venv copied from another machine points
      # at a base Python that is not here ("No Python at ..."), so fall back to PATH.
      $cxVenvPy = Join-Path $cortexHome ".venv\Scripts\python.exe"
      if (Test-PythonRuns $cxVenvPy) { $CortexPython = $cxVenvPy } else { $CortexPython = "python" }
    }
    if (-not (Test-Path $cxPkg)) {
      Write-Host "Skipping Cortex: $cxPkg not found" -ForegroundColor Yellow
    } elseif (-not (Test-PythonRuns $CortexPython)) {
      Write-Host "Skipping Cortex: no working Python ($CortexPython). Set CORTEX_PYTHON or -CortexPython." -ForegroundColor Yellow
    } else {
      Write-Host "Starting Cortex on :$cortexPort ($CortexPython, cwd $cortexHome)..."
      # Kill stale listener if Force-style reclaim needed
      try {
        Get-NetTCPConnection -LocalPort $cortexPort -State Listen -ErrorAction SilentlyContinue |
          ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 1
      } catch { }
      $l2Flag = if ($env:DMS_L2_ENABLED) { $env:DMS_L2_ENABLED } else { "0" }
      $l2ModelEnv = if ($env:DMS_L2_MODEL) { "`$env:DMS_L2_MODEL='$($env:DMS_L2_MODEL)'; " } else { "" }
      # Cortex warehouse.py reads DMS_WAREHOUSE_DB, not CORTEX_WAREHOUSE_DB.
      # Start-Process inherits this script's DMS lake; on Windows that exclusive-locks
      # Studio ingest (LINEAGE-05). Pin the child to the Cortex file.
      $cxWh = if ($env:CORTEX_WAREHOUSE_DB) { $env:CORTEX_WAREHOUSE_DB } else { Join-Path $cortexHome "data\dms_demo.duckdb" }
      $cxLog = Join-Path $RepoRoot "logs\cortex.host.log"
      Start-Process powershell.exe -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-Command",
        "`$env:PACK='dms'; `$env:OPENVAULT_HOME='$($env:OPENVAULT_HOME)'; `$env:OPENVAULT_URL='$OpenVaultUrl'; `$env:DMS_L2_ENABLED='$l2Flag'; `$env:DMS_WAREHOUSE_DB='$cxWh'; `$env:CORTEX_WAREHOUSE_DB='$cxWh'; ${l2ModelEnv}Set-Location '$cortexHome'; & '$CortexPython' -m uvicorn CortexOS.api.main:app --host 127.0.0.1 --port $cortexPort 2>&1 | Tee-Object -FilePath '$cxLog'"
      ) -WindowStyle Minimized
      Write-Host "Cortex log -> $cxLog (first start on a cold drive can take several minutes)"
    }
  }
}

# --- API ---
# Without Docker there is no compose API to wait for.
$apiOk = Wait-HttpOk $ApiUrl $(if ($dockerOk) { 45 } else { 2 })
if (-not $apiOk -and -not $NoLocalApiFallback) {
  Write-Host "Compose API not up - starting local uvicorn on :$apiPort..." -ForegroundColor Yellow
  $apiLog = Join-Path $RepoRoot "logs\api.host.log"
  $pyCmd = @(
    "`$env:OPENVAULT_HOME='$($env:OPENVAULT_HOME)'",
    "`$env:OPENVAULT_URL='$OpenVaultUrl'",
    "`$env:CORTEX_URL='$CortexUrl'",
    "`$env:DMS_ASK_MODE='$($env:DMS_ASK_MODE)'",
    "`$env:DMS_DEMO_FALLBACK='$($env:DMS_DEMO_FALLBACK)'",
    "`$env:DMS_LEARNED_MEMORY='$($env:DMS_LEARNED_MEMORY)'",
    "`$env:DMS_VQ_RAG='$($env:DMS_VQ_RAG)'",
    "`$env:DMS_INSIGHTS_TIMEOUT_S='$(if ($env:DMS_INSIGHTS_TIMEOUT_S) { $env:DMS_INSIGHTS_TIMEOUT_S } else { 60 })'",
    "`$env:DMS_WAREHOUSE_DB='$($env:DMS_WAREHOUSE_DB)'",
    "`$env:CORTEX_WAREHOUSE_DB='$($env:CORTEX_WAREHOUSE_DB)'",
    "Set-Location '$RepoRoot'",
    "& '$dmsPython' -m uvicorn dms_api.app:app --app-dir apps/api --host 127.0.0.1 --port $apiPort 2>&1 | Tee-Object -FilePath '$apiLog'"
  ) -join "; "
  Write-Host "API log -> $apiLog"
  Start-Process powershell.exe -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $pyCmd) -WindowStyle Minimized
  $apiOk = Wait-HttpOk $ApiUrl 60
}

if ($apiOk) { Write-Host "DMS API ok $ApiUrl" -ForegroundColor Green }
else { Write-Host "DMS API still DOWN at $ApiUrl" -ForegroundColor Red }

# --- UI ---
if ($StartUi) {
  if (-not (Test-HttpOk $UiUrl)) {
    $uiDir = Join-Path $RepoRoot "apps\ui"
    Write-Host "Starting Vite UI on :$uiPort..."
    # VITE_API_TARGET: vite.config.ts proxies /api there (default :8090).
    # npm.cmd, not npm: in PowerShell `npm` resolves to npm.ps1, which drops
    # `-- --host ... --port ...`, so Vite ran as `vite 127.0.0.1 3000` and bound
    # [::1]:5173 with the wrong root instead of 127.0.0.1:3000.
    Start-Process powershell.exe -ArgumentList @(
      "-NoProfile", "-ExecutionPolicy", "Bypass",
      "-Command",
      "`$env:VITE_API_TARGET='$apiBase'; Set-Location '$uiDir'; npm.cmd run dev -- --host 127.0.0.1 --port $uiPort"
    ) -WindowStyle Minimized
    [void](Wait-HttpOk $UiUrl 90)
  } else {
    Write-Host "UI already ok $UiUrl"
  }
}

$cxOk = Test-HttpOk "$CortexUrl/health"
$ovOk = Test-HttpOk "$OpenVaultUrl/api/healthz"
Write-Host ("Cortex    {0}  {1}" -f $(if ($cxOk) { "ok" } else { "DOWN" }), "$CortexUrl/health")
Write-Host ("OpenVault {0}  {1}" -f $(if ($ovOk) { "ok" } else { "DOWN" }), "$OpenVaultUrl/api/healthz")

# Warm the answer path before saying we are ready (#43).
#
# /health answering is liveness, not readiness. A cold engine returns 200 on
# /health while its first real submit still takes long enough to time out, so
# the launcher printed "Cortex ok" and the founder asked the first question
# straight into the slow path. That first question is the demo's first
# question, on a cold laptop.
#
# One throwaway ask absorbs the warm-up here instead. Its answer is discarded -
# what matters is that the slow path has been walked once before anyone is
# watching. Never fatal: if this cannot complete, the stack is still up and the
# operator should see the real failure on a real question, not a launcher
# refusing to finish.
if ($apiOk) {
  $apiBase = $ApiUrl -replace '/health$',''
  # A real Space id is required. An invalid one 404s on space_not_found in
  # well under a second, before the engine is touched at all - so it would
  # print "warm" having warmed nothing, which is worse than not trying.
  $warmSpace = $null
  try {
    $spaces = Invoke-RestMethod -Uri "$apiBase/v1/spaces" -UseBasicParsing -TimeoutSec 15
    if ($spaces -is [array] -and $spaces.Count -gt 0) { $warmSpace = $spaces[0].id }
    elseif ($spaces.spaces -and $spaces.spaces.Count -gt 0) { $warmSpace = $spaces.spaces[0].id }
  } catch { }

  if ($warmSpace) {
    Write-Host "Warming the answer path (first submit on a cold engine is slow)..."
    $warmBody = (@{ question = "warmup"; space_id = $warmSpace } | ConvertTo-Json -Compress)
    $warmStart = Get-Date
    try {
      Invoke-WebRequest -Uri "$apiBase/v1/chat/ask" -Method POST -Body $warmBody `
        -ContentType "application/json" -UseBasicParsing -TimeoutSec 180 | Out-Null
    } catch {
      # An abstain, a refusal, even a timeout are all fine. The answer is
      # discarded; what matters is that the slow path has been walked once
      # before anyone is watching. Never fatal - the stack is up either way,
      # and the operator should meet a real failure on a real question rather
      # than a launcher that refuses to finish.
    }
    $warmSecs = [math]::Round(((Get-Date) - $warmStart).TotalSeconds, 1)
    if ($warmSecs -lt 0.5) {
      Write-Host ("Warm-up returned in {0}s - too fast to have reached the engine; first real ask may still be slow" -f $warmSecs) -ForegroundColor Yellow
    } else {
      Write-Host ("Answer path warm ({0}s absorbed here instead of on your first question)" -f $warmSecs) -ForegroundColor Green
    }
  } else {
    Write-Host "Skipped answer-path warm-up (no Space to ask against yet)" -ForegroundColor Yellow
  }
}

Write-Host ""
Write-Host "URLs" -ForegroundColor Cyan
Write-Host "  Chat     $UiUrl/"
Write-Host "  Library  $UiUrl/library"
Write-Host "  Studio   $UiUrl/studio"
Write-Host "  API      $ApiUrl"
Write-Host "  Cortex   $CortexUrl"
Write-Host "  OpenVault $OpenVaultUrl"
Write-Host ""

if ($OpenBrowser) {
  $target = if (Test-HttpOk $UiUrl) { $UiUrl } else { $ApiUrl }
  Write-Host "Opening browser -> $target"
  Start-Process $target
}

Write-Host "Live smoke: python scripts/smoke_live_ask.py"
Write-Host "After a Studio upload (if chat cannot see it): stop Cortex, python scripts/sync_bronze_to_serving.py, restart"
Write-Host "Desktop shortcut: double-click Install-DesktopShortcut.bat once"
