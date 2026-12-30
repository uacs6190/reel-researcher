@echo off
rem Instagram and YouTube change often. This gets the newest downloader and restarts the program.
"%~dp0.venv\Scripts\python.exe" -m pip install --upgrade "yt-dlp[default,curl-cffi]" deno
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*-m reelr run*' -and $_.Name -like 'python*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
call "%~dp0start.cmd"
