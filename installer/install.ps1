# Instalador do Monitor Wi-Fi. Aberto por Instalar.cmd.
# Este arquivo precisa ficar em UTF-8 com BOM (Windows PowerShell 5.1).
param(
    [switch]$Silent,                       # instala sem janela (para testes)
    [ValidateSet('notebook', 'hotspot')][string]$Mode = 'notebook',
    [ValidateSet('monitor', 'dryrun', 'auto')][string]$Behavior = 'dryrun',
    [string]$Server = '',
    [string]$Key = '',                     # código do PC do hotspot
    [string]$Destination = (Join-Path $env:LOCALAPPDATA 'Programs\MonitorWiFi'),
    [switch]$DesktopShortcut,
    [switch]$Startup,
    [switch]$Hidden,                       # roda sem janela
    [switch]$Firewall,
    [switch]$NoRegister,                   # sem atalhos nem registro (para testes)
    [string]$Screenshot = '',              # só desenha a janela num PNG
    [switch]$TestClick                     # clica em Instalar sozinho (para testes)
)

$ErrorActionPreference = 'Stop'
$AppName = 'Monitor Wi-Fi'
$Source = Split-Path -Parent $PSScriptRoot
$script:Report = { param($text) Write-Host $text }

function Test-Python([string]$exe, [string[]]$prefix) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    try {
        $code = 'import sys, venv; sys.version_info >= (3, 9) and print(sys.executable)'
        $found = & $exe @prefix -c $code 2>$null
        if ($LASTEXITCODE -eq 0 -and $found) { return "$found".Trim() }
    } catch {} finally { $ErrorActionPreference = $old }
    return $null
}

function Find-Python {
    $candidates = @()
    foreach ($name in 'py', 'python') {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        # O "python" da Microsoft Store é só um atalho para a loja.
        if ($command -and $command.Source -notlike '*\WindowsApps\*') {
            $candidates += , @($command.Source, $(if ($name -eq 'py') { '-3' } else { $null }))
        }
    }
    foreach ($root in "$env:LOCALAPPDATA\Programs\Python", $env:ProgramFiles) {
        Get-ChildItem "$root\Python3*\python.exe" -ErrorAction SilentlyContinue |
            ForEach-Object { $candidates += , @($_.FullName, $null) }
    }
    foreach ($candidate in $candidates) {
        $prefix = @(); if ($candidate[1]) { $prefix = @($candidate[1]) }
        $found = Test-Python $candidate[0] $prefix
        if ($found) { return $found }
    }
    return $null
}

function Invoke-Checked([string]$exe, [string[]]$arguments, [string]$failure) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $output = & $exe @arguments 2>&1 | Out-String } finally { $ErrorActionPreference = $old }
    if ($LASTEXITCODE -ne 0) {
        $tail = ($output.Trim() -split "`n" | Select-Object -Last 6) -join "`n"
        throw "$failure`n`n$tail"
    }
}

function New-Shortcut([string]$path, [string]$target, [string]$folder, [string]$arguments = '') {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($path)
    $link.TargetPath = $target
    $link.Arguments = $arguments
    $link.WorkingDirectory = $folder
    $link.Save()
}

function Get-LaunchArguments {
    $arguments = "--modo $Mode"
    if ($Mode -eq 'notebook') {
        if ($Behavior -eq 'dryrun') { $arguments += ' --dry-run' }
        if ($Behavior -eq 'auto') { $arguments += ' --auto' }
        if ($Server) { $arguments += " --servidor $Server" }
    }
    return $arguments
}

function Add-FirewallRule([int]$port) {
    $command = "Remove-NetFirewallRule -DisplayName 'MonitorWiFi' -ErrorAction SilentlyContinue; " +
        "New-NetFirewallRule -DisplayName 'MonitorWiFi' -Direction Inbound -Action Allow " +
        "-Protocol TCP -LocalPort $port -RemoteAddress LocalSubnet -Profile Any"
    try {
        $process = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden `
            -ArgumentList '-NoProfile', '-Command', "`"$command`""
        return $process.ExitCode -eq 0
    } catch { return $false }   # a pessoa recusou a elevação
}

