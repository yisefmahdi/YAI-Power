' Portable silent launcher for Laptop Power Monitor (works with ANY Python 3 install on Windows)
Set objShell = CreateObject("WScript.Shell")
Set objFSO = CreateObject("Scripting.FileSystemObject")
Set objEnv = objShell.Environment("Process")
objEnv("NO_BROWSER") = "1"
scriptDir = objFSO.GetParentFolderName(WScript.ScriptFullName)
objShell.CurrentDirectory = scriptDir

' Try locating pythonw.exe dynamically via PATH first
pythonwPath = ""
On Error Resume Next
Set execObj = objShell.Exec("where.exe pythonw.exe")
If Err.Number = 0 Then
  Do While Not execObj.StdOut.AtEndOfStream
    candidate = Trim(execObj.StdOut.ReadLine())
    If Len(candidate) > 0 And objFSO.FileExists(candidate) And InStr(LCase(candidate), "windowsapps") = 0 Then
      pythonwPath = candidate
      Exit Do
    End If
  Loop
End If
On Error GoTo 0

If pythonwPath = "" Then
  pythonwPath = "pythonw.exe"
End If

objShell.Run """" & pythonwPath & """ """ & scriptDir & "\server.py""", 0, False
