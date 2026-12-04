@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
echo ============================================================
echo   CircuitPkg (芯积木) 本地可视化上位机工作台启动中...
echo   浏览器将自动打开 http://127.0.0.1:8765
echo ============================================================
py -m circuitpkg ui --port 8765
pause
