@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem 沒有 git 時改下載 ZIP；LKP_COMMIT 要和 tools/lkpatcher submodule 指向的 commit 一致
set "LKP=%~dp0tools\lkpatcher"
set "LKP_COMMIT=270937fbb550ba663587b58909c98d1e065bb12c"
set "LKP_ZIP_URL=https://github.com/lokey0905/lkpatcher/archive/%LKP_COMMIT%.zip"
rem liblk 不在 PyPI，lkpatcher 原本用 git+https 安裝；改用 GitHub ZIP 就不需要 git
set "LIBLK_COMMIT=75c8f14f16457b6c53d950d18d1ed7d2a665bed6"
set "LIBLK_ZIP_URL=https://github.com/R0rt1z2/liblk/archive/%LIBLK_COMMIT%.zip"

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

%PY% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
    echo [ERROR] 需要 Python 3.10 以上版本。
    pause
    exit /b 1
)

if not exist "%LKP%\pyproject.toml" (
    call :fetch_lkpatcher
    if errorlevel 1 goto :error
)

%PY% -m pip install --upgrade pip
if errorlevel 1 goto :error
%PY% -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto :error

%PY% -m pip install "%LIBLK_ZIP_URL%"
if errorlevel 1 goto :error

set "LKP_REQ=%TEMP%\lkpatcher-requirements.txt"
findstr /v /i /b /c:"liblk" "%LKP%\requirements.txt" > "%LKP_REQ%"
%PY% -m pip install -r "%LKP_REQ%"
if errorlevel 1 goto :error
del "%LKP_REQ%" >nul 2>nul

%PY% -m pip install --no-deps -e "%LKP%"
if errorlevel 1 goto :error

echo [OK] Python 依賴安裝完成。
pause
exit /b 0

:error
if defined LKP_REQ del "%LKP_REQ%" >nul 2>nul
if defined LKP_ZIP del "%LKP_ZIP%" >nul 2>nul
if defined LKP_STAGE if exist "%LKP_STAGE%" rmdir /s /q "%LKP_STAGE%"
echo [ERROR] Python 依賴安裝失敗。
pause
exit /b 1

:fetch_lkpatcher
if not exist "%~dp0.git" goto :download_lkpatcher
where git >nul 2>nul
if errorlevel 1 goto :download_lkpatcher
echo [INFO] 透過 git 取得 lkpatcher submodule...
git submodule update --init --recursive
exit /b

:download_lkpatcher
echo [INFO] 沒有 git 或不是 git clone，改從 GitHub 下載 lkpatcher ZIP...
set "LKP_ZIP=%TEMP%\lkpatcher-%LKP_COMMIT%.zip"
"%SystemRoot%\System32\curl.exe" -fL -o "%LKP_ZIP%" "%LKP_ZIP_URL%"
if errorlevel 1 exit /b 1
rem 先解壓到暫存目錄，確認完整後才複製到 tools\lkpatcher
set "LKP_STAGE_CANDIDATE=%TEMP%\lkpatcher-stage-%RANDOM%-%RANDOM%"
mkdir "%LKP_STAGE_CANDIDATE%" 2>nul
if errorlevel 1 exit /b 1
set "LKP_STAGE=%LKP_STAGE_CANDIDATE%"
set "LKP_STAGE_CANDIDATE="
"%SystemRoot%\System32\tar.exe" -xf "%LKP_ZIP%" -C "%LKP_STAGE%" --strip-components=1
if errorlevel 1 exit /b 1
if not exist "%LKP_STAGE%\pyproject.toml" (
    echo [ERROR] lkpatcher ZIP 內容不完整。
    exit /b 1
)
if not exist "%LKP%" mkdir "%LKP%"
dir /b /a "%LKP%" 2>nul | "%SystemRoot%\System32\findstr.exe" . >nul
if not errorlevel 1 goto :lkpatcher_not_empty
xcopy "%LKP_STAGE%\*" "%LKP%\" /E /I /H /Y >nul
if errorlevel 1 exit /b 1
(echo %LKP_COMMIT%) > "%LKP%\.source-commit"
del "%LKP_ZIP%" >nul 2>nul
set "LKP_ZIP="
rmdir /s /q "%LKP_STAGE%"
set "LKP_STAGE="
exit /b 0

:lkpatcher_not_empty
echo [ERROR] tools\lkpatcher 裡有不完整的舊檔案，請清空這個資料夾後再執行一次。
exit /b 1
