; Check the actual installation files before replacing or deleting any payload.
; Installation ends current-user MKLink work, including legacy Skill/MCP.
; Retain the file gate for permissions and unrelated processes holding files.
Var MklinkBlockedFile
Var MklinkFileError
Var MklinkPrepareMessage
Var MklinkStagedMain
!include "${__FILEDIR__}\installer-update-lock.nsh"
!include "${__FILEDIR__}\installer-elevation.nsh"
!ifndef MKLINK_PREPARE_SCRIPT
  !define MKLINK_PREPARE_SCRIPT "${__FILEDIR__}\installer-prepare.ps1"
!endif

!macro MKLINK_INSPECT_FILE FILE
  ${If} ${FileExists} "$INSTDIR\${FILE}"
    ; Match NSIS File's GENERIC_WRITE / FILE_SHARE_READ without truncation.
    System::Call 'kernel32::CreateFileW(w "$INSTDIR\${FILE}", i 0x40000000, i 1, p 0, i 3, i 0x80, p 0) p .r0 ?e'
    Pop $MklinkFileError
    ${If} $0 == -1
      StrCpy $MklinkBlockedFile "$INSTDIR\${FILE}"
      Goto inspected
    ${EndIf}
    System::Call 'kernel32::CloseHandle(p r0)'
  ${EndIf}
!macroend

; Files may be missing after an old uninstall or an interrupted upgrade.
; Probe the selected directory before stopping clients or cleaning metadata.
Function MklinkCheckInstallDirectory
  Push $0
  Push $1
  StrCpy $MklinkBlockedFile "$INSTDIR"
  System::Call 'shell32::SHCreateDirectoryExW(p 0, w "$INSTDIR", p 0) i .r0'
  StrCpy $MklinkFileError $0
  ${If} $0 == 0
  ${OrIf} $0 == 183
    ; CREATE_NEW and DELETE_ON_CLOSE leave existing files untouched.
    System::Call 'kernel32::GetCurrentProcessId() i .r1'
    System::Call 'kernel32::CreateFileW(w "$INSTDIR\.mklink-write-$1.tmp", i 0x40000000, i 0, p 0, i 1, i 0x04000100, p 0) p .r0 ?e'
    Pop $MklinkFileError
    ${If} $0 != -1
      System::Call 'kernel32::CloseHandle(p r0)'
      StrCpy $MklinkBlockedFile ""
    ${EndIf}
  ${EndIf}
  Pop $1
  Pop $0
FunctionEnd

; Do not truncate a working launcher or offer "Ignore" if a scanner opens
; the destination between the gate and extraction. Stage on the same volume.
!macro MKLINK_REPLACE_MAIN SOURCE NAME
  ClearErrors
  GetTempFileName $MklinkStagedMain "$INSTDIR"
  IfErrors stage_failed
  SetOverwrite try
  File "/oname=$MklinkStagedMain" "${SOURCE}"
  SetOverwrite on
  IfErrors replace_failed
  StrCpy $MklinkBlockedFile "$INSTDIR\${NAME}"
  replace_retry:
  StrCpy $0 0
  replace_attempt:
    System::Call 'kernel32::MoveFileExW(w "$MklinkStagedMain", w "$MklinkBlockedFile", i 9) i .r1 ?e'
    Pop $MklinkFileError
    ${If} $1 != 0
      Goto replaced
    ${EndIf}
    ${If} $MklinkFileError == 32
    ${OrIf} $MklinkFileError == 33
    ${OrIf} $MklinkFileError == 5
      ${If} $0 < 60
        IntOp $0 $0 + 1
        Sleep 250
        Goto replace_attempt
      ${EndIf}
    ${EndIf}
    DetailPrint "Cannot replace $MklinkBlockedFile (Windows error $MklinkFileError)"
    IfSilent replace_failed
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "无法替换主程序。请关闭占用它的软件，检查目录权限后重试。$\r$\nCannot replace the application. Close programs using the file and check permissions before retrying.$\r$\n$MklinkBlockedFile (Windows error $MklinkFileError)" /SD IDCANCEL IDRETRY replace_retry
  replace_failed:
    Delete "$MklinkStagedMain"
  stage_failed:
    Call MklinkReleaseInstallLock
    SetErrorLevel 2
    Abort "未能更新主程序，安装已中止 / Application replacement failed. Setup stopped: $INSTDIR"
  replaced:
    ClearErrors
