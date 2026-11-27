; NSIS uninstaller hook for Lectio.
; When the user checks "Delete application data" on uninstall (and it is not an in-place update),
; also remove Lectio's default local workspace directories (imported PPTs, outputs, and .state/agent.db).
; Custom data directories migrated by the user to another location are intentionally left untouched.
!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $DeleteAppDataCheckboxState = 1
  ${AndIf} $UpdateMode <> 1
    SetShellVarContext current
    RMDir /r "$INSTDIR\workspace"
    RMDir /r "$LOCALAPPDATA\Lectio\workspace"
    RMDir "$LOCALAPPDATA\Lectio"
    RMDir "$INSTDIR"
  ${EndIf}
!macroend
