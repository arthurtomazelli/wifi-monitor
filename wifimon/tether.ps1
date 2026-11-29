# Persistent session: one JSON line per "q" line read from stdin. ASCII only.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
$loadError = $null
$manager = $null
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
    $null = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
} catch { $loadError = "$_" }

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ($line -ne 'q') { break }
    try {
        if ($loadError) { throw $loadError }
        $internet = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
        # Without internet there is no profile: keep using the last manager.
        if ($internet) {
            $manager = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($internet)
        }
        if (-not $manager) { throw 'no internet connection profile' }
        $ap = $manager.GetCurrentAccessPointConfiguration()
        $clients = @($manager.GetTetheringClients() | ForEach-Object {
            @{ mac = $_.MacAddress; names = @($_.HostNames | ForEach-Object { $_.DisplayName }) }
        })
        $out = @{
            state = "$($manager.TetheringOperationalState)"
            ssid = $ap.Ssid
            band = "$($ap.Band)"
            max = $manager.MaxClientCount
            clients = $clients
        }
    } catch {
        $out = @{ error = "$_" }
    }
    [Console]::Out.WriteLine((ConvertTo-Json -InputObject $out -Compress -Depth 4))
    [Console]::Out.Flush()
}
