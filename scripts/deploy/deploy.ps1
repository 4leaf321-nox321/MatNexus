<#
릴리스를 고정 폴더에 배포한다.

    <AppPath>              항상 여기서 실행한다
    <AppPath>_prev         직전 버전 (롤백용)
    <AppPath>_venvs\       가상환경 — requirements 가 바뀔 때만 다시 만든다
    <AppPath>_data\        filestore · logs — 배포가 건드리지 않는다

의존성은 패키지에 동봉된 wheel 번들에서 설치하므로(`pip install --no-index`)
배포가 네트워크에 의존하지 않는다. 사내망에서 pip 이 불안정해도 멈추지 않는다.

배포 전에 앱을 중지한다 — 윈도우는 실행 중인 파일을 잠근다.

사용:
  .\deploy.ps1 -AppPath 'C:\Server\MatNexus'
  .\deploy.ps1 -AppPath 'C:\Server\MatNexus' -Tag v0.2.0
  .\deploy.ps1 -AppPath 'C:\Server\MatNexus' -ZipPath 'C:\tmp\deploy_package.zip'
  .\deploy.ps1 -AppPath 'C:\Server\MatNexus' -SkipMigrations
#>

param(
    [Parameter(Mandatory = $true)][string]$AppPath,
    [string]$Repo = '4leaf321-nox321/MatNexus',
    [string]$Tag,
    [string]$ZipPath,
    [string]$PythonExe,
    [switch]$SkipMigrations
)

$ErrorActionPreference = 'Stop'

<#
매개변수를 값으로 받아 버리는 것을 막는다 — **대시는 하나다.**

`--AppPath 'C:\Server\MatNexus'` 로 쓰면 PowerShell 은 오류를 내지 않는다.
'--AppPath' 라는 문자열이 첫 위치 매개변수에 들어가고, 뒤따르는 진짜 경로는
그 다음 위치 매개변수로 **밀려 들어간다.** deploy.ps1 에서는 그것이 -Repo 라서
`gh release download --repo C:\Server\MatNexus` 가 실행됐고, 사람은 "gh 가
안 된다" 를 보게 됐다(실측). 값이 잘못 들어갔다는 신호가 어디에도 없었다.

값이 대시로 시작하면 그건 경로도 저장소도 아니다. 그 자리에서 멈춘다.
#>
function Assert-NotFlag([string]$value, [string]$name) {
    if ($value -and $value.StartsWith('-')) {
        throw @"
-$name 값이 '$value' 입니다 — 대시를 두 번 쓰신 것 같습니다.

PowerShell 매개변수는 대시가 하나입니다:  -$name '<값>'
'--$name' 처럼 쓰면 그 글자 자체가 값이 되고, 뒤에 적은 진짜 값은 다른
매개변수로 밀려 들어갑니다. 아무것도 실행하지 않았습니다.
"@
    }
}

Assert-NotFlag $AppPath 'AppPath'
Assert-NotFlag $ZipPath 'ZipPath'
Assert-NotFlag $Tag 'Tag'
Assert-NotFlag $PythonExe 'PythonExe'

# -Repo 는 'owner/name' 이다. 경로가 여기 들어와 있으면 위의 밀림이 일어난 것이다.
if ($Repo -and $Repo -notmatch '^[^/\:]+/[^/\:]+$') {
    throw "-Repo 는 'owner/name' 형식입니다. 지금 값: '$Repo' — -AppPath 에 쓰려던 경로가 여기로 밀려 들어오지 않았는지 확인하세요."
}
function Write-Log([string]$m) { Write-Host "[$(Get-Date -Format 'HH:mm:ss')] $m" }

<#
네이티브 명령 실행 — stderr 를 오류로 착각하지 않는다.

Windows PowerShell 5.1 은 $ErrorActionPreference='Stop' 상태에서 네이티브 명령이
stderr 에 한 줄만 써도 그것을 종료성 오류로 바꾼다. alembic 은 INFO 로그를
stderr 로 내보내므로, 출력을 로그 파일로 리다이렉트하는 순간 정상 배포가
실패로 뒤집힌다(실측). 성공 여부는 종료 코드로만 판정한다.
#>
function Invoke-Native {
    param([Parameter(Mandatory = $true)][string]$FailureMessage, [Parameter(Mandatory = $true)][scriptblock]$Command)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Command
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($code -ne 0) { throw "$FailureMessage (exit $code)" }
}

# 8.3 단축경로(C:\Users\계정~1\...)를 원래 경로로 되돌린다. 계정명이 한글이면
# 경로가 단축형으로 잡히는 일이 있는데, 그대로 넘기면 문자열을 다루는 중간
# 도구에서 어긋난다. .NET GetFullPath 도 풀어주지 않으므로 Win32 를 직접 부른다.
# (52의 실전 대응을 그대로 가져왔다)
Add-Type -MemberDefinition @'
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
public static extern uint GetLongPathName(string lpszShortPath,
                                          System.Text.StringBuilder lpszLongPath,
                                          uint cchBuffer);
'@ -Name NativePath -Namespace MnxDeploy -ErrorAction SilentlyContinue

function Resolve-LongPath([string]$path) {
    if (-not $path) { return $path }
    try {
        $buffer = New-Object System.Text.StringBuilder 32768
        $length = [MnxDeploy.NativePath]::GetLongPathName($path, $buffer, $buffer.Capacity)
        if ($length -gt 0 -and $length -lt $buffer.Capacity) { return $buffer.ToString() }
    } catch { }
    return $path
}

$AppPath = Resolve-LongPath $AppPath
if ($ZipPath) { $ZipPath = Resolve-LongPath $ZipPath }
if ($AppPath -like '*~*') {
    Write-Warning "경로에 단축형이 남아 있습니다: $AppPath — 긴 경로로 다시 지정하는 것이 안전합니다."
}

$prevPath = $AppPath + '_prev'
$stagingPath = $AppPath + '_staging'
$isFirstRun = -not (Test-Path $AppPath)

# **「첫 배포」 가 진짜 첫 배포가 아닐 수 있다**(실측 2026-09-21). 교체는 Move 가
# 두 번인데(운영→_prev, _staging→운영) 둘째가 액세스 거부로 막히면 운영 폴더가 **없는**
# 상태로 끝난다. 그 뒤에 다시 돌리면 여기서 「기존 설치가 없다」 로 보고 첫 배포 경로로
# 가는데, 그 경로는 `.env` 를 이어받지 않는다 — DATABASE_URL 이 없어 마이그레이션이
# 실패하고, 사람은 마이그레이션을 원인으로 읽는다. 아래에서 `_prev` 를 보고 그 사정을
# 말해 주고, `.env` 도 거기서 이어받는다.
$interrupted = $isFirstRun -and (Test-Path $prevPath)
if ($isFirstRun -and -not $interrupted) {
    Write-Log "$AppPath 에 기존 설치가 없습니다 — 첫 배포로 처리합니다."
}
if ($interrupted) {
    Write-Warning (
        "$AppPath 가 없는데 $prevPath 가 있습니다 — 지난 배포가 교체 도중에 끊긴 흔적입니다.`n" +
        "  · 첫 배포처럼 진행하되 `.env` 는 $prevPath 에서 이어받습니다.`n" +
        "  · $prevPath 는 **다음 배포 때 지워집니다** — 그 전에 이 배포가 제대로 끝났는지 보세요."
    )
}