!macroend

!macro MKLINK_DEFINE_FILE_CHECK PREFIX
Function ${PREFIX}MklinkInspectUpgradeFiles
  Push $0
  StrCpy $MklinkBlockedFile ""
  !insertmacro MKLINK_INSPECT_FILE "mklink-ai-probe.exe"
  !insertmacro MKLINK_INSPECT_FILE "mklink-sidecar.exe"
  !insertmacro MKLINK_INSPECT_FILE "mklink-stcp.dll"
  inspected:
  Pop $0
FunctionEnd

Function ${PREFIX}MklinkWaitForUpgradeFiles
  Push $0
  retry:
  !if "${PREFIX}" == ""
    Call MklinkAcquireInstallLock
    Call MklinkCheckInstallDirectory
    ${If} $MklinkBlockedFile != ""
      ${If} $MklinkFileError == 5
        Call MklinkTryElevatedInstall
      ${EndIf}
      Goto inaccessible
    ${EndIf}
    InitPluginsDir
    Push $OUTDIR
    SetOutPath "$PLUGINSDIR"
    File /oname=mklink-installer-prepare.ps1 "${MKLINK_PREPARE_SCRIPT}"
    Pop $0
    SetOutPath "$0"
    nsExec::ExecToStack '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\mklink-installer-prepare.ps1" -InstallDir "$INSTDIR"'
    Pop $0
    Pop $MklinkPrepareMessage
    ${If} $0 == 5
      Call MklinkTryElevatedInstall
    ${EndIf}
    ${If} $0 != 0
      DetailPrint "$MklinkPrepareMessage"
      IfSilent blocked
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "无法结束旧 MKLink 进程。请检查进程权限或重启旧后台的客户端后重试。$\r$\n$\r$\nCould not terminate the old MKLink process. Check permissions or the client restarting it, then Retry.$\r$\n$\r$\n$MklinkPrepareMessage" /SD IDCANCEL IDRETRY retry
      Goto blocked
    ${EndIf}
  !endif
  StrCpy $0 0
  inspect:
  Call ${PREFIX}MklinkInspectUpgradeFiles
  ${If} $MklinkBlockedFile == ""
    Goto ready
  ${EndIf}
  !if "${PREFIX}" == ""
    ${If} $MklinkFileError == 5
      Call MklinkTryElevatedInstall
      ; Retrying an access check cannot repair a permissions problem.
      Goto inaccessible
    ${EndIf}
  !endif
  ; Tolerate delayed DLL release and short antivirus scans after termination.
  ${If} $0 < 60
    IntOp $0 $0 + 1
    Sleep 250
    Goto inspect
  ${EndIf}
  inaccessible:
  DetailPrint "MKLink file is not writable: $MklinkBlockedFile (Windows error $MklinkFileError)"
  IfSilent blocked
  MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "无法覆盖原安装目录。请关闭占用文件的软件后重试；如果旧目录需要管理员权限，请取消后以管理员身份运行此安装包。不会改装到其他目录。$\r$\n$\r$\nCannot replace the existing installation. Close software holding its files and retry. If the old directory requires administrator access, cancel and run this installer as administrator. No second installation will be created elsewhere.$\r$\n$\r$\n$MklinkBlockedFile$\r$\nWindows error: $MklinkFileError" /SD IDCANCEL IDRETRY retry
  blocked:
  !if "${PREFIX}" == ""
    Call MklinkReleaseInstallLock
  !endif
  SetErrorLevel 2
  Abort "MKLink files are still in use or inaccessible. No new payload was written."
  ready:
  Pop $0
FunctionEnd
!macroend

!insertmacro MKLINK_DEFINE_FILE_CHECK ""
!insertmacro MKLINK_DEFINE_FILE_CHECK "un."
