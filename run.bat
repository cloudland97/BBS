@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
chcp 65001 > nul

if not exist logs mkdir logs

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
:: Import every third-party package bot.py needs, not just discord: a venv missing
:: any one of these starts fine and then crash-loops on import.
:: Rebuild retries run before the watchdog lock, so they are capped (12 x 5 min):
:: two copies retrying forever would delete each other's venv.
set VENV_TRIES=0
:venv_check
"%VENV_PY%" -c "import discord, aiohttp, icalendar, dotenv, matplotlib, alembic, curl_cffi" > nul 2>&1
if errorlevel 1 (
    echo [%date% %time%] venv broken, recreating... >> logs\startup_error.txt
    echo venv broken - recreating...
    :: Only processes holding this venv open, never every python.exe on the machine:
    :: a bare IMAGENAME filter also killed the BBS-SCV bridge and the external watchers.
    powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and ($_.ExecutablePath -like '%~dp0.venv\*' -or $_.CommandLine -like '*bot.py*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
    powershell -NoProfile -Command "Start-Sleep -Seconds 2"
    rmdir /s /q .venv > nul 2>&1
    py -3.14 -m venv .venv
    if errorlevel 1 (
        echo [%date% %time%] python -m venv failed >> logs\startup_error.txt
        echo [ERROR] Failed to create venv. Check Python installation.
        goto venv_retry
    )
    echo Installing packages...
    "%VENV_PY%" -m pip install -r requirements.txt -c requirements.lock
    if errorlevel 1 (
        echo [%date% %time%] pip install failed >> logs\startup_error.txt
        echo [ERROR] pip install failed.
        goto venv_retry
    )
    echo venv restored successfully.
)
goto venv_ok

:venv_retry
set /a VENV_TRIES+=1
if %VENV_TRIES% GEQ 12 (
    echo [%date% %time%] venv rebuild gave up after %VENV_TRIES% tries >> logs\startup_error.txt
    exit /b 1
)
:: ping, not Start-Sleep: a PowerShell that fails to spawn sleeps 0 s (2026-10-06 hot loop).
ping -n 301 127.0.0.1 > nul
goto venv_check

:venv_ok


set DELAY=5

:: Single-instance guard for the watchdog itself. Two copies of this script
:: fight each other: every :restart kills any python running bot.py, so the
:: second watchdog kills the first one's healthy bot and vice versa, which is
:: exactly the crash loop observed from 2026-09-01 (1,622 restarts).
:: Redirecting to a file takes an exclusive handle held for this process
:: lifetime; a second instance cannot open it. The OS releases the handle even
:: on a hard kill, so a lock held by a live process is the only kind there is.
call :take_lock
if errorlevel 1 (
    echo [%date% %time%] another run.bat watchdog already running - exiting >> logs\startup_error.txt
    echo Another run.bat watchdog is already running. Exiting.
    exit /b 1
)
exit /b 0

:: --- lock helpers ---------------------------------------------------------
:take_lock
:: An older run.bat from before this guard existed holds no lock at all, so
:: the file lock alone cannot see it and the two would still fight over
:: bot.py. Check the process table first - before taking the lock, so the
:: PowerShell probe can never inherit the lock handle - and stand down for any
:: watchdog that started before us.
call :count_other_watchdogs
if not "!OTHER_WATCHDOGS!"=="0" exit /b 1
:: Only the redirection itself runs with stderr suppressed. Everything the
:: watchdog launches keeps its own stderr, or bot.py crash output would be
:: discarded for the whole lifetime of the watchdog.
2>nul (
    9>>"logs\watchdog.lock" (
        call :runloop
        exit /b 0
    )
)
:: Refused even though no older watchdog is running, so the holder is a
:: leftover process and the lock is stale: clear it and try once more rather
:: than refusing to start forever.
echo [%date% %time%] watchdog lock held with no live watchdog - clearing stale holder >> logs\startup_error.txt
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*bot.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
powershell -NoProfile -Command "Start-Sleep -Seconds 2"
2>nul (
    9>>"logs\watchdog.lock" (
        call :runloop
        exit /b 0
    )
)
exit /b 1

:count_other_watchdogs
:: Counts run.bat watchdogs that started BEFORE this one. Excludes our own
:: process chain, not just one parent: `for /f` runs its command through an
:: extra cmd.exe, so this watchdog is PowerShell's grandparent and would
:: otherwise count itself. Comparing start times rather than counting all
:: others keeps two simultaneous starts from both standing down.
:: Fail closed: the default is 1, and only an explicit 0 from PowerShell
:: clears it, so a probe that errors out never licenses killing anything.
set "OTHER_WATCHDOGS=1"
set "WD_COUNT="
for /f "usebackq" %%c in (`powershell -NoProfile -Command "$ids = @(); $p = $PID; while ($p -and $ids.Count -lt 8) { $ids += $p; $p = (Get-CimInstance Win32_Process -Filter ('ProcessId=' + $p)).ParentProcessId }; $all = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'cmd.exe' -and $_.CommandLine -like '*run.bat*' }); $mine = ($all | Where-Object { $ids -contains $_.ProcessId } | Sort-Object CreationDate | Select-Object -First 1).CreationDate; if ($mine) { @($all | Where-Object { $ids -notcontains $_.ProcessId -and $_.CreationDate -lt $mine }).Count } else { @($all | Where-Object { $ids -notcontains $_.ProcessId }).Count }"`) do set "WD_COUNT=%%c"
:: Only an explicit 0 clears the fail-closed default.
if "!WD_COUNT!"=="0" set "OTHER_WATCHDOGS=0"
exit /b 0

:runloop
:restart
:: 이전 bot.py 프로세스 잔존 시 종료
:: Matches bot.py alone: an instance started as `python bot.py` from this folder
:: has no venv path anywhere in its command line, so the old path filter left it
:: running and every DM went out twice. bot.py is unique to this project on this
:: machine; bot.py itself also refuses to start twice (utils/single_instance.py).
powershell -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*bot.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
powershell -NoProfile -Command "Start-Sleep -Seconds 1"

echo [%date% %time%] bot start
:: Every start goes to the log, not only short runs: utils/ops_health counts
:: these lines, so a bot that dies after more than a minute still pages.
echo [%date% %time%] bot start >> logs\startup_error.txt
set PYTHONIOENCODING=utf-8
:: Clear before each capture: `for /f` leaves the variable untouched when the
:: command emits nothing, so a transient PowerShell failure used to leave a
:: stale value from the previous cycle and produce nonsense elapsed times
:: (logs recorded "bot exited after -1784956267s").
set "T0="
for /f %%a in ('powershell -NoProfile -Command "[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()"') do set T0=%%a
:: 9>nul gives the child its own handle 9 instead of the inherited watchdog
:: lock: without it an orphaned bot.py would keep the lock open and every
:: later run.bat would be refused forever.
:: Single `>` truncates per run, on purpose. The root logger's StreamHandler
:: writes the whole INFO stream to stderr, so appending duplicated bot.log into
:: an unbounded file. The previous run's file is kept as bot_stderr.prev.log
:: first, so the crash that caused this restart survives one more start.
if exist "logs\bot_stderr.log" move /y "logs\bot_stderr.log" "logs\bot_stderr.prev.log" >nul 2>&1
"%VENV_PY%" bot.py 2>"logs\bot_stderr.log" 9>nul
set "T1="
for /f %%a in ('powershell -NoProfile -Command "[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()"') do set T1=%%a
:: RAN stays undefined when either timestamp is missing (PowerShell failed to
:: spawn): an unknown run length must not read as a 0s run or a healthy one.
set "RAN="
if defined T0 if defined T1 set /a RAN=T1-T0
if defined RAN if !RAN! LSS 0 set "RAN="

:: A run lasting a minute means the bot actually came up, so reset the wait.
:: Anything shorter is a startup failure -- a bad token, a held single-instance
:: lock, a corrupt DB -- and retrying every 5s forever just hammers the Discord
:: login endpoint and buries the real error in restart spam.
if not defined RAN (
    if !DELAY! LSS 60 set DELAY=60
    echo [%date% %time%] bot run time unknown - backing off !DELAY!s >> logs\startup_error.txt
) else if !RAN! GEQ 60 (
    set DELAY=5
) else (
    set /a DELAY=DELAY*3
    if !DELAY! GTR 300 set DELAY=300
    echo [%date% %time%] bot exited after !RAN!s - backing off !DELAY!s >> logs\startup_error.txt
)

echo [%date% %time%] bot stop - restart in !DELAY!s...
:: ping, not `timeout` or PowerShell: timeout.exe aborts at once when stdin
:: is not a console (the hidden launcher), and Start-Sleep did nothing whenever
:: PowerShell failed to spawn, so the loop spun with no delay (2026-10-06:
:: 99 restarts in one minute). ping waits about one second per echo after the first.
set /a PING_N=DELAY+1
ping -n !PING_N! 127.0.0.1 >nul
goto restart
