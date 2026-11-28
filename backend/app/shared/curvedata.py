"""저장된 곡선을 계산 커널이 쓰는 `Frame` 으로 — **저장소와 matcore 사이의 다리.**

`matcore` 는 DB 도 파일시스템도 모른다(그것이 이 설계의 전제다). 그런데 곡선은
Parquet 파일에 있고, 단위는 시험종류 정의에 있고, 시편 치수는 `Specimen` 에 있다.
그 셋을 모아 `Frame` 을 만드는 일이 어딘가에는 있어야 한다.

**왜 `shared` 인가.** 처음에는 처리 모듈 안에 두었는데, Phase 3~4 에서 통계·적합·
내보내기가 전부 같은 것을 필요로 한다. 각자 자기 버전을 갖게 두면 "처리는 이
단위로 읽는데 통계는 저 단위로 읽는" 어긋남이 생기고, 그 어긋남은 숫자로만
드러나서 아무도 못 본다. 재료 가시 범위를 `permissions` 한 곳에 둔 것과 같은
판단이다.

여기는 **읽기만 한다.** 계산도 저장도 하지 않는다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.materials.models import Material, Sample, Specimen
from app.modules.tests.models import Curve, TestChannel, TestRun
from app.modules.vocabulary.services import Field
from app.shared import filestore, specimen_size
from app.shared.errors import NotFound
from matcore import curves, processing, units

#: 정규화 곡선의 기본 키. 표가 하나뿐인 파일(대부분)에서 쓰인다.
RAW_CURVE = "raw"


def curves_of(db: Session, run_id: object) -> list[Curve]:
    """시험의 곡선 전부. **`raw` 만 보면 안 된다.**

    한 파일이 곡선을 여럿 낸다(TA DMA850 주파수-온도 스윕은 8벌). 그때 키는 표
    이름의 slug 이고 `raw` 는 아예 없다 — `raw` 만 찾던 화면들이 저장된 곡선을
    하나도 못 봤다. `raw` 를 맨 앞에 두어 표가 하나뿐인 파일에서 예전과 같은
    것이 기본이 되게 한다.

    **측정 곡선이 장비가 계산한 곡선(`derived`)보다 앞이다**(2026-10-22) — 시험 모듈의
    `curves_of` 와 같은 차례. 키 글자순만 보면 `TTS - master curve` 같은 계산 곡선이 처리의
    기본 곡선이 될 수 있었다.
    """
    rows = list(db.scalars(select(Curve).where(Curve.test_run_id == run_id)))
    return sorted(rows, key=curve_order)


def curve_order(curve: Curve) -> tuple[bool, bool, str]:
    """처리의 곡선 차례 — 측정 곡선 먼저, `raw` 먼저, 그다음 키 차례."""
    return (curve.kind != "measured", curve.key != RAW_CURVE, curve.key)


def channel_units(db: Session, test_type_id: object) -> dict[str, str]:
    """채널 키 → 저장 단위.

    계산은 **단위를 믿고** 돈다. 변형률이 % 로 들어오면 100배 어긋나는데 곡선을
    봐서는 알 수 없다. 그래서 정의에 적힌 단위를 값과 함께 실어 보낸다.
    """
    rows = db.execute(
        select(TestChannel.key, TestChannel.si_unit).where(
            TestChannel.test_type_id == test_type_id
        )
    )
    return {key: si_unit for key, si_unit in rows}


def load_frame(
    db: Session, run: TestRun, curve_key: str | None
) -> tuple[processing.Frame, Curve]:
    """곡선 하나를 `Frame` 으로 읽는다."""
    available = curves_of(db, run.id)
    if not available:
        raise NotFound(
            "MNX-PROCESSING-0001",
            "정규화된 곡선이 아직 없습니다. 파일이 읽히기를 기다리거나 다시 읽으세요.",
        )
    curve = (
        next((item for item in available if item.key == curve_key), None)
        if curve_key
        else available[0]
    )
    if curve is None:
        keys = ", ".join(item.key for item in available)
        raise NotFound(
            "MNX-PROCESSING-0002", f"'{curve_key}' 곡선이 없습니다. 있는 곡선: {keys}"
        )

    raw = curves.read_columns(filestore.read_bytes(curve.storage_path))
    units = channel_units(db, run.test_type_id)
    columns = {
        name: np.asarray(
            [np.nan if value is None else float(value) for value in values], dtype=np.float64
        )
        for name, values in raw.items()
    }
    return processing.Frame(columns, {name: units.get(name, "1") for name in columns}), curve


#: 파이프라인이 `@declared_…` 로 참조할 수 있는 선언 물성. **이름을 여기 적는다** —
#: 기준정보의 항목 이름(사람이 고치는 말)과 참조 키(레시피에 적히는 말)를 잇는 자리다.
#: (참조 키, SI 단위). 단위를 여기 적는 이유: 선언 행은 단위를 안 들고 있는데
#: (환산해 저장하므로), 화면의 자동 연결은 **단위가 같은 것만** 후보로 낸다 —
#: 단위가 비면 목록에 안 뜨고, 사람은 이 값이 있는 줄도 모른다.
#: 기준정보에 `measured_key` 가 없는 항목의 참조 키. 기준정보의 물성 항목은 한글
#: 이름이라 `@declared_…` 뒤에 붙일 영문 키가 따로 필요하다 — 잰 값이 있는 항목은
#: 그 키(`measured_key`)를 그대로 쓰고, 없는 항목은 여기서 찾고, 그래도 없으면
#: 기호(`symbol`)를 쓴다.
DECLARED_KEYS = {
    "탄성계수": ("youngs_modulus", "Pa"),
    "포아송비": ("poisson_ratio", "1"),
    "푸아송비": ("poisson_ratio", "1"),
    "밀도": ("density", "kg/m3"),
    "전단탄성계수": ("shear_modulus", "Pa"),
    "항복강도": ("yield_strength", "Pa"),
    "인장강도": ("tensile_strength", "Pa"),
    "선팽창계수(CTE)": ("thermal_expansion", "1/K"),
    "열전도율": ("thermal_conductivity", "W/(m.K)"),
    "비열": ("specific_heat", "J/(kg.K)"),
    # 옛 이름(2026-09-06 개명 전) — 마이그레이션이 저장 줄을 바꿔 주지만,
    # 씨앗을 안 심었거나 백업에서 복원한 DB 의 옛 줄도 계속 읽혀야 한다.
    "열팽창계수": ("thermal_expansion", "1/K"),
    "열전도도": ("thermal_conductivity", "W/(m.K)"),
}


@dataclass(frozen=True)
class DeclaredKey:
    """선언 물성 항목 하나를 파이프라인·비교가 어떻게 부르는가."""

    key: str
    """`@declared_<key>` 의 그 키."""
    si_unit: str
    measured_key: str | None
    """같은 물성을 처리 결과가 낸다면 그 스칼라 키. 선언↔측정을 **이것으로 잇는다**."""


def declared_keys(db: Session) -> dict[str, DeclaredKey]:
    """기준정보의 물성 항목 전부 → 참조 키(2026-09-05).

    전에는 위 표의 셋(탄성계수·포아송비·밀도)만 파이프라인에 들어갔고, 나머지는 적어
    둬도 **오류 없이 조용히 무시**됐다 — 사람은 「적어 놨는데 왜 안 쓰나」 를 알 길이
    없었다. 이제 기준정보의 항목이면 전부 들어간다.

    선언과 측정을 잇는 열쇠도 여기서 온다. 라벨 문자열로 이으면 용어를 개명하거나
    플러그인이 라벨을 바꿀 때 오류 없이 「매칭 안 됨」 으로 빠진다 — 항목의
    `measured_key` 가 정본이다.
    """
    from app.modules.materials.declared import catalog

    found: dict[str, DeclaredKey] = {}
    for item, spec in catalog(db).items():
        measured = spec.get("measured_key") or None
        builtin = DECLARED_KEYS.get(item)
        symbol = str(spec.get("symbol") or "").strip()
        key = (
            measured
            or (builtin[0] if builtin else None)
            or (symbol.lower() if symbol.isascii() and symbol.isidentifier() else None)
        )
        if key is None:
            continue
        si_unit = str(spec.get("si_unit") or (builtin[1] if builtin else "1"))
        found[item] = DeclaredKey(key=key, si_unit=si_unit, measured_key=measured)
    # 기준정보에 아직 없는 옛 이름(씨앗을 안 심은 DB)도 표의 것은 읽힌다.
    for item, (key, si_unit) in DECLARED_KEYS.items():
        found.setdefault(item, DeclaredKey(key=key, si_unit=si_unit, measured_key=None))
    return found


def declared_scalars(db: Session, run: TestRun) -> list[processing.Scalar]:
    """재료에 **사람이 적어 둔** 물성을 파이프라인에 넘긴다(ADR 0016).

    ## 왜 필요한가

    탄성 구간에 점이 몇 개 없는 곡선이 있다. 장비가 성기게 찍었거나, 그 재료가
    거의 곧바로 항복한다 — 그러면 탄성계수 단계가 **값을 거절한다**(그것이 맞다:
    두어 점을 지나는 직선은 언제나 R²≈1 이라 맞았는지 알 수 없다). 그런데 항복강도는
    탄성계수가 있어야 그을 수 있어서, 거기서 처리가 통째로 막힌다.

    실사용에서 그 막다른 길이 나왔다(2026-09-02: 「자동으로 해도 안 된다. 탄성구간에
    점이 실제로 적을 수도 있잖아?」). 답은 **아는 값을 쓰는 것**이다 — 강판의
    탄성계수는 재료에 적혀 있고, 그것이 선언 물성이 있는 이유다.

    레시피에 이렇게 적는다:

        {"plugin": "tensile.elastic_modulus",
         "options": {"method": "manual", "youngs_modulus": "@declared_youngs_modulus"}}

    **잰 값과 한 글자도 안 겹치는 이름을 준다**(`declared_` 접두어). 결과를 보는
    사람이 잰 값인지 적은 값인지 구별할 수 있어야 하고, 그 구별이 카드에 근거를
    박는 이유 전부다.

    없는 값은 넘기지 않는다 — 참조가 「그 값이 없습니다」 로 실패하는 편이,
    0 이 조용히 섞이는 것보다 낫다.
    """
    specimen = db.get(Specimen, run.specimen_id)
    if specimen is None:
        return []
    sample = db.get(Sample, specimen.sample_id)
    material = db.get(Material, sample.material_id) if sample else None
    if material is None:
        return []

    given: list[processing.Scalar] = []
    keys = declared_keys(db)
    temperature_k = run_temperature_k(run)
    for row in material.declared_properties or []:
        found = keys.get(str(row.get("item")))
        if found is None:
            continue
        key, si_unit = found.key, found.si_unit
        points = [
            point
            for point in (row.get("points") or [])
            if isinstance(point.get("value_si"), int | float)
        ]
        if not points:
            continue
        # **시험 온도에 가장 가까운 점**(2026-11-28 전반 점검). 전에는 첫 점(가장 낮은
        # 온도)이라 23 · 80 ℃ 로 적은 재료의 80 ℃ 시험에 23 ℃ 의 E 가 들어가 0.2 % 항복 ·
        # 진소성변형률 · 덱까지 경고 없이 틀렸다. 온도가 여럿이면 어느 온도 값인지 라벨에
        # 적는다.
        point = nearest_point(points, temperature_k)
        label = f"재료에 적은 {row.get('item')}"
        if len(points) > 1:
            celsius = float(point.get("temperature_k") or ROOM_K) - 273.15
            label += f" ({celsius:g} ℃ 값)"
        given.append(
            processing.Scalar(f"declared_{key}", label, float(point["value_si"]), si_unit)
        )
    return given


#: 시험 온도를 안 적은 시험은 상온으로 본다 — 선언 점의 온도를 안 적은 것도 같다.
ROOM_K = 293.15


def run_temperature_k(run: TestRun) -> float:
    """시험 조건의 온도(K). 안 적었으면 상온."""
    temperature = (run.conditions or {}).get("temperature")
    return float(temperature) if isinstance(temperature, int | float) else ROOM_K


def nearest_point(
    points: Sequence[Mapping[str, Any]], temperature_k: float
) -> Mapping[str, Any]:
    """선언 점 가운데 **시험 온도에 가장 가까운** 것 — 같으면 앞의 것(낮은 온도). 빈 목록은
    부르는 쪽이 거른다."""
    return min(
        points,
        key=lambda one: abs(float(one.get("temperature_k") or ROOM_K) - temperature_k),
    )


def measures_shear_channels(db: Session, run: TestRun) -> bool:
    """이 시험이 **전단 탄성률 채널**(G′)로 쟀는가 — 측정 곡선에 G′ 가 있고 E′ 는 없다.

    변형 모드 조건(`deformation_mode`)은 DMA 에만 있다. 레오미터 진동처럼 채널 이름부터 G 인
    시험은 조건을 안 적어도 G 다(2026-10-20).

    **판정은 곡선에 실제로 든 채널로 한다.** 점탄성 화면(`viscoelastic.services.sweeps_of`)이
    곡선마다 열을 보고 E/G 를 고르므로 같은 근거여야 한다. 처음에는 시험 종류의 채널 정의를
    봤다 — 종류가 두 계열을 다 선언하고 파일이 G′ 로 매핑되면 화면은 「G′ 로 잰 곡선」 이라
    말하고 카드는 E 로 담아, 덱이 2(1+ν) 로 한 번 더 나눴다(2026-10-20 검토). 채널 목록이 비어
    있는 옛 곡선만 종류 정의로 본다.
    """
    present: set[str] = set()
    for curve in curves_of(db, run.id):
        if curve.kind == "measured":
            present.update(curve.channels or [])
    if not present:
        present = set(
            db.scalars(
                select(TestChannel.key).where(TestChannel.test_type_id == run.test_type_id)
            )
        )
    return "shear_storage_modulus" in present and "storage_modulus" not in present


def specimen_scalars(db: Session, run: TestRun) -> list[processing.Scalar]:
    """시편 치수를 파이프라인이 `@` 로 참조할 수 있게 넘긴다.

    **규격에서 물려받은 값도 넘어간다.** 시편이 비어 있어도 그 규격이 공칭을
    갖고 있으면 그것으로 돈다(`specimen_size`) — 시편 41개 중 치수가 있는 것이
    3개뿐이라 처리가 첫 단계에서 막히던 문제가 여기서 풀린다. 잰 값이 있으면
    그것이 이긴다.

    **읽는 순서는 넷이다** — 이 시험이 잰 값 → 시편에 적힌 값 → 규격 공칭 →
    재료의 스펙 두께. 치수는 그 시험에서 잰 값이라 앞엣것이 이긴다
    (`specimen_size.sizes_of`).

    **잰 값이 아니면 이름에 그렇게 적는다.** 처리 화면은 이 이름만 보여 주므로,
    안 적으면 물려받은 값을 자기가 잰 값으로 읽는다 — 그리고 그 값으로 낸 응력을
    실측이라고 믿는다.

    **없는 값은 넘기지 않는다.** 0 이나 기본값으로 채우면 응력이 조용히 틀린다 —
    단면적이 잘못되면 자릿수가 통째로 어긋나는데 숫자는 그럴듯해 보인다. 없으면
    `@specimen_area` 참조가 "그 값이 없습니다" 로 실패하고, 그게 맞다.
    """
    specimen = db.get(Specimen, run.specimen_id)
    if specimen is None:
        return []

    # **이 시험이 잰 값이 먼저다.** 같은 시편에 시험이 여럿이면 시편 한 벌을
    # 나눠 쓰게 되는데, 치수는 그 시험에서 잰 값이다(실사용에서 나왔다).
    sizes = specimen_size.sizes_of(db, specimen, run.dimensions or {})
    #: 잰 값이 아닌 것에 붙는 꼬리표. `specimen_size` 의 출처 이름과 같아야 한다.
    origin = {"nominal": " (규격 공칭)", "material": " (재료 스펙)"}
    given: list[processing.Scalar] = [
        processing.Scalar(
            f"specimen_{item.key}",
            f"시편 {item.label}{origin.get(item.source, '')}",
            item.value,
            item.si_unit,
        )
        for item in sizes.items
    ]

    # 단면적은 **규격이 고른 식**으로 낸다 — 평판은 폭 곱하기 두께, 환봉은
    # π(직경/2)². 식을 안 골랐으면 옛 규칙(폭·두께)으로 되돌아간다.
    area = specimen_size.area_of(db, specimen, run.dimensions or {})
    if area:
        given.append(processing.Scalar("specimen_area", "시편 초기 단면적", area, "m2"))
    return given


#: 치수 출처 → 사람이 읽는 말. `specimen_size.Size.source` 와 같은 이름이다.
SIZE_SOURCES = {
    "run": "이 시험 파일",
    "measured": "시편 실측",
    "nominal": "규격 공칭",
    "material": "재료 스펙",
}


def specimen_provenance(db: Session, run: TestRun) -> str | None:
    """처리가 쓴 시편 치수와 **그 출처** 한 줄 — 없으면 `None`.

    2026-11-14(VOC 56): 파일 헤더에 실측 폭 · 두께가 있는데 옛 시험이라 시험에 안 담겨,
    처리가 규격 공칭(폭 12.5 · 두께 1.0 mm)으로 응력을 냈다. 결과에는 단면적 숫자만 남아 어느
    값으로 냈는지 나중에 답할 수 없었다. 결과는 불변이라, 그때 쓴 치수를 그 자리에 적는다.
    """
    specimen = db.get(Specimen, run.specimen_id)
    if specimen is None:
        return None
    sizes = specimen_size.sizes_of(db, specimen, run.dimensions or {})
    if not sizes.items:
        return None
    parts = []
    for item in sizes.items:
        # 규격이 없는 시편은 칸 이름이 키 그대로다(`thickness`) — 옛 셋은 우리말 이름을 안다.
        label = (
            specimen_size.LEGACY_LABELS.get(item.key, item.label)
            if (item.label == item.key)
            else item.label
        )
        where = SIZE_SOURCES.get(item.source, item.source)
        if item.si_unit == "m":
            parts.append(f"{label} {item.value * 1000:.4g} mm({where})")
        else:
            parts.append(f"{label} {item.value:.4g} {item.si_unit}({where})")
    return "쓴 시편 치수: " + " · ".join(parts)


def condition_scalars(db: Session, run: TestRun) -> list[processing.Scalar]:
    """이 시험의 **조건**을 파이프라인이 `@` 로 참조할 수 있게 넘긴다.

    ## 왜 필요했나

    실사용에서 나왔다 — *"거긴 시험 종류에서 정의하잖아? 그럼 거기서 정의된 걸
    처리에서 받아가서 정의하도록 해야 하는데, 그게 지금은 안 돼"*.

    맞는 지적이다. 시험 종류가 조건을 선언하고(속도·온도·예하중), 업로드가 그
    값을 받아 SI 로 담는데, **처리는 그것을 볼 길이 없었다.** 시편 치수만
    넘어가고 있었다.

    처리에는 조건을 써야 하는 자리가 실제로 있다 — 변형률 속도로 나누는 보정,
    온도에 따른 시프트, 예하중 빼기. 그때마다 사람이 숫자를 손으로 옮겨 적으면,
    그 숫자는 **조건이 고쳐져도 안 따라간다.**

    ## 숫자만 넘긴다

    `sensor_type` 같은 글자 조건은 계산에 못 쓴다. 넘기면 `@sensor_type` 이
    이어 붙는 자리에 뜨는데, 고르고 나면 파이프라인이 "숫자가 아닙니다" 로
    멈춘다 — 고를 수 있는데 못 쓰는 것이 가장 나쁘다.

    ## 이름에 접두어를 둔다

    `condition_` 을 붙인다. 조건 키는 시험 종류가 정하므로 채널 이름과 겹칠 수
    있고(둘 다 `temperature` 를 쓸 수 있다), 겹치면 어느 것이 이어졌는지 알 수
    없게 된다.
    """
    from app.modules.tests.models import TestConditionField

    fields = list(
        db.scalars(
            select(TestConditionField)
            .where(TestConditionField.test_type_id == run.test_type_id)
            .order_by(TestConditionField.sort_order)
        )
    )
    given: list[processing.Scalar] = []
    for field in fields:
        if field.value_type != "number":
            continue
        value = (run.conditions or {}).get(field.key)
        if not isinstance(value, int | float):
            continue
        given.append(
            processing.Scalar(
                f"condition_{field.key}",
                field.label,
                float(value),
                field.si_unit or "1",
            )
        )
    return given


def specimen_sources(db: Session, run: TestRun) -> dict[str, str]:
    """`specimen_scalars` 가 낸 값이 **어디서 왔는가.** 키는 같은 이름이다.

    `matcore.processing.Scalar` 에 넣지 않는다 — 그 층은 계산만 알아야 하고,
    출처는 화면이 사람에게 설명하려고 쓰는 값이다.

        run       이 시험이 잰 값 (그 파일의 a0·b0)
        measured  시편에 적힌 값
        nominal   규격이 정한 공칭

    **왜 보여 줘야 하나:** 치수가 세 곳에 살 수 있게 되면서 "어느 게 맞느냐" 를
    묻게 됐다. 답이 안 보이면 그 자리가 조용히 틀리는 자리가 된다.
    """
    specimen = db.get(Specimen, run.specimen_id)
    if specimen is None:
        return {}
    sizes = specimen_size.sizes_of(db, specimen, run.dimensions or {})
    return {f"specimen_{item.key}": item.source for item in sizes.items}


# --- 장비가 준 시편 치수 ------------------------------------------------------

#: 파일 메타데이터에서 시편 치수를 찾는 이름들.
#:
#: **파서마다 이름이 다르다.** Zwick 은 규격 기호를 그대로 쓰고(`a0`=두께,
#: `b0`=폭), 프로파일로 읽는 파일은 프로파일에 적힌 이름을 쓴다. 실측:
#:
#:     Zwick .tra   specimen_thickness_a0 = "0.986",  specimen_width_b0 = "12.473"
#:     TA DMA .csv  specimen_thickness    = "0.989 mm", specimen_width = "4.938 mm"
#:
#: 값의 모양도 다르다 — 한쪽은 숫자만 오고 단위가 별도 키에 있고, 다른 쪽은
#: `"0.989 mm"` 한 문자열이다. 여기서 둘 다 받는다.
#:
#: 파서 출력 키를 통일하지 않는 이유: 이미 저장된 `source_metadata` 가 있고,
#: 그것을 바꾸려면 마이그레이션이 필요하다. 읽는 쪽에서 별칭을 아는 편이 싸다.
DIMENSION_ALIASES: dict[str, tuple[str, ...]] = {
    "thickness": ("specimen_thickness", "specimen_thickness_a0", "thickness"),
    "width": ("specimen_width", "specimen_width_b0", "width"),
    "gauge_length": ("gauge_length", "specimen_gauge_length", "l0", "specimen_length"),
}


def _as_metres(raw: object, unit_hint: str | None) -> float | None:
    """`"0.989 mm"` · `"0.986"`(+단위 힌트) 을 m 로.

    **단위를 못 찾으면 포기한다.** 숫자만 있고 단위를 모를 때 mm 라고 가정하면,
    m 로 적힌 파일에서 1000배 틀린 시편이 만들어진다 — 그 뒤 응력이 통째로
    어긋나는데 숫자는 그럴듯하다.

    **길이가 아닌 단위도 포기한다.** 파일이 `"1.2 kg"` 이라고 적어 오면 `kg` 은
    아는 단위라 환산이 무사히 끝나고, 그 1.2 가 아래 범위 검사까지 통과해
    **두께 1.2 m 짜리 시편**이 된다. 프로파일은 열마다 단위를 지정할 수 있으므로
    이것은 가정이 아니라 한 글자 오타면 나는 일이다.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    parts = text.split()
    number_text, symbol = (parts[0], parts[1]) if len(parts) >= 2 else (text, unit_hint)
    if not symbol:
        return None
    try:
        value = float(number_text)
    except ValueError:
        return None
    try:
        found = units.unit_of(symbol)
    except units.UnknownUnit:
        return None
    if not units.same_dimension(found.dimension, "length"):
        return None
    metres = units.to_si(value, symbol)
    if not (0 < metres < 10):
        # 길이는 맞는데 자릿수가 틀린 경우 — 시편이 10m 일 리 없다.
        return None
    return metres


