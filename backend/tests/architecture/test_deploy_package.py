"""배포 패키지 — **문서가 쓰라는 스크립트가 실제로 들어 있는가.**

`deploy_package.zip` 은 폐쇄망 서버가 받는 **유일한 반입물**이다. 배포 스크립트가
거기 없으면 서버에서는 손에 넣을 방법이 없다.

실제로 빠진 적이 있다. `backup.ps1` 이 패키징 목록에 없어서, 배포 문서는 백업을
먼저 받으라고 적었는데 **복사할 파일이 서버에 없었다.** 백업은 업데이트 배포의
전제라 그 순서가 통째로 막힌다.

빠졌다는 것은 zip 을 풀어 보기 전에는 안 보인다 — 빌드는 성공하고, 릴리스도
발행되고, 서버에서 파일을 찾을 때 처음 드러난다.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACKAGER = ROOT / "scripts" / "ci" / "package_deploy.ps1"
DEPLOY_SCRIPTS = ROOT / "scripts" / "deploy"


def test_배포_스크립트가_전부_패키지에_들어간다() -> None:
    """`scripts/deploy/` 의 `.ps1` 은 하나도 빠짐없이 zip 에 담겨야 한다.

    새 스크립트를 만들고 패키징에 추가하는 것을 잊는 것이 실제 실패 경로다.
    """
    # **주석이 아니라 실제 복사 줄을 본다.** 처음에는 파일 전체에서 이름을
    # 찾았는데, 머리말 주석이 스크립트를 나열하고 있어서 `Copy-Item` 을 지워도
    # 통과했다 — 시험이 있으나 마나였다.
    copied = chr(10).join(
        line
        for line in PACKAGER.read_text(encoding="utf-8-sig").splitlines()
        if line.strip().startswith("Copy-Item")
    )
    missing = [
        script.name
        for script in sorted(DEPLOY_SCRIPTS.glob("*.ps1"))
        if script.name not in copied
    ]
    assert not missing, (
        f"{', '.join(missing)} 이(가) package_deploy.ps1 에 없습니다. "
        f"zip 에 안 들어가면 폐쇄망 서버는 그 스크립트를 손에 넣을 방법이 없습니다 — "
        f"실제로 backup.ps1 이 빠져 백업 절차가 막힌 적이 있습니다."
    )


def test_배포_문서가_패키지에_들어간다() -> None:
    """폐쇄망 서버는 zip 하나만 받는다.

    문서가 저장소에만 있으면 **정작 설치하는 자리에서 볼 수 없다.** 절차를
    외우고 가거나 따로 챙겨야 하는데, 따로 챙기는 것은 잊는다.
    """
    packager = PACKAGER.read_text(encoding="utf-8-sig")
    guide = ROOT / "배포.md"
    assert guide.exists(), "배포.md 가 저장소에 없습니다."
    assert guide.name in packager, (
        "배포.md 가 package_deploy.ps1 에 없습니다. zip 에 안 들어가면 서버에서 "
        "절차를 볼 방법이 없습니다."
    )


def test_확장_폴더가_패키지에_남는다() -> None:
    """물성 확장은 **폴더로 배포된다**(ADR 0013).

    `pip install` 이 아니라 폴더로 둔 이유가 폐쇄망이다 — 반입물이 zip 하나이고
    `Copy-Item -Recurse .\backend` 가 통째로 담으므로 저절로 따라간다.

    그런데 그 아래 **걷어내는 목록**이 있다(`.venv`·`__pycache__`·`logs`…).
    거기에 `extensions` 가 들어가면 확장이 조용히 사라지고, **서버에서 그 물성만
    목록에 안 뜬다.** 빌드는 성공하고 릴리스도 발행되므로 알아챌 길이 없다.
    """
    packager = PACKAGER.read_text(encoding="utf-8-sig")
    stripped = [
        line
        for line in packager.splitlines()
        if "foreach ($junk" in line and "extensions" in line
    ]
    assert not stripped, (
        "package_deploy.ps1 이 extensions 를 걷어냅니다. 그러면 확장 물성이 "
        "서버에서 조용히 사라집니다 — 빌드는 성공하고 릴리스도 발행됩니다."
    )
    assert (ROOT / "backend" / "extensions").is_dir(), (
        "backend/extensions 폴더가 없습니다. 비어 있어도 README 로 남겨 둡니다 — "
        "폴더가 없으면 어디에 확장을 넣어야 하는지 알 길이 없습니다."
    )


def test_서비스_래퍼가_패키지에_들어간다() -> None:
    """서비스 등록(`service.ps1`)은 `bin/nssm.exe` 가 있어야 한다.

    폐쇄망 서버는 zip 하나만 받는다 — 바이너리가 저장소에만 있으면 `-Action Install`
    이 「nssm.exe 가 패키지에 없습니다」 로 멈춘다. README 는 출처·버전·해시를 든다.
    """
    binary = DEPLOY_SCRIPTS / "bin" / "nssm.exe"
    assert binary.exists() and binary.stat().st_size > 100_000, "bin/nssm.exe 가 없습니다."
    assert (DEPLOY_SCRIPTS / "bin" / "README.md").exists(), (
        "bin/README.md(출처·해시)가 없습니다."
    )
    copied = chr(10).join(
        line
        for line in PACKAGER.read_text(encoding="utf-8-sig").splitlines()
        if line.strip().startswith("Copy-Item")
    )
    assert "bin\\nssm.exe" in copied, "package_deploy.ps1 이 bin\\nssm.exe 를 안 담습니다."


def test_pgvector_산출물이_패키지에_들어간다() -> None:
    """서버 이전 때 사람이 따로 나르던 유일한 것이었다(2026-09-15). zip 에 없으면
    `install_pgvector.ps1` 이 -FromDir 없이는 멈춘다."""
    bundle = DEPLOY_SCRIPTS / "pgvector" / "pg17"
    assert (bundle / "vector.dll").exists(), (
        "scripts/deploy/pgvector/pg17/vector.dll 이 없습니다."
    )
    assert (bundle / "vector.control").exists()
    assert list(bundle.glob("vector--*.sql")), "vector--*.sql 이 없습니다."
    assert (bundle / "build-info.json").exists(), "build-info.json(판 확인용)이 없습니다."
    copied = chr(10).join(
        line
        for line in PACKAGER.read_text(encoding="utf-8-sig").splitlines()
        if line.strip().startswith("Copy-Item")
    )
    assert "scripts\\deploy\\pgvector" in copied, (
        "package_deploy.ps1 이 pgvector 폴더를 안 담습니다."
    )


def test_배포가_부르는_백엔드_스크립트가_전부_있다() -> None:
    """`deploy.ps1` 이 `scripts\\<이름>.py` 로 부르는 것은 저장소에 있어야 한다(2026-11-15).

    배포는 이 단계들의 실패를 「배포는 계속합니다」 로 넘기므로, 이름을 틀리게 적거나
    스크립트를 지우면 **아무도 모른 채** 채우기 · 보고서가 안 돈다.
    """
    import re

    text = (DEPLOY_SCRIPTS / "deploy.ps1").read_text(encoding="utf-8-sig")
    called = set(re.findall(r"scripts\\([A-Za-z_]+\.py)", text))
    called |= set(re.findall(r"'([a-z_]+\.py)'", text))
    assert {"ops_report.py", "backfill_run_dimensions.py"} <= called, called
    missing = sorted(
        name for name in called if not (ROOT / "backend" / "scripts" / name).exists()
    )
    assert not missing, missing


def test_서버_이전_절차가_배포의_씨앗과_채움을_다_돌린다() -> None:
    """`docs/서버 이전.md` 는 배포를 안 거치고 손으로 마이그레이션 · 씨앗을 돌린다(2026-12-18).

    그 목록이 넷(alembic · 가이드 · 카탈로그 · 의미 검색 표)에 멈춰 있는 동안 배포는 채움
    (`backfill_*`) · 알림 규칙 · 정의판 · 공지를 더했고, 새 서버는 다음 갱신 배포 때까지 그것이
    비었다. 배포가 부르는 스크립트는 이전 절차에도 있어야 한다.
    """
    import re

    text = (DEPLOY_SCRIPTS / "deploy.ps1").read_text(encoding="utf-8-sig")
    called = set(re.findall(r"scripts\\([a-z][A-Za-z_]+\.py)", text))
    called |= set(re.findall(r"'([a-z][a-z_]+\.py)'", text))
    assert {"refresh_builtins.py", "backfill_run_dimensions.py"} <= called, called
    guide = (ROOT / "docs" / "서버 이전.md").read_text(encoding="utf-8")
    missing = sorted(name for name in called if f"scripts\\{name}" not in guide)
    assert not missing, (
        f"서버 이전.md 가 배포의 {', '.join(missing)} 를 안 돌립니다 — "
        "6번(마이그레이션과 씨앗)에 deploy.ps1 과 같은 차례로 더하세요."
    )


def test_읽기만_하는_보고서는_서비스를_띄운_뒤에_돈다() -> None:
    """서비스를 내린 채 보고서를 기다리지 않는다(2026-11-16 운영 배포).

    처음 판은 마이그레이션 · 씨앗 · 채우기 다음 자리(서비스가 멈춘 채)에서 보고서를 돌렸다.
    보고서는 읽기만 하니 서비스가 떠 있어도 같은 것을 본다.
    """
    lines = (DEPLOY_SCRIPTS / "deploy.ps1").read_text(encoding="utf-8-sig").splitlines()
    calls = [
        index
        for index, line in enumerate(lines)
        if line.strip().startswith("Invoke-OpsReport")
    ]
    assert calls, "deploy.ps1 이 운영 점검 보고서를 부르지 않습니다."
    started = max(
        index
        for index, line in enumerate(lines)
        if line.strip().startswith("Start-KnownServices $runningServices")
    )
    # 서비스로 띄우는 길: 띄운 뒤. 창으로 띄우는 길: 안내 뒤 맨 끝.
    assert calls[0] > started, (calls, started)
    defined = next(
        index
        for index, line in enumerate(lines)
        if line.startswith("function Invoke-OpsReport")
    )
    body_end = next(index for index in range(defined, len(lines)) if lines[index] == "}")
    reports = [
        index
        for index, line in enumerate(lines)
        if "& $backendPython scripts\\ops_report.py" in line
    ]
    assert reports, "deploy.ps1 에서 ops_report.py 를 부르는 줄을 못 찾았습니다."
    assert all(defined < index < body_end for index in reports), (
        "ops_report.py 를 Invoke-OpsReport 밖에서 부릅니다 — 서비스를 띄우기 전에 돌 수 "
        "있습니다."
    )


def test_배포는_파이썬_출력을_파이프로_자르지_않는다() -> None:
    """`| Select-Object -Last 3` 이 요약 줄을 자르고, 파이프가 「—」 를 「?」 로
    깨뜨렸다(2026-11-16).

    파이썬은 콘솔에 바로 쓸 때만 유니코드로 쓴다 — 파이프로 받으면 CP949 로 떨어진다
    (`scripts/_console.py`). 요약은 스크립트의 `--brief` 가 낸다.
    """
    text = (DEPLOY_SCRIPTS / "deploy.ps1").read_text(encoding="utf-8-sig")
    cut = [
        line.strip()
        for line in text.splitlines()
        if "$backendPython" in line and "| Select-Object" in line
    ]
    assert not cut, cut
    for name in (
        "backfill_column_evidence.py",
        "backfill_run_dimensions.py",
        "backfill_curve_fingerprints.py",
    ):
        assert f"'{name}'" in text, name
    assert '"scripts\\$($fill[0])" --apply --brief' in text


def test_새_설치도_배포의_씨앗을_심는다() -> None:
    """2026-11-28 전반 점검: `install.ps1` 은 deploy.ps1 을 `-SkipMigrations` 로 불러 씨앗
    단계가 전부 건너뛰고, 그 뒤에는 `seed_install.py` 만 돌렸다 — 새 서버는 첫 갱신 배포 전까지
    시편 분류의 치수 칸 · 물성 항목 연결 · 정의판 · 공지 · 가이드 · 문헌 카탈로그가 없었다.
    배포가 심는 씨앗을 설치도 같은 차례로 심는지(카탈로그 뒤에 기본값 맞추기를 한 번 더),
    부르는 스크립트가 있는지 본다."""
    import re

    text = (DEPLOY_SCRIPTS / "install.ps1").read_text(encoding="utf-8-sig")
    after = text[text.index("seed_install.py") :]
    seeds = re.findall(r"@\('([a-z_]+\.py)'", after)
    assert seeds == [
        "refresh_builtins.py",
        "import_guides.py",
        "import_export_profiles.py",
        "import_notices.py",
        "import_materialtwin.py",
        "refresh_builtins.py",
        "ensure_notification_rules.py",
    ], seeds
    deploy = (DEPLOY_SCRIPTS / "deploy.ps1").read_text(encoding="utf-8-sig")
    for name in set(seeds):
        assert f"scripts\\{name}" in deploy, name  # 배포와 같은 씨앗이다
        assert (ROOT / "backend" / "scripts" / name).exists(), name
