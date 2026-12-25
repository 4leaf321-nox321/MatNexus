"""예/아니오 조건 — **「아니오」 는 거짓이다**(2026-12-22, 기능 점검 A3).

전에는 `bool(given)` 이라 글자로 온 「아니오」 · 「false」 · 「0」 이 전부 참으로 저장됐다.
화면이 글자 상자였고 커넥터 · 요약표도 글자로 보낸다 — 조용히 반대 값이 들어간다.
"""

from __future__ import annotations

import pytest

from app.modules.tests.models import TestConditionField
from app.shared.conditions import _as_boolean, normalize_value
from app.shared.errors import AppError


@pytest.mark.parametrize(
    "given", [False, 0, 0.0, "아니오", "아니요", "false", "FALSE", "0", "no", "N", " x "]
)
def test_아니오는_거짓이다(given: object) -> None:
    assert _as_boolean(given, "노치") is False


@pytest.mark.parametrize("given", [True, 1, "예", "네", "true", "True", "1", "yes", "Y", "O"])
def test_예는_참이다(given: object) -> None:
    assert _as_boolean(given, "노치") is True


@pytest.mark.parametrize("given", ["아마도", "2", 2, "", float("nan")])
def test_모르는_표기는_거절한다(given: object) -> None:
    """모르는 것을 참으로 치면 같은 사고다 — 무엇이 틀렸는지 말하고 막는다."""
    with pytest.raises(AppError) as caught:
        _as_boolean(given, "노치")
    assert caught.value.status == 422
    assert "노치" in caught.value.message


def test_조건_판정이_그_판정을_쓴다() -> None:
    """등록 · 편집 · 커넥터 · 요약표가 지나는 자리(`normalize_value`)에서 — 함수만 고치고
    그 자리가 옛 `bool()` 을 부르면 같은 사고다."""
    field = TestConditionField(key="notched", label="노치", value_type="boolean")
    assert normalize_value(field, "아니오") == (False, None)
    assert normalize_value(field, "true") == (True, None)
    with pytest.raises(AppError):
        normalize_value(field, "아마도")
