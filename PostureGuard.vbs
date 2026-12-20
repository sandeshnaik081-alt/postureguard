' Silent one-click launcher for PostureGuard (no console window).
' Run setup_and_run.bat once first so .venv is installed.
Option Explicit

Dim fso, shell, appDir, pythonw, scriptPath, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

appDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = fso.BuildPath(appDir, ".venv\Scripts\pythonw.exe")
scriptPath = fso.BuildPath(appDir, "main.py")

If Not fso.FileExists(pythonw) Then
    ' First-time setup needed; launch visible installer batch script instead.
    shell.Run """" & fso.BuildPath(appDir, "setup_and_run.bat") & """", 1, False
    WScript.Quit 0
End If

shell.CurrentDirectory = appDir
cmd = """" & pythonw & """ """ & scriptPath & """"
shell.Run cmd, 0, False
