param([string]$Date, [string]$LocalRoot, [switch]$CurrentRoute, [switch]$SelfTest)
$ErrorActionPreference='Stop'
$repository=Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $repository
. (Join-Path $PSScriptRoot 'app_python.ps1')
$interpreter=Get-AppPython $repository
$env:DELTA1_DATA_ROOT=Join-Path $repository 'data'
$env:PYTHONNOUSERSITE='1'
Remove-Item Env:PYTHONPATH,Env:PYTHONHOME -ErrorAction SilentlyContinue
$bootstrap="import runpy,sys;sys.path.insert(0,'.');runpy.run_module('dashboard.marketdata.ddb_source_check',run_name='__main__',alter_sys=True)"
$arguments=@('-B','-s','-X','utf8','-c',$bootstrap)
if ($SelfTest) {
    & $interpreter @arguments --help
    exit $LASTEXITCODE
}
if (-not $Date -and -not $LocalRoot -and -not $CurrentRoute) {
    $Date=Read-Host 'Trade date (YYYY-MM-DD). Enter for the latest completed session'
}
$arguments+='--configured-python'
if ($Date) { $arguments+=@('--date',$Date.Trim()) }
if ($LocalRoot) { $arguments+=@('--local-root',$LocalRoot) }
if ($CurrentRoute) { $arguments+='--current-route' }
& $interpreter @arguments
exit $LASTEXITCODE