# --- 서비스(service.ps1, 2026-09-15) — 무엇이 돌고 있는지만 먼저 본다 ---------------
#
# 서비스는 죽여도 SCM 이 되살린다 — 프로세스가 아니라 서비스를 멈춰야 폴더가 풀린다.
# **멈추는 것은 교체 직전이다.** 여기서 멈추면 zip 이 없거나 wheel 이 빠진 채 실패했을
# 때 서버가 내려간 채로 끝난다 — 「운영 폴더는 그대로입니다」 가 거짓이 된다. 돌고 있던
# 것만 기억해 뒀다가 배포가 끝나면 그것만 다시 띄운다(일부러 멈춰 둔 서비스는 그대로).
$serviceNames = @('MatNexusMcp', 'MatNexusWorker', 'MatNexus')   # 멈추는 차례 — MCP·워커부터
$installedServices = @($serviceNames | Where-Object { Get-Service -Name $_ -ErrorAction SilentlyContinue })
$runningServices = @($installedServices | Where-Object { (Get-Service -Name $_).Status -ne 'Stopped' })
if ($runningServices.Count -gt 0) {
    Write-Log ("서비스로 돌고 있습니다: " + ($runningServices -join ', ') + " — 교체 직전에 멈추고 끝나면 다시 띄웁니다.")
}

function Start-KnownServices([string[]]$names) {
    # 서버부터, 워커·MCP 는 그 다음 — 등록된 것 가운데 돌고 있던 것만.
    foreach ($name in @('MatNexus', 'MatNexusWorker', 'MatNexusMcp')) {
        if ($names -notcontains $name) { continue }
        try {
            Start-Service -Name $name
            Write-Log "서비스 $name 시작"
        } catch {
            Write-Warning "서비스 $name 을 시작하지 못했습니다: $_ — .\service.ps1 -Action Status 로 보세요."
        }
    }
}

<#
서버가 **정말 답하는지** 본다(2026-12-18) — 서비스가 Running 이라고 앱이 뜬 것은 아니다.
install.ps1 에 같은 함수가 있다(스크립트마다 따로 돈다 — Invoke-Native 와 같다).

전에는 서비스를 시작한 것만으로 「서비스로 다시 떴습니다」 를 찍었다. 앱이 기동 중에 죽어도
(.env 오타 · DB 비밀번호 · 빠진 패키지) NSSM 은 되살리기를 되풀이할 뿐 서비스는 Running 으로
보이고, 그 사실은 사용자가 화면을 열 때에야 드러났다.

`/api/health` 는 DB 까지 찔러 보고 버전을 함께 준다. **버전이 배포한 것과 다르면** 옛
프로세스가 포트를 쥐고 답하는 것이다 — 답은 오는데 새 코드가 아니다. 결과만 말하고 멈추지
않는다(종료 코드도 그대로다): 파일은 이미 바뀌었고, 무엇을 할지는 로그를 본 사람이 정한다.
#>
function Wait-Health([int]$Port, [string]$Expected, [int]$TimeoutSec = 120) {
    $url = "http://127.0.0.1:$Port/api/health"
    Write-Log "서버가 답하는지 확인 — $url (최대 ${TimeoutSec}초)"
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $last = '답이 없습니다'
    while ((Get-Date) -lt $deadline) {
        try {
            $body = Invoke-RestMethod -UseBasicParsing -Uri $url -TimeoutSec 5
            if ($Expected -and $body.version -ne $Expected) {
                $last = "답은 오는데 버전이 $($body.version) 입니다(배포한 것은 $Expected) — 옛 프로세스가 포트를 쥐고 있을 수 있습니다"
            } else {
                Write-Log "서버가 답합니다 — $($body.version), DB $($body.database)"
                return $true
            }
        } catch {
            $code = $null
            if ($_.Exception.Response) {
                try { $code = [int]$_.Exception.Response.StatusCode } catch { $code = $null }
            }
            if ($code -eq 503) {
                $last = "앱은 떴는데 DB 를 못 찌릅니다(503) — $($_.ErrorDetails.Message)"
            } else {
                $last = "답이 없습니다 — $($_.Exception.Message)"
            }
        }
        Start-Sleep -Seconds 3
    }
    Write-Warning "서버가 ${TimeoutSec}초 안에 제대로 답하지 않았습니다: $last"
    return $false
}

# 배포는 포트를 매개변수로 안 받는다 — 설치가 .env 에 적어 둔 것을 읽는다(watchdog.ps1 과 같다).
function Read-AppPort {
    $envFile = Join-Path $AppPath 'backend\.env'
    if (Test-Path $envFile) {
        $line = Select-String -Path $envFile -Pattern '^\s*PORT\s*=\s*(\d+)' | Select-Object -First 1
        if ($line) { return [int]$line.Matches[0].Groups[1].Value }
    }
    return 8010
}

# 폴더가 잠겨 있으면 시작 전에 멈춘다.
#
# **루트에 파일을 써 보는 것으로는 부족하다.** 실측: run_server.ps1 이 작업
# 디렉터리를 <AppPath>\backend 로 옮기므로, 그 프로세스(또는 거기 머문 셸)가
# 살아 있으면 루트 쓰기는 성공하는데 폴더 이동은 실패한다. 게다가 Move-Item 은
# 그 상황에서 **부분 이동**을 해버려 _prev 에는 복사본이 생기고 운영 폴더는
# 반쯤 지워진 상태로 남는다.
#
# 그래서 실제로 할 연산(이름 바꾸기)을 그대로 시험한다. 성공하면 되돌린다.
function Test-FolderMovable([string]$path) {
    $probe = $path + '_lockprobe'
    try {
        [System.IO.Directory]::Move($path, $probe)
        [System.IO.Directory]::Move($probe, $path)
        return $true
    } catch {
        if (Test-Path $probe) { [System.IO.Directory]::Move($probe, $path) }
        return $false
    }
}

