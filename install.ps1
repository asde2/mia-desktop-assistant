# Установка окружения для ассистента «Мия».
# Запуск:  powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

Write-Host "== 1/5 Виртуальное окружение ==" -ForegroundColor Cyan
if (-not (Test-Path $py)) {
    python -m venv .venv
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
} else {
    Write-Host "   голос уже скачан"
}

Write-Host "== 4/5 Модель распознавания речи ==" -ForegroundColor Cyan
& $py -c @"
from app.voice.stt import STT
stt = STT('small')
stt.preload(progress=lambda m: print('  ', m))
print('   готово' if stt.ready else '   не удалось загрузить модель')
"@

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
