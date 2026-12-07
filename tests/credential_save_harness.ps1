# Synthetic integration harness only. No real credential slot is used.
param([string]$TestDirectory,[string]$Case='Good',[string]$Operation='Save')
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$tempRoot=[IO.Path]::GetFullPath([IO.Path]::GetTempPath())
if (-not [IO.Path]::GetFullPath($TestDirectory).StartsWith($tempRoot,[StringComparison]::OrdinalIgnoreCase)) { throw 'Test storage must stay in OS temporary directory' }
$source=[IO.File]::ReadAllText((Join-Path $root 'scripts\Protect-NeonDemoCredential.ps1'))
$source=$source.Replace('$PSScriptRoot',("'"+(Join-Path $root 'scripts').Replace("'","''")+"'"))
$line='$credentialDirectory = Join-Path ([Environment]::GetFolderPath(''LocalApplicationData'')) ''ai-saas-course\neon-render-demo'''
if (-not $source.Contains($line)) { throw 'Harness storage binding is stale' }
$source=$source.Replace($line,('$credentialDirectory = '''+$TestDirectory.Replace("'","''")+''''))
$script:synthetic='postgresql://neondb_owner:synthetic-offline-only@ep-frosty-dawn-bgjw627n.c-9.eu-central-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require'
switch ($Case) {
    'Encoded' { $script:synthetic=$script:synthetic.Replace('synthetic-offline-only','synthetic%40%3A%2F%26%25%20%23') }
    'Quoted' { $script:synthetic="'"+$script:synthetic+"'" }
    'Snippet' { $script:synthetic='psql "'+$script:synthetic+'"' }
    'Whitespace' { $script:synthetic=' '+$script:synthetic }
    'Host' { $script:synthetic=$script:synthetic.Replace('.c-9','-pooler.c-9') }
    'Query' { $script:synthetic+='&options=unexpected' }
    'Tls' { $script:synthetic=$script:synthetic.Replace('sslmode=require','sslmode=prefer') }
    'Binding' { $script:synthetic=$script:synthetic.Replace('channel_binding=require','channel_binding=prefer') }
    'Encoding' { $script:synthetic=$script:synthetic.Replace('synthetic-offline-only','synthetic%XX') }
    'Empty' { $script:synthetic='' }
    'AclFailure' { $source=$source.Replace('Set-Acl -LiteralPath $credentialDirectory -AclObject $acl',"throw (New-Object UnauthorizedAccessException('synthetic'))") }
    'Existing' {
        [void][IO.Directory]::CreateDirectory($TestDirectory)
        $s=ConvertTo-SecureString 'synthetic-existing-slot' -AsPlainText -Force
        try { [IO.File]::WriteAllText((Join-Path $TestDirectory 'owner.connection.dpapi'),(ConvertFrom-SecureString $s)) } finally { $s.Dispose() }
    }
}
function global:Read-Host { param($Prompt,[switch]$AsSecureString)
    if($Case -eq 'Existing'){ throw 'Prompt must not run when file exists' }
    if($Case -eq 'Empty'){ return (New-Object Security.SecureString) }
    ConvertTo-SecureString $script:synthetic -AsPlainText -Force
}
if ($Operation -eq 'ResumeDryRun') {
    & ([ScriptBlock]::Create($source)) -Mode Save -Role owner -Action Offline
    $fakeRunner=Join-Path $TestDirectory 'stdin-runner.py'
    $fakeCa=Join-Path $TestDirectory 'public-test-ca.txt'
    [IO.File]::WriteAllText($fakeCa,'synthetic-public-test-marker')
    $fakeSource=@'
import sys,json
assert sys.argv[1:3]==['--mode','resumeafter002']
assert sys.argv[3]=='--ca-file'
assert sys.argv[5:]==['--approval','APPROVE-ISOLATED-NEON-RESUME-AFTER-002']
data=sys.stdin.buffer.read()
assert b'synthetic-offline-only' in data
print(json.dumps({'resume_wrapper_dry_run':True,'credentials_via_stdin':True,'network':False}))
'@
    [IO.File]::WriteAllText($fakeRunner,$fakeSource)
    $runnerLine='$runner = Join-Path $PSScriptRoot ''neon_demo_runner.py'''.Replace('$PSScriptRoot',("'"+(Join-Path $root 'scripts').Replace("'","''")+"'"))
    if (-not $source.Contains($runnerLine)) { throw 'Harness runner binding is stale' }
    $source=$source.Replace($runnerLine,('$runner = '''+$fakeRunner.Replace("'","''")+''''))
    & ([ScriptBlock]::Create($source)) -Mode ValidateStored -Role owner -Action ResumeAfter002 -CaFile $fakeCa -Approval APPROVE-ISOLATED-NEON-RESUME-AFTER-002
}
else { & ([ScriptBlock]::Create($source)) -Mode $Operation -Role owner -Action Offline }
if ($Operation -eq 'Save') {
    $acl=Get-Acl -LiteralPath $TestDirectory
    if(-not $acl.AreAccessRulesProtected){ throw 'Synthetic store ACL inheritance not disabled' }
    Write-Output 'SYNTHETIC_SAVE_ACL_OK'
}
