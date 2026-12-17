<#
Day 0 — 신규 서버 설치.

**이 절차는 참고한 어느 프로젝트에도 없다.** 52의 배포 문서는 "이미 돌고 있는
설치를 갱신하는 절차"이며 신규 구축을 명시적으로 제외하고, 65는 docker compose
한 줄이라 도커가 없으면 성립하지 않는다. 그래서 새로 쓴다(개발계획 §9.1).

폴더 배치 — 운영 데이터는 앱 폴더 **바깥**에 둔다.

    <AppPath>              코드. 배포마다 통째로 교체된다
    <AppPath>_prev         직전 버전 (롤백용)
    <AppPath>_venvs\       가상환경
    <AppPath>_data\        filestore · logs   ← 배포와 무관하게 살아남는다

52는 배포마다 uploads 를 복사해 옮기지만, CAE 시험 데이터는 GB 단위라 그 방식이
성립하지 않는다. 바깥에 두면 복사 자체가 없다.

각 단계는 멱등하다. 중간에 끊겨 다시 실행해도 같은 결과가 나오고, 특히 이미 있는
관리자 계정의 비밀번호를 되돌리지 않는다.

스크립트는 `C:\Server\tools\MatNexus\` 처럼 **프로젝트별 하위 폴더**에 둔다.
`C:\Server\tools` 바로 아래에 두면 같은 서버의 다른 앱과 파일명이 겹쳐 서로를
덮어쓴다(실측).

사용:
  .\install.ps1 -AppPath 'C:\Server\MatNexus' -DbPassword '...'
  .\install.ps1 -AppPath 'C:\Server\MatNexus' -ZipPath 'C:\tmp\deploy_package.zip' `
                -DbHost localhost -DbUser postgres -DbPassword '...'
#>

