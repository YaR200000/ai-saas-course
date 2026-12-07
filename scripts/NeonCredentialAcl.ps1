param([string]$Path,[switch]$Directory)

function Assert-NeonCredentialAcl([string]$LiteralPath,[switch]$IsDirectory) {
    $ErrorActionPreference='Stop'
    $resolved=[IO.Path]::GetFullPath($LiteralPath)
    $ancestor=$resolved
    while ($ancestor) {
        if (Test-Path -LiteralPath $ancestor) {
            if ((Get-Item -LiteralPath $ancestor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'NEON_CREDENTIAL_ACL_FAILED' }
        }
        $ancestor=[IO.Path]::GetDirectoryName($ancestor)
    }
    $item=Get-Item -LiteralPath $resolved -Force
    if ($IsDirectory.IsPresent -ne $item.PSIsContainer) { throw 'NEON_CREDENTIAL_ACL_FAILED' }
    $acl=Get-Acl -LiteralPath $resolved
    $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid) { throw 'NEON_CREDENTIAL_ACL_FAILED' }
    if ($IsDirectory -and -not $acl.AreAccessRulesProtected) { throw 'NEON_CREDENTIAL_ACL_FAILED' }
    $full=@{}
    foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        $identity=$rule.IdentityReference.Value
        if ($identity -notin @($sid,'S-1-5-18') -or $rule.AccessControlType -ne 'Allow') { throw 'NEON_CREDENTIAL_ACL_FAILED' }
        if (($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq [Security.AccessControl.FileSystemRights]::FullControl) { $full[$identity]=$true }
    }
    if (-not $full.ContainsKey($sid) -or -not $full.ContainsKey('S-1-5-18')) { throw 'NEON_CREDENTIAL_ACL_FAILED' }
}

if ($PSBoundParameters.ContainsKey('Path')) {
    try {
        Assert-NeonCredentialAcl -LiteralPath $Path -IsDirectory:$Directory
        Write-Output '{"credential_acl_verified":true}'
    } catch {
        Write-Output '{"error_code":"NEON_CREDENTIAL_ACL_FAILED"}'
        exit 1
    }
}
