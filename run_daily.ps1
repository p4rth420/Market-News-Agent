# One full run, started by hand: pull news, analyse, send the brief,
# then update outcomes for earlier ideas. Logs go to logs\run-YYYY-MM-DD.log.
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot
New-Item -ItemType Directory -Force -Path logs | Out-Null
$log = "logs\run-$(Get-Date -Format yyyy-MM-dd).log"
$py = "python"
foreach ($candidate in @($env:NEWSAGENT_PYTHON, ".venv\Scripts\python.exe", "C:\venvs\newsagent\Scripts\python.exe")) {
    if ($candidate -and (Test-Path $candidate)) { $py = $candidate; break }
}
& $py -m newsagent -v run *>> $log
& $py -m newsagent evaluate *>> $log