param(
    [Parameter(Mandatory = $true)][string]$AppPath,
    [string]$ZipPath,
    [string]$Repo = '4leaf321-nox321/MatNexus',
    [string]$Tag,
    [string]$DbHost = 'localhost',
    [int]$DbPort = 5432,
    [string]$DbName = 'matnexus',
    [string]$DbUser = 'postgres',
    [Parameter(Mandatory = $true)][string]$DbPassword,
    [int]$Port = 8010,
    [string]$PythonExe,
    [string]$AdminEmail = 'admin@matnexus.local',
    [switch]$SkipPrecheck,
    # 서비스로 등록하지 않는다 — 콘솔(run_server.ps1)로 띄울 때. 나중에 service.ps1 로 더할 수 있다.
    [switch]$NoService,
    # pgvector(의미 검색)를 PostgreSQL 에 넣지 않는다. 기본은 **DB 가 이 PC 에 있을 때만** 넣는다.
    [switch]$NoPgvector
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
Assert-NotFlag $DbPassword 'DbPassword'
Assert-NotFlag $PythonExe 'PythonExe'

if ($Repo -and $Repo -notmatch '^[^/\:]+/[^/\:]+$') {
    throw "-Repo 는 'owner/name' 형식입니다. 지금 값: '$Repo' — -AppPath 에 쓰려던 경로가 여기로 밀려 들어오지 않았는지 확인하세요."
}
function Write-Log([string]$m) { Write-Host "[$(Get-Date -Format 'HH:mm:ss')] $m" }

<#
네이티브 명령 실행 — stderr 를 오류로 착각하지 않는다.

Windows PowerShell 5.1 은 $ErrorActionPreference='Stop' 상태에서 네이티브 명령이
stderr 에 한 줄만 써도 그것을 종료성 오류로 바꾼다. alembic 은 INFO 로그를
stderr 로 내보내므로, 출력을 로그 파일로 리다이렉트하는 순간 정상 설치가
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

<#
서버가 **정말 답하는지** 본다(2026-12-18) — 서비스가 Running 이라고 앱이 뜬 것은 아니다.
deploy.ps1 에 같은 함수가 있다(스크립트마다 따로 돈다 — Invoke-Native 와 같다).

전에는 서비스를 등록한 것만으로 「설치 완료 — 이미 떠 있습니다」 를 찍었다. 앱이 기동 중에
죽어도(.env 오타 · DB 비밀번호 · 빠진 패키지) NSSM 은 되살리기를 되풀이할 뿐 서비스는
Running 으로 보이고, 그 사실은 사용자가 화면을 열 때에야 드러났다.

`/api/health` 는 DB 까지 찔러 보고 버전을 함께 준다. **버전이 깐 것과 다르면** 옛 프로세스가
포트를 쥐고 답하는 것이다. 결과만 말하고 멈추지 않는다(종료 코드도 그대로다).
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

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$dataPath = $AppPath + '_data'
$dsn = "postgresql+psycopg://${DbUser}:${DbPassword}@${DbHost}:${DbPort}/${DbName}"

# --- 1. 환경 점검 -------------------------------------------------------------
if (-not $SkipPrecheck) {
    Write-Log '환경 점검'
    & (Join-Path $scriptDir 'precheck.ps1') -AppPath $AppPath -DatabaseUrl $dsn -Port $Port
    if ($LASTEXITCODE -ne 0) { throw '환경 점검에서 문제가 발견됐습니다. 위 목록을 해결하고 다시 실행하세요.' }
}

# --- 2. 코드 배치 — deploy.ps1 을 그대로 쓴다 ----------------------------------
# 첫 설치와 갱신이 같은 경로를 타야 "설치는 되는데 갱신이 안 되는" 상태가 생기지
# 않는다. 마이그레이션은 .env 를 만든 뒤에 돌려야 하므로 여기서는 건너뛴다.
Write-Log '코드 배치'
$deployArgs = @{ AppPath = $AppPath; SkipMigrations = $true }
if ($ZipPath) { $deployArgs.ZipPath = $ZipPath }
if ($Repo) { $deployArgs.Repo = $Repo }
if ($Tag) { $deployArgs.Tag = $Tag }
if ($PythonExe) { $deployArgs.PythonExe = $PythonExe }
& (Join-Path $scriptDir 'deploy.ps1') @deployArgs
if ($LASTEXITCODE -ne 0 -and $null -ne $LASTEXITCODE) { throw "코드 배치 실패 (exit $LASTEXITCODE)" }

# --- 3. 운영 데이터 폴더 -------------------------------------------------------
foreach ($sub in @('filestore', 'logs')) {
    $dir = Join-Path $dataPath $sub
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
}
Write-Log "운영 데이터 폴더: $dataPath"

# --- 4. .env 생성 (있으면 건드리지 않는다) --------------------------------------
$envFile = Join-Path $AppPath 'backend\.env'
if (Test-Path $envFile) {
    Write-Log '.env 가 이미 있습니다 — 그대로 둡니다.'
} else {
    # JWT 비밀키는 난수로 만든다. 기본값이 운영에 새면 누구나 토큰을 위조할 수
    # 있어 앱이 기동을 거부한다(app/main.py).
    $bytes = New-Object byte[] 48
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $secret = [Convert]::ToBase64String($bytes)

    $lines = @(
        'APP_ENV=production',
        "DATABASE_URL=$dsn",
        "JWT_SECRET=$secret",
        'HOST=0.0.0.0',
        "PORT=$Port",
        "LOG_DIR=$dataPath\logs",
        "FILESTORE_DIR=$dataPath\filestore",
        '# https 로 서비스하면 true 로 올린다',
        'REFRESH_COOKIE_SECURE=false'
    )
    # BOM 없이 쓴다. PowerShell 5.1 의 `Set-Content -Encoding utf8` 은 BOM 을 붙이는데,
    # 그러면 첫 줄 키가 조용히 무시된다(app/config.py 주석 참조). 읽는 쪽도
    # utf-8-sig 로 흡수하지만, 만드는 쪽에서 깨끗하게 두는 편이 낫다.
    [System.IO.File]::WriteAllLines($envFile, $lines, (New-Object System.Text.UTF8Encoding $false))
    Write-Log ".env 생성: $envFile"
}

$backendPython = Join-Path ($AppPath + '_venvs') 'backend\Scripts\python.exe'
if (-not (Test-Path $backendPython)) { throw "가상환경을 찾을 수 없습니다: $backendPython" }

# --- 5. 데이터베이스 ----------------------------------------------------------
Write-Log "데이터베이스 확인/생성: $DbName"
$createDb = @'
import sys
import psycopg
host, port, user, password, name = sys.argv[1:6]
with psycopg.connect(host=host, port=int(port), user=user, password=password,
                     dbname="postgres", autocommit=True) as conn:
    if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
        print(f"이미 있음: {name}")
    else:
        conn.execute(f'CREATE DATABASE "{name}" ENCODING \'UTF8\'')
        print(f"생성: {name}")
'@
# **임시 파일을 쓰지 않는다.** 스크립트를 표준입력으로 넘긴다 — 쓰고 지우는
# 자리가 없으면 그 경로 때문에 막힐 일도 없다(precheck 에서 실제로 겪었다).
Invoke-Native '데이터베이스 생성 실패' {
    $createDb | & $backendPython - $DbHost $DbPort $DbUser $DbPassword $DbName
}

# --- 6. 마이그레이션 ----------------------------------------------------------
Write-Log '마이그레이션 적용'
Push-Location (Join-Path $AppPath 'backend')
try {
    Invoke-Native '마이그레이션 실패' { & $backendPython -m alembic upgrade head }
    # **의미 검색 표도 여기서.** 위 2번이 deploy.ps1 을 -SkipMigrations 로 부르는 바람에 그쪽의
    # 「의미 검색 표」 단계까지 건너뛰어, 첫 설치는 갱신 배포를 한 번 할 때까지 표가 없었다
    # (실측 2026-09-16, 새 운영 서버 — 워커가 색인을 조용히 건너뛰었다). pgvector 가 없으면
    # 스크립트가 조용히 넘어가므로 실패로 치지 않는다.
    try {
        Invoke-Native '의미 검색 표 준비 실패' { & $backendPython scripts\ensure_semantic_schema.py }
    } catch {
        Write-Warning "의미 검색 표를 준비하지 못했습니다(검색은 글자로만 돕니다): $_"
    }
} finally {
    Pop-Location
}

# --- 7. 설치 시드 (데모 데이터 아님) --------------------------------------------
Write-Log '설치 시드'
Push-Location (Join-Path $AppPath 'backend')
try {
    Invoke-Native '시드 실패' { & $backendPython scripts\seed_install.py --email $AdminEmail }
} finally {
    Pop-Location
}

# --- 7-1. 배포가 심는 씨앗 ------------------------------------------------------
# **갱신 배포와 같은 씨앗을 여기서도 심는다**(2026-11-28 전반 점검). 위 2번이 deploy.ps1 을
# -SkipMigrations 로 부르는 바람에 그쪽의 씨앗 단계가 전부 건너뛰어, 새 서버는 첫 갱신 배포 전까지
# 시편 분류의 치수 칸 · 물성 항목 ↔ 문헌 연결 · 비상용 정의판 · 공지 · 가이드 · 문헌 카탈로그가
# 없었다(의미 검색 표와 같은 갈래의 구멍). 순서는 deploy.ps1 과 같다 — 카탈로그를 적재한 뒤 기본값
# 맞추기를 한 번 더 해야 물성 항목 연결이 선다. 옛 데이터가 없으니 채우기 셋은 부르지 않는다.
# 실패해도 설치는 계속한다 — 다음 갱신 배포가 같은 것을 다시 심는다.
Push-Location (Join-Path $AppPath 'backend')
try {
    foreach ($seed in @(
        @('refresh_builtins.py', '기본값 맞추기', @()),
        @('import_guides.py', '핸드북 씨앗', @()),
        @('import_export_profiles.py', '정의판 씨앗', @()),
        @('import_notices.py', '안내 공지', @()),
        @('import_materialtwin.py', '문헌 카탈로그 씨앗(몇 분 걸립니다)', @('--apply')),
        @('refresh_builtins.py', '기본값 다시 맞추기(카탈로그 뒤)', @()),
        @('ensure_notification_rules.py', '알림 규칙 맞추기', @())
    )) {
        $seedScript = $seed[0]
        $arguments = $seed[2]
        Write-Log $seed[1]
        try {
            Invoke-Native "$($seed[1]) 실패" { & $backendPython "scripts\$seedScript" @arguments }
        } catch {
            Write-Warning "$($seed[1]) 실패 (설치는 계속합니다 — 다음 갱신 배포가 다시 심습니다): $_"
        }
    }
} finally {
    Pop-Location
}

# --- 8. 방화벽 ----------------------------------------------------------------
$ruleName = "MatNexus $Port"
$existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Log "방화벽 규칙이 이미 있습니다: $ruleName"
} else {
    # -ErrorAction Stop 이 필요하다. CIM 계열 cmdlet 은 5.1에서
    # $ErrorActionPreference='Stop' 을 따르지 않고 비종료 오류를 내는 경우가 있어,
    # 그대로 두면 실패했는데도 아래 성공 로그가 찍힌다(실측).
    try {
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow `
            -Protocol TCP -LocalPort $Port -ErrorAction Stop | Out-Null
        Write-Log "방화벽 열기: TCP $Port"
    } catch {
        Write-Warning "방화벽 규칙을 만들지 못했습니다(관리자 권한 필요)."
        Write-Warning "관리자 PowerShell 에서 다음을 실행하세요:"
        Write-Warning "  New-NetFirewallRule -DisplayName '$ruleName' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port"
    }
}

# --- 8-b. pgvector (선택) -------------------------------------------------------
# 의미 검색의 부품이다. **없어도 앱은 돈다** — 검색이 이름·별칭으로만 답할 뿐이다. DB 가 이
# PC 에 있고 패키지에 그 판의 산출물이 있으면 넣는다(관리자 권한이 필요한 자리라 실패해도
# 설치는 계속한다). 어느 PostgreSQL 인지는 install_pgvector.ps1 이 **DB 에 물어서** 정한다 —
# 둘이 깔린 서버에서 엉뚱한 쪽에 넣지 않게. 원격 DB 면 그 서버에서 따로 돌린다.
$localDb = $DbHost -in @('localhost', '127.0.0.1', '::1', $env:COMPUTERNAME)
if ($NoPgvector) {
    Write-Log 'pgvector 건너뜀 (-NoPgvector)'
} elseif (-not $localDb) {
    Write-Log "pgvector 건너뜀 — DB 가 다른 PC($DbHost)에 있습니다. 그 서버에서 install_pgvector.ps1 을 돌리세요."
} else {
    Write-Log 'pgvector 설치'
    try {
        & (Join-Path $scriptDir 'install_pgvector.ps1') -DatabaseUrl $dsn
        if ($LASTEXITCODE -ne 0 -and $null -ne $LASTEXITCODE) { throw "exit $LASTEXITCODE" }
    } catch {
        Write-Warning "pgvector 를 넣지 못했습니다(의미 검색만 꺼진 채 갑니다): $_"
        Write-Warning "나중에 관리자 PowerShell 에서:  .\install_pgvector.ps1 -DatabaseUrl '<DATABASE_URL>'"
    }
}

# --- 9. 서비스 ----------------------------------------------------------------
# 부팅하면 뜨고 죽으면 되살아난다. 이것이 없으면 재부팅 뒤 누군가 로그인해서
# run_server.ps1 을 켜야 하고, 그 사실은 화면이 안 열리는 날 아침에야 드러난다.
# 등록은 service.ps1 한 곳이 한다(기존 설치에 더할 때도 같은 스크립트).
$serviceRegistered = $false
if ($NoService) {
    Write-Log '서비스 등록 건너뜀 (-NoService)'
} else {
    Write-Log '서비스 등록 (API · 워커 · MCP)'
    try {
        & (Join-Path $scriptDir 'service.ps1') -AppPath $AppPath -Action Install
        if ($LASTEXITCODE -ne 0 -and $null -ne $LASTEXITCODE) { throw "exit $LASTEXITCODE" }
        $serviceRegistered = $true
    } catch {
        Write-Warning "서비스를 등록하지 못했습니다: $_"
        Write-Warning "관리자 PowerShell 에서 다시 시도하세요:  .\service.ps1 -AppPath '$AppPath' -Action Install"
        Write-Warning "그때까지는 콘솔로 띄웁니다:  cd '$AppPath' ; .\run_server.ps1"
    }
}

Write-Host ''
# **무엇이 깔렸는지 남긴다.** 태그를 지정하지 않고 배포하면 나중에 되짚을 방법이
# 없었다. 패키지가 자기 버전을 들고 오므로 여기서 읽어 적기만 하면 된다.
$installed = Get-Content (Join-Path $AppPath 'BUILD_INFO.txt') -ErrorAction SilentlyContinue |
    Where-Object { $_ -match '^version=' }
if ($installed) { Write-Log ("배포한 버전: " + ($installed -replace '^version=', '')) }

# --- 10. 답하는지 --------------------------------------------------------------
# 서비스로 띄웠으면 서버가 깐 버전으로 답하는지 본다(위 Wait-Health). 콘솔로 띄울 때는 아직
# 아무것도 안 떠 있으므로 안 본다.
$healthy = $false
if ($serviceRegistered) {
    $expected = if ($installed) { (@($installed)[0] -replace '^version=', '').Trim() } else { '' }
    $healthy = Wait-Health $Port $expected
}

Write-Host '설치 완료.'
Write-Host ''
if ($serviceRegistered -and $healthy) {
    Write-Host "  서비스      : MatNexus · MatNexusWorker · MatNexusMcp — 떠서 답합니다 (.\service.ps1 -AppPath '$AppPath' -Action Status)"
} elseif ($serviceRegistered) {
    Write-Warning "서비스는 등록했지만 서버가 답하지 않습니다 — 로그: $dataPath\logs\service-server.log · 상태: .\service.ps1 -AppPath '$AppPath' -Action Status"
} else {
    Write-Host "  시작        : cd '$AppPath' ; .\run_server.ps1   (워커 .\run_worker.ps1 · MCP .\run_mcp.ps1)"
}
Write-Host "  접속        : http://<서버주소>:$Port/"
Write-Host "  운영 데이터 : $dataPath  (백업 대상 — DB와 함께 받아야 복구가 성립한다)"
Write-Host ''
Write-Host '  위에 출력된 관리자 비밀번호는 다시 표시되지 않습니다. 첫 로그인 시 변경이 강제됩니다.'
Write-Host ''
