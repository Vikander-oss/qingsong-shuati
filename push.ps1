<#
  一键推送：把当前项目同时推到 Gitee 与 GitHub

  用法（在本目录打开 PowerShell）：
    .\push.ps1                     只推送已有提交
    .\push.ps1 "说明文字"           先把全部改动提交，再推两个平台

  说明：
  - 这台机器没装 Git，脚本用便携版 Git（路径见下）。便携版放在临时目录，
    若被系统清理，重新下载 PortableGit 解压到同一位置即可。
  - 认证走 SSH 公钥，私钥在 %USERPROFILE%\.ssh\gitee_ed25519，
    Gitee 与 GitHub 都已添加对应公钥。
#>
param([string]$Message)

$ErrorActionPreference = 'Stop'

$gitExe = 'C:\Users\YZ\AppData\Local\Temp\PortableGit\cmd\git.exe'
$sshExe = 'C:\Users\YZ\AppData\Local\Temp\PortableGit\usr\bin\ssh.exe'
$keyFile = Join-Path $env:USERPROFILE '.ssh\gitee_ed25519'

if (-not (Test-Path -LiteralPath $gitExe)) {
    throw "找不到便携版 Git：$gitExe`n请重新下载 PortableGit 解压到该目录，或改装正式版 Git 后把本脚本里的路径改掉。"
}
if (-not (Test-Path -LiteralPath $sshExe)) {
    throw "找不到 ssh：$sshExe"
}
if (-not (Test-Path -LiteralPath $keyFile)) {
    throw "找不到私钥：$keyFile"
}

Set-Location -LiteralPath $PSScriptRoot
$env:GIT_SSH_COMMAND = '"' + $sshExe + '" -i "' + $keyFile + '" -o StrictHostKeyChecking=no -o BatchMode=yes'

if ($Message) {
    & $gitExe add -A
    & $gitExe commit -m $Message
    if ($LASTEXITCODE -ne 0) { throw "提交失败（退出码 $LASTEXITCODE），检查是否有改动或冲突。" }
}

foreach ($remote in @('origin', 'github')) {
    Write-Host ""
    Write-Host "推送至 $remote ..."
    & $gitExe push $remote main
    if ($LASTEXITCODE -ne 0) { throw "$remote 推送失败（退出码 $LASTEXITCODE）" }
}

Write-Host ""
Write-Host "已同步：Gitee 与 GitHub 均为最新。"
& $gitExe log --oneline -1