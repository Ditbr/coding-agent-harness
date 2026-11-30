# Apply the benchmark resource profile to the current Windows user's .wslconfig.
[CmdletBinding(SupportsShouldProcess)]
param()

$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne 'Win32NT') {
    throw 'Run this script in Windows PowerShell under the account that runs Docker Desktop.'
}

$config = Join-Path $env:USERPROFILE '.wslconfig'
$settings = [ordered]@{ memory = '20GB'; processors = '24'; swap = '4GB' }
$original = if (Test-Path -LiteralPath $config) { [IO.File]::ReadAllText($config) } else { '' }
$newline = if ($original.Contains("`r`n") -or !$original) { "`r`n" } else { "`n" }
$lines = [Collections.Generic.List[string]]::new()
$inWsl2 = $false
$seenWsl2 = $false

foreach ($line in ($original -split '\r?\n')) {
    if (!$original) { break }
    if ($line -match '^\s*\[([^\]]+)\]') {
        $inWsl2 = $Matches[1].Trim() -ieq 'wsl2'
        if ($inWsl2) {
            if ($seenWsl2) { throw 'Multiple [wsl2] sections. Resolve those sections before applying.' }
            $seenWsl2 = $true
            $lines.Add($line)
            foreach ($key in $settings.Keys) { $lines.Add("$key=$($settings[$key])") }
            continue
        }
    }
    if ($inWsl2 -and $line -match '^\s*(memory|processors|swap)\s*=') { continue }
    $lines.Add($line)
}

if (!$seenWsl2) {
    if ($lines.Count -and $lines[$lines.Count - 1] -ne '') { $lines.Add('') }
    $lines.Add('[wsl2]')
    foreach ($key in $settings.Keys) { $lines.Add("$key=$($settings[$key])") }
}
$updated = ($lines -join $newline).TrimEnd([char]13, [char]10) + $newline
if ($updated -ceq $original) {
    Write-Output 'WSL2 benchmark resource settings are already configured.'
} elseif ($PSCmdlet.ShouldProcess($config, 'Set WSL2 memory=20GB, processors=24, swap=4GB')) {
    if (Test-Path -LiteralPath $config) {
        $backup = "$config.backup-$(Get-Date -Format 'yyyyMMdd-HHmmssfff')"
        Copy-Item -LiteralPath $config -Destination $backup
        Write-Output "Backup: $backup"
    }
    $staged = "$config.$([Guid]::NewGuid()).tmp"
    try {
        [IO.File]::WriteAllText($staged, $updated, [Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $config) {
            [IO.File]::Replace($staged, $config, $null)
        } else {
            [IO.File]::Move($staged, $config)
        }
    } finally {
        if (Test-Path -LiteralPath $staged) { Remove-Item -LiteralPath $staged }
    }
    Write-Output 'Updated .wslconfig. Apply it by shutting down WSL after active jobs finish.'
}
