@echo off
setlocal
chcp 65001 >nul
set "SHINANO_LAUNCHER=%~f0"
powershell.exe -NoLogo -NoProfile -Command "$p=$env:SHINANO_LAUNCHER; $s=[IO.File]::ReadAllText($p,[Text.Encoding]::UTF8).Replace([string][char]13,''); & ([scriptblock]::Create($s.Substring($s.IndexOf([char]10+'# POWERSHELL'+[char]10)+13)))"
set "SHINANO_EXIT=%errorlevel%"
if not defined SHINANO_UNATTENDED pause
exit /b %SHINANO_EXIT%
# POWERSHELL
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$ProgressPreference = 'SilentlyContinue'
$version = '__VERSION__'
$kitHash = '__KIT_SHA256__'
$kitName = "shinano-tools-$version.zip"
$store = if ($env:SHINANO_INSTALL_HOME) { $env:SHINANO_INSTALL_HOME } else { Join-Path $env:LOCALAPPDATA 'Shinano-Lucia' }
$store = [IO.Path]::GetFullPath($store)
$base = Split-Path -LiteralPath $env:SHINANO_LAUNCHER
$kit = Join-Path $store "tools-$kitHash"
$stage = '打开安装菜单'
$proxyUrl = $null
$mirror = $null

function Get-CheckedArchive($url, $localName, $sha, $dest) {
    $temp = Join-Path $store ("unpack-" + [guid]::NewGuid().ToString('N'))
    $null = New-Item -ItemType Directory -Path $temp
    try {
        $download = Join-Path $base $localName
        if (!(Test-Path -LiteralPath $download -PathType Leaf)) {
            $download = Join-Path $store ("download-" + $sha + ".partial")
            $urls = @($url)
            if ($mirror -and $url.StartsWith('https://github.com/')) { $urls = @($mirror.TrimEnd('/') + '/' + $url) }
            if ($url.StartsWith('https://download.blender.org/')) { $urls += $url.Replace('download.blender.org','mirrors.dotsrc.org/blender') }
            Write-Host "正在下载 $localName"
            $options = @('--fail','--location','--silent','--show-error','--retry','2','--connect-timeout','15','--speed-time','45','--speed-limit','1024')
            if ($proxyUrl) { $options += @('--proxy',$proxyUrl) }
            foreach ($address in $urls) {
                for ($attempt = 0; $attempt -lt 5; $attempt++) {
                    $previous = if (Test-Path -LiteralPath $download) { (Get-Item -LiteralPath $download).Length } else { 0 }
                    & curl.exe @options --continue-at - --output $download -- $address
                    if (!$LASTEXITCODE -or !(Test-Path -LiteralPath $download) -or (Get-Item -LiteralPath $download).Length -le $previous) { break }
                    Write-Host "连接中断，已保存进度，正在续传 $localName"
                }
                if ($LASTEXITCODE -eq 0) { break }
            }
            if ($LASTEXITCODE) { throw "$localName 下载中断（curl $LASTEXITCODE）。重试将续传，也可将完整 ZIP 放在启动器旁。" }
        }
        $stream = [IO.File]::OpenRead($download)
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try { $actual = [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-','') }
        finally { $stream.Dispose(); $algorithm.Dispose() }
        if ($actual -ne $sha) {
            if ($download -eq (Join-Path $store ("download-" + $sha + ".partial"))) { Remove-Item -LiteralPath $download }
            throw "$localName 的 SHA-256 不匹配，请重新下载本版附件。"
        }
        $contents = Join-Path $temp 'contents'
        $null = New-Item -ItemType Directory -Path $contents
        & tar.exe -xf $download -C $contents
        if ($LASTEXITCODE) { throw "$localName 解压失败。" }
        [IO.Directory]::Move($contents,$dest)
        if ($download -eq (Join-Path $store ("download-" + $sha + ".partial"))) { Remove-Item -LiteralPath $download }
    } finally {
        if ((Split-Path -Parent $temp) -eq $store -and (Test-Path -LiteralPath $temp)) {
            Remove-Item -LiteralPath $temp -Recurse -Force
        }
    }
}

try {
    $null = [IO.Directory]::CreateDirectory($store)
    Write-Host "信浓 → Lucia   $version"
    $action = $env:SHINANO_ACTION
    if (!$action) {
        $choice = Read-Host '1 安装   2 卸载并恢复原文件   回车选择安装'
        if ($choice -eq '2') { $action='uninstall' } elseif ($choice -in @('','1')) { $action='install' } else { throw '请输入 1 或 2。' }
    }
    if ($action -notin @('install','uninstall')) { throw '操作必须是 install 或 uninstall。' }
    $lock = [IO.File]::Open((Join-Path $store 'launcher.lock'),'OpenOrCreate','ReadWrite','None')
    if ($action -eq 'uninstall' -and !(Test-Path -LiteralPath (Join-Path $store 'installation.json'))) { Write-Host '当前没有安装记录。'; exit 0 }
    if ($action -eq 'install' -or !(Test-Path -LiteralPath $kit)) {
        $stage = '选择下载方式'
        if (!$env:SHINANO_UNATTENDED) {
            if ((Read-Host '使用 HTTP 代理？[y/N]') -match '^(y|yes|是)$') {
                $proxyUrl = (Read-Host '代理端口或完整地址（回车 7890）').Trim()
                if (!$proxyUrl) { $proxyUrl='7890' }
                if ($proxyUrl -match '^\d+$') { $proxyUrl = "http://127.0.0.1:$proxyUrl" }
                if ($proxyUrl -notmatch '^https?://') { throw '代理地址应为 HTTP(S) 或端口号。' }
            }
            if ((Read-Host '使用 GitHub 下载镜像？[y/N]') -match '^(y|yes|是)$') {
                $mirror = (Read-Host '输入你使用的 HTTPS 镜像前缀（会在其后拼接原始 GitHub URL）').Trim()
                if ($mirror -notmatch '^https://[^/]+') { throw '请输入有效的 HTTPS 镜像前缀。' }
            }
        } else { $proxyUrl=$env:SHINANO_DOWNLOAD_PROXY; $mirror=$env:SHINANO_MIRROR }
        if (!(Test-Path -LiteralPath $kit)) {
            $stage = '下载和校验源码与构建工具'
            Get-CheckedArchive "https://github.com/Littleduan01/shinano-lucia-tools/releases/download/$version/$kitName" $kitName $kitHash $kit
        }
    }
    $python = Join-Path $kit 'python/python.exe'
    $arguments = @((Join-Path $kit 'scripts/player_install.py'),$action,'--home',$store)
    if ($action -eq 'install') {
        $stage = '准备 Blender 5.3'
        $blender = $env:SHINANO_BLENDER
        if (!$blender) {
            $candidates = @((Join-Path $store 'blender-5.3/blender-5.3.0-windows-x64/blender.exe'), "$env:ProgramFiles\Blender Foundation\Blender 5.3\blender.exe")
            foreach ($drive in [IO.DriveInfo]::GetDrives()) {
                if ($drive.DriveType -eq 'Fixed') { $candidates += Join-Path $drive.RootDirectory.FullName 'SteamLibrary/steamapps/common/Blender/blender.exe' }
            }
            $found = Get-Command blender.exe -ErrorAction SilentlyContinue
            if ($found) { $candidates += $found.Source }
            foreach ($file in $candidates) {
                if ((Test-Path -LiteralPath $file -PathType Leaf) -and ((& $file --version | Select-Object -First 1) -eq 'Blender 5.3.0')) { $blender=$file; break }
            }
        }
        if (!$blender) {
            $bundle = 'blender-5.3.0-windows-x64.zip'
            Get-CheckedArchive "https://download.blender.org/release/Blender5.3/$bundle" $bundle '3ac567a63d59d9934f7b9213bfb27ba05760e1fb366f8f55c381573ec3eabfa8' (Join-Path $store 'blender-5.3')
            $blender = Join-Path $store 'blender-5.3/blender-5.3.0-windows-x64/blender.exe'
        }
        $arguments += @('--blender',$blender)
        foreach ($key in @('game','loader','overlay','model','original')) {
            $value = [Environment]::GetEnvironmentVariable('SHINANO_INPUT_' + $key)
            if ($value) { $arguments += @("--$key",$value) }
        }
        if ($env:SHINANO_UNATTENDED -eq '1') { $arguments += '--yes' }
    }
    $stage = '运行本机安装程序'
    & $python @arguments
    if ($LASTEXITCODE) { throw "安装程序退出码 $LASTEXITCODE。详细阶段见窗口上方和本机日志。" }
    exit 0
} catch {
    Write-Host ("操作未完成：" + $_.Exception.Message) -ForegroundColor Red
    $detail = [regex]::Replace($_.Exception.Message,'(?i)(https?://)[^/\s@]+@','$1***@')
    $errorFile = Join-Path $store 'last-error.json'
    if ($stage -eq '运行本机安装程序' -and (Test-Path -LiteralPath $errorFile)) {
        $lastError = [IO.File]::ReadAllText($errorFile) | ConvertFrom-Json
        $stage = $lastError.stage
        $detail = $lastError.error
    }
    $prompt = "请帮我排查 Shinano-Lucia $version Windows 安装器。操作 $action，失败阶段 $stage，错误 $detail。请先读取本机 $store 下的 last-run.log、installation.json（若存在），并结合窗口中最后一条错误诊断。保留玩家现有存档、其他 Mod 和 .before 备份；先提出能验证原因的最小检查，再协助恢复或重试。"
    Write-Host "可复制给你的 agent："
    Write-Host $prompt
    if (Test-Path -LiteralPath $store) { [IO.File]::WriteAllText((Join-Path $store 'agent-help.txt'),$prompt,[Text.Encoding]::UTF8) }
    exit 1
} finally {
    if ($lock) { $lock.Dispose() }
}
