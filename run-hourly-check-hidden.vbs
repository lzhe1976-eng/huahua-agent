Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell -WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File """ & scriptDir & "\agent-hourly-check.ps1""", 0, False
