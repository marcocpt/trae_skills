@echo off
rem 由 Mac 侧 launch.sh 通过 prlctl 调用：读 req.txt 的第一行（已是盘符路径），用 IAR 打开。
rem 盘符路径下 IAR 的预构建 "cd <工程目录>" 才能正常工作。
setlocal
set "REQ=\\Mac\Home\.iar-vm\req.txt"
set "PROJ="
for /f "usebackq delims=" %%L in ("%REQ%") do if not defined PROJ set "PROJ=%%L"
if not defined PROJ exit /b 1

set "IARB="
for /d %%D in ("C:\Program Files\IAR Systems\Embedded Workbench*") do (
    if exist "%%D\common\bin\IarIdePm.exe" set "IARB=%%D\common\bin\IarIdePm.exe"
)
if not defined IARB exit /b 2
if not exist "%PROJ%" exit /b 3

start "IAR" "%IARB%" "%PROJ%"
endlocal