def _candidates(field: Field) -> tuple[str, ...]:
    """이 칸을 가리킬 만한 파일 항목 이름들. **앞엣것이 먼저다.**

    ## 기호로도 찾는다

    **장비 파일의 항목 이름이 곧 규격 기호다.** Zwick 은 두께를 `a0`, 폭을 `b0`,
    직경을 `d0` 로 적는다 — 규격서 도면의 글자를 그대로 쓴 것이다. 규격의 칸이
    그 글자를 갖고 있으므로(`symbol`), 이름이 안 맞아도 글자로 이을 수 있다.

    그래서 규격에 칸을 더하고 기호를 적어 두면 **파일 채우기가 저절로 따라온다.**
    전에는 두께·폭·게이지 셋만 아는 표가 코드에 박혀 있어서, 환봉 파일의 직경은
    갈 곳이 없었다.
    """
    names = [*DIMENSION_ALIASES.get(field.key, ()), field.key, f"specimen_{field.key}"]
    if field.symbol:
        mark = field.symbol.strip().lower()
        # `Specimen diameter d0` → `specimen_diameter_d0`. 글자만으로도 받는다 —
        # 항목 이름이 `d0` 하나인 파일이 있다.
        names += [
            mark,
            f"specimen_{mark}",
            f"{field.key}_{mark}",
            f"specimen_{field.key}_{mark}",
        ]
    return tuple(dict.fromkeys(names))