# 무엇이 잡고 있는지 **이름을 대 준다.**
#
# 실측(운영 서버): "열려 있는 창을 다 닫았는데도" 이동이 안 됐다. 사람이 눈으로
# 찾을 수 있는 것 — 탐색기, 터미널 — 은 이미 닫은 뒤다. 남는 것은 보이지 않는
# 것들이다: 배포를 돌리는 셸 자신, 창 없이 살아남은 python.exe, 서비스로 등록된
# 실행 파일. 목록을 못 주면 사람에게 남는 선택지는 재부팅뿐이다.
#
# 경로 비교에 -like 를 쓰지 않는다. 경로에 '[' 가 들어 있으면 와일드카드로 읽혀
# 아무것도 안 걸린다. StartsWith 로 문자 그대로 본다.
function Get-FolderHolders([string]$path) {
    $found = New-Object System.Collections.ArrayList
    $cmp = [System.StringComparison]::OrdinalIgnoreCase

    $here = (Get-Location).Path
    if ($here.StartsWith($path, $cmp)) {
        [void]$found.Add("이 창의 현재 위치가 그 폴더 안입니다: $here")
    }

    # (1) 그 폴더 안의 실행 파일로 도는 프로세스. venv 의 python.exe 가 여기 걸린다.
    $seen = @{}
    foreach ($proc in Get-Process -ErrorAction SilentlyContinue) {
        $exe = $null
        try { $exe = $proc.Path } catch { }   # 권한 없는 프로세스는 조용히 넘긴다
        if ($exe -and $exe.StartsWith($path, $cmp)) {
            $seen[$proc.Id] = $true
            [void]$found.Add("프로세스 $($proc.Id) $($proc.ProcessName) — $exe")
        }
    }

    # (2) 명령줄에 그 경로가 있는 프로세스. 시스템 python 으로 띄웠으면 (1) 에
    #     안 걸리고 여기 걸린다.
    try {
        foreach ($proc in Get-CimInstance Win32_Process -ErrorAction Stop) {
            if ($seen[[int]$proc.ProcessId]) { continue }
            $line = $proc.CommandLine
            if ($line -and $line.IndexOf($path, $cmp) -ge 0) {
                # 명령줄은 길다. 어느 프로세스인지 알아볼 만큼만 남긴다.
                if ($line.Length -gt 120) { $line = $line.Substring(0, 120) + '…' }
                [void]$found.Add("프로세스 $($proc.ProcessId) $($proc.Name) — $line")
            }
        }
    } catch { }

    # (3) 서비스로 등록돼 있으면 죽여도 되살아난다. 먼저 멈춰야 한다.
    try {
        foreach ($svc in Get-CimInstance Win32_Service -ErrorAction Stop) {
            if ($svc.PathName -and $svc.PathName.IndexOf($path, $cmp) -ge 0) {
                [void]$found.Add("서비스 '$($svc.Name)' ($($svc.State)) — Stop-Service '$($svc.Name)' 로 먼저 멈추세요")
            }
        }
    } catch { }

    return $found
}

# 서비스가 돌고 있으면 지금은 당연히 잠겨 있다 — 그 검사는 교체 직전(멈춘 뒤)에 한다.
if (-not $isFirstRun -and $runningServices.Count -eq 0) {
    if (-not (Test-FolderMovable $AppPath)) {
        $holders = Get-FolderHolders $AppPath
        $detail = if ($holders.Count -gt 0) {
            "잡고 있는 것으로 보이는 것:`n" + (($holders | ForEach-Object { "  · $_" }) -join "`n")
        } else {
            @"
프로세스 목록에서는 찾지 못했습니다. 남은 후보:
  · 탐색기 창(미리 보기 창 포함) — 다른 폴더로 옮기거나 닫으세요.
  · 백신 검사나 인덱싱이 그 폴더를 훑는 중.
  · 열려 있는 파일 핸들 — 리소스 모니터 > CPU > 연결된 핸들 에서
    '$(Split-Path -Leaf $AppPath)' 로 검색하면 보입니다.
확실한 방법은 서버 재시작입니다. 배포 중에는 어차피 앱이 멈춥니다.
"@
        }
        throw @"
$AppPath 를 옮길 수 없습니다 — 무언가 이 폴더를 잡고 있습니다.

$detail

  · 실행 중인 앱(run_server.ps1)과 워커(run_worker.ps1)를 중지하세요.
  · 그 폴더나 하위 폴더에 들어가 있는 탐색기·터미널 창을 닫으세요.
    (특히 <AppPath>\backend 에 머문 셸이 흔한 원인입니다)

이 서버는 아무것도 바뀌지 않았습니다.
"@
    }
}

# --- 릴리스 zip 확보 ----------------------------------------------------------
# %TEMP% 를 일부러 쓰지 않는다. 윈도우 계정명이 비ASCII 면 %TEMP% 가 8.3 단축
# 경로로 잡히고, 문자열을 그대로 넘기는 도구에서 풀리지 않는 경로가 된다.
# 앱 폴더 옆에 펼친다 — 그 경로는 배포를 실행하는 사람이 정했고 쓰기 권한도 이미
# 확인된 자리다.
$tempZipDir = $null
if (-not $ZipPath) {
    if (-not $Repo) {
        throw '-ZipPath 또는 -Repo 중 하나가 필요합니다. 폐쇄망이라면 zip 을 반입하고 -ZipPath 를 쓰세요.'
    }
    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
        throw "gh CLI 가 없습니다. 설치 후 'gh auth login' 하거나(비공개 저장소), -ZipPath 를 쓰세요."
    }
    $tempZipDir = $AppPath + '_download'
    if (Test-Path $tempZipDir) { Remove-Item -Recurse -Force $tempZipDir }
    New-Item -ItemType Directory -Force -Path $tempZipDir | Out-Null
    $ghArgs = @('release', 'download')
    if ($Tag) { $ghArgs += $Tag }
    $ghArgs += @('--repo', $Repo, '--pattern', 'deploy_package.zip', '--dir', $tempZipDir)
    Write-Log '릴리스 자산 다운로드'
    & gh @ghArgs
    if ($LASTEXITCODE -ne 0) {
        # **비공개 저장소다.** 이 서버의 gh 가 로그인돼 있지 않으면 여기서 막힌다.
        # 위에 gh 자신의 오류가 찍혀 있으니 그것이 1차 근거다. 실측: 운영 서버는
        # 개발 PC 와 다른 계정으로 돌아서 gh 인증이 따라오지 않는다.
        throw @"
gh release download 실패 (exit $LASTEXITCODE). 위에 찍힌 gh 오류가 이유입니다.

  · 인증 확인:  gh auth status
    비공개 저장소라 로그인이 없으면 받을 수 없습니다 — 'gh auth login' 하세요.
  · 태그 확인:  gh release list --repo $Repo
  · 폐쇄망이거나 인증을 서버에 두고 싶지 않다면, 다른 PC 에서 zip 을 받아
    옮기고 -ZipPath 로 지정하세요. 그쪽이 원래 의도한 길입니다:

      gh release download $(if ($Tag) { $Tag } else { '<태그>' }) --repo $Repo ``
        --pattern deploy_package.zip --dir .
      .\deploy.ps1 -AppPath '$AppPath' -ZipPath '<옮긴 경로>\deploy_package.zip'

이 서버는 아무것도 바뀌지 않았습니다.
"@
    }
    $ZipPath = Join-Path $tempZipDir 'deploy_package.zip'
}
if (-not (Test-Path $ZipPath)) { throw "zip 을 찾을 수 없습니다: $ZipPath" }

# --- staging 에 펼치고 검사한다. 여기까지는 운영 폴더를 건드리지 않는다 ---------
if (Test-Path $stagingPath) { Remove-Item -Recurse -Force $stagingPath }
Write-Log "펼치기: $stagingPath"
Expand-Archive -Path $ZipPath -DestinationPath $stagingPath -Force
if ($tempZipDir) { Remove-Item -Recurse -Force $tempZipDir }

function Abort-Staging([string]$message) {
    Remove-Item -Recurse -Force $stagingPath -ErrorAction SilentlyContinue
    throw $message
}

