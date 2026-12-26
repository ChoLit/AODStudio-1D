@echo off
setlocal
cd /d "%~dp0"
for /f "usebackq delims=" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSROOT=%%i"
if not defined VSROOT exit /b 1
call "%VSROOT%\VC\Auxiliary\Build\vcvars64.bat" || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /LD motion_compact.cpp /Fe:motion_compact.dll || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /LD wave_analysis.cpp /Fe:wave_analysis.dll || exit /b 1
call build_original.cmd || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /LD move16.cpp /Fe:move_reserve.dll || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /LD phase_search.cpp /Fe:phase16.dll || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /LD signal.cpp array_wave.cpp /Fe:signal16.dll || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /LD camera_view.cpp /Fe:camera_view.dll || exit /b 1
call build_directed.cmd || exit /b 1
call build_native.cmd || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /LD motion_trial.cpp /Fe:motion_trial.dll || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /LD fast.cpp /Fe:fast.dll
exit /b %errorlevel%


