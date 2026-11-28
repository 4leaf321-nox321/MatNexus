"""기본 시험 종류 정의 — 시드이자, 수준 2 설계의 증명.

여기 있는 것은 **데이터의 초기값이지 코드가 아니다.** 새 시험 종류(압축·굽힘·
DMA)를 추가하는 일은 관리 화면에서 행을 넣는 일이고, 등록·목록·조회·곡선 표시는
배포 없이 동작한다. 전용 계산이 필요할 때만 `matcore` 에 플러그인을 붙인다.

인장 하나만 넣는 이유: **파서가 있는 것만 넣는다.** 정의만 있고 읽지 못하는
종류가 목록에 보이면 사용자가 올렸다가 실패한다. DMA 는 파서와 함께 들어온다.

채널은 실제 장비 파일(`Example.tra`, Zwick)을 열어 확인한 것에 맞췄다. 장비가
주는 것은 응력-변형률이 아니라 **변위·하중·시편폭**이다 — 공칭→진응력 변환과
r 값 계산(이방성 확장)은 MatNexus 가 한다. **n 값(가공경화지수)은 아직 안 낸다** — 전에
여기 「n·r 값 계산」 이라 적혀 있었는데 n 을 내는 처리는 없다(2026-10-07 점검). 옛 장비
데이터의 n 은 프로파일이 읽어 둔 값뿐이다(`legacy_hardening_n`).

멱등하다. 이미 있으면 건드리지 않는다.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.tests.models import TestChannel, TestConditionField, TestType
from app.shared import standard_conditions
from matcore import viscoelastic

#: 시험 종류 → 채널 · 조건 항목.
#:
#: 조건에 넣지 않은 것들이 있다. 시험자·장비·시험일은 `TestRun` 의 컬럼이고,
#: 실측 두께·폭·게이지길이는 **시편**의 속성이다(같은 시편으로 두 번 시험해도
#: 치수는 같다). 기존 앱은 이 셋을 시험 조건에 두어 시험마다 다시 적게 했다.
BUILTIN_TEST_TYPES: list[dict[str, Any]] = [
    {
        "key": "tensile",
        "label": "인장시험",
        "abbr": "TEN",
        "parser_key": "zwick_tra",
        "description": "단축 인장. 변위-하중 원본에서 공칭·진응력 곡선을 만든다.",
        "sort_order": 10,
        "channels": [
            ("displacement", "변위", "length", "m", True),
            ("force", "하중", "force", "N", True),
            ("specimen_width", "시편 폭", "length", "m", False),
        ],
        "conditions": [
            ("temperature", "시험 온도", "number", "temperature", "K", None, False),
            ("speed_elastic", "탄성역 속도", "number", "velocity", "m/s", None, False),
            ("speed_plastic", "소성역 속도", "number", "velocity", "m/s", None, False),
            ("preload", "예하중", "number", "force", "N", None, False),
            # **시편 규격은 여기 없다.** 시편으로 옮겼다(`Specimen.standard`) —
            # 규격은 자를 때 정해지고 게이지 길이·폭을 정하는 쪽이다. 여기 남은
            # 것들은 전부 **시험할 때 정해지는 것**이다.
            ("sensor_type", "센서 종류", "text", None, None, None, False),
            ("testing_group", "시험 그룹", "text", None, None, None, False),
        ],
    },
    {
        # **읽을 수 있는 것만 넣는다.** 인장은 `.tra` 파서가, DMA 는 형식
        # 프로파일이 읽는다(`legacy_profiles.py`) — 둘 다 올리면 곡선이 나온다.
        "key": "dma_sweep",
        "label": "DMA 스윕",
        "abbr": "DMA",
        # 전용 파서가 없다. 프로파일이 읽는다 — 그게 ADR 0005 의 요점이다.
        "parser_key": None,
        "description": "동적 기계 분석. 온도·주파수 스윕에서 저장·손실 탄성률을 얻는다.",
        "sort_order": 20,
        # 채널은 실파일(`Example FreqTemp2.csv`, TA DMA850)을 열어 맞췄다.
        # 온도 6단(-40~10 °C)에 주파수 8점(0.1~20 Hz)씩.
        "channels": [
            # **필수는 넷이다.** 점탄성 계산이 이것 없이는 성립하지 않는다.
            # 다만 "모든 곡선" 이 아니라 "파일 전체" 기준이다 — 장비가 표마다
            # 다른 열을 준다. 실제로 첫 스윕 표에만 `Frequency` 가 있고
            # 나머지 여섯에는 없다.
            ("storage_modulus", "저장 탄성률", "stress", "Pa", True),
            ("loss_modulus", "손실 탄성률", "stress", "Pa", True),
            ("temperature", "온도", "temperature", "K", True),
            ("angular_frequency", "각주파수", "angular_frequency", "rad/s", True),
            ("frequency", "주파수", "frequency", "Hz", False),
            ("tan_delta", "손실계수", "dimensionless", "1", False),
            ("oscillation_strain", "진동 변형률", "strain", "1", False),
            ("oscillation_stress", "진동 응력", "stress", "Pa", False),
            ("step_time", "구간 시간", "time", "s", False),
            # 마스터커브 표가 함께 주는 것들. 장비가 계산한 값이라 버리지 않는다.
            ("phase_angle", "위상각", "angle", "rad", False),
            ("complex_modulus", "복소 탄성률", "stress", "Pa", False),
        ],
        "conditions": [
            # **기준 온도가 조건이다.** 마스터커브는 어느 온도로 겹쳤느냐에
            # 따라 다른 곡선이고, 그것을 안 적으면 나중에 알 방법이 없다.
            # 실파일에는 20 °C 와 30 °C 두 벌이 함께 들어 있었다.
            ("reference_temperature", "기준 온도", "number", "temperature", "K", None, False),
            ("preload", "예하중", "number", "force", "N", None, False),
            ("clamp", "지그", "text", None, None, None, False),
            # **모드가 E 인지 G 인지를 정한다.** 열 이름은 둘 다 「저장 탄성률」 이라
            # 곡선만으로는 못 가른다. 전단으로 잰 G′ 를 E′ 로 읽으면 덱이 2(1+ν) 로
            # 한 번 더 나눠 고무가 약 3 배 무르게 나갔다(2026-09-30 가이드 대조에서 드러남).
            (
                "deformation_mode",
                "변형 모드",
                "choice",
                None,
                None,
                list(viscoelastic.DMA_MODES),
                False,
            ),
        ],
    },
    {
        # **레오미터 유동 곡선** — 전단율에 따른 점도. TA HR 시리즈의 TRIOS 내보내기
        # (`Flow sweep` 단)를 프로파일이 읽는다(`ta_hr_flow`). 채널은 공개 실파일
        # (read-rheol 의 HR30 내보내기)의 열을 그대로 따랐다:
        #     Stress,Shear rate,Viscosity,Step time,Temperature,Normal stress
        #     Pa,1/s,Pa.s,min,°C,Pa
        # 유변 식(Cross·Carreau)이 전단율·점도를 x·y 로 맞춘다.
        "key": "rheometer_flow",
        "label": "레오미터 유동",
        "abbr": "RHE",
        "parser_key": None,
        "description": "회전 레오미터 유동 스윕. 전단율별 점도·전단응력 곡선을 얻는다.",
        "sort_order": 30,
        "channels": [
            ("shear_rate", "전단율", "strain_rate", "1/s", True),
            ("viscosity", "점도", "viscosity", "Pa.s", True),
            ("shear_stress", "전단응력", "stress", "Pa", False),
            ("temperature", "온도", "temperature", "K", False),
            ("step_time", "구간 시간", "time", "s", False),
            ("normal_stress", "수직응력", "stress", "Pa", False),
        ],
        "conditions": [
            ("temperature", "시험 온도", "number", "temperature", "K", None, False),
            ("geometry", "지오메트리", "text", None, None, None, False),
            ("testing_group", "시험 그룹", "text", None, None, None, False),
        ],
    },
    {
        # **피로(S-N)** — 시편마다 점 하나다. 곡선 파일이 없고 「표로 시험 입력」 으로
        # 들어온다: 조건(응력 진폭·응력비·주파수)과 요약값(파단 수명 `cycles_to_failure`,
        # 런아웃 `runout`). 채널이 없는 첫 시험 종류다 — 채널이 없다는 것이 이 종류의
        # 데이터 모양이다. S-N 묶음(`fatigue.sn_curve`, 확장)이 시편들을 Basquin 으로 잇는다.
        "key": "fatigue",
        "label": "피로",
        "abbr": "FAT",
        "parser_key": None,
        "description": (
            "정하중 진폭 피로. 시편마다 (응력 진폭, 파단 수명) 점 하나 — 표로 넣는다."
        ),
        "sort_order": 40,
        "channels": [],
        "conditions": [
            ("stress_amplitude", "응력 진폭", "number", "stress", "Pa", None, True),
            ("stress_ratio", "응력비 R", "number", "dimensionless", "1", None, False),
            ("frequency", "주파수", "number", "frequency", "Hz", None, False),
            ("temperature", "시험 온도", "number", "temperature", "K", None, False),
            ("loading", "하중 방식", "text", None, None, None, False),
            ("testing_group", "시험 그룹", "text", None, None, None, False),
        ],
    },
    {
        # **크리프**(2026-10-12) — 정하중을 걸고 시간에 따른 변형률을 잰다. 시험 한 건이 (응력,
        # 온도) 점 하나의 최소 크리프 속도를 주고(처리 `creep.rate`), 여러 건을 묶어 Norton ·
        # Garofalo 를 맞춘다(묶음 `creep.law`, 확장 `creep`). 장비마다 파일 모양이 달라 전용
        # 파서는 없다 — 형식 프로파일이 읽는다. 보고서의 최소 크리프 속도만 있으면 표로 넣는다
        # (요약값 `min_creep_rate`).
        "key": "creep",
        "label": "크리프",
        "abbr": "CRP",
        "parser_key": None,
        "description": (
            "정하중 크리프. 시간-변형률 곡선에서 최소(정상상태) 크리프 속도를 얻는다 — "
            "응력 · 온도마다 한 건."
        ),
        "sort_order": 50,
        "channels": [
            ("time", "시간", "time", "s", True),
            ("strain", "변형률", "strain", "1", True),
            ("temperature", "온도", "temperature", "K", False),
        ],
        "conditions": [
            # 묶음이 이 둘로 점을 놓는다 — 없으면 그 시험은 Norton 점이 못 된다.
            ("applied_stress", "가한 응력", "number", "stress", "Pa", None, True),
            ("temperature", "시험 온도", "number", "temperature", "K", None, True),
            ("testing_group", "시험 그룹", "text", None, None, None, False),
        ],
    },
    {
        # **응력완화**(2026-10-12) — 변형률을 잡아 두고 시간에 따른 응력을 잰다. 완화 탄성률
        # E(t) = σ(t)/ε₀ 가 시간 영역의 점탄성이라, 묶어서 Prony 를 맞추면 DMA 와 같은 점탄성
        # 카드가 선다(확장 `relaxation`).
        "key": "stress_relaxation",
        "label": "응력완화",
        "abbr": "SRX",
        "parser_key": None,
        "description": (
            "응력완화. 변형률을 유지한 채 시간에 따른 응력에서 완화 탄성률 E(t) 를 얻는다."
        ),
        "sort_order": 60,
        "channels": [
            ("time", "시간", "time", "s", True),
            ("stress", "응력", "stress", "Pa", True),
            ("strain", "변형률", "strain", "1", False),
            ("temperature", "온도", "temperature", "K", False),
        ],
        "conditions": [
            # E(t) = σ/ε₀ 의 ε₀ — 변형률 채널이 있으면 그 평균을 쓰고 이것과 견준다.
            ("held_strain", "유지 변형률", "number", "strain", "1", None, False),
            ("temperature", "시험 온도", "number", "temperature", "K", None, False),
            ("testing_group", "시험 그룹", "text", None, None, None, False),
        ],
    },
    {
        # **굽힘**(2026-10-16) — 3점 · 4점. 칩 · 모듈처럼 인장 시편을 못 만드는 것의 등가 E 를
        # 이 길로 낸다(확장 `flexural`). 처짐은 처짐계(`deflection`)가 있으면 그것, 없으면
        # 크로스헤드(`displacement`) — 둘 중 하나면 된다. 스팬 · 폭 · 두께는 **시편
        # 기록**(규격)이 정한다(분류 「굽힘」). Zwick `.tra` 는 파서가, Instron Bluehill
        # CSV 는 형식 프로파일이 읽는다.
        "key": "flexural",
        "label": "굽힘시험",
        "abbr": "FLX",
        "parser_key": "zwick_tra",
        "description": (
            "3점 · 4점 굽힘. 하중-처짐에서 굽힘 응력 · 변형률 · 탄성률(등가 E) · 강도를 낸다."
        ),
        "sort_order": 70,
        "channels": [
            ("force", "하중", "force", "N", True),
            ("displacement", "크로스헤드 변위", "length", "m", False),
            ("deflection", "처짐(처짐계)", "length", "m", False),
            ("time", "시간", "time", "s", False),
        ],
        "conditions": [
            ("temperature", "시험 온도", "number", "temperature", "K", None, False),
            ("test_speed", "시험 속도", "number", "velocity", "m/s", None, False),
            ("testing_group", "시험 그룹", "text", None, None, None, False),
        ],
    },
    {
        # **압축**(2026-10-16) — 고무 · 폼 · 플라스틱. 변형은 압축계 변형률(`strain`)이 있으면
        # 그것, 없으면 크로스헤드 변위 ÷ 초기 높이. 높이 · 면적은 시편 기록(분류 「압축」)이
        # 정한다. 반복 하중(Mullins · ISO 3386 의 4번째 사이클)은 처리에서 고른다(확장
        # `compression`).
        "key": "compression",
        "label": "압축시험",
        "abbr": "CMP",
        "parser_key": "zwick_tra",
        "description": (
            "압축. 하중-변위에서 압축 응력 · 변형률 · 탄성률과 규격 보고값(몇 % 압축 응력 · "
            "압축 강도 · 폼 지표)을 낸다."
        ),
        "sort_order": 80,
        "channels": [
            ("force", "하중", "force", "N", True),
            ("displacement", "크로스헤드 변위", "length", "m", False),
            ("strain", "변형률(압축계)", "strain", "1", False),
            ("time", "시간", "time", "s", False),
        ],
        "conditions": [
            ("temperature", "시험 온도", "number", "temperature", "K", None, False),
            ("test_speed", "시험 속도", "number", "velocity", "m/s", None, False),
            ("testing_group", "시험 그룹", "text", None, None, None, False),
        ],
    },
    {
        # **박리 · 이탈력**(2026-10-20) — 테이프 박리, 배터리 PTT(당김), SIM 트레이 삽입 ·
        # 인출. 하중-변위에서 최대 하중 · 안정 구간 평균 박리력 · 박리 강도(N/m) · 파단
        # 에너지를 낸다(확장 `adhesion`). 폭은 시편 기록, 박리 각도는 조건이다. 사용자 보고:
        # 이 시험들의 처리 단계가 없었다.
        "key": "adhesion",
        "label": "박리 · 이탈력",
        "abbr": "ADH",
        "parser_key": "zwick_tra",
        "description": (
            "박리 · 삽입/인출 · 이탈. 하중-변위에서 최대 하중 · 안정 구간 평균 박리력 · "
            "박리 강도(N/m) · 파단 에너지를 낸다."
        ),
        "sort_order": 90,
        "channels": [
            ("force", "하중", "force", "N", True),
            ("displacement", "변위", "length", "m", True),
            ("time", "시간", "time", "s", False),
        ],
        "conditions": [
            ("temperature", "시험 온도", "number", "temperature", "K", None, False),
            ("test_speed", "시험 속도", "number", "velocity", "m/s", None, False),
            ("peel_angle", "박리 각도", "number", "angle", "rad", None, False),
            ("testing_group", "시험 그룹", "text", None, None, None, False),
        ],
    },
]


def refresh_builtin_test_types(db: Session) -> list[str]:
    """이미 있는 기본 시험 종류에 **빠진 채널·조건**을 더한다. 있는 것은 안 건드린다 — 보기를
    잃은 「선택」 조건에 보기를 되살리는 것만 예외다.

    `ensure` 는 종류가 있으면 통째로 건너뛴다 — 라벨·정렬은 관리자 것이라 옳다.
    그런데 코드가 채널을 더하면(예: DMA 의 위상각·복소 탄성률) 기존 DB 는 그것을
    못 받고, 그 채널을 읽는 처리가 조용히 「채널 없음」 으로 빠진다. 형식 프로파일과
    같은 부류다(2026-09-12). 바뀐 종류의 key 를 돌려준다.
    """
    # `ensure` 가 방금 더한 것이 아직 안 내려갔을 수 있다 — 자동 flush 가 꺼진 세션에서
    # 같은 채널을 두 번 넣는다(시험에서 실측).
    db.flush()
    changed: list[str] = []
    for spec in BUILTIN_TEST_TYPES:
        test_type = db.scalar(select(TestType).where(TestType.key == spec["key"]))
        if test_type is None:
            continue
        touched = False
        have = set(
            db.scalars(select(TestChannel.key).where(TestChannel.test_type_id == test_type.id))
        )
        for order, (key, label, dimension, si_unit, required) in enumerate(spec["channels"]):
            if key in have:
                continue
            db.add(
                TestChannel(
                    test_type_id=test_type.id,
                    key=key,
                    label=label,
                    dimension=dimension,
                    si_unit=si_unit,
                    is_required=required,
                    sort_order=order * 10,
                )
            )
            touched = True
        have_conditions = set(
            db.scalars(
                select(TestConditionField.key).where(
                    TestConditionField.test_type_id == test_type.id
                )
            )
        )
        for order, condition in enumerate(spec["conditions"]):
            key, label, value_type, dimension, si_unit, choices, required = condition
            if key in have_conditions:
                # **잃은 보기는 되살린다**(2026-11-28). 편집 창이 보기를 늘 `null` 로 보내,
                # 관리자가 라벨만 고쳐 저장해도 DMA 「변형 모드」 의 보기가 지워졌다 — 보기가
                # 빈 「선택」 조건은 어떤 값도 받지 않아 업로드가 막힌다. 관리자가 고친 보기는
                # 안 건드린다.
                field = db.scalar(
                    select(TestConditionField).where(
                        TestConditionField.test_type_id == test_type.id,
                        TestConditionField.key == key,
                    )
                )
                if (
                    field is not None
                    and choices
                    and field.value_type == "choice"
                    and not field.choices
                ):
                    field.choices = list(choices)
                    touched = True
                continue
            db.add(
                TestConditionField(
                    test_type_id=test_type.id,
                    key=key,
                    label=label,
                    value_type=value_type,
                    dimension=dimension,
                    si_unit=si_unit,
                    choices=choices,
                    is_required=required,
                    sort_order=order * 10,
                    # 표준 조건에 잇는다 — `temperature` 는 온도. 정의 편집과 같은 판정.
                    canonical_key=standard_conditions.resolve(key, si_unit=si_unit)
                    if value_type == "number"
                    else None,
                )
            )
            touched = True
        if touched:
            changed.append(spec["key"])
    if changed:
        db.flush()
    return changed


def ensure_builtin_test_types(db: Session) -> list[str]:
    """기본 시험 종류를 보장한다. 새로 만든 것의 key 를 돌려준다.

    이미 있는 종류는 손대지 않는다 — 운영 중에 관리자가 라벨이나 정렬을
    고쳤을 수 있고, 시드가 그것을 되돌리면 안 된다.
    """
    created: list[str] = []

    for spec in BUILTIN_TEST_TYPES:
        existing = db.scalar(select(TestType).where(TestType.key == spec["key"]))
        if existing is not None:
            continue

        test_type = TestType(
            key=spec["key"],
            label=spec["label"],
            abbr=spec["abbr"],
            parser_key=spec["parser_key"],
            description=spec["description"],
            sort_order=spec["sort_order"],
        )
        db.add(test_type)
        db.flush()  # id 가 있어야 자식을 매단다

        for order, (key, label, dimension, si_unit, required) in enumerate(spec["channels"]):
            db.add(
                TestChannel(
                    test_type_id=test_type.id,
                    key=key,
                    label=label,
                    dimension=dimension,
                    si_unit=si_unit,
                    is_required=required,
                    sort_order=order * 10,
                )
            )

        for order, condition in enumerate(spec["conditions"]):
            key, label, value_type, dimension, si_unit, choices, required = condition
            db.add(
                TestConditionField(
                    test_type_id=test_type.id,
                    key=key,
                    label=label,
                    value_type=value_type,
                    dimension=dimension,
                    si_unit=si_unit,
                    choices=choices,
                    is_required=required,
                    sort_order=order * 10,
                    # 표준 조건에 잇는다 — `temperature` 는 온도. 정의 편집과 같은 판정.
                    canonical_key=standard_conditions.resolve(key, si_unit=si_unit)
                    if value_type == "number"
                    else None,
                )
            )

        created.append(spec["key"])

    return created
