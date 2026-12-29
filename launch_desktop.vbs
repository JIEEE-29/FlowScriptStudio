Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "d:\JJgemini\FlowScriptStudio"
WshShell.Run """d:\JJgemini\FlowScriptStudio\.venv\Scripts\pythonw.exe"" ""d:\JJgemini\FlowScriptStudio\app.py""", 0, False
