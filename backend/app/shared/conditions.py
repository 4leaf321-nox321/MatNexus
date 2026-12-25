"""시험 조건 값 — 정의에 맞춰 검증하고 SI 로 바꾼다.

**여기 있는 이유:** 시험 등록(`tests`)이 쓰던 것인데 측정 의뢰(`commissions`)의
항목도 같은 조건 칸을 같은 규칙으로 받는다. 모듈끼리 직접 부르지 않으므로
(AGENTS.md) 공유해야 하는 판정은 shared 에 둔다 — 두 벌이 되면 「등록은 되는데
의뢰는 막힌다」 가 생긴다. 오류 코드는 옛 자리(`MNX-TESTS-*`)를 그대로 둔다 —
화면과 문서가 그 코드를 알고 있다.
"""

from __future__ import annotations

import math
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.tests.models import TestConditionField, TestType
from app.shared.errors import AppError
from matcore import units


def condition_fields(db: Session, test_type_id: uuid.UUID) -> list[TestConditionField]:
    return list(
        db.scalars(
            select(TestConditionField)
            .where(TestConditionField.test_type_id == test_type_id)
            .order_by(TestConditionField.sort_order)
        )
    )


def normalize_conditions(
    db: Session,
    test_type: TestType,
    raw: dict[str, Any],
    given_units: dict[str, str] | None = None,
    *,
    require: bool = True,
) -> tuple[dict[str, Any], dict[str, str]]:
    """조건 입력을 정의에 맞춰 검증하고 SI 로 바꾼다.

    정의에 없는 키는 **거절한다.** 조용히 버리면 오타로 넣은 조건이 사라진 줄
    모르고 저장되고, 받아 두면 정체 모를 키가 쌓인다. 둘 다 나쁘므로 알려 준다.

    `given_units` 는 **화면이 어떤 단위로 받았는지**다. 이것을 안 받던 때 실제
    사고가 났다: 정의의 `si_unit` 이 `m/s` 인데 화면은 사람이 쓰는 `mm/min` 으로
    라벨을 붙여 놓고 값은 그대로 보냈다. 서버가 `to_si(10, "m/s")` 를 해서 10 을
    10 m/s 로 저장했는데 사용자가 뜻한 것은 10 mm/min 이었다 — **6만 배**다.
    숫자가 그럴듯해 보여서 화면 어디에도 티가 나지 않는다.

    그래서 단위를 값과 함께 받고, **차원이 맞는지 확인한다.** 길이 자리에 시간
    단위가 오면 거절한다 — 계수만 맞춰 통과시키면 같은 종류의 사고가 다시 난다.

    돌려주는 둘째 값은 입력 단위다 — SI 로 바꿔 저장하되 무엇으로 입력했는지
    남긴다(ADR 0004).

    `require=False` 는 **일부만 채우는 자리**(커넥터의 온도 · 습도 힌트)다 — 빈 필수 칸을
    막지 않는다. 값이 있는 칸의 검사(단위 · 차원 · 선택지)는 그대로다.
    """
    supplied = given_units or {}
    fields = {field.key: field for field in condition_fields(db, test_type.id)}
    unknown = sorted(set(raw) - set(fields))
    if unknown:
        raise AppError(
            "MNX-TESTS-0004",
            f"{test_type.label} 에 없는 조건입니다: {', '.join(unknown)}",
            status=422,
        )

    values: dict[str, Any] = {}
    input_units: dict[str, str] = {}

    for key, field in fields.items():
        if key not in raw or raw[key] is None or raw[key] == "":
            if field.is_required and require:
                raise AppError(
                    "MNX-TESTS-0005", f"'{field.label}' 은 필수 조건입니다.", status=422
                )
            continue

        value, unit = normalize_value(field, raw[key], supplied.get(key))
        values[key] = value
        if unit:
            input_units[key] = unit

    return values, input_units


