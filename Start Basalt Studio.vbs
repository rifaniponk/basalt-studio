Set WshShell = CreateObject("WScript.Shell")
AppDir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
PythonW = AppDir & "\.venv\Scripts\pythonw.exe"
WshShell.CurrentDirectory = AppDir
WshShell.Run """" & PythonW & """ """ & AppDir & "\app.py""", 0, False
