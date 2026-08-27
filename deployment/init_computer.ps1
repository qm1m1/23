# One-time Windows host setup: firewall, Mosquitto and local DJI Cloud config.
$ErrorActionPreference = "Stop"

$currentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($currentIdentity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $elevated = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList @(
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        ('"{0}"' -f $PSCommandPath)
    )
    exit $elevated.ExitCode
}

$root = Split-Path $PSScriptRoot -Parent
$mqttDir = Join-Path $root "streaming\mosquitto"
$mqttConf = Join-Path $mqttDir "mosquitto.conf"
$configPath = Join-Path $root "dji_cloud_config.json"

if (-not (Test-Path -LiteralPath $mqttConf)) {
    New-Item -ItemType Directory -Force -Path $mqttDir | Out-Null
    @"
listener 1883 0.0.0.0
protocol mqtt
allow_anonymous true
persistence false
log_dest file mosquitto.log
log_type error
log_type warning
log_type notice
"@ | Set-Content -LiteralPath $mqttConf -Encoding ASCII
}

function Get-MosquittoExecutable {
    $candidates = @(
        (Join-Path $mqttDir "mosquitto.exe"),
        "C:\Program Files\mosquitto\mosquitto.exe",
        "C:\Program Files (x86)\mosquitto\mosquitto.exe"
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }

    $command = Get-Command mosquitto -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }
    return $null
}

function Ensure-Mosquitto {
    $executable = Get-MosquittoExecutable
    if ($executable) {
        Write-Host "已找到 Mosquitto：$executable" -ForegroundColor Green
        return $executable
    }

    Write-Host "首次部署正在自动安装内置 MQTT Broker（Mosquitto）……" -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path $mqttDir | Out-Null

    $downloaded = $null
    $downloadUrls = @(
        "https://mosquitto.org/files/binary/win64/mosquitto-2.1.2-install-windows-x64.exe",
        "https://mosquitto.org/files/binary/win64/mosquitto-2.0.18-install-windows-x64.exe",
        "https://mosquitto.org/files/binary/win64/mosquitto-2.0.15-install-windows-x64.exe"
    )
    foreach ($url in $downloadUrls) {
        try {
            $installer = Join-Path $env:TEMP "mosquitto-uav-insight-installer.exe"
            Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
            $downloaded = $installer
            break
        } catch {
            Write-Host "下载失败，尝试下一个地址：$url" -ForegroundColor Yellow
        }
    }

    if ($downloaded) {
        $process = Start-Process -FilePath $downloaded -ArgumentList @("/S") -Wait -PassThru
        if ($process.ExitCode -ne 0) {
            throw "Mosquitto 安装程序返回错误码 $($process.ExitCode)"
        }
    } elseif (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "改为通过 winget 安装 Mosquitto……" -ForegroundColor Cyan
        & winget install --id EclipseMosquitto.Mosquitto -e --silent --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) {
            throw "winget 安装 Mosquitto 失败，返回码 $LASTEXITCODE"
        }
    } else {
        throw "未能下载 Mosquitto，且系统没有 winget。请检查网络后重新运行初始化。"
    }

    $executable = Get-MosquittoExecutable
    if (-not $executable) {
        throw "Mosquitto 已安装，但未能在常见路径中找到 mosquitto.exe。"
    }
    Write-Host "Mosquitto 安装完成：$executable" -ForegroundColor Green
    return $executable
}

function Set-LocalDjiCloudConfig {
    $existing = $null
    if (Test-Path -LiteralPath $configPath) {
        $existing = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
    }

    $hasExternalBroker = $existing -and $existing.PSObject.Properties.Name -contains "mqtt_host" -and
        -not [string]::IsNullOrWhiteSpace([string]$existing.mqtt_host)
    if ($hasExternalBroker) {
        Write-Host "检测到已配置的第三方 MQTT Broker，保留现有 dji_cloud_config.json。" -ForegroundColor Yellow
        return
    }

    $config = [ordered]@{
        mqtt_host       = "127.0.0.1"
        mqtt_port       = 1883
        mqtt_client_id  = "uav-insight-server"
        mqtt_username   = ""
        mqtt_password   = ""
        mqtt_tls        = $false
        gateway_sn      = ""
        video_id        = ""
        video_quality   = 2
        app_id          = ""
        app_key         = ""
        app_license     = ""
        workspace_id    = ""
        platform_name   = "UAV Insight"
        platform_desc   = "Local UAV semantic detection service"
    }

    if ($existing) {
        foreach ($property in $existing.PSObject.Properties) {
            if ($config.Contains($property.Name)) {
                $config[$property.Name] = $property.Value
            }
        }
    }

    $config | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $configPath -Encoding UTF8
    Write-Host "已生成本地 MQTT 配置：$configPath" -ForegroundColor Green
}

