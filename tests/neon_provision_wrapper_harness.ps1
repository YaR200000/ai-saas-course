# Executes the real wrapper with synthetic temp storage and test-only local runner.
param([string]$TestDirectory,[string]$Case='good',[string]$Action='Provision')
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$tempRoot=[IO.Path]::GetFullPath([IO.Path]::GetTempPath())
if (-not [IO.Path]::GetFullPath($TestDirectory).StartsWith($tempRoot,[StringComparison]::OrdinalIgnoreCase)) { throw 'OS temporary test directory required' }
$env:LOCALAPPDATA=$TestDirectory
$source=[IO.File]::ReadAllText((Join-Path $root 'scripts\Protect-NeonDemoCredential.ps1'))
$literal="'"+(Join-Path $root 'scripts').Replace("'","''")+"'"
$source=$source.Replace('$PSScriptRoot',$literal)
$store=Join-Path $TestDirectory 'ai-saas-course\neon-render-demo'
$line='$credentialDirectory = Join-Path ([Environment]::GetFolderPath(''LocalApplicationData'')) ''ai-saas-course\neon-render-demo'''
if (-not $source.Contains($line)) { throw 'Stale storage binding' }
$source=$source.Replace($line,('$credentialDirectory = '''+$store.Replace("'","''")+''''))
$adapter=Join-Path $PSScriptRoot 'neon_provision_lab_runner.py'
$runnerLine='$runner = Join-Path '+$literal+' ''neon_demo_runner.py'''
if (-not $source.Contains($runnerLine)) { throw 'Stale runner binding' }
$source=$source.Replace($runnerLine,('$runner = '''+$adapter.Replace("'","''")+''''))
$config=Join-Path $TestDirectory 'lab-config.json'
[void][IO.Directory]::CreateDirectory($TestDirectory)
[IO.File]::WriteAllText($config,(@{case=$Case} | ConvertTo-Json))
$argumentLine='$start.Arguments = ''-I "'' + $runner + ''" --mode '' + $Action.ToLowerInvariant()'
if (-not $source.Contains($argumentLine)) { throw 'Stale argument binding' }
$replacement='$start.Arguments = ''-I "'' + $runner + ''" --lab-config "'+$config.Replace("'","''")+'" --mode '' + $Action.ToLowerInvariant()'
$source=$source.Replace($argumentLine,$replacement)
function global:Read-Host { param($Prompt,[switch]$AsSecureString)
    $synthetic='postgresql://neondb_owner:synthetic-resume-owner-only@ep-frosty-dawn-bgjw627n.c-9.eu-central-1.aws.neon.tech/neondb?sslmode=verify-full&channel_binding=require'
    ConvertTo-SecureString $synthetic -AsPlainText -Force
}
if (-not (Test-Path -LiteralPath (Join-Path $store 'owner.connection.dpapi'))) {
    $null=& ([ScriptBlock]::Create($source)) -Mode Save -Role owner -Action Offline
}
if ($Case -eq 'bad_directory_acl') {
    $acl=Get-Acl -LiteralPath $store
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(([Security.Principal.SecurityIdentifier]'S-1-5-32-545'),'Read','ContainerInherit,ObjectInherit','None','Allow')))
    Set-Acl -LiteralPath $store -AclObject $acl
}
$role='owner'
if ($Action -eq 'RuntimeIdentity') { $role='runtime' }
$ca=Join-Path $root '.tools\neon-resume-lab-root.crt'
if ($Case -eq 'wrong_ca') { $ca=Join-Path $root '.tools\neon-lab-root.crt' }
$approval='APPROVE-ISOLATED-NEON-DDL'
if ($Action -eq 'SetTemporaryPassword') { $approval='APPROVE-ISOLATED-NEON-TEMP-PASSWORD' }
if ($Action -eq 'EnableRuntimeLogin') { $approval='APPROVE-ISOLATED-NEON-LOGIN' }
& ([ScriptBlock]::Create($source)) -Mode ValidateStored -Role $role -Action $Action -CaFile $ca -Approval $approval
