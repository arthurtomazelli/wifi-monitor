# Desinstalador. Este arquivo precisa ficar em UTF-8 com BOM.
param([switch]$Silent, [switch]$NoRegister)

$ErrorActionPreference = 'Stop'
$AppName = 'Monitor Wi-Fi'
$Folder = Split-Path -Parent $PSScriptRoot
Add-Type -AssemblyName System.Windows.Forms

function Show-Message($text, $buttons = 'OK') {
    if ($Silent) { Write-Host $text; return 'Yes' }
    return [Windows.Forms.MessageBox]::Show($text, $AppName, $buttons)
}

try {
    # A marca impede apagar a pasta do código-fonte ou qualquer outra.
    if (-not (Test-Path "$Folder\.monitorwifi")) {
        Show-Message "Esta pasta não é uma instalação do $AppName; nada foi apagado." | Out-Null
        exit 1
    }
    if ((Show-Message "Remover o $AppName, incluindo configuração e logs?" 'YesNo') -ne 'Yes') { exit 0 }

    if (-not $NoRegister) {
        $name = "$AppName.lnk"
        foreach ($place in 'Desktop', 'Startup') {
            $link = Join-Path ([Environment]::GetFolderPath($place)) $name
            if (Test-Path $link) { Remove-Item $link }
        }
        $menu = Join-Path ([Environment]::GetFolderPath('Programs')) $AppName
        if (Test-Path $menu) { Remove-Item $menu -Recurse }
        $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MonitorWiFi'
        if (Test-Path $key) { Remove-Item $key -Recurse }
        if (Get-NetFirewallRule -DisplayName 'MonitorWiFi' -ErrorAction SilentlyContinue) {
            try {
                Start-Process powershell.exe -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList `
                    '-NoProfile', '-Command', "`"Remove-NetFirewallRule -DisplayName 'MonitorWiFi'`""
            } catch {}
        }
    }
    $python = "$Folder\venv\Scripts\python.exe"
    if ((Test-Path $python) -and (Test-Path "$Folder\wifimon\background.py")) {
        & $python "$Folder\app.py" --parar | Out-Null
    }
    Set-Location $env:TEMP
    Remove-Item $Folder -Recurse -Force
    Show-Message "$AppName removido." | Out-Null
} catch {
    Show-Message "Não consegui remover tudo. Feche o programa e tente de novo.`n$($_.Exception.Message)" | Out-Null
    exit 1
}
