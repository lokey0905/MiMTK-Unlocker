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

%PY% -m pip install --upgrade pip
if errorlevel 1 goto :error
%PY% -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto :error

echo [OK] Python 依賴安裝完成。
pause
exit /b 0

:error
echo [ERROR] Python 依賴安裝失敗。
pause
exit /b 1
