' start-bots.vbs -- hidden launcher for both BBS bots (no console windows).
' Runs the existing .bat files unmodified so their self-heal / restart loops
' keep working; only the windows are hidden. Startup shortcut BBS_Bots.lnk
' points here (via wscript.exe). For a visible/debug run start run.bat directly. Lives in C:\DEV\BBS.
'
' Idempotent: a bot whose supervisor or process is already running is skipped.
' Two copies of run.bat kill each other's bot every restart cycle (the crash
' loop of 2026-09-01..06 started with this launcher running twice), and a
' second start_bot.bat only bounces the bridge. Launching is therefore gated
' on a process check, so double-clicking this file or a repeated logon is
' harmless.

Option Explicit

Dim sh, wmi, fso, botsHost
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

' Bots start only on the PC named in data\bots_host.txt (untracked, first line).
' A second PC would put another instance on the same tokens, so a missing file
' or another name means standby.
Const HOST_FILE = "C:\DEV\BBS\data\bots_host.txt"
If Not fso.FileExists(HOST_FILE) Then WScript.Quit 0
botsHost = ""
' A failed read must not raise: wscript would show a modal box nobody sees.
On Error Resume Next
With fso.OpenTextFile(HOST_FILE, 1)
    If Not .AtEndOfStream Then botsHost = Trim(.ReadLine)
    .Close
End With
On Error GoTo 0
If UCase(botsHost) <> UCase(sh.ExpandEnvironmentStrings("%COMPUTERNAME%")) Then WScript.Quit 0
Set wmi = GetObject("winmgmts:\\.\root\cimv2")

Function CountProcesses(nameFilter, cmdFragment)
    ' Number of processes named nameFilter whose command line contains cmdFragment.
    Dim procs, p, n
    n = 0
    Set procs = wmi.ExecQuery("SELECT CommandLine FROM Win32_Process WHERE Name = '" & nameFilter & "'")
    For Each p In procs
        If Not IsNull(p.CommandLine) Then
            If InStr(1, p.CommandLine, cmdFragment, vbTextCompare) > 0 Then n = n + 1
        End If
    Next
    CountProcesses = n
End Function

' Discord bot: run.bat is a watchdog loop, so its cmd.exe is the thing to test.
If CountProcesses("cmd.exe", "run.bat") = 0 Then
    sh.Run "cmd /c ""C:\DEV\BBS\run.bat""", 0, False
End If

' Telegram bridge: start_bot.bat is a restart loop too, so its cmd.exe counts as
' running even while the bridge python is down between restarts (backoff sleep).
If CountProcesses("cmd.exe", "start_bot.bat") = 0 And CountProcesses("python.exe", "telegram_bridge.py") = 0 Then
    sh.Run "cmd /c ""C:\DEV\BBS-SCV\start_bot.bat""", 0, False
End If