$req = Join-Path $stagingPath 'backend\requirements.txt'
if (-not (Test-Path $req)) { Abort-Staging '패키지에 backend\requirements.txt 가 없습니다.' }
$wheels = Get-ChildItem -Path (Join-Path $stagingPath 'backend\packages') -Filter '*.whl' -ErrorAction SilentlyContinue
if (-not $wheels) { Abort-Staging '패키지에 wheel 번들이 없습니다. 운영 폴더는 그대로입니다.' }
Write-Log "wheel 번들: $($wheels.Count) 개"

# 백엔드가 frontend\dist 에서 SPA 를 서빙한다. 없으면 모든 페이지가 API 의 JSON
# 404 를 돌려주는데, 그러면 라우팅 버그처럼 보여 원인을 엉뚱한 데서 찾게 된다.
if (-not (Test-Path (Join-Path $stagingPath 'frontend\dist\index.html'))) {
    Abort-Staging '패키지에 frontend\dist\index.html 이 없습니다. 운영 폴더는 그대로입니다.'
}
Write-Log '프론트엔드 포함 확인'

# 동봉된 wheel 은 빌드한 파이썬의 ABI 태그를 달고 있어 마이너 버전이 다르면
# 설치 단계에서 실패한다. 운영 폴더가 아직 멀쩡할 때 여기서 잡는다.
$buildInfoPath = Join-Path $stagingPath 'BUILD_INFO.txt'
$buildPython = $null
if (Test-Path $buildInfoPath) {
    $buildPython = ((Get-Content $buildInfoPath | Where-Object { $_ -match '^python=' }) -replace '^python=', '').Trim()
}

$interpreter = $null
if ($PythonExe) {
    $interpreter = $PythonExe
    Write-Log "-PythonExe 로 지정한 인터프리터: $interpreter"
} elseif ($buildPython) {
    # PATH 의 python 을 믿지 않는다. 서버에 새 파이썬이 앞에 있어도 앱은 다른
    # 버전으로 돌아야 할 수 있다.
    try {
        $resolved = & py "-$buildPython" -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $resolved) {
            $interpreter = $resolved.Trim()
            Write-Log "py 런처로 찾은 Python ${buildPython}: $interpreter"
        }
    } catch { }
}
if (-not $interpreter) { $interpreter = 'python' }

try {
    $serverPython = & $interpreter -c "import sys; print('{}.{}'.format(sys.version_info[0], sys.version_info[1]))"
} catch {
    Abort-Staging "'$interpreter' 를 실행하지 못했습니다. Python 설치를 확인하거나 -PythonExe 를 주세요."
}
if ($LASTEXITCODE -ne 0) {
    Abort-Staging "'$interpreter' 를 실행하지 못했습니다. Python 설치를 확인하거나 -PythonExe 를 주세요."
}

if ($buildPython) {
    if ($buildPython -ne $serverPython) {
        Write-Host ''
        Write-Host "  사용한 인터프리터 : $interpreter"
        Write-Host "  그 버전           : $serverPython"
        Write-Host "  패키지 빌드 버전  : $buildPython"
        Write-Host ''
        Write-Host "  Python $buildPython 를 설치하거나, -PythonExe 로 올바른 python.exe 를 지정하거나,"
        Write-Host "  CI·릴리스 워크플로의 python-version 을 '$serverPython' 로 맞춰 새 릴리스를 만드세요."
        Write-Host ''
        Abort-Staging 'Python 버전 불일치. 이 서버는 아무것도 바뀌지 않았습니다.'
    }
    Write-Log "Python 버전 일치 ($serverPython)"
} else {
    Write-Warning "패키지에 BUILD_INFO.txt 가 없습니다. Python $serverPython 로 진행합니다."
}

# --- 교체 --------------------------------------------------------------------
# Move-Item 이 아니라 [System.IO.Directory]::Move 를 쓴다. Move-Item 은 옮기지
# 못하는 항목이 있으면 복사+삭제로 흘러가 폴더를 반쯤 옮긴 상태로 남기지만,
# Directory.Move 는 원자적 이름 변경이라 실패하면 아무것도 바뀌지 않는다.
if (-not $isFirstRun) {
    # **여기서 멈춘다** — staging 검사가 다 끝난 뒤라, 이 아래에서 실패해도 되살릴 것은 서비스뿐이다.
    foreach ($name in $runningServices) {
        Write-Log "서비스 $name 멈춤"
        Stop-Service -Name $name -Force
    }
    if ($runningServices.Count -gt 0 -and -not (Test-FolderMovable $AppPath)) {
        $holders = Get-FolderHolders $AppPath
        Start-KnownServices $runningServices
        Abort-Staging (
            "서비스를 멈췄는데도 $AppPath 를 옮길 수 없습니다 — 서비스는 다시 띄웠고 운영 폴더는 그대로입니다.`n" +
            (($holders | ForEach-Object { "  · $_" }) -join "`n") +
            "`n  · 그 폴더나 하위 폴더에 들어가 있는 탐색기·터미널 창을 닫고 다시 시도하세요."
        )
    }
    # **staging 도 먼저 잰다**(2026-09-21). 아래 Move 가 둘인데 첫째만 재고 있었다 —
    # 둘째(staging→운영)가 막히면 운영 폴더가 사라진 채로 끝난다. 막 압축을 푼 폴더는
    # 백신이 훑는 중이거나 탐색기가 들어가 있기 쉽다. 여기서 막으면 **아무것도 안 바뀐다.**
    if (-not (Test-FolderMovable $stagingPath)) {
        $holders = Get-FolderHolders $stagingPath
        Start-KnownServices $runningServices
        Abort-Staging (
            "$stagingPath 를 옮길 수 없습니다 — 무언가 새 버전 폴더를 잡고 있습니다.`n" +
            "운영 폴더는 그대로이고 서비스도 다시 띄웠습니다.`n" +
            (($holders | ForEach-Object { "  · $_" }) -join "`n") +
            "`n  · 백신 검사가 방금 푼 파일을 훑는 중일 수 있습니다 — 잠시 뒤 다시 시도하세요." +
            "`n  · 그 폴더에 들어가 있는 탐색기·터미널 창을 닫으세요."
        )
    }
    if (Test-Path $prevPath) {
        Write-Log '이전 백업 삭제'
        # **실패하면 서비스를 되살리고 멈춘다**(2026-11-15 전반 점검). 누가 그 폴더에 탐색기를
        # 열어 뒀거나 백신이 훑는 중이면 삭제가 중간에 멈추는데, 전에는 그대로 예외로 끝나
        # 운영 폴더는 멀쩡한데 서비스 셋이 멈춘 채였다(위아래의 다른 실패는 되살린다).
        try {
            Remove-Item -Recurse -Force $prevPath -ErrorAction Stop
        } catch {
            Start-KnownServices $runningServices
            Abort-Staging (
                "이전 백업 폴더 $prevPath 를 지울 수 없습니다 — 운영 폴더는 그대로이고 서비스도 다시 띄웠습니다.`n" +
                "  · $_`n" +
                "  · 그 폴더에 들어가 있는 탐색기·터미널 창을 닫고 다시 시도하세요.`n" +
                "  · 이전 백업은 일부만 지워졌을 수 있습니다 — 롤백 대상으로 쓰지 마세요."
            )
        }
    }
    Write-Log "현재 설치를 $prevPath 로 이동"
    [System.IO.Directory]::Move($AppPath, $prevPath)
}
Write-Log "새 버전 배치: $AppPath"
try {
    [System.IO.Directory]::Move($stagingPath, $AppPath)
} catch {
    # **여기서 멈추면 운영 폴더가 없다.** 되돌릴 수 있으면 되돌리고, 못 되돌리면
    # 사람이 손으로 할 한 줄을 준다 — 「액세스 거부」 만 남기고 끝내지 않는다.
    $failure = $_
    if (-not $isFirstRun -and -not (Test-Path $AppPath) -and (Test-Path $prevPath)) {
        try {
            [System.IO.Directory]::Move($prevPath, $AppPath)
            Start-KnownServices $runningServices
            throw (
                "새 버전을 배치하지 못했습니다: $failure`n" +
                "**되돌렸습니다** — 운영 폴더는 이전 버전 그대로이고 서비스도 다시 띄웠습니다.`n" +
                "  · $stagingPath 를 무언가 잡고 있습니다(백신 검사·탐색기 창).`n" +
                "  · 잠시 뒤 다시 배포하세요."
            )
        } catch [System.IO.IOException] {
            throw (
                "새 버전을 배치하지 못했고 되돌리지도 못했습니다: $failure`n" +
                "**지금 $AppPath 가 없습니다.** 손으로 되돌리세요:`n" +
                "  Move-Item '$prevPath' '$AppPath'`n" +
                "  .\service.ps1 -AppPath '$AppPath' -Action Start"
            )
        }
    }
    throw $failure
}

