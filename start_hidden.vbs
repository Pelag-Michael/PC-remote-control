Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
localDir = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\RemotePCControl"
pythonw = localDir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pythonw) Then
    pyPathFile = localDir & "\python_path.txt"
    If fso.FileExists(pyPathFile) Then
        Set ts = fso.OpenTextFile(pyPathFile, 1)
        If Not ts.AtEndOfStream Then
            savedPy = Trim(ts.ReadLine)
            If savedPy <> "" Then
                pythonw = fso.GetParentFolderName(savedPy) & "\pythonw.exe"
            End If
        End If
        ts.Close
    End If
End If
If Not fso.FileExists(pythonw) Then
    pythonw = dir & "\.venv\Scripts\pythonw.exe"
End If
If Not fso.FileExists(pythonw) Then
    MsgBox "Python environment not found. Please run setup.bat first.", 16, "Remote PC Control"
    WScript.Quit 1
End If
script = dir & "\app.py"
shell.CurrentDirectory = dir
shell.Run """" & pythonw & """ """ & script & """", 0, False
