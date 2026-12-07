# Run manually in Windows PowerShell -STA; redirected stdin does not prevent OLE clipboard access.
[CmdletBinding()]
param([switch]$ClipboardHistoryAndSyncDisabled,[switch]$PreflightOnly)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$secure=$null
$pointer=[IntPtr]::Zero
$plain=$null
$renderUri=$null
$writeAttempted=$false
$failed=$false
$stage='SAFETY'

function Test-ProductionRuntimeUri([string]$Value) {
    $repoRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $python=Join-Path $repoRoot '.venv\Scripts\python.exe'
    $caFile=Join-Path $repoRoot '.tools\neon-trusted-ca.pem'
    # Run the actual production engine validator, but never connect. Credentials
    # enter only this child's stdin, then its private environment; never argv.
    $code=@'
import os,sys
sys.path.insert(0,os.getcwd())
os.environ['DATABASE_URL']=sys.stdin.buffer.read(16385).decode('utf-8')
try:
    from app.database import create_database_engine
    engine=create_database_engine()
    engine.sync_engine.dispose()
except Exception:
    sys.exit(1)
print('RENDER_PRODUCTION_VALIDATOR_OK')
'@
    $start=New-Object Diagnostics.ProcessStartInfo
    $start.FileName=$python
    $start.Arguments='-I -B -c "'+$code+'"'
    $start.WorkingDirectory=$repoRoot
    $start.UseShellExecute=$false
    $start.CreateNoWindow=$true
    $start.RedirectStandardInput=$true
    $start.RedirectStandardOutput=$true
    $start.RedirectStandardError=$true
    $start.EnvironmentVariables.Clear()
    foreach($name in @('SystemRoot','WINDIR','TEMP','TMP','LOCALAPPDATA')) {
        $entry=[Environment]::GetEnvironmentVariable($name)
        if($entry){$start.EnvironmentVariables[$name]=$entry}
    }
    $start.EnvironmentVariables['APP_ENV']='production'
    $start.EnvironmentVariables['DATABASE_SSL_ROOT_CERT']=$caFile
    $child=New-Object Diagnostics.Process
    $child.StartInfo=$start
    $inputBytes=$null
    try {
        [void]$child.Start()
        $outputTask=$child.StandardOutput.ReadToEndAsync()
        $errorTask=$child.StandardError.ReadToEndAsync()
        $inputBytes=[Text.Encoding]::UTF8.GetBytes($Value)
        $child.StandardInput.BaseStream.Write($inputBytes,0,$inputBytes.Length)
        $child.StandardInput.Close()
        if(-not $child.WaitForExit(20000)){ $child.Kill(); throw 'Production validator timed out' }
        $safeOutput=$outputTask.Result
        $privateError=$errorTask.Result
        if($child.ExitCode -ne 0 -or $safeOutput.Trim() -cne 'RENDER_PRODUCTION_VALIDATOR_OK'){ throw 'Production validator failed' }
    } finally {
        if($null -ne $inputBytes){[Array]::Clear($inputBytes,0,$inputBytes.Length)}
        $Value=$null; $privateError=$null
        $child.Dispose()
    }
}