# --- 패키지에 없는 것 이어받기 -------------------------------------------------
# .env 는 접속 정보라 git 에도 패키지에도 없다. filestore·logs 는 <AppPath>_data
# 에 있어 애초에 교체 대상이 아니다 — 52는 배포마다 uploads 를 복사하지만
# 시험 데이터가 GB 단위가 되면 그 방식은 성립하지 않는다.
# `$interrupted` 도 함께 본다 — 끊긴 배포 뒤의 「첫 배포」 에서 이것을 안 하면
# DATABASE_URL 이 없어 바로 아래 마이그레이션이 실패한다(2026-09-21 실측).
if (-not $isFirstRun -or $interrupted) {
    $envFrom = Join-Path $prevPath 'backend\.env'
    $envTo = Join-Path $AppPath 'backend\.env'
    if (Test-Path $envFrom) {
        Write-Log ('.env 이어받기' + $(if ($interrupted) { " (끊긴 배포의 $prevPath 에서)" } else { '' }))
        Copy-Item -Force $envFrom $envTo
    } else {
        Write-Warning ".env 를 $envFrom 에서 찾지 못했습니다."
    }
}

if (-not (Test-Path (Join-Path $AppPath 'backend\.env'))) {
    Write-Warning 'backend\.env 가 없습니다. 마이그레이션과 기동에 DATABASE_URL 이 필요합니다.'
}

# --- 직전 버전의 프론트 자산 이어받기 ------------------------------------------
# 배포 순간에 화면을 열어 둔 사람의 브라우저는 **옛 index.html** 을 들고 있고, 그 안의
# 청크 이름(해시)은 옛 파일을 가리킨다. 폴더를 통째로 바꾸면 그 파일이 사라져, 아직 안
# 들어가 본 화면을 여는 순간 "Failed to fetch dynamically imported module" 로 창이 안
# 열린다 — 새로고침하면 새 index 를 받아 되고(실측 2026-09-16, 매일 릴리스하니 자주 났다).
# 해시 이름은 내용이 같으면 같고 다르면 다르므로 옛 파일을 **새 폴더에 그대로 두어도**
# 충돌이 없다. 한 세대만 이어받는다 — 그 다음 배포 때는 그 사람도 새로고침한 뒤다.
if (-not $isFirstRun -or $interrupted) {
    $assetsFrom = Join-Path $prevPath 'frontend\dist\assets'
    $assetsTo = Join-Path $AppPath 'frontend\dist\assets'
    if ((Test-Path $assetsFrom) -and (Test-Path $assetsTo)) {
        # **정말로 한 세대만**(2026-11-15 전반 점검). 직전 폴더에는 그 전 배포가 이어받은 것도
        # 들어 있어, 그대로 다 복사하면 지난 모든 판의 청크가 끝없이 쌓였다(한 판 23MB, 릴리스는
        # 매일). 이어받은 이름을 `.carried` 에 적어 두고, 다음 배포는 그 이름을 건너뛴다.
        $listName = '.carried'
        $inherited = @{}
        $oldList = Join-Path $assetsFrom $listName
        if (Test-Path $oldList) {
            foreach ($name in Get-Content -Encoding utf8 $oldList) { $inherited[$name.Trim()] = $true }
        }
        $carried = @()
        foreach ($one in Get-ChildItem -File $assetsFrom) {
            if ($one.Name -eq $listName -or $inherited.ContainsKey($one.Name)) { continue }
            $target = Join-Path $assetsTo $one.Name
            if (-not (Test-Path $target)) { Copy-Item $one.FullName $target; $carried += $one.Name }
        }
        Set-Content -Encoding utf8 -Path (Join-Path $assetsTo $listName) -Value $carried
        Write-Log "직전 버전의 프론트 자산 $($carried.Count) 개 이어받기(열어 둔 화면이 배포 중에도 열리게)"
    }
}

# --- 가상환경 -----------------------------------------------------------------
$syncScript = Join-Path $AppPath 'venv_sync.ps1'
if (-not (Test-Path $syncScript)) { throw "패키지에 venv_sync.ps1 이 없습니다 ($syncScript)." }
# **여기서 실패하면 새 코드는 배치됐고 서비스는 멈춘 채다**(2026-11-15 전반 점검) — 마이그레이션
# 실패와 같은 자리인데 복구 안내가 없었다. 같은 안내를 내고 끝낸다.
try {
    & $syncScript -AppPath $AppPath -PythonExe $interpreter
    if ($LASTEXITCODE -ne 0 -and $null -ne $LASTEXITCODE) { throw "가상환경 준비 실패 (exit $LASTEXITCODE)" }
} catch {
    Write-Host "가상환경 준비 실패: $_" -ForegroundColor Red
    Write-Host ''
    Write-Host '새 코드는 배치됐지만 의존성 설치가 끝나지 않았습니다(마이그레이션은 아직 안 돌았습니다).'
    if ($runningServices.Count -gt 0) {
        Write-Host "서비스($($runningServices -join ', '))는 멈춘 채입니다 — 롤백 뒤 .\service.ps1 -Action Start 로 띄우세요."
    }
    Write-Host "파일만 되돌리려면:  .\rollback.ps1 -AppPath '$AppPath'"
    exit 11
}

$backendPython = Join-Path ($AppPath + '_venvs') 'backend\Scripts\python.exe'

