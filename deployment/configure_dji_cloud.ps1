# DJI Cloud broker configuration. Default is the computer's local broker.
param(
    [switch]$External
)

$ErrorActionPreference = "Stop"

$root = Split-Path $PSScriptRoot -Parent
$configPath = Join-Path $root "dji_cloud_config.json"

function Get-PilotMqttAddress {
    $addresses = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notlike "127.*" -and
            $_.IPAddress -notlike "169.254.*" -and
            $_.PrefixOrigin -ne "WellKnown"
        }

    $hotspotAddress = $addresses |
        Where-Object {
            $_.InterfaceAlias -like "*DJI RC Pro Enterprise*" -or
            $_.IPAddress -like "192.168.43.*"
        } |
        Sort-Object { if ($_.IPAddress -like "192.168.43.*") { 0 } else { 1 } } |
        Select-Object -First 1

    if ($hotspotAddress) {
        return $hotspotAddress.IPAddress
    }
    return ($addresses | Select-Object -First 1).IPAddress
}

function Read-Value {
    param(
        [string]$Name,
        [string]$Prompt,
        [string]$Default = ""
    )
    $saved = $Default
    if ($existing -and $existing.PSObject.Properties.Name -contains $Name) {
        $saved = [string]$existing.$Name
    }
    $answer = Read-Host "$Prompt$(if ($saved) { " [$saved]" })"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $saved.Trim() }
    return $answer.Trim()
}

function Read-RequiredValue {
    param(
        [string]$Name,
        [string]$Prompt
    )
    do {
        $value = Read-Value -Name $Name -Prompt $Prompt
        if (-not [string]::IsNullOrWhiteSpace($value)) {
            return $value
        }
        Write-Host "此项不能为空。" -ForegroundColor Yellow
    } while ($true)
}

if (-not $External) {
    $existing = $null
    if (Test-Path -LiteralPath $configPath) {
        $existing = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
    }

    $hasExternalBroker = $existing -and
        $existing.PSObject.Properties.Name -contains "mqtt_host" -and
        -not [string]::IsNullOrWhiteSpace([string]$existing.mqtt_host) -and
        [string]$existing.mqtt_host -ne "127.0.0.1"
    if ($hasExternalBroker) {
        Write-Host "检测到已配置的第三方 MQTT Broker，未做修改。" -ForegroundColor Yellow
        Write-Host "如需改回电脑内置 Broker，请先运行“首次安装-初始化电脑端.cmd”。"
    } else {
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
        }
    }

    if (-not $config) {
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
    }

    if ([string]::IsNullOrWhiteSpace([string]$config.app_id)) {
        $config.app_id = Read-RequiredValue -Name "app_id" -Prompt "DJI Cloud API App ID"
    }
    if ([string]::IsNullOrWhiteSpace([string]$config.app_key)) {
        $config.app_key = Read-RequiredValue -Name "app_key" -Prompt "DJI Cloud API App Key"
    }
    if ([string]::IsNullOrWhiteSpace([string]$config.app_license)) {
        $config.app_license = Read-RequiredValue -Name "app_license" -Prompt "DJI Cloud API App License"
    }
    if ([string]::IsNullOrWhiteSpace([string]$config.workspace_id)) {
        $config.workspace_id = Read-Value -Name "workspace_id" -Prompt "工作空间 ID（可留空，系统自动生成）"
    }

    $config | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $configPath -Encoding UTF8

    $pilotIp = Get-PilotMqttAddress
    Write-Host ""
    Write-Host "DJI Pilot 2 开放平台 URL：" -ForegroundColor Green
    Write-Host "  http://${pilotIp}:8000/recognition/dji-cloud/pilot/"
    Write-Host "如果地址为空，请先运行“启动无人机语义识别系统.cmd”，让电脑加入遥控器热点。"
    exit
}

$existing = $null
if (Test-Path -LiteralPath $configPath) {
    $existing = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
}

$mqttHost = Read-Value "mqtt_host" "MQTT Broker 地址（IP 或域名）"
$mqttPortText = Read-Value "mqtt_port" "MQTT Broker 端口" "1883"
$mqttClientId = Read-Value "mqtt_client_id" "本服务 MQTT Client ID" "uav-insight-server"
$mqttUsername = Read-Value "mqtt_username" "MQTT 用户名（可留空）"
$mqttPassword = Read-Value "mqtt_password" "MQTT 密码（可留空）"
$tlsAnswer = (Read-Value "mqtt_tls" "是否启用 TLS（Y/N）" "N").ToLowerInvariant()
$mqttTls = $tlsAnswer -in @("y", "yes", "1", "true")

$gatewaySn = Read-Value "gateway_sn" "遥控器 gateway_sn（未知可留空，系统会从 OSD/state 自动识别）"
$videoId = Read-Value "video_id" "默认 video_id（未知可留空，系统会从直播能力自动识别）"
$qualityText = Read-Value "video_quality" "默认直播清晰度（0 自适应/1 流畅/2 标清/3 高清/4 超清）" "2"
$appId = Read-RequiredValue "app_id" "DJI Cloud API App ID"
$appKey = Read-RequiredValue "app_key" "DJI Cloud API App Key"
$appLicense = Read-RequiredValue "app_license" "DJI Cloud API App License"
$workspaceId = Read-Value "workspace_id" "工作空间 ID（可留空，系统自动生成）"
$platformName = Read-Value "platform_name" "平台名称" "UAV Insight"
$platformDesc = Read-Value "platform_desc" "平台描述" "Local UAV semantic detection service"

try {
    $mqttPort = [int]$mqttPortText
} catch {
    $mqttPort = 1883
}
try {
    $videoQuality = [int]$qualityText
    if ($videoQuality -lt 0 -or $videoQuality -gt 4) { $videoQuality = 2 }
} catch {
    $videoQuality = 2
}

$config = [ordered]@{
    mqtt_host       = $mqttHost
    mqtt_port       = $mqttPort
    mqtt_client_id  = $mqttClientId
    mqtt_username   = $mqttUsername
    mqtt_password   = $mqttPassword
    mqtt_tls        = $mqttTls
    gateway_sn      = $gatewaySn
    video_id        = $videoId
    video_quality   = $videoQuality
    app_id          = $appId
    app_key         = $appKey
    app_license     = $appLicense
    workspace_id    = $workspaceId
    platform_name   = $platformName
    platform_desc   = $platformDesc
}

$config | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $configPath -Encoding UTF8

Write-Host ""
Write-Host "第三方 DJI Cloud API 配置已保存到：$configPath" -ForegroundColor Green
Write-Host "安卓伴侣端会在“一键开始作业”连接成功后，自动把本地 RTMP 推流地址写入 Pilot 2。"
$pilotIp = Get-PilotMqttAddress
Write-Host ""
Write-Host "DJI Pilot 2 开放平台 URL："
Write-Host "  http://${pilotIp}:8000/recognition/dji-cloud/pilot/"
