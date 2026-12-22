# Установка окружения для ассистента «Мия».
# Запуск:  powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$env:PYTHONUTF8 = "1"
New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "logs") | Out-Null
try { Start-Transcript -Path (Join-Path $PSScriptRoot "logs\install.log") -Force | Out-Null } catch { }
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

Write-Host "== 1/5 Виртуальное окружение ==" -ForegroundColor Cyan
if (-not (Test-Path $py)) {
    # Нужен именно Python 3.12: не для всех более новых версий есть готовые библиотеки.
    # Одной команды python мало: в Windows это часто заглушка Microsoft Store.
    $found = @()
    foreach ($root in "HKCU:\Software\Python\PythonCore", "HKLM:\Software\Python\PythonCore") {
        $key = Join-Path $root "3.12\InstallPath"
        if (Test-Path $key) {
            $dir = (Get-Item $key).GetValue("")
            if ($dir) { $found += (Join-Path $dir "python.exe") }
        }
    }
    $found += Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
    $found += Join-Path $env:ProgramFiles "Python312\python.exe"
    foreach ($drive in [System.IO.DriveInfo]::GetDrives()) {
        if (($drive.DriveType -eq "Fixed") -and $drive.IsReady) {
            $found += Join-Path $drive.Name "Python312\python.exe"
        }
    }
    $onPath = Get-Command python -ErrorAction SilentlyContinue
    if ($onPath -and ($onPath.Source -notlike "*\WindowsApps\*")) { $found += $onPath.Source }

    $base = $null
    $ErrorActionPreference = "Continue"
    foreach ($exe in $found) {
        if (-not (Test-Path $exe)) { continue }
        $version = & $exe -c "import sys; print('%d.%d' % sys.version_info[:2])"
        if ($version -eq "3.12") { $base = $exe; break }
    }
    if ($base) {
        Write-Host "   Python: $base"
        & $base -m venv .venv
    }
    $ErrorActionPreference = "Stop"
    if (-not $base) {
        throw "Не найден Python 3.12. Скачай его: https://www.python.org/downloads/release/python-31210/ и запусти install.bat ещё раз"
    }
    if (-not (Test-Path $py)) { throw "Не удалось создать окружение .venv" }
} else {
    Write-Host "   .venv уже есть"
}

Write-Host "== 2/5 Python-зависимости ==" -ForegroundColor Cyan
& $py -m pip install --upgrade pip -q
& $py -m pip install -r requirements.txt -q
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Write-Host "== 3/5 Офлайн-голос Piper ==" -ForegroundColor Cyan
$voiceDir = Join-Path $PSScriptRoot "assets\models\piper"
$voice = Join-Path $voiceDir "ru_RU-irina-medium.onnx"
if (-not (Test-Path $voice)) {
    New-Item -ItemType Directory -Force -Path $voiceDir | Out-Null
    & $py -c @"
import pathlib, requests
base = 'https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium/'
dst = pathlib.Path(r'$voiceDir')
for name in ['ru_RU-irina-medium.onnx', 'ru_RU-irina-medium.onnx.json']:
    p = dst / name
    if p.exists() and p.stat().st_size > 1000:
        print('  есть', name); continue
    r = requests.get(base + name, timeout=180); r.raise_for_status()
    p.write_bytes(r.content); print('  скачан', name)
"@
    if ($LASTEXITCODE -ne 0) { throw "Не скачался голос Piper. Проверь интернет или VPN и запусти ещё раз" }
} else {
    Write-Host "   голос уже скачан"
}

Write-Host "== 4/5 Модель распознавания речи ==" -ForegroundColor Cyan
& $py -c @"
from app.voice.stt import STT
stt = STT('small')
stt.preload(progress=lambda m: print('  ', m))
print('   готово' if stt.ready else '   не удалось загрузить модель')
raise SystemExit(0 if stt.ready else 1)
"@
if ($LASTEXITCODE -ne 0) { throw "Не скачалась модель речи. Проверь интернет или VPN и запусти ещё раз" }

Write-Host "== 5/5 Автозапуск ==" -ForegroundColor Cyan
& $py -c @"
from app.config import Config
from app.autostart import ensure
cfg = Config.load()
ensure(cfg.autostart)
print('   автозапуск:', 'включён' if cfg.autostart else 'выключен')
"@

Write-Host ""
Write-Host "Готово. Запуск: .\run.bat" -ForegroundColor Green
try { Stop-Transcript | Out-Null } catch { }
