# Registers a Windows Task Scheduler task that runs nightly-rebuild.ps1 every night at 02:15 (see docs/scheduled-rebuilds.md).
# NOT RUN by the author of this file: read it, adjust the paths, and run it once in an elevated PowerShell if the task must run
# whether or not you are logged on (a task that runs as a service account also needs "Log on as a batch job").
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File register-nightly-task.ps1
$script = "C:\graph\nightly-rebuild.ps1"
$config = "C:\graph\config.json"
$legacyGraph = "C:\graph\.venv\Scripts\legacy-graph.exe"      # absolute: a scheduled task does not get your PATH

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`" -Config `"$config`" -LegacyGraph `"$legacyGraph`""
$trigger = New-ScheduledTaskTrigger -Daily -At 2:15am
# IgnoreNew: if last night's run is still going, do not start a second one. StartWhenAvailable: run when the machine was off at 02:15.
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 4)
Register-ScheduledTask -TaskName "legacy-graph nightly rebuild" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Full rebuild of the code graph; the previous database stays in place until the new one is verified."

# The same with the older tool (no settings: add "Do not start a new instance" in the task's properties):
#   schtasks /Create /TN "legacy-graph nightly rebuild" /SC DAILY /ST 02:15 /TR "powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\graph\nightly-rebuild.ps1 -Config C:\graph\config.json"
# Check the last result:  Get-ScheduledTaskInfo -TaskName "legacy-graph nightly rebuild"   (LastTaskResult 0 = success)