def instrument_dimensions(
    metadata: Mapping[str, object], fields: Sequence[Field] = ()
) -> dict[str, float]:
    """장비 파일이 준 시편 치수. 못 찾은 것은 빠진 채로 온다.

    `fields` 는 그 시편의 **규격이 선언한 칸**이다. 주면 그 칸들을 이름과 기호로
    찾고, 안 주면 옛 셋(두께·폭·게이지)만 찾는다.
    """
    known = list(fields) or [
        Field(
            key=key,
            label=key,
            dimension="length",
            si_unit="m",
            is_required=False,
            help=None,
            inherited=False,
        )
        for key in DIMENSION_ALIASES
    ]

    found: dict[str, float] = {}
    for field in known:
        if field.kind != "number":
            continue
        for alias in _candidates(field):
            if alias not in metadata:
                continue
            metres = _as_metres(
                metadata[alias], str(metadata.get(f"{alias}_unit") or "") or None
            )
            if metres is not None:
                found[field.key] = metres
                break
    return found


def unread_dimensions(
    metadata: Mapping[str, object], fields: Sequence[Field] = ()
) -> list[str]:
    """파일에 치수가 **있는데 못 읽은** 칸 — `"두께 '0.986'(단위 없음)"` 처럼.

    `instrument_dimensions` 는 단위를 모르면 포기한다(1000배 틀린 시편보다 낫다). 그런데 말없이
    포기하면 처리는 규격 공칭으로 응력을 내고, 사람은 파일 값으로 낸 줄 안다(VOC 56). 그래서
    못 읽은 것은 읽기 경고로 남긴다.
    """
    found = instrument_dimensions(metadata, fields)
    known = list(fields) or [
        Field(
            key=key,
            label=specimen_size.LEGACY_LABELS.get(key, key),
            dimension="length",
            si_unit="m",
            is_required=False,
            help=None,
            inherited=False,
        )
        for key in DIMENSION_ALIASES
    ]
    missed: list[str] = []
    for field in known:
        if field.kind != "number" or field.key in found:
            continue
        for alias in _candidates(field):
            raw = metadata.get(alias)
            if raw is None or not str(raw).strip():
                continue
            unit = str(metadata.get(f"{alias}_unit") or "").strip()
            why = f"단위 {unit}" if unit else "단위 없음"
            missed.append(f"{field.label} '{str(raw).strip()}'({why})")
            break
    return missed
