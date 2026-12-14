# Збирає dist\pdfmrc\ (pdfmrc-gui.exe, pdfmrc.exe і спільна _internal) та архів для релізу.
# Запуск із кореня проєкту: powershell -ExecutionPolicy Bypass -File packaging\build.ps1
$ErrorActionPreference = "Stop"
$py = if (Test-Path .venv\Scripts\python.exe) { ".venv\Scripts\python.exe" } else { "python" }
& $py -m PyInstaller --noconfirm --clean packaging\pdfmrc.spec
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$version = & $py -c "import pdfmrc; print(pdfmrc.__version__)"
Copy-Item LICENSE, THIRD_PARTY_NOTICES.md, pdfmrc\presets.toml dist\pdfmrc\
Copy-Item -Recurse -Force licenses dist\pdfmrc\
$zip = "dist\pdfmrc-$version-windows-x64.zip"
Compress-Archive -Force -Path dist\pdfmrc -DestinationPath $zip
Write-Output $zip