try {
    if (-not $PreflightOnly -and -not $ClipboardHistoryAndSyncDisabled) { throw 'Clipboard safety confirmation required' }
    $stage='APARTMENT'
    if ([Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') { throw 'STA required' }
    $stage='ACL_IMPORT'
    . (Join-Path $PSScriptRoot 'NeonCredentialAcl.ps1')
    # Dot-sourcing declares a typed [switch]$Directory in this scope. PowerShell
    # variable names are case-insensitive: never reuse it for a path string.
    $credentialDirectory=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'ai-saas-course\neon-render-demo'
    $file=Join-Path $credentialDirectory 'runtime.connection.dpapi'
    $stage='ACL_DIRECTORY'
    Assert-NeonCredentialAcl -LiteralPath $credentialDirectory -IsDirectory
    $stage='ACL_FILE'
    Assert-NeonCredentialAcl -LiteralPath $file
    if($PreflightOnly){Write-Output 'RENDER_PREFLIGHT_ACL_OK'}
    $stage='STORE_READ'
    $cipher=[IO.File]::ReadAllText($file)
    # Reuse the existing allowlist validator; no cloud connection and no .env.
    $stage='OFFLINE_RUN'
    $metadata=& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'Protect-NeonDemoCredential.ps1') -Mode ValidateStored -Role runtime -Action Offline 2>&1
    $stage='OFFLINE_RESULT'
    if ($LASTEXITCODE -ne 0 -or -not (($metadata -join "`n" | ConvertFrom-Json).validated_offline)) { throw 'Offline validation failed' }
    if($PreflightOnly){Write-Output 'RENDER_PREFLIGHT_OFFLINE_OK'}
    $stage='STORE_CHANGED'
    if ($cipher -cne [IO.File]::ReadAllText($file)) { throw 'Credential changed' }
    $stage='DPAPI_DECRYPT'
    $secure=ConvertTo-SecureString $cipher
    $pointer=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $plain=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    if($PreflightOnly){Write-Output 'RENDER_PREFLIGHT_DPAPI_OK'}
    # Require the verified production policy; preserve the encoded password.
    $stage='URI_POLICY'
    if ($plain -cnotmatch '^postgres(?:ql)?://' -or $plain -cnotmatch '[?&]sslmode=verify-full(?:&|$)') { throw 'Production TLS policy required' }
    $stage='URI_FORM'
    $renderUri=[regex]::Replace($plain,'^postgres(?:ql)?://','postgresql+psycopg://')
    if($PreflightOnly){Write-Output 'RENDER_PREFLIGHT_URI_OK'}
    $stage='PRODUCTION_VALIDATOR'
    Test-ProductionRuntimeUri $renderUri
    if($PreflightOnly){Write-Output 'RENDER_PREFLIGHT_PRODUCTION_OK'}
    $stage='LOAD'
    Add-Type -AssemblyName System.Windows.Forms
    if($PreflightOnly){
        Write-Output 'RENDER_PREFLIGHT_CLIPBOARD_RUNTIME_OK'
        Write-Output 'RENDER_PREFLIGHT_OK: no clipboard access or cloud connection attempted.'
        return
    }
    $stage='WRITE'
    $writeAttempted=$true
    [Windows.Forms.Clipboard]::SetText($renderUri)
    $stage='VERIFY'
    if (-not [String]::Equals([Windows.Forms.Clipboard]::GetText(),$renderUri,[StringComparison]::Ordinal)) { throw 'Clipboard verification failed' }
    Write-Output 'RENDER_CLIPBOARD_OK'
    Write-Output 'Paste ONLY into Render DATABASE_URL. Clipboard clears within 90 seconds; in an interactive console press any key here after pasting.'
    $stage='WAIT'
    $deadline=[DateTime]::UtcNow.AddSeconds(90)
    while ([DateTime]::UtcNow -lt $deadline) {
        if (-not [Console]::IsInputRedirected -and [Console]::KeyAvailable) { [void][Console]::ReadKey($true); break }
        Start-Sleep -Milliseconds 100
    }
} catch {
    $failed=$true
    # Stage is assigned only fixed literals; never emit exception details.
    Write-Output ('RENDER_CLIPBOARD_'+$stage+'_FAILED: details suppressed; no credentials changed.')
} finally {
    if ($writeAttempted) {
        try {
            if ([String]::Equals([Windows.Forms.Clipboard]::GetText(),$renderUri,[StringComparison]::Ordinal)) { [Windows.Forms.Clipboard]::Clear() }
            Write-Output 'Clipboard cleanup completed. Credential store unchanged.'
        } catch { $failed=$true; Write-Output 'RENDER_CLIPBOARD_CLEAR_FAILED: clear Windows clipboard manually now.' }
    }
    if ($pointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    if ($null -ne $secure) { $secure.Dispose() }
    $plain=$null; $renderUri=$null; $cipher=$null
}
if ($failed) { exit 1 }