function Install-App {
    # Vai para dentro de um .cmd: só aceita endereço simples.
    if ($Server -and $Server -notmatch '^[A-Za-z0-9.\-]+:\d{1,5}$') {
        throw 'Servidor inválido. Use IP:porta, por exemplo 192.168.1.100:8765'
    }
    if ([IO.Path]::GetFullPath($Destination).TrimEnd('\') -eq $Source.TrimEnd('\')) {
        throw 'A pasta de instalação não pode ser a própria pasta do instalador.'
    }
    if ($Key -and $Key -notmatch '^[A-Za-z0-9]{6,64}$') {
        throw 'Código inválido. Copie o que aparece no painel do PC do hotspot.'
    }
    $notes = @()

    & $script:Report 'Procurando o Python...'
    $python = Find-Python
    if (-not $python) { throw 'PYTHON_MISSING' }

    # Um monitor já aberto (talvez escondido) segura a porta e os arquivos.
    $oldPython = "$Destination\venv\Scripts\python.exe"
    $canStop = (Test-Path $oldPython) -and (Test-Path "$Destination\wifimon\background.py")
    if ($canStop) {
        & $script:Report 'Fechando o monitor aberto...'
        Invoke-Checked $oldPython @("$Destination\app.py", '--parar') 'Não consegui fechar o monitor aberto.'
    }

    & $script:Report 'Copiando os arquivos...'
    New-Item -ItemType Directory -Force $Destination, "$Destination\wifimon", "$Destination\installer" | Out-Null
    Set-Content "$Destination\.monitorwifi" 'instalado pelo Monitor Wi-Fi' -Encoding ASCII
    Copy-Item "$Source\app.py", "$Source\requirements.txt", "$Source\README.md" $Destination -Force
    Copy-Item "$Source\wifimon\*.py", "$Source\wifimon\*.ps1" "$Destination\wifimon" -Force
    Copy-Item "$Source\installer\uninstall.ps1" "$Destination\installer" -Force
    Copy-Item "$Source\Desinstalar.cmd" $Destination -Force
    if (Test-Path "$Destination\config.json") {
        $notes += 'O config.json que já existia foi mantido.'
    } elseif (Test-Path "$Source\config.json") {
        Copy-Item "$Source\config.json" $Destination
    }

    if (Test-Path "$Destination\config.local.json") {
        $notes += 'O config.local.json que já existia foi mantido.'
    } elseif (Test-Path "$Source\config.local.json") {
        Copy-Item "$Source\config.local.json" $Destination
    }

    if ($Key) { Set-Content "$Destination\chave.txt" $Key -Encoding ASCII }

    & $script:Report 'Preparando o ambiente do Python...'
    $venvPython = "$Destination\venv\Scripts\python.exe"
    if (-not (Test-Path $venvPython)) {
        Invoke-Checked $python @('-m', 'venv', "$Destination\venv") 'Não consegui criar o ambiente do Python.'
    }
    & $script:Report 'Instalando o psutil (precisa de internet)...'
    Invoke-Checked $venvPython @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', "$Destination\requirements.txt") `
        'Não consegui instalar as dependências. Confira a internet e feche o programa se estiver aberto.'

    & $script:Report 'Conferindo a instalação...'
    Invoke-Checked $venvPython @('-c', 'import psutil') 'O psutil não carregou.'
    Invoke-Checked $venvPython @("$Destination\app.py", '--help') 'O programa não abriu.'

    $arguments = Get-LaunchArguments
    $launcher = "$Destination\Monitor.cmd"
    $pythonw = "$Destination\venv\Scripts\pythonw.exe"
    $hiddenArguments = "`"$Destination\app.py`" $arguments --sem-tela"
    $lines = if ($Hidden) {
        @('@echo off', "start `"`" `"%~dp0venv\Scripts\pythonw.exe`" `"%~dp0app.py`" $arguments --sem-tela")
    } else {
        @('@echo off', "title $AppName", "`"%~dp0venv\Scripts\python.exe`" `"%~dp0app.py`" $arguments",
          'if errorlevel 1 pause')
    }
    Set-Content $launcher -Encoding ASCII -Value $lines

    if (-not $NoRegister) {
        & $script:Report 'Criando os atalhos...'
        $menu = Join-Path ([Environment]::GetFolderPath('Programs')) $AppName
        New-Item -ItemType Directory -Force $menu | Out-Null
        # Escondido, os atalhos chamam o pythonw direto para nem piscar um console.
        $target, $targetArguments = if ($Hidden) { $pythonw, $hiddenArguments } else { $launcher, '' }
        New-Shortcut "$menu\$AppName.lnk" $target $Destination $targetArguments
        New-Shortcut "$menu\Parar o monitor.lnk" $pythonw $Destination "`"$Destination\app.py`" --parar"
        $page = "$menu\Ver painel.url"
        if ($Mode -eq 'hotspot') {
            Set-Content $page -Encoding ASCII -Value '[InternetShortcut]', 'URL=http://127.0.0.1:8765/'
        } elseif (Test-Path $page) { Remove-Item $page }
        New-Shortcut "$menu\Configurar.lnk" "$Destination\config.json" $Destination
        New-Shortcut "$menu\Desinstalar.lnk" "$Destination\Desinstalar.cmd" $Destination

        $desktop = Join-Path ([Environment]::GetFolderPath('Desktop')) "$AppName.lnk"
        if ($DesktopShortcut) { New-Shortcut $desktop $target $Destination $targetArguments }
        elseif (Test-Path $desktop) { Remove-Item $desktop }
        $boot = Join-Path ([Environment]::GetFolderPath('Startup')) "$AppName.lnk"
        if ($Startup) { New-Shortcut $boot $target $Destination $targetArguments }
        elseif (Test-Path $boot) { Remove-Item $boot }

        $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\MonitorWiFi'
        New-Item -Path $key -Force | Out-Null
        $values = @{ DisplayName = $AppName; DisplayVersion = '2.0'; Publisher = 'Casa'
            InstallLocation = $Destination; UninstallString = "`"$Destination\Desinstalar.cmd`"" }
        foreach ($name in $values.Keys) { Set-ItemProperty $key $name $values[$name] }
    }

    if ($Firewall -and $Mode -eq 'hotspot') {
        & $script:Report 'Liberando a página no firewall (o Windows vai pedir permissão)...'
        $port = 8765
        try {
            $configured = (Get-Content "$Destination\config.json" -Raw -Encoding UTF8 | ConvertFrom-Json).server.port
            if ($configured) { $port = [int]$configured }
        } catch {}
        if (-not (Add-FirewallRule $port)) {
            $notes += "A regra de firewall não foi criada; os notebooks podem não alcançar a porta $port."
        }
    }
    return $notes
}

