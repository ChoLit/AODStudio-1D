@echo off
setlocal
cd /d "%~dp0"
for /f "usebackq delims=" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSROOT=%%i"
if not defined VSROOT exit /b 1
call "%VSROOT%\VC\Auxiliary\Build\vcvars64.bat" || exit /b 1
rem Build the checked-in adapter using a locally installed SDK.
if /I not "%~1"=="select" cl /nologo /std:c++17 /O2 /MT /EHsc /utf-8 /D_CRT_SECURE_NO_WARNINGS /LD original_core.cpp common\ostools\spcm_ostools_win.cpp /Fe:original_core.dll || exit /b 1
cl /DSELECT_OPT /nologo /std:c++17 /O2 /MT /EHsc /utf-8 /D_CRT_SECURE_NO_WARNINGS /LD original_core.cpp common\ostools\spcm_ostools_win.cpp /Fe:original_select.dll || exit /b 1
