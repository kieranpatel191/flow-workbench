; Flow 工作台的 NSIS 钩子（Tauri 会在卸载段末尾插入 NSIS_HOOK_POSTUNINSTALL）
; 卸载（不是升级）时删掉首次打开时下载的运行环境和日志：%LOCALAPPDATA%\FlowStudio（约 600 MB）。
; 勾了「删除应用数据」才连工作台自己的设置、账本和助手对话（%APPDATA%\flow-studio）一起删。
; gflow 的 Google 登录（%LOCALAPPDATA%\ffroliva\gflow-cli）和命令行共用，不动。
!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $UpdateMode <> 1
    SetShellVarContext current
    RmDir /r "$LOCALAPPDATA\FlowStudio"
    ${If} $DeleteAppDataCheckboxState = 1
      RmDir /r "$APPDATA\flow-studio"
    ${EndIf}
  ${EndIf}
!macroend