def normalize_value(
    field: TestConditionField, given: Any, unit: str | None = None
) -> tuple[Any, str | None]:
    """**칸 하나**를 정의에 맞춰 검증하고 SI 로 — 둘째 값은 입력 단위(숫자 칸만).

    요약표 흡수가 줄마다 칸마다 부른다(2026-12-22, 기능 점검 A8). 전에는 거기서 조건을
    숫자로만 읽어 글자 조건(하중 방식 · 시험 그룹)이 버려지고, 선택지 검사가 없고, 글자 칸의
    「1」 이 1.0 이 됐다 — 시험 등록과 같은 판정을 쓰게 한다.
    """
    if field.value_type == "number":
        number = _as_number(given, field.label)
        unit = unit or field.si_unit
        if unit:
            return _to_si_checked(number, unit, field), unit
        return number, None
    if field.value_type == "choice":
        allowed = field.choices or []
        if given not in allowed:
            raise AppError(
                "MNX-TESTS-0007",
                f"'{field.label}' 은 {', '.join(allowed)} 중 하나여야 합니다.",
                status=422,
            )
        return given, None
    if field.value_type == "boolean":
        return _as_boolean(given, field.label), None
    return str(given), None


def _to_si_checked(number: float, unit: str, field: TestConditionField) -> float:
    """단위를 SI 로 바꾸되 **차원이 맞는지 먼저 본다.**

    계수만 맞으면 통과시키는 변환은 위험하다. `mm` 자리에 `ms` 가 와도 둘 다
    0.001 이라 조용히 지나간다.
    """
    try:
        resolved = units.unit_of(unit)
    except units.UnknownUnit as exc:
        raise AppError(
            "MNX-TESTS-0006",
            f"'{field.label}' 의 단위를 알 수 없습니다: {exc.symbol}",
            status=422,
        ) from exc

    if field.dimension and not units.same_dimension(resolved.dimension, field.dimension):
        raise AppError(
            "MNX-TESTS-0014",
            f"'{field.label}' 은 {field.dimension} 인데 {unit} 은 "
            f"{resolved.dimension} 입니다.",
            status=422,
        )
    return units.to_si(number, unit)


def _as_number(given: Any, label: str) -> float:
    """숫자로 읽는다. **`NaN` · `inf` 는 숫자가 아니다**(2026-12-22, 기능 점검 A4) — `float()`
    는 받아 주지만 JSONB 가 거절해, 파일 · 폼 어디로 와도 저장에서 500 이었다."""
    try:
        number = float(given)
    except (TypeError, ValueError) as exc:
        raise AppError("MNX-TESTS-0008", f"'{label}' 은 숫자여야 합니다.", status=422) from exc
    if not math.isfinite(number):
        raise AppError(
            "MNX-TESTS-0008",
            f"'{label}' 은 숫자여야 합니다 — {given!r} 는 값이 아닙니다.",
            status=422,
        )
    return number


#: 예/아니오 조건이 받는 표기(대소문자 무시) — 화면 · 커넥터 · 요약표가 쓰는 것.
TRUE_TEXTS = frozenset({"true", "yes", "y", "1", "on", "o", "예", "네", "참"})
FALSE_TEXTS = frozenset({"false", "no", "n", "0", "off", "x", "아니오", "아니요", "거짓"})


def _as_boolean(given: Any, label: str) -> bool:
    """예/아니오로 읽는다. **`bool()` 로 바꾸지 않는다**(2026-12-22, 기능 점검 A3).

    `bool("아니오")` · `bool("false")` · `bool("0")` 은 전부 참이다 — 글자 상자로 받던 때
    「아니오」 라고 적은 조건이 「예」 로 저장됐다. 아는 표기만 받고 나머지는 거절한다.
    """
    if isinstance(given, bool):
        return given
    if isinstance(given, int | float) and given in (0, 1):
        return bool(given)
    text = str(given).strip().lower()
    if text in TRUE_TEXTS:
        return True
    if text in FALSE_TEXTS:
        return False
    raise AppError(
        "MNX-TESTS-0007",
        f"'{label}' 은 예 · 아니오 중 하나여야 합니다 — {given!r} 는 알 수 없습니다.",
        status=422,
    )
