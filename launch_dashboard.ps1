$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$cfgPath = Join-Path $root 'config.json'
$port = 38417
$logPath = Join-Path $env:LOCALAPPDATA 'RemotePCControl\server.log'
if (Test-Path -LiteralPath $cfgPath) {
    try {
        $cfg = Get-Content -LiteralPath $cfgPath -Raw | ConvertFrom-Json
        if ($cfg.port) { $port = [int]$cfg.port }
    } catch {}
}

$url = "http://127.0.0.1:$port/"

function Test-ServerReady {
    try {
        $res = Invoke-RestMethod -UseBasicParsing -Uri "${url}api/health" -TimeoutSec 1
        return ($res.status -eq 'ok')
    } catch {
        return $false
    }
}

function Test-PythonWReady {
    param([string]$PythonWPath)
    if (-not $PythonWPath -or -not (Test-Path -LiteralPath $PythonWPath)) {
        return $false
    }
    if ($PythonWPath -match '\\WindowsApps\\') {
        return $false
    }
    $pyDir = Split-Path -Parent $PythonWPath
    $pythonExe = Join-Path $pyDir 'python.exe'
    if (-not (Test-Path -LiteralPath $pythonExe)) {
        return $true
    }
    try {
        $p = Start-Process -FilePath $pythonExe -ArgumentList '-c "import fastapi, uvicorn, segno, psutil, pycaw, PIL, winpty, screen_brightness_control"' -WindowStyle Hidden -Wait -PassThru
        return ($p.ExitCode -eq 0)
    } catch {
        return $false
    }
}

$mutex = New-Object System.Threading.Mutex($false, "Local\RemotePCControl_$port")
$locked = $false
try {
    try { $locked = $mutex.WaitOne(15000) }
    catch [System.Threading.AbandonedMutexException] { $locked = $true }

    if (-not (Test-ServerReady)) {
        $localDir = Join-Path $env:LOCALAPPDATA 'RemotePCControl'
        $localVenvPy = Join-Path $localDir '.venv\Scripts\pythonw.exe'
        $pyPathFile = Join-Path $localDir 'python_path.txt'
        $repoVenvPy = Join-Path $root '.venv\Scripts\pythonw.exe'
        $candidates = @($localVenvPy)
        if (Test-Path -LiteralPath $pyPathFile) {
            $savedPy = (Get-Content -LiteralPath $pyPathFile -TotalCount 1 -ErrorAction SilentlyContinue).Trim()
            if ($savedPy) {
                $candidates += (Join-Path (Split-Path -Parent $savedPy) 'pythonw.exe')
            }
        }
        $candidates += $repoVenvPy
        foreach ($cmd in @(Get-Command pythonw.exe -All -ErrorAction SilentlyContinue)) {
            if ($cmd.Source -and $cmd.Source -notmatch '\\WindowsApps\\') {
                $candidates += $cmd.Source
            }
        }
        $pythonw = $null
        foreach ($cand in $candidates) {
            if (Test-PythonWReady $cand) {
                $pythonw = $cand
                break
            }
        }
        if (-not $pythonw) {
            throw "Python virtual environment not found or missing dependencies. Please run setup.bat first on this PC."
        }
        $appScript = Join-Path $root 'app.py'
        $logStartLen = if (Test-Path -LiteralPath $logPath) { (Get-Item -LiteralPath $logPath).Length } else { 0 }
        $proc = Start-Process -FilePath $pythonw -ArgumentList "`"$appScript`"" -WorkingDirectory $root -WindowStyle Hidden -PassThru
        $deadline = [DateTime]::UtcNow.AddSeconds(12)
        while (-not (Test-ServerReady)) {
            if ($proc.HasExited) {
                $tail = ''
                if (Test-Path -LiteralPath $logPath) {
                    $curLen = (Get-Item -LiteralPath $logPath).Length
                    if ($curLen -gt $logStartLen) {
                        $fs = [System.IO.File]::Open($logPath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
                        try {
                            $null = $fs.Seek($logStartLen, [System.IO.SeekOrigin]::Begin)
                            $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
                            $newText = $sr.ReadToEnd().Trim()
                            if ($newText) { $tail = "`n`n$newText" }
                        } finally {
                            $fs.Dispose()
                        }
                    } else {
                        $tail = "`n`n" + ((Get-Content -LiteralPath $logPath -Tail 12) -join "`n")
                    }
                }
                throw "Remote PC Control exited unexpectedly (code $($proc.ExitCode)).$tail"
            }
            if ([DateTime]::UtcNow -ge $deadline) {
                throw "Remote PC Control did not become ready in time."
            }
            Start-Sleep -Milliseconds 200
        }
    }
} catch {
    $shell = New-Object -ComObject WScript.Shell
    $null = $shell.Popup($_.Exception.Message, 0, 'Remote PC Control', 16)
    throw
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}

Start-Process $url