# --- 마이그레이션 --------------------------------------------------------------
if ($SkipMigrations) {
    Write-Log '마이그레이션 건너뜀'
} else {
    Write-Log '마이그레이션 적용'
    Push-Location (Join-Path $AppPath 'backend')
    try {
        if (-not (Test-Path $backendPython)) { throw "가상환경을 찾을 수 없습니다: $backendPython" }
        Invoke-Native 'alembic upgrade 실패' { & $backendPython -m alembic upgrade head }
        Write-Log '마이그레이션 완료'
    } catch {
        Pop-Location
        # **Write-Error 를 쓰지 않는다**(2026-10-04). 이 스크립트는 $ErrorActionPreference='Stop' 이라
        # Write-Error 가 그 자리에서 종료성 오류가 된다 — 아래 복구 안내와 `exit 10` 이 한 줄도 안
        # 돌았다. 사람은 「마이그레이션 실패」 만 보고, 서비스가 멈춘 채라는 것도 롤백 명령도 못 봤다.
        Write-Host "마이그레이션 실패: $_" -ForegroundColor Red
        Write-Host ''
        Write-Host '새 코드는 배치됐지만 데이터베이스가 일부만 적용됐을 수 있습니다.'
        if ($runningServices.Count -gt 0) {
            Write-Host "서비스($($runningServices -join ', '))는 멈춘 채입니다 — 롤백 뒤 .\service.ps1 -Action Start 로 띄우세요."
        }
        Write-Host "파일만 되돌리려면:  .\rollback.ps1 -AppPath '$AppPath'"
        exit 10
    }
    Pop-Location
}

# --- 코드의 씨앗 맞추기 -----------------------------------------------------------
#
# 기본 축·물성 항목·시험 종류·형식 프로파일은 코드에 씨앗이 있는데, 설치 때 한 번
# 심고 그 뒤로는 아무도 다시 안 심었다. 코드가 채널·규칙·선택지를 더해도 기존 DB 는
# 못 받았다 — 실측(2026-09-12): DMA 마스터커브 자동 등록 규칙이 08-31 에 코드에
# 들어갔는데 그 전에 설치된 서버는 오류 없이 그 기능이 없었다. 이제 배포마다 맞춘다.
# **관리자가 고친 값은 안 건드린다** — 없는 것만 만들고 빠진 것만 채운다.
if ($SkipMigrations) {
    Write-Log '씨앗 맞추기 건너뜀 (마이그레이션과 함께)'
} else {
    Push-Location (Join-Path $AppPath 'backend')
    try {
        Invoke-Native '씨앗 맞추기 실패' { & $backendPython scripts\refresh_builtins.py }
    } catch {
        Write-Log "씨앗 맞추기 실패 (배포는 계속합니다): $_"
    }
    # **받아 온 문헌 값의 등급을 되살린다**(2026-10-03). 전에 받아 온 줄은 출처로만 등급이
    # 매겨져 1등급 논문 값이 3 이었다 — 숫자 · 출처 제목이 그 문헌 값과 맞는 줄에만 근거를
    # 붙인다. 이미 붙은 줄은 건너뛰어 몇 번 돌아도 같다(scripts\backfill_declared_catalog.py).
    try {
        Invoke-Native '받아 온 문헌 등급 되살리기 실패' { & $backendPython scripts\backfill_declared_catalog.py --apply }
    } catch {
        Write-Log "받아 온 문헌 등급 되살리기 실패 (배포는 계속합니다): $_"
    }
    # **옛 데이터의 빈 칸을 채운다**(2026-11-15). 새 칸이 생기기 전에 들어온 행은 비어 있는데, 채우는
    # 스크립트를 사람이 기억해 돌려야 했다. 셋 다 **빈 칸만** 채우고 이미 찬 칸은 건너뛰어 몇 번
    # 돌아도 같다 — 값을 고치지 않는다(채택된 결과를 다시 처리하는 것은 사람이 정한다, 아래 보고서).
    #   backfill_column_evidence    밀도 · 푸아송비에 문헌 근거(VOC 50 — 숫자를 대 본 줄에만)
    #   backfill_run_dimensions     시험에 파일 헤더의 실측 치수(VOC 56 — 다시 읽지 않는다)
    #   backfill_curve_fingerprints 곡선에 값 지문(VOC 54 — 중복 점검 · 통계의 「하나로」)
    # **출력을 파이프로 자르지 않는다**(2026-11-16 운영 배포). `| Select-Object -Last 3` 은 끝 세 줄만
    # 남겨 곡선 지문의 「몇 개 채웠나」 가 잘리고 중복 묶음 목록만 남았고, 파이프로 받는 순간 파이썬이
    # CP949 로 써 「—」 가 「?」 로 찍혔다(콘솔에 바로 쓰면 멀쩡하다, scripts\_console.py). 요약만
    # 찍는 것은 스크립트의 `--brief` 가 한다.
    foreach ($fill in @(
        @('backfill_column_evidence.py', '밀도 · 푸아송비 근거 채우기'),
        @('backfill_run_dimensions.py', '시험 실측 치수 채우기'),
        @('backfill_curve_fingerprints.py', '곡선 지문 채우기')
    )) {
        try {
            Write-Log $fill[1]
            Invoke-Native "$($fill[1]) 실패" {
                & $backendPython "scripts\$($fill[0])" --apply --brief
            }
        } catch {
            Write-Log "$($fill[1]) 실패 (배포는 계속합니다): $_"
        }
    }
    # **알림 규칙을 활성 계정 전부에 맞춘다**(2026-10-04). 규칙은 승인 · 부서 이동 · 알림 설정
    # 화면을 열 때만 만들어져서, 새 사건 종류(측정 의뢰 `commission.*`)가 코드에 들어와도 그 전에
    # 승인된 사람은 그 화면을 열기 전까지 알림을 못 받았다 — 오류도 없이. 스크립트는 계정마다
    # `ensure_rules` 를 부르는 멱등 보정이다(있는 규칙은 안 건드리므로 사람이 끈 것은 꺼진 채다).
    # 계정마다 찍는 줄은 이메일 목록이라 배포 로그에는 요약 한 줄만 남긴다.
    try {
        Invoke-Native '알림 규칙 맞추기 실패' {
            & $backendPython scripts\ensure_notification_rules.py | Where-Object { $_ -notmatch '^\s' }
        }
    } catch {
        Write-Log "알림 규칙 맞추기 실패 (배포는 계속합니다): $_"
    }
    Pop-Location
}

# --- 핸드북 씨앗 -------------------------------------------------------------
#
# **코드 배포 ≠ DB 반영이다.** 가이드 본문은 행이라 `alembic upgrade` 로는 안
# 들어간다 — 실측(2026-08-31): 운영 가이드가 통째로 비어 있었고, 씨앗 파일은
# 패키지에 실려 서버에 이미 가 있었는데 넣는 명령을 아무도 안 돌렸다.
#
# **기본 모드는 사람이 고친 절을 안 덮는다** — 빠진 문서·절을 채우고, 씨앗이
# 넣은 판 그대로인 절만 새 씨앗으로 바꾼다. 운영에서 고쳐 승인한 본문과 검토 대기
# 초안이 있는 절은 그대로 두고 이름을 적는다(덮으려면 사람이 `--replace` 를
# 의식적으로 부른다).
#
# **실패해도 배포는 세우지 않는다.** 가이드가 비는 것은 불편이지 장애가 아닌데,
# 여기서 세우면 앱이 통째로 안 올라간다. 대신 로그에 남겨 다음 사람이 본다.
if ($SkipMigrations) {
    Write-Log '핸드북 씨앗 건너뜀 (마이그레이션과 함께)'
} else {
    Write-Log '핸드북 씨앗 적재'
    Push-Location (Join-Path $AppPath 'backend')
    try {
        Invoke-Native '씨앗 적재 실패' { & $backendPython scripts\import_guides.py }
        Write-Log '핸드북 씨앗 완료'
    } catch {
        Write-Log "핸드북 씨앗 실패 (배포는 계속합니다): $_"
        Write-Host ''
        Write-Host '가이드 화면이 비어 보일 수 있습니다. 서버에서 직접 돌려 보세요:'
        Write-Host "  cd '$AppPath\backend'"
        Write-Host "  & '$backendPython' scripts\import_guides.py"
    }
    Pop-Location
}

