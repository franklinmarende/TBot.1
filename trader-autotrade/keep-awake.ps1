# Keeps Windows from sleeping until today's autotrade run has finished.
# Done = the log has a line dated today (New York) saying "past flat_by" or
# "no session left today". Safety cap: gives up after -MaxHours.
#   powershell -WindowStyle Hidden -File keep-awake.ps1 [-MaxHours 20]
param([double]$MaxHours = 20)

Add-Type -Namespace Win -Name Power -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags);
'@
$ES_CONTINUOUS = [uint32]2147483648; $ES_SYSTEM_REQUIRED = [uint32]1
$log  = 'C:\Users\frank\day-trader-skill\trading\trader\state\autotrade.log'
$mine = 'C:\Users\frank\day-trader-skill\trading\trader\state\keep-awake.log'
$ny   = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId((Get-Date), 'Eastern Standard Time').ToString('yyyy-MM-dd')
$until = (Get-Date).AddHours($MaxHours)
"$(Get-Date -f s) keep-awake on for NY date $ny (cap $($until.ToString('s')))" | Add-Content $mine

$why = "cap reached"
while ((Get-Date) -lt $until) {
    [void][Win.Power]::SetThreadExecutionState($ES_CONTINUOUS -bor $ES_SYSTEM_REQUIRED)
    if (Test-Path $log) {
        $hit = Get-Content $log -Tail 30 | Where-Object { $_ -like "$ny *" -and ($_ -match 'past flat_by|no session left today') }
        if ($hit) { $why = "bot finished: $($hit[-1])"; break }
    }
    Start-Sleep -Seconds 60
}
[void][Win.Power]::SetThreadExecutionState($ES_CONTINUOUS)
"$(Get-Date -f s) keep-awake off ($why)" | Add-Content $mine