function Get-PilotMqttAddress {
    $preferred = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notlike "127.*" -and
            $_.IPAddress -notlike "169.254.*" -and
            $_.PrefixOrigin -ne "WellKnown"
        }

    $hotspotAddress = $preferred |
        Where-Object {
            $_.InterfaceAlias -like "*DJI RC Pro Enterprise*" -or
            $_.IPAddress -like "192.168.43.*"
        } |
        Sort-Object { if ($_.IPAddress -like "192.168.43.*") { 0 } else { 1 } } |
        Select-Object -First 1

    if ($hotspotAddress) {
        return $hotspotAddress.IPAddress
    }
    return ($preferred | Select-Object -First 1).IPAddress
}

Ensure-Mosquitto | Out-Null
Set-LocalDjiCloudConfig

$ruleGroup = "UAV Insight 专用局域网"
Get-NetFirewallRule -Group $ruleGroup -ErrorAction SilentlyContinue | Remove-NetFirewallRule

New-NetFirewallRule `
    -DisplayName "UAV Insight 控制与状态" `
    -Group $ruleGroup `
    -Direction Inbound `
    -Action Allow `
    -Profile Any `
    -InterfaceType Any `
    -RemoteAddress LocalSubnet `
    -Protocol TCP `
    -LocalPort 8000 | Out-Null

New-NetFirewallRule `
    -DisplayName "UAV Insight DJI Pilot 2 推流" `
    -Group $ruleGroup `
    -Direction Inbound `
    -Action Allow `
    -Profile Any `
    -InterfaceType Any `
    -RemoteAddress LocalSubnet `
    -Protocol TCP `
    -LocalPort 1935 | Out-Null

New-NetFirewallRule `
    -DisplayName "UAV Insight DJI Cloud MQTT" `
    -Group $ruleGroup `
    -Direction Inbound `
    -Action Allow `
    -Profile Any `
    -InterfaceType Any `
    -RemoteAddress LocalSubnet `
    -Protocol TCP `
    -LocalPort 1883 | Out-Null

New-NetFirewallRule `
    -DisplayName "UAV Insight 遥控器发现" `
    -Group $ruleGroup `
    -Direction Inbound `
    -Action Allow `
    -Profile Any `
    -InterfaceType Any `
    -RemoteAddress LocalSubnet `
    -Protocol UDP `
    -LocalPort 47777 | Out-Null

$profile = Get-NetConnectionProfile -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -eq "DJI RC Pro Enterprise" } |
    Select-Object -First 1
if ($profile -and $profile.NetworkCategory -ne "Private") {
    Set-NetConnectionProfile -InterfaceIndex $profile.InterfaceIndex -NetworkCategory Private
}

$pilotIp = Get-PilotMqttAddress

Write-Host ""
Write-Host "电脑端初始化完成。以后双击“启动无人机语义识别系统”即可。" -ForegroundColor Green
Write-Host "已放行：控制服务、RTMP 推流、DJI Cloud MQTT、遥控器自动发现。"
Write-Host ""
Write-Host "下一步：运行“配置DJI云平台.cmd”填写 DJI App ID/Key/License。"
Write-Host "然后在 DJI Pilot 2 云服务 -> 开放平台中填入："
Write-Host "  http://${pilotIp}:8000/recognition/dji-cloud/pilot/"
Write-Host "如果这里显示的地址为空，先运行启动脚本，让电脑加入遥控器热点后再查看。"