function Install-Python {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) {
        Start-Process 'https://www.python.org/downloads/windows/'
        throw 'Instale o Python 3 pela página que abriu e rode o instalador de novo.'
    }
    & $script:Report 'Instalando o Python (pode levar alguns minutos)...'
    Start-Process $winget.Source -Wait -ArgumentList 'install', '-e', '--id', 'Python.Python.3.13',
        '--scope', 'user', '--accept-package-agreements', '--accept-source-agreements'
    if (-not (Find-Python)) { throw 'O Python não foi instalado. Instale por python.org e tente de novo.' }
}

if ($Silent) {
    try {
        Install-App | ForEach-Object { Write-Host "Nota: $_" }
        Write-Host "Instalado em $Destination"
        exit 0
    } catch {
        Write-Host "ERRO: $($_.Exception.Message)"
        exit 1
    }
}

function Show-Box([string]$text, [string]$buttons = 'OK', [string]$icon = 'Information') {
    if ($TestClick) { Write-Host "CAIXA [$icon]: $text"; return 'No' }
    return [Windows.Forms.MessageBox]::Show($text, $AppName, $buttons, $icon)
}

# --- janela -------------------------------------------------------------------
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()

function Add-Control($parent, $type, $text, $x, $y, $width, $height = 24) {
    $control = New-Object "System.Windows.Forms.$type"
    $control.Text = $text
    $control.SetBounds($x, $y, $width, $height)
    $parent.Controls.Add($control)
    return $control
}

