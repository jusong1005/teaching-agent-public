; NSIS installer & uninstaller hooks for Lectio.

; Stop bundled lectio-backend.exe process tree (never touches user's own python.exe)
; and give Windows 500ms to release .pyd / .dll file locks before overwriting or deleting files.
!macro _LectioStopBackend
  nsExec::ExecToLog 'taskkill /F /T /IM lectio-backend.exe'
  Sleep 500
!macroend

!macro _LectioWaitAppExit
  !define _LectioWaitId ${__LINE__}
  ; 应用内更新（/UPDATE）时旧版 Lectio.exe 刚拉起安装器并调用 exit(0)，最多轮询等待 4 秒让其释放文件锁，
  ; 避免 Restart Manager 瞬间误报权限不足或占用冲突。
  ${If} $UpdateMode = 1
  ${AndIf} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    StrCpy $0 0
    _lectio_wait_loop_${_LectioWaitId}:
      ClearErrors
      FileOpen $1 "$INSTDIR\${MAINBINARYNAME}.exe" a
      ${IfNot} ${Errors}
        FileClose $1
        Goto _lectio_wait_end_${_LectioWaitId}
      ${EndIf}
      IntOp $0 $0 + 1
      ${If} $0 < 16
        Sleep 250
        Goto _lectio_wait_loop_${_LectioWaitId}
      ${EndIf}
    _lectio_wait_end_${_LectioWaitId}:
  ${EndIf}
  !undef _LectioWaitId
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro _LectioWaitAppExit
  ; Close Lectio.exe first (prompts in interactive mode; auto-closes in passive /UPDATE mode).
  ; If the user cancels in interactive mode, installer aborts before we touch lectio-backend.exe.
  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
  !insertmacro _LectioStopBackend
  ; Clean previous bundled backend directory on overwrite/update so stale PyInstaller _internal DLLs never linger.
  ; User data in $INSTDIR\workspace is intentionally preserved.
  IfFileExists "$INSTDIR\backend\*.*" 0 +2
    RMDir /r "$INSTDIR\backend"
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
  !insertmacro _LectioStopBackend
!macroend

; When the user checks "Delete application data" on uninstall (and it is not an in-place update),
; also remove Lectio's default local workspace directories (imported PPTs, outputs, and .state/agent.db).
; Custom data directories migrated by the user to another location are intentionally left untouched.
!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $DeleteAppDataCheckboxState = 1
  ${AndIf} $UpdateMode <> 1
    SetShellVarContext current
    ; 仅当存在 Lectio 状态库标识时才递归清理 workspace，避免安装到公共目录时误删用户同名文件夹
    IfFileExists "$INSTDIR\workspace\.state\agent.db" 0 +2
      RMDir /r "$INSTDIR\workspace"
    IfFileExists "$LOCALAPPDATA\Lectio\workspace\.state\agent.db" 0 +2
      RMDir /r "$LOCALAPPDATA\Lectio\workspace"
    RMDir "$LOCALAPPDATA\Lectio"
    RMDir "$INSTDIR"
  ${EndIf}
!macroend