# --- 기본 형식의 정의판 -------------------------------------------------------
#
# 코드판이 틀렸을 때 「사용 중단」 하고 대신 켜는 비상용이다(ADR 0037 · 0038 · 0047).
# 코드판은 배포와 함께 오지만 정의판은 **행**이라 넣는 명령이 따로 있어야 한다 —
# 전에는 개발 서버에만 손으로 넣어 두어서, 운영에서 사용 중단을 걸면 대신 쓸 것이 없었다.
#
# **꺼진 채로만 넣는다**(켜면 메뉴에 같은 형식이 둘 선다). 아무도 손대지 않은 것만 새
# 씨앗을 따르고, 고쳤거나 켰거나 손으로 들여온 옛 판은 안 덮고 이름을 로그에 남긴다.
# 실패해도 배포는 세우지 않는다 — 비상용이 비는 것은 장애가 아니다.
if ($SkipMigrations) {
    Write-Log '정의판 씨앗 건너뜀 (마이그레이션과 함께)'
} else {
    Write-Log '정의판 씨앗 적재'
    Push-Location (Join-Path $AppPath 'backend')
    try {
        Invoke-Native '정의판 씨앗 적재 실패' { & $backendPython scripts\import_export_profiles.py }
        Write-Log '정의판 씨앗 완료'
    } catch {
        Write-Log "정의판 씨앗 실패 (배포는 계속합니다): $_"
        Write-Host ''
        Write-Host '기본 형식을 사용 중단할 때 대신 켤 정의판이 없을 수 있습니다. 서버에서 직접 돌려 보세요:'
        Write-Host "  cd '$AppPath\backend'"
        Write-Host "  & '$backendPython' scripts\import_export_profiles.py"
    }
    Pop-Location
}

# --- 배포에 실려 온 안내 → 공지 초안 -------------------------------------------
#
# 새 기능은 코드와 함께 도착하는데, 알리는 글은 사람이 따로 써야 했다(2026-09-12).
# `backend/seeds/notices/*.md` 를 **초안**으로 넣는다 — 관리자만 보고, 읽고 발행한다.
# 같은 키는 두 번 안 들어온다. 실패해도 배포는 세우지 않는다.
if ($SkipMigrations) {
    Write-Log '안내 공지 건너뜀 (마이그레이션과 함께)'
} else {
    Push-Location (Join-Path $AppPath 'backend')
    try {
        Invoke-Native '안내 공지 적재 실패' { & $backendPython scripts\import_notices.py }
    } catch {
        Write-Log "안내 공지 적재 실패 (배포는 계속합니다): $_"
    }
    Pop-Location
}

# --- 문헌 카탈로그 씨앗 -------------------------------------------------------
#
# 문헌 물성 42,209건과 측정법 750건도 **행이라 `alembic upgrade` 로는 안 들어간다**
# — 핸드북과 같은 사정이다. 전에는 사람이 원본 84MB 를 서버로 반입해 손으로
# 돌려야 했는데, 그러면 언젠가 아무도 안 한다(핸드북이 실제로 그랬다). 지금은
# 깎아 낸 원본이 패키지에 실려 있어 반입할 것이 없다.
#
# **다시 돌려도 된다.** mt_id 로 멱등이라 두 번째부터는 전량 「동일」 이고 5초에
# 끝난다. 원본 스키마가 아는 것과 다르면 아무것도 안 쓰고 거절한다 — 조용히
# 절반만 들어가는 일은 없다. 처음 한 번은 몇 분 걸린다.
#
# **실패해도 배포는 세우지 않는다** — 핸드북과 같은 이유. 문헌 물성이 비는 것은
# 불편이지 장애가 아닌데, 여기서 세우면 앱이 통째로 안 올라간다.
if ($SkipMigrations) {
    Write-Log '문헌 카탈로그 씨앗 건너뜀 (마이그레이션과 함께)'
} else {
    Write-Log '문헌 카탈로그 씨앗 적재 (처음 한 번은 몇 분 걸립니다)'
    Push-Location (Join-Path $AppPath 'backend')
    try {
        Invoke-Native '카탈로그 적재 실패' { & $backendPython scripts\import_materialtwin.py --apply }
        Write-Log '문헌 카탈로그 씨앗 완료'
        # **씨앗을 한 번 더 맞춘다.** 기본 물성 항목 ↔ 문헌 물성 키 연결은 문헌
        # 정의를 가리키는데, 위 씨앗 맞추기는 이 적재보다 **앞에** 돈다 — 갓 설치한
        # 서버에서는 그때 정의가 없어 아무것도 못 잇는다. 멱등이라 두 번째는
        # 「할 일이 없습니다」 로 끝난다.
        try {
            Invoke-Native '씨앗 다시 맞추기 실패' { & $backendPython scripts\refresh_builtins.py }
        } catch {
            Write-Log "씨앗 다시 맞추기 실패 (배포는 계속합니다): $_"
        }
    } catch {
        Write-Log "문헌 카탈로그 씨앗 실패 (배포는 계속합니다): $_"
        Write-Host ''
        Write-Host '문헌 물성 화면이 비어 보일 수 있습니다. 서버에서 직접 돌려 보세요:'
        Write-Host "  cd '$AppPath\backend'"
        Write-Host "  & '$backendPython' scripts\import_materialtwin.py           # 드라이런"
        Write-Host "  & '$backendPython' scripts\import_materialtwin.py --apply"
    }
    Pop-Location
}

# --- 의미 검색 표 (선택 부품) -------------------------------------------------
#
# **마이그레이션에 넣을 수 없다.** `search_chunks` 는 `vector` 열을 갖고, 그것은
# pgvector 확장이 있어야 만들어진다 — 마이그레이션에 넣으면 확장을 아직 안 넣은
# 서버에서 `alembic upgrade` 가 통째로 실패하고, 검색의 곁가지 때문에 릴리스가
# 못 나간다.
#
# 그래서 **있으면 만들고 없으면 조용히 넘어가는** 스크립트를 매번 부른다. 나중에
# `install_pgvector.ps1` 로 확장을 넣으면 그다음 배포에서 표가 저절로 생긴다.
if ($SkipMigrations) {
    Write-Log '의미 검색 표 건너뜀 (마이그레이션과 함께)'
} else {
    Push-Location (Join-Path $AppPath 'backend')
    try {
        Invoke-Native '의미 검색 표 준비 실패' { & $backendPython scripts\ensure_semantic_schema.py }
    } catch {
        Write-Log "의미 검색 표 준비 실패 (배포는 계속합니다): $_"
    }
    Pop-Location
}