try {
    $form = New-Object Windows.Forms.Form
    $form.Text = "Instalar $AppName"
    $form.ClientSize = New-Object Drawing.Size(480, 496)
    $form.Font = New-Object Drawing.Font('Segoe UI', 9)
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.StartPosition = 'CenterScreen'

    $title = Add-Control $form Label $AppName 20 14 440 30
    $title.Font = New-Object Drawing.Font('Segoe UI', 15)

    $which = Add-Control $form GroupBox 'Este computador é' 20 52 440 78
    $notebook = Add-Control $which RadioButton 'Um notebook (vê o sinal e pode trocar de rede)' 14 22 410
    $hotspot = Add-Control $which RadioButton 'O PC que serve o hotspot' 14 48 410
    $notebook.Checked = $true

    $options = Add-Control $form GroupBox 'Notebook' 20 138 440 150
    $dryrun = Add-Control $options RadioButton 'Simular as trocas, sem trocar (recomendado no começo)' 14 22 410
    $monitorOnly = Add-Control $options RadioButton 'Só mostrar o sinal' 14 46 410
    $auto = Add-Control $options RadioButton 'Trocar de rede automaticamente' 14 70 410
    $dryrun.Checked = $true
    $null = Add-Control $options Label 'Enviar leituras (opcional): IP:porta          e o código do PC do hotspot' 14 98 410 18
    $serverBox = Add-Control $options TextBox '' 14 118 200
    $keyBox = Add-Control $options TextBox '' 226 118 198

    $firewallBox = Add-Control $form CheckBox 'Hotspot: liberar a página na rede local (pede permissão de administrador)' 24 296 440
    $firewallBox.Checked = $true
    $firewallBox.Enabled = $false
    $desktopBox = Add-Control $form CheckBox 'Criar atalho na área de trabalho' 24 322 440
    $desktopBox.Checked = $true
    $startupBox = Add-Control $form CheckBox 'Abrir junto com o Windows' 24 348 440

    $hiddenBox = Add-Control $form CheckBox 'Rodar escondido, sem janela' 24 374 440

    $statusLabel = Add-Control $form Label '' 20 408 440 36
    $install = Add-Control $form Button 'Instalar' 260 452 95 30
    $close = Add-Control $form Button 'Fechar' 365 452 95 30
    $form.AcceptButton = $install
    $form.CancelButton = $close
    $close.Add_Click({ $form.Close() })

    $hotspot.Add_CheckedChanged({
        $options.Enabled = -not $hotspot.Checked
        $firewallBox.Enabled = $hotspot.Checked
    })

    $script:Report = {
        param($text)
        $statusLabel.Text = $text
        [Windows.Forms.Application]::DoEvents()
    }

    $install.Add_Click({
        $script:Mode = if ($hotspot.Checked) { 'hotspot' } else { 'notebook' }
        $script:Behavior = if ($auto.Checked) { 'auto' } elseif ($monitorOnly.Checked) { 'monitor' } else { 'dryrun' }
        $script:Server = $serverBox.Text.Trim()
        $script:Key = $keyBox.Text.Trim()
        $script:DesktopShortcut = $desktopBox.Checked
        $script:Startup = $startupBox.Checked
        $script:Hidden = $hiddenBox.Checked
        $script:Firewall = $firewallBox.Checked
        $install.Enabled = $false
        $close.Enabled = $false
        $form.UseWaitCursor = $true
        try {
            try { $notes = Install-App }
            catch {
                if ($_.Exception.Message -ne 'PYTHON_MISSING') { throw }
                $answer = Show-Box 'O Python 3 não está instalado. Instalar agora?' 'YesNo' 'Question'
                if ($answer -ne 'Yes') { throw 'O programa precisa do Python 3.' }
                Install-Python
                $notes = Install-App
            }
            & $script:Report 'Instalação concluída.'
            $message = "Instalado. Abra pelo menu Iniciar: $AppName."
            if ($notes) { $message += "`n`n" + ($notes -join "`n") }
            $message += "`n`nAbrir agora?"
            $answer = Show-Box $message 'YesNo'
            if ($answer -eq 'Yes') {
                if ($script:Hidden) {
                    Start-Process "$Destination\venv\Scripts\pythonw.exe" -WorkingDirectory $Destination `
                        -ArgumentList "`"$Destination\app.py`" $(Get-LaunchArguments) --sem-tela"
                } else { Start-Process "$Destination\Monitor.cmd" -WorkingDirectory $Destination }
            }
            $form.Close()
        } catch {
            & $script:Report 'A instalação não terminou.'
            Show-Box $_.Exception.Message 'OK' 'Error' | Out-Null
            $install.Enabled = $true
        } finally {
            $close.Enabled = $true
            $form.UseWaitCursor = $false
        }
    })

    if ($Screenshot) {
        $form.ShowInTaskbar = $false
        $form.StartPosition = 'Manual'
        $form.Location = New-Object Drawing.Point(-3000, -3000)
        $form.Show()
        [Windows.Forms.Application]::DoEvents()
        $bitmap = New-Object Drawing.Bitmap($form.Width, $form.Height)
        $form.DrawToBitmap($bitmap, (New-Object Drawing.Rectangle(0, 0, $form.Width, $form.Height)))
        $bitmap.Save($Screenshot)
        $form.Close()
    } elseif ($TestClick) {
        $form.ShowInTaskbar = $false
        $form.StartPosition = 'Manual'
        $form.Location = New-Object Drawing.Point(-3000, -3000)
        $form.Show()
        $hotspot.Checked = ($Mode -eq 'hotspot')
        $firewallBox.Checked = [bool]$Firewall
        $desktopBox.Checked = [bool]$DesktopShortcut
        $startupBox.Checked = [bool]$Startup
        $hiddenBox.Checked = [bool]$Hidden
        $serverBox.Text = $Server
        $keyBox.Text = $Key
        $install.PerformClick()
        Write-Host "ESTADO: $($statusLabel.Text)"
        $form.Close()
    } else {
        [void]$form.ShowDialog()
    }
} catch {
    [Windows.Forms.MessageBox]::Show("O instalador falhou:`n$($_.Exception.Message)", $AppName) | Out-Null
    exit 1
}
