# Run manually in an interactive Windows PowerShell -STA console only.
[CmdletBinding()]
param([switch]$ClipboardHistoryAndSyncDisabled)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$secure=$null
$pointer=[IntPtr]::Zero
$plain=$null
$renderUri=$null
$copied=$false
$failed=$false
try {
    if (-not $ClipboardHistoryAndSyncDisabled -or [Threading.Thread]::CurrentThread.ApartmentState -ne 'STA' -or [Console]::IsInputRedirected) { throw 'Interactive STA and clipboard safety confirmation required' }
    . (Join-Path $PSScriptRoot 'NeonCredentialAcl.ps1')
    $directory=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'ai-saas-course\neon-render-demo'
    $file=Join-Path $directory 'runtime.connection.dpapi'
    Assert-NeonCredentialAcl -LiteralPath $directory -IsDirectory
    Assert-NeonCredentialAcl -LiteralPath $file
    $cipher=[IO.File]::ReadAllText($file)
    # Reuse the existing allowlist validator; no cloud connection and no .env.
    $metadata=& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'Protect-NeonDemoCredential.ps1') -Mode ValidateStored -Role runtime -Action Offline 2>&1
    if ($LASTEXITCODE -ne 0 -or -not (($metadata -join "`n" | ConvertFrom-Json).validated_offline)) { throw 'Offline validation failed' }
    if ($cipher -cne [IO.File]::ReadAllText($file)) { throw 'Credential changed' }
    $secure=ConvertTo-SecureString $cipher
    $pointer=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $plain=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    # Require the verified production policy; preserve the encoded password.
    if ($plain -cnotmatch '^postgres(?:ql)?://' -or $plain -cnotmatch '[?&]sslmode=verify-full(?:&|$)') { throw 'Production TLS policy required' }
    $renderUri=[regex]::Replace($plain,'^postgres(?:ql)?://','postgresql+psycopg://')
    Add-Type -AssemblyName System.Windows.Forms
    [Windows.Forms.Clipboard]::SetText($renderUri)
    $copied=$true
    Write-Output 'Paste ONLY into Render DATABASE_URL. Press any key here after pasting; clipboard clears within 90 seconds.'
    $deadline=[DateTime]::UtcNow.AddSeconds(90)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ([Console]::KeyAvailable) { [void][Console]::ReadKey($true); break }
        Start-Sleep -Milliseconds 100
    }
} catch {
    $failed=$true
    Write-Output 'RENDER_CLIPBOARD_FAILED: details suppressed; no credentials changed.'
} finally {
    if ($copied) {
        try {
            if ([Windows.Forms.Clipboard]::GetText() -ceq $renderUri) { [Windows.Forms.Clipboard]::Clear() }
            Write-Output 'Clipboard cleanup completed. Credential store unchanged.'
        } catch { $failed=$true; Write-Output 'RENDER_CLIPBOARD_CLEAR_FAILED: clear Windows clipboard manually now.' }
    }
    if ($pointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    if ($null -ne $secure) { $secure.Dispose() }
    $plain=$null; $renderUri=$null; $cipher=$null
}
if ($failed) { exit 1 }
