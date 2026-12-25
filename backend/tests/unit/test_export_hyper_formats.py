"""초탄성 덱 형식은 **옮길 수 있는 식에서만 「가능」 이다**(2026-12-22, 기능 점검 F2).

Radioss LAW42 는 Ogden 꼴이라 Yeoh · 2차 다항식을 못 옮기고, Nastran MATHP 는 다항식이라
Ogden 을 못 받는다. 전에는 요구가 「초탄성 블록이 있는가」 뿐이라 형식 목록 · BOM 이 「가능」
이라 하고, 내려받으면 422 였다 — 누르기 전에 알아야 한다(`missing_for`).
"""

from __future__ import annotations

from typing import Any

import pytest

from matcore import cards, export
from matcore.export import ansys, bulk, dyna, radioss  # noqa: F401  (렌더러 등록)

cards.load_builtin()

TERMS: dict[str, dict[str, float]] = {
    "neo_hookean": {"c10": 0.5e6},
    "mooney_rivlin": {"c10": 0.5e6, "c01": 0.1e6},
    "yeoh": {"c10": 0.5e6, "c20": -0.01e6, "c30": 0.001e6},
    "ogden_1": {"mu": 1.0e6, "alpha": 2.5},
    "polynomial_2": {"c10": 0.3e6, "c01": 0.06e6, "c20": 2e3, "c11": -1.5e3, "c02": 800.0},
}


def deck(family: str) -> export.Deck:
    blocks: dict[str, Any] = {
        "elastic": {"values": {"poisson_ratio": 0.4995, "density": 1100.0}},
        "hyperelastic": {
            "values": {"family": family},
            "rows": [
                {"name": name, "value": value, "si_unit": "Pa"}
                for name, value in TERMS[family].items()
            ],
        },
    }
    return export.Deck(name="RUBBER", solver_id=1, blocks=blocks)


@pytest.mark.parametrize(
    ("key", "refused"),
    [
        ("openradioss_hyperelastic", {"yeoh", "polynomial_2"}),
        ("nastran_hyperelastic", {"ogden_1"}),
    ],
)
def test_못_옮기는_식은_목록에서_빠지고_옮기는_식은_낸다(key: str, refused: set[str]) -> None:
    for family in TERMS:
        missing = export.missing_for(deck(family), key)
        if family in refused:
            assert missing, f"{key} 가 {family} 를 「가능」 이라 한다"
            assert key not in export.available_formats(deck(family))
            # 누르면 어차피 거절된다 — 목록과 내려받기가 같은 답이다.
            with pytest.raises(export.ExportError):
                export.render(key, deck(family), export.SYSTEMS[0])
        else:
            assert not missing, (family, missing)
            assert export.render(key, deck(family), export.SYSTEMS[0]).text


def test_식의_이름이_먼저다() -> None:
    """단축 압축으로 맞춘 식은 등록 키가 달라도(`neo_hookean_compression`) 식은 같다."""
    made = deck("neo_hookean")
    made.blocks["hyperelastic"]["values"] = {
        "family": "neo_hookean_compression",
        "model": "neo_hookean",
    }
    assert not export.missing_for(made, "openradioss_hyperelastic")
    assert not export.missing_for(made, "nastran_hyperelastic")