# --- 운영 점검 보고서 ---------------------------------------------------------
#
# 옛 규칙으로 남은 것(치수가 바뀐 채택 결과 · 단위 실수로 보이는 탄성률 · 옛 카드 · 경고 빈도 …)을
# **읽기만** 해 한 파일로 남긴다(2026-11-15, scripts\ops_report.py). 사람이 스크립트 일곱을 기억해
# 돌리지 않게 — 다시 처리할지는 이 보고서를 보고 사람이 정한다. 고치지 않으므로 실패해도 배포는
# 세우지 않는다.
#
# **서비스를 띄운 뒤에 돈다**(2026-11-16 운영 배포). 처음 판은 이 자리(서비스를 내린 채)에서 돌아,
# 읽기만 하는 보고서를 기다리느라 서비스가 그만큼 더 내려가 있었다. 마이그레이션 · 씨앗 · 채우기가
# 다 끝난 DB 를 읽으므로 서비스가 떠 있어도 같은 것을 본다. 그래서 여기서는 정의만 하고 맨 끝에서 부른다.
function Invoke-OpsReport {
    if ($SkipMigrations) {
        Write-Log '운영 점검 보고서 건너뜀 (마이그레이션과 함께)'
        return
    }
    $reportPath = Join-Path "$($AppPath)_data\logs" ("ops-report-" + (Get-Date -Format 'yyyyMMdd-HHmm') + '.txt')
    Write-Log '운영 점검 보고서 (읽기만)'
    Push-Location (Join-Path $AppPath 'backend')
    try {
        Invoke-Native '운영 점검 보고서 실패' { & $backendPython scripts\ops_report.py --out $reportPath }
        Write-Log "운영 점검 보고서: $reportPath"
    } catch {
        Write-Log "운영 점검 보고서 실패 (배포는 계속합니다): $_"
        Write-Host "  서버에서 직접:  & '$backendPython' scripts\ops_report.py"
    } finally {
        Pop-Location
    }
}

# **무엇이 깔렸는지 남긴다.** 태그를 지정하지 않고 배포하면 나중에 되짚을 방법이
# 없었다. 패키지가 자기 버전을 들고 오므로 여기서 읽어 적기만 하면 된다.
$installed = Get-Content (Join-Path $AppPath 'BUILD_INFO.txt') -ErrorAction SilentlyContinue |
    Where-Object { $_ -match '^version=' }
if ($installed) { Write-Log ("배포한 버전: " + ($installed -replace '^version=', '')) }
$deployedVersion = if ($installed) { (@($installed)[0] -replace '^version=', '').Trim() } else { '' }

Write-Log '배포 완료'
Write-Host ''
if ($installedServices.Count -gt 0) {
    Start-KnownServices $runningServices
    $stayed = @($installedServices | Where-Object { $runningServices -notcontains $_ })
    if ($runningServices -contains 'MatNexus') {
        # 「다시 떴습니다」 는 서버가 새 버전으로 답한 뒤에만 말한다(위 Wait-Health).
        if (Wait-Health (Read-AppPort) $deployedVersion) {
            Write-Host '서비스로 다시 떴습니다 — 창을 열 필요가 없습니다.'
        } else {
            Write-Warning "로그:  $($AppPath)_data\logs\service-server.log  ·  상태:  .\service.ps1 -AppPath '$AppPath' -Action Status"
            Write-Warning "고쳐지지 않으면 직전 버전으로:  .\rollback.ps1 -AppPath '$AppPath'"
        }
    } elseif ($runningServices.Count -gt 0) {
        Write-Host '서비스로 다시 떴습니다 — 창을 열 필요가 없습니다.'
    }
    if ($stayed.Count -gt 0) {
        Write-Host ("배포 전에 멈춰 있던 서비스는 그대로 둡니다: " + ($stayed -join ', ') + " — 띄우려면 .\service.ps1 -Action Start")
    }
    # 감시(watchdog.ps1)는 서비스가 있을 때만 뜻이 있다 — 서비스가 등록돼 있으면 배포가
    # 알아서 붙인다(없으면 등록, 있으면 이번 패키지의 스크립트로 갱신). 사람이 service.ps1
    # -Action Install 을 한 번 더 돌릴 것을 기억해야 한다면 그것은 안 붙는 것과 같다(2026-09-17).
    if ($installedServices -contains 'MatNexus') {
        $watchdog = Join-Path $PSScriptRoot 'watchdog.ps1'
        if (Test-Path $watchdog) {
            try {
                & $watchdog -AppPath $AppPath -Register   # 스크립트가 등록 한 줄을 찍고 watchdog.log 에도 남긴다
            } catch {
                Write-Warning "감시 작업을 등록하지 못했습니다: $_ — 관리자 PowerShell 에서 .\watchdog.ps1 -AppPath '$AppPath' -Register"
            }
        }
    }
    Invoke-OpsReport   # 서비스를 띄운 뒤 — 읽기만 한다
    Write-Host ''
    Write-Host "  상태:  .\service.ps1 -AppPath '$AppPath' -Action Status"
    Write-Host "  로그:  $($AppPath)_data\logs\service-server.log · service-worker.log · service-mcp.log · watchdog.log"
    if ($installedServices -notcontains 'MatNexusWorker') {
        Write-Host '  워커는 서비스가 아닙니다 — 창에서 .\run_worker.ps1 을 다시 띄우세요(옛 워커는 새 작업 종류를 모릅니다).'
    }
    Write-Host ''
    Write-Host "배포한 것이 $AppPath 에, 직전 버전이 $prevPath 에 있습니다."
    exit 0
}
Write-Host '시작 — 창 두 개:'
Write-Host "  cd '$AppPath'"
Write-Host '  .\run_server.ps1     # 창 1'
Write-Host '  .\run_worker.ps1     # 창 2'
Write-Host '  .\run_mcp.ps1        # 창 3 (AI 연결 — 안 쓰면 생략)'
Write-Host ''
# **워커도 반드시 다시 띄운다.** 워커는 코드를 다시 읽지 않는다 — 옛 워커가 남아
# 있으면 새 작업 종류를 몰라 실패로 닫는다(2026-08-28 실측: 배포 전 워커가
# `pipelines.parse_inbox` 를 세 번 실패시켰다).
Write-Host '  워커는 코드를 다시 읽지 않습니다. 옛 워커가 떠 있으면 새 작업 종류를 몰라 실패로 닫습니다 — 반드시 다시 띄우세요.'
Write-Host ''
Write-Host "재부팅해도 저절로 뜨게 하려면(한 번):  .\service.ps1 -AppPath '$AppPath' -Action Install   (관리자 PowerShell)"
Write-Host ''
Write-Host "직전 버전은 $prevPath 에 있습니다 (롤백: .\rollback.ps1 -AppPath '$AppPath')"
Write-Host ''
# 서비스가 없으면 사람이 창으로 띄운다 — 안내를 먼저 보이고, 보고서를 만드는 동안 띄워도 된다(읽기만).
Write-Host '이제 운영 점검 보고서를 만듭니다(읽기만) — 그동안 위 창들을 띄워도 됩니다.'
Invoke-OpsReport
