@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if not errorlevel 1 (
    set "PY=py -3"
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo [ERROR] 找不到 Python 3，請先安裝並加入 PATH。
        pause
        exit /b 1
    )
    set "PY=python"
)

if not exist "private.key" (
    echo [ERROR] 找不到 private.key
    pause
    exit /b 1
)

%PY% -c "import cryptography" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] 尚未安裝 Python 依賴。
    echo 請先執行 install_dependencies.bat
    pause
    exit /b 1
)

%PY% "%~dp0xiaomi_unlock_min.py"
set "RC=%errorlevel%"
pause
exit /b %RC%
