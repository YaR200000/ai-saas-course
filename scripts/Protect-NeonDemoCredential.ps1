[CmdletBinding()]
param(
    [ValidateSet('Save', 'ValidateStored', 'SelfTest')]
    [string] $Mode = 'Save',
    [ValidateSet('owner', 'runtime')]
    [string] $Role = 'owner',
    [ValidateSet('Offline','Identity','RuntimeIdentity','Apply','ResumeAfter002','Provision','SetTemporaryPassword','EnableRuntimeLogin')]
    [string] $Action = 'Offline',
    [string] $CaFile,
    [ValidateSet('APPROVE-ISOLATED-NEON-DDL','APPROVE-ISOLATED-NEON-RESUME-AFTER-002','APPROVE-ISOLATED-NEON-TEMP-PASSWORD','APPROVE-ISOLATED-NEON-LOGIN')]
    [string] $Approval
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = Join-Path $repoRoot '.venv\Scripts\python.exe'
$validator = Join-Path $PSScriptRoot 'neon_demo_target.py'
$credentialDirectory = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'ai-saas-course\neon-render-demo'
$credentialFile = Join-Path $credentialDirectory ($Role + '.connection.dpapi')
$script:stage = 'CONFIG'
$validationCodes = @('NEON_URI_INVALID','NEON_INPUT_EMPTY','NEON_INPUT_TOO_LONG','NEON_INPUT_QUOTED','NEON_INPUT_SNIPPET','NEON_INPUT_WHITESPACE','NEON_INPUT_ENCODING','NEON_URI_SCHEME','NEON_URI_HOST','NEON_URI_PORT','NEON_URI_DATABASE','NEON_URI_ROLE','NEON_URI_PASSWORD','NEON_URI_QUERY','NEON_URI_TLS','NEON_URI_CHANNEL_BINDING')
$fixedCodes = @('NEON_STORE_EXISTS','NEON_PATH_UNSAFE','NEON_PYTHON_MISSING','NEON_CREDENTIAL_ACL_FAILED')
$onlineCodes = @('NEON_AUTH_FAILED','NEON_AUTHORIZATION_FAILED','NEON_PRIVILEGE_DENIED','NEON_DATABASE_MISSING','NEON_IDENTITY_POLICY_FAILED','NEON_CHANNEL_BINDING_FAILED','NEON_TLS_TRUST_FAILED','NEON_CONNECT_TIMEOUT','NEON_CONNECTION_FAILED','NEON_IDENTITY_CHECK_FAILED','NEON_RUNNER_LOCAL_FAILED')

function Test-OfflineTarget([Security.SecureString] $Value) {
    $pointer = [IntPtr]::Zero
    $child = $null
    $plain = $null
    $inputBytes = $null
    try {
        $script:stage = 'DPAPI_DECODE'
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
        $start = New-Object Diagnostics.ProcessStartInfo
        $start.FileName = $python
        $start.Arguments = '-I "' + $validator + '" ' + $Role
        if ($Action -ne 'Offline') {
            $expectedRole='owner'
            if ($Action -eq 'RuntimeIdentity') { $expectedRole='runtime' }
            if ($Mode -ne 'ValidateStored' -or $Role -ne $expectedRole) { throw 'Expected stored credential role required.' }
            if (-not $CaFile -or $CaFile.Contains('"') -or -not (Test-Path -LiteralPath $CaFile -PathType Leaf)) { throw 'Explicit trusted CA required.' }
            $runner = Join-Path $PSScriptRoot 'neon_demo_runner.py'
            $start.Arguments = '-I "' + $runner + '" --mode ' + $Action.ToLowerInvariant() + ' --ca-file "' + [IO.Path]::GetFullPath($CaFile) + '"'
            if ($Action -in @('Apply','Provision')) {
                if ($Approval -ne 'APPROVE-ISOLATED-NEON-DDL') { throw 'Explicit approval required.' }
                $start.Arguments += ' --approval APPROVE-ISOLATED-NEON-DDL'
            }
            if ($Action -eq 'ResumeAfter002') {
                if ($Approval -ne 'APPROVE-ISOLATED-NEON-RESUME-AFTER-002') { throw 'Explicit resume approval required.' }
                $start.Arguments += ' --approval APPROVE-ISOLATED-NEON-RESUME-AFTER-002'
            }
            if ($Action -in @('SetTemporaryPassword','EnableRuntimeLogin')) {
                $needed='APPROVE-ISOLATED-NEON-TEMP-PASSWORD'
                if ($Action -eq 'EnableRuntimeLogin') { $needed='APPROVE-ISOLATED-NEON-LOGIN' }
                if ($Approval -ne $needed) { throw 'Explicit owner recovery approval required.' }
                $start.Arguments += ' --approval ' + $needed
            }
            if ($Action -eq 'Provision') { $start.Arguments += ' --runtime-file "' + (Join-Path $credentialDirectory 'runtime.connection.dpapi') + '"' }
        }
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardInput = $true
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.StandardOutputEncoding = New-Object Text.UTF8Encoding($false)
        $start.EnvironmentVariables.Clear()
        foreach ($name in @('SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'LOCALAPPDATA')) {
            $entry = [Environment]::GetEnvironmentVariable($name)
            if ($entry) { $start.EnvironmentVariables[$name] = $entry }
        }
        $child = New-Object Diagnostics.Process
        $child.StartInfo = $start
        $script:stage = 'CHILD_START'
        [void] $child.Start()
        $script:stage = 'CHILD_STDIN'
        $inputBytes = [Text.Encoding]::UTF8.GetBytes($plain)
        $child.StandardInput.BaseStream.Write($inputBytes, 0, $inputBytes.Length)
        $child.StandardInput.BaseStream.Flush()
        $child.StandardInput.Close()
        $plain = $null
        if ($null -ne $inputBytes) { [Array]::Clear($inputBytes, 0, $inputBytes.Length) }
        $script:stage = 'CHILD_RESULT'
        $safeOutput = $child.StandardOutput.ReadToEnd()
        $safeError = $child.StandardError.ReadToEnd()
        $child.WaitForExit()
        if ($child.ExitCode -ne 0) {
            try { $diagnostic = $safeError | ConvertFrom-Json -ErrorAction Stop } catch { $diagnostic = $null }
            $allowedCodes = $validationCodes
            if ($Action -ne 'Offline') { $allowedCodes = $validationCodes + $onlineCodes }
            if ($null -ne $diagnostic -and $allowedCodes -contains $diagnostic.error_code) { throw $diagnostic.error_code }
            throw 'Child operation failed.'
        }
        if ($Action -eq 'Provision') {
            $script:stage='POST_PROVISION_ACL'
            Assert-NeonCredentialAcl -LiteralPath (Join-Path $credentialDirectory 'runtime.connection.dpapi')
            Assert-NeonCredentialAcl -LiteralPath (Join-Path $credentialDirectory 'runtime.provision-state.json')
        }
        Write-Output $safeOutput.Trim()
    }
    finally {
        $plain = $null
        if ($null -ne $inputBytes) { [Array]::Clear($inputBytes, 0, $inputBytes.Length) }
        if ($pointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
        if ($null -ne $child) { $child.Dispose() }
    }
}

$secure = $null
try {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'NEON_PYTHON_MISSING' }
    if ($Mode -eq 'SelfTest') {
        $testUri = 'postgresql://' + $(if ($Role -eq 'owner') {'neondb_owner'} else {'render_app'}) + ':synthetic-offline-only@ep-frosty-dawn-bgjw627n.c-9.eu-central-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require'
        $first = ConvertTo-SecureString $testUri -AsPlainText -Force
        $script:stage = 'DPAPI_ENCRYPT'
        try { $cipher = ConvertFrom-SecureString $first } finally { $first.Dispose() }
        if ($cipher.Contains('synthetic-offline-only')) { throw 'Encryption self-test failed.' }
        $script:stage = 'DPAPI_DECODE'
        $secure = ConvertTo-SecureString $cipher
        Test-OfflineTarget $secure
        Write-Output 'DPAPI roundtrip passed; no files written; no network attempted.'
    }
    elseif ($Mode -eq 'ValidateStored') {
        $script:stage='STORED_ACL'
        . (Join-Path $PSScriptRoot 'NeonCredentialAcl.ps1')
        Assert-NeonCredentialAcl -LiteralPath $credentialDirectory -IsDirectory
        Assert-NeonCredentialAcl -LiteralPath $credentialFile
        if ($Action -eq 'Provision') {
            foreach ($name in @('runtime.connection.dpapi','runtime.provision-state.json')) {
                if (Test-Path -LiteralPath (Join-Path $credentialDirectory $name)) { throw 'NEON_STORE_EXISTS' }
            }
        }
        $script:stage = 'STORE_READ'
        $secure = ConvertTo-SecureString ([IO.File]::ReadAllText($credentialFile))
        Test-OfflineTarget $secure
    }
    else {
        # Refuse before asking for a secret or changing directory ACLs.
        $script:stage = 'STORE_PRECHECK'
        if (Test-Path -LiteralPath $credentialFile) { throw 'NEON_STORE_EXISTS' }
        $script:stage = 'INPUT'
        $secure = Read-Host 'Paste the isolated Neon connection URI (hidden; URL-encode password)' -AsSecureString
        Test-OfflineTarget $secure
        $script:stage = 'PATH_CHECK'
        if ([IO.Path]::GetFullPath($credentialDirectory).StartsWith($repoRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'NEON_PATH_UNSAFE'
        }
        # Refuse link redirection before writing any encrypted data.
        $ancestor = $credentialDirectory
        while ($ancestor) {
            if (Test-Path -LiteralPath $ancestor) {
                if ((Get-Item -LiteralPath $ancestor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'NEON_PATH_UNSAFE' }
            }
            $ancestor = [IO.Path]::GetDirectoryName($ancestor)
        }
        $script:stage = 'DIRECTORY_CREATE'
        [void] [IO.Directory]::CreateDirectory($credentialDirectory)
        $script:stage = 'ACL_BUILD'
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl = New-Object Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true, $false)
        $acl.SetOwner($sid)
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(([Security.Principal.SecurityIdentifier]'S-1-5-18'), 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
        $script:stage = 'ACL_APPLY'
        Set-Acl -LiteralPath $credentialDirectory -AclObject $acl
        if (Test-Path -LiteralPath $credentialFile) { throw 'NEON_STORE_EXISTS' }
        $script:stage = 'DPAPI_ENCRYPT'
        $cipher = ConvertFrom-SecureString $secure
        $script:stage = 'FILE_CREATE'
        $file = [IO.File]::Open($credentialFile, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try {
            $script:stage = 'FILE_WRITE'
            $bytes = [Text.Encoding]::ASCII.GetBytes($cipher)
            $file.Write($bytes, 0, $bytes.Length)
        } finally { $file.Dispose() }
        Write-Output 'Encrypted current-user DPAPI credential saved outside repository. No cloud connection attempted.'
    }
}
catch {
    # Never let exception text, invocation details or a rejected URI escape.
    $code = 'NEON_' + $script:stage + '_FAILED'
    if (($validationCodes + $fixedCodes + $onlineCodes) -contains $_.Exception.Message) { $code = $_.Exception.Message }
    $category = 'operation'
    $failure = $_.Exception
    while ($null -ne $failure) {
        if ($failure -is [UnauthorizedAccessException] -or $failure -is [Security.SecurityException]) { $category = 'permission' }
        elseif ($failure -is [Security.Cryptography.CryptographicException]) { $category = 'dpapi' }
        elseif ($failure -is [IO.IOException]) { $category = 'io' }
        $failure = $failure.InnerException
    }
    Write-Output ('Operation stopped [' + $code + ']; category=' + $category + '. Details suppressed.')
    if ($Action -ne 'Offline') { Write-Output 'Inspect server state before any retry.' }
    exit 1
}
finally { if ($null -ne $secure) { $secure.Dispose() } }
