"""문헌 재료 → **가상 사내 재료** — 문헌 값을 사내 물성 매핑으로 옮긴다, 저장은 안 한다.

문헌 덱과 BOM 덱의 문헌 줄이 이것을 거친다(2026-09-28). 전에는 문헌 값을 덱 블록으로
바로 옮기는 표(`litdeck.DECK_SLOTS`, 코드에 다섯 줄)가 따로 있었다 — 사내 물성 매핑과
같은 일을 하는 **두 번째 표**라 어긋났다: 선팽창계수는 매핑에 이어져 있는데 그 표에
없어서, 문헌에 값이 있어도 덱에 안 실렸다.

## 「반영」 과 같은 번역이다

문헌 재료 화면의 「사내 재료에 반영」(`AdoptDialog`)이 하는 일을 **저장 없이** 한다:

    사내 항목 (선언 물성)    매핑 화면에서 `same_as` 로 이은 것 — 폐기된 키는 뺀다
    재료 기본 칸            밀도 · 포아송비 (`catalog.mapping.PROPERTY_ITEM_MAP` 의 column)
    어느 값을               물성마다 대표값 하나(`shared/representative`) — 화면의 기본 선택
    출처                    literature · datasheet · standard · estimate(등급 4·추정·계산)

그 가상 재료가 선언 물성 카드의 조립기(`shared/declared_card`)를 지난다 — 같은 문헌 값이
반영해서 카드로 갈 때와 덱으로 바로 갈 때 같은 모양이 된다. 덱 각주도 사내 항목 이름으로
적는다(「선팽창계수(CTE)」 — 문헌 키가 아니라).

## 안 이어진 값은 조용히 빠지지 않는다

덱에 쓰일 수 있는 물성(블록 칸이 가리키는 문헌 키)인데 사내 항목과 안 이어져 못 옮긴
값은 이름을 모아 둔다 — 덱 각주와 화면이 그것을 말한다. 이어 달라는 뜻이다.

## 각주는 블록에 실린 값에만

옮기는 것은 이어진 값 전부지만(반영과 같다), **덱 머리 각주는 블록 칸이 가리키는 값에만**
단다. 전부 달았더니 항복강도·경도·융점까지 덱 머리에 「값 = … [tier 1]」 로 섰다 — 덱만
받은 사람은 그것이 덱에 들어간 줄 안다(2026-09-28, MCP 점검에서 AI 가 「각주에만 실린 값」
을 따로 가려 말해야 했다). 합성 곡선의 입력은 합성 쪽이 제 각주를 단다.

## 주파수 · 파장 표 (2026-10-08)

유전율 · 굴절률처럼 주파수 · 파장을 타는 항목은 대표값 **하나**로는 덱이 안 선다 — Dk 의
분산, n(λ) 가 덱의 본문이다. 그 항목은 **축 값마다 대표 하나씩** 점으로 옮긴다(`_series`).
값들이 여러 온도에 걸쳐 있으면 **한 온도의 점만** 쓴다 — 주파수와 온도의 2차원 표는 선언
물성이 담지 않는 모양이라(`declared_conditions`) 섞으면 어느 축의 표인지 덱이 모른다.
뺀 값 수는 각주가 말한다.

## 각주는 그 덱이 읽는 블록에만

`blocks` 를 주면 그 블록의 칸이 가리키는 값에만 각주를 단다 — 형식마다 다르다. 유전율이
있는 PCB 적층판을 LS-DYNA 탄성 덱으로 내면서 덱 머리에 「유전율 = …」 이 서면, 덱만 받은
사람은 그것이 덱에 들어간 줄 안다.

## 숫자는 SI 로, 상온이 아니면 온도를 적는다 (2026-11-15)

문헌 값은 정의의 단위로 저장돼 있다 — 직접 만든 정의는 MPa · GPa · g/cm3 도 받는다. 사내
항목은 SI 라 옮길 때 환산한다(`declared_catalog.si_number`). 전에는 숫자를 그대로 옮겨, 단위
MPa 정의의 210000 이 덱에 210000 Pa 로 실렸다.

대표값 순위는 등급이 온도보다 앞이라(`representative`) 상온이 아닌 값이 뽑힐 수 있다 —
538 °C 탄성률 144.8 GPa 가 「출처 [tier 2]」 만 달고 `*ELASTIC` 상수로 나갔다. 뽑힌 값이
상온(23 ± 5 °C) 밖이면 덱 각주와 근거 문자열(카드 블록의 `…_reference`)에 그 온도를
적는다.

## 합성 곡선의 입력은 정합한 짝으로

항복강도·인장강도의 대표값은 물성마다 따로 뽑혀 서로 다른 출처에서 올 수 있다. 그대로
담으면 항복 > 인장인 재료가 되고 곡선이 물리적으로 불가능해진다. 그때는 **등급 합이 가장
좋은 정합 짝**(항복 ≤ 인장)을 담고 그 사실을 각주로 적는다(MT 원본의 판단, 전에는
`litdeck.synthetic_assembly` 가 곡선을 지을 때 했다).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.catalog import mapping
from app.modules.catalog.models import (
    QUALITY_TIERS,
    CatalogDefinition,
    CatalogMaterial,
    CatalogSource,
    CatalogValue,
)
from app.modules.catalog.ontology_models import PropertyLink
from app.modules.materials.models import Material
from app.modules.vocabulary.models import VocabularyTerm
from app.shared import (
    declared_catalog,
    declared_conditions,
    display,
    representative,
    value_bounds,
)
from matcore import cards

#: 합성 곡선의 두 입력 — 모순(항복 > 인장)이면 정합한 짝으로 바꾼다.
YIELD, TENSILE = "mechanical.yield_strength", "mechanical.tensile_strength"


@dataclass
class Virtual:
    """반영했다면 적혔을 사내 재료 — **DB 에 없다**(세션에 안 넣는다)."""

    material: Material
    provenance: list[str] = field(default_factory=list)
    """값마다 한 줄 — 사내 이름 · 값 · 출처 · 등급. 덱 머리에 그대로 실린다."""
    unmapped: list[str] = field(default_factory=list)
    """덱에 쓰일 수 있는데 사내 항목과 안 이어져 못 옮긴 문헌 물성(이름)."""
    adjusted: str | None = None
    """항복 > 인장이라 짝을 바꿨으면 그 말(`_consistent`). 곡선 미리보기가 그대로 보여 준다."""


def targets(db: Session) -> dict[str, tuple[str, str]]:
    """문헌 키 → `(자리, 이름)`. 자리는 `declared`(사내 항목) · `column`(재료 기본 칸).

    `/catalog/properties/adoptable` 과 같은 규칙이다 — 매핑 화면에서 `same_as` 로 이은 것,
    폐기된 키는 빼고, 한 키에 여럿이면 첫 것(눈금 순). 기본 칸은 코드 표가 정한다.
    """
    retired = set(
        db.scalars(
            select(CatalogDefinition.key).where(CatalogDefinition.deprecated_at.is_not(None))
        )
    )
    out: dict[str, tuple[str, str]] = {}
    for link, item in db.execute(
        select(PropertyLink, VocabularyTerm.value)
        .join(VocabularyTerm, VocabularyTerm.id == PropertyLink.term_id)
        .where(PropertyLink.kind == "same_as", PropertyLink.property_key.not_in(retired))
        .order_by(PropertyLink.property_key, PropertyLink.scale)
    ).all():
        out.setdefault(link.property_key, ("declared", str(item)))
    for key, target in mapping.PROPERTY_ITEM_MAP.items():
        if target.place == "column":
            out[key] = ("column", mapping.COLUMN_TARGETS[target.label])
    return out


#: 합성 곡선의 입력 — 「곡선 합성」 을 켤 때만 덱에 쓰인다(각주는 합성이 단다).
SYNTH_INPUTS = {
    YIELD: "항복강도",
    TENSILE: "인장강도",
    "mechanical.elongation_at_break": "연신율",
}


#: 문헌 재료로 **짓는** 블록 — 덱 각주는 이 블록의 칸이 가리키는 값에만 단다. 전에는 모든
#: 블록의 칸을 봤는데, S-N 카드에 인장 · 항복강도 칸이, 소성 표에 파단 연신율 칸이 생기자
#: (2026-10-08) 문헌 덱이 안 싣는 그 값들이 「값 = … [tier 1]」 로 덱 머리에 섰다. 덱이
#: 안 읽는 참고 물성은 블록에 붙어도 각주를 안 단다. 전기 · 광학은 2026-10-08 부터 —
#: 그 전에는 AEDT · CST · Zemax 같은 형식을 문헌 재료로 아예 못 냈다.
DECK_BLOCKS = (
    "elastic",
    "thermal",
    "electrical",
    "optical",
    "model_params",
    "hyperelastic",
    "rate_table",
)

#: 축 값이 같은지 볼 때의 자릿수 — `frequency_MHz` 에 1e6 을 곱하는 환산이 끝자리를 흔든다.
AXIS_DIGITS = 12


def deck_keys(blocks: Iterable[str] | None = None) -> dict[str, str]:
    """문헌 덱이 짓는 블록의 칸이 가리키는 문헌 키 → 사람이 읽는 이름. 덱에 실리는 값이다.

    `blocks` 를 주면 그 가운데 `DECK_BLOCKS` 에 드는 것만 — 형식이 읽는 블록이다."""
    cards.load_builtin()
    wanted = set(DECK_BLOCKS if blocks is None else blocks)
    found: dict[str, str] = {}
    for spec in (cards.block(key) for key in DECK_BLOCKS if key in wanted):
        for slot in spec.produces:
            if slot.property_key:
                found.setdefault(slot.property_key, slot.label)
    return found


def source_of(value: CatalogValue, source: CatalogSource | None) -> str:
    """선언 물성의 출처 낱말 — 화면의 `adoptionSource` 와 같다."""
    if value.quality_tier == 4 or value.method in ("estimated", "computed"):
        return "estimate"
    if source is not None and source.kind in ("datasheet", "standard"):
        return str(source.kind)
    return "literature"


def cite_of(value: CatalogValue, source: CatalogSource | None) -> str:
    """출처 한 줄 — 제목(또는 발행처) · 연도 · DOI · 세부."""
    parts = [
        part
        for part in (
            (source.title or source.publisher) if source else None,
            str(source.year) if source and source.year else None,
            f"doi:{source.doi}" if source and source.doi else None,
            value.source_detail,
        )
        if part
    ]
    return " · ".join(parts)


def reference_of(value: CatalogValue, source: CatalogSource | None) -> str:
    """근거 문자열 — 화면의 `adoptionReference` 와 같은 모양(출처, 등급)."""
    tier = QUALITY_TIERS.get(value.quality_tier, f"t{value.quality_tier}")
    return f"{cite_of(value, source) or '카탈로그'} (문헌 물성 카탈로그, {tier})"


def si_of(value: CatalogValue) -> float:
    """문헌 값의 숫자를 SI 로 — 정의의 단위로 저장돼 있다(머리말). 수치가 없으면 0."""
    return declared_catalog.value_si(value) or 0.0


def measured_at(value: CatalogValue) -> str:
    """상온이 아니면 「 (538 degC 에서 잰 값)」 — 상온이거나 온도가 안 적혔으면 빈 글자."""
    kelvin = representative.off_room(value.conditions)
    if kelvin is None:
        return ""
    return f" ({display.quantity(kelvin, 'degC')} 에서 잰 값)"


def _consistent(
    rows: list[tuple[CatalogValue, CatalogSource | None]],
    chosen: dict[str, tuple[CatalogValue, CatalogSource | None]],
) -> str | None:
    """항복 > 인장이면 등급 합이 가장 좋은 정합 짝으로 바꾼다. 바꿨으면 그 말을 돌려준다."""
    if YIELD not in chosen or TENSILE not in chosen:
        return None
    sigy = si_of(chosen[YIELD][0])
    uts = si_of(chosen[TENSILE][0])
    if sigy <= uts:
        return None
    # **짝 후보는 대표가 될 수 있는 값만**(2026-11-28 전반 점검). 전에는 행 전부에서 등급 합만
    # 보아, 원본에서 빠진 값 · 「minimum」 하한 줄 · 538 ℃ 값이 합성 곡선의 항복 · 인장으로
    # 섰다 — 대표값 순위가 뒤로 보내는 것들이다. 등급이 같으면 상온에 가까운 짝이 앞선다.
    yields = [pair for pair in rows if pair[0].property_key == YIELD and _pairable(pair[0])]
    tensiles = [
        pair for pair in rows if pair[0].property_key == TENSILE and _pairable(pair[0])
    ]
    best: tuple[tuple[float, ...], Any, Any] | None = None
    for one in yields:
        for two in tensiles:
            if si_of(one[0]) <= si_of(two[0]):
                score = (
                    float(one[0].quality_tier + two[0].quality_tier),
                    representative.temperature_distance(
                        representative.semantic_conditions(one[0].conditions)
                    )
                    + representative.temperature_distance(
                        representative.semantic_conditions(two[0].conditions)
                    ),
                    float(one[0].quality_tier),
                    float(two[0].quality_tier),
                )
                if best is None or score < best[0]:
                    best = (score, one, two)
    if best is None:
        del chosen[TENSILE]
        return (
            f"항복({sigy / 1e6:.0f} MPa)이 인장강도({uts / 1e6:.0f} MPa)보다 커서 "
            "(출처 불일치) 인장강도를 빼고 담았습니다."
        )
    _, one, two = best
    chosen[YIELD], chosen[TENSILE] = one, two
    return (
        f"대표값 조합이 물리적으로 모순(항복 {sigy / 1e6:.0f} > 인장 {uts / 1e6:.0f} MPa)"
        "이라, "
        f"정합한 조합(항복 {si_of(one[0]) / 1e6:.0f} / 인장 "
        f"{si_of(two[0]) / 1e6:.0f} MPa)을 담았습니다."
    )


def _pairable(value: CatalogValue) -> bool:
    """정합 짝의 후보가 될 수 있나 — 원본에서 빠진 값 · 산점의 점 · 범위의 끝 · 식의 항은
    아니다."""
    return not (
        representative.is_missing(value)
        or representative.is_scatter(value)
        or representative.is_term(value)
        or value_bounds.side(value.conditions)
    )


#: 축의 점 하나 — `(축 SI 값, 켈빈 또는 None, 값, 출처)`.
Point = tuple[float, float | None, CatalogValue, CatalogSource | None]


def _series(
    rows: list[tuple[CatalogValue, CatalogSource | None]],
    key: str,
    condition: declared_conditions.Condition,
) -> tuple[list[Point], int]:
    """주파수 · 파장 축의 점 — **축 값마다 대표 하나, 한 온도에서만.** `(점들, 뺀 값 수)`.

    점은 축 오름차순이다. 온도는 축 값이 가장 많이 서는 온도를 고르고, 같으면 23 °C 에
    가까운 것(대표값과 같은 기준, 미기재는 5 K 벌점).
    """
    found: list[Point] = []
    for value, source in rows:
        if (
            value.property_key != key
            or representative.is_term(value)
            or representative.is_missing(value)
        ):
            continue
        at = declared_conditions.from_catalog(value.conditions, condition)
        if at is None:
            continue
        kelvin = declared_conditions.from_catalog(
            value.conditions, declared_conditions.TEMPERATURE
        )
        found.append((float(f"{at:.{AXIS_DIGITS}g}"), kelvin, value, source))
    groups: dict[float | None, list[Point]] = {}
    for one in found:
        groups.setdefault(None if one[1] is None else round(one[1], 1), []).append(one)
    if not groups:
        return [], 0

    def rank(item: tuple[float | None, list[Point]]) -> tuple[int, float]:
        kelvin, members = item
        distance = 5.0 if kelvin is None else abs(kelvin - 296.15)
        return (-len({member[0] for member in members}), distance)

    _, members = min(groups.items(), key=rank)
    by_axis: dict[float, list[Point]] = {}
    for one in members:
        by_axis.setdefault(one[0], []).append(one)
    points: list[Point] = []
    for at in sorted(by_axis):
        bucket = by_axis[at]
        marks = representative.annotate([member[2] for member in bucket])
        best = next((member for member in bucket if marks[member[2].id].representative), None)
        if best is not None:
            points.append(best)
    return points, len(found) - len(members)


def _footnote(
    label: str, number: float, value: CatalogValue, source: CatalogSource | None, at: str = ""
) -> str:
    """덱 각주 한 줄 — 출처와 `[tier N: 뜻]`. 덱만 받은 사람이 숫자의 무게를 되짚는 자리다."""
    tier = QUALITY_TIERS.get(value.quality_tier, str(value.quality_tier))
    return (
        f"{label} = {number:.6E}{at} — {cite_of(value, source) or '출처 미상'} "
        f"[tier {value.quality_tier}: {tier}]"
    )


def _series_row(
    name: str, condition: declared_conditions.Condition, series: list[Point]
) -> dict[str, Any]:
    """축의 점들을 선언 물성 한 줄로 — 저장 모양(`materials/declared.py`)과 같다.

    출처 낱말은 **가장 약한 것**을 쓴다(추정 > 문헌 > 규격 > 데이터시트) — 표 한 장에 한
    낱말이라 센 쪽을 쓰면 추정값이 섞인 표가 데이터시트 등급을 받는다.
    """
    order = ("datasheet", "standard", "literature", "estimate")
    words = [source_of(value, source) for _, _, value, source in series]
    weakest = max(words, key=lambda word: order.index(word) if word in order else 0)
    cited = list(dict.fromkeys(reference_of(value, source) for _, _, value, source in series))
    return {
        "item": name,
        "points": [
            {
                condition.key: at,
                "temperature_k": kelvin,
                "value_si": si_of(value),
            }
            for at, kelvin, value, _ in series
        ],
        "source": weakest,
        "reference": cited[0] + (f" 외 {len(cited) - 1}건" if len(cited) > 1 else ""),
        "note": "문헌 물성 카탈로그에서 — 덱에 바로 실었다(반영하지 않음)",
    }


def virtual(
    db: Session,
    material: CatalogMaterial,
    *,
    synthesize: bool = False,
    blocks: Iterable[str] | None = None,
) -> Virtual:
    """문헌 재료 하나를 사내 재료의 모양으로. **대표값만**(주파수 · 파장 항목은 축 값마다
    하나), 매핑된 것만.

    `synthesize` 면 합성 입력(항복·인장·연신율)도 「덱에 쓰일 값」 으로 친다 — 안 이어져
    있으면 그 이름을 말한다. `blocks` 는 덱이 읽는 블록 — 각주와 「안 이어진 값」 을 그
    블록의 칸으로 좁힌다(비우면 `DECK_BLOCKS` 전부).
    """
    rows = list(
        db.execute(
            select(CatalogValue, CatalogSource)
            .outerjoin(CatalogSource, CatalogSource.id == CatalogValue.source_id)
            .where(
                CatalogValue.material_id == material.id, CatalogValue.value_num.is_not(None)
            )
            .order_by(CatalogValue.property_key)
        ).all()
    )
    marks = representative.annotate([value for value, _ in rows])
    chosen: dict[str, tuple[CatalogValue, CatalogSource | None]] = {}
    for value, source in rows:
        # 변수 값(Prony 의 E0 …)은 그 물성의 대표가 아니다 — 항마다 따로 대표가 선다.
        if (
            marks[value.id].representative
            and not representative.is_term(value)
            and value.property_key not in chosen
        ):
            chosen[value.property_key] = (value, source)
    pairs = [(value, source) for value, source in rows]
    fix = _consistent(pairs, chosen)

    places = targets(db)
    # 항목마다 값이 무엇에 따라 변하나 — 유전율이면 주파수를 점에 싣는다.
    axes = declared_conditions.of_items(db)
    slots = deck_keys(blocks)
    usable = {**slots, **(SYNTH_INPUTS if synthesize else {})}
    out = Virtual(
        material=Material(record_name=material.name, declared_properties=[]),
        # 문헌 재료 id 까지 — 덱 글자에서 거꾸로 찾는 길(`fitting.lineage.deck_sources`).
        provenance=[
            f"문헌 카탈로그: {material.name} · {material.id} — "
            "사내 물성 매핑을 거쳐 실었습니다"
        ],
    )
    declared_rows: list[dict[str, Any]] = []
    for key, (value, source) in chosen.items():
        # **SI 로 옮긴다** — 값은 정의의 단위로 저장돼 있다(머리말).
        number = si_of(value)
        place = places.get(key)
        if place is None:
            if key in usable:
                out.unmapped.append(usable[key])
            continue
        kind, name = place
        # 상온이 아닌 대표값은 근거에 그 온도를 적는다 — 카드 블록의 `…_reference` 로 간다.
        when = measured_at(value)
        reference = reference_of(value, source) + when
        if kind == "column":
            # 기본 칸의 서버 제약 — 화면의 반영과 같다(음의 푸아송비는 못 담는다).
            if name == "poisson_ratio" and not 0.0 <= number < 0.5:
                continue
            if name == "density_si" and number <= 0.0:
                continue
            setattr(out.material, name, number)
            label = "포아송비" if name == "poisson_ratio" else "밀도"
        else:
            # **조건을 항목의 축으로 옮긴다.** 온도는 `temperature_k` 와 `temperature_c` 가
            # 둘 다 있다 — 전에는 앞엣것만 읽어 섭씨로 적힌 값의 온도가 빠졌다.
            condition = axes.get(name, declared_conditions.DEFAULT)
            if condition is not declared_conditions.TEMPERATURE:
                series, dropped = _series(pairs, key, condition)
                if len(series) >= 2:
                    declared_rows.append(_series_row(name, condition, series))
                    if key in slots:
                        for at, _, one, cited in series:
                            where = f" ({condition.label} {at:.4g} {condition.si_unit})"
                            out.provenance.append(
                                _footnote(name, si_of(one), one, cited, where)
                            )
                        if dropped:
                            out.provenance.append(
                                f"{name}: 다른 온도에서 잰 값 {dropped}개는 안 실었습니다 — "
                                f"{condition.label} 축과 온도의 2차원 표는 담지 않습니다."
                            )
                    continue
            point: dict[str, Any] = {
                "temperature_k": declared_conditions.from_catalog(
                    value.conditions, declared_conditions.TEMPERATURE
                ),
                "value_si": number,
            }
            if condition is not declared_conditions.TEMPERATURE:
                point[condition.key] = declared_conditions.from_catalog(
                    value.conditions, condition
                )
            declared_rows.append(
                {
                    "item": name,
                    "points": [point],
                    "source": source_of(value, source),
                    "reference": reference,
                    "note": "문헌 물성 카탈로그에서 — 덱에 바로 실었다(반영하지 않음)",
                }
            )
            label = name
        if key not in slots:
            # 옮기되(반영과 같다) 각주는 안 단다 — 블록에 안 실리는 값이다(머리말).
            continue
        # 덱 각주는 전과 같은 모양 — 이름만 사내 항목 이름이 됐다. 상온이 아니면 그 온도를
        # 단다.
        # 하한 · 상한 줄이 대표로 섰으면 그렇다고(2026-11-17) — 범위 가운데 값이 없는 물성이다.
        line = _footnote(label, number, value, source, when) + value_bounds.note(
            value.conditions
        )
        if marks[value.id].n_candidates > 1:
            line += f" (후보 {marks[value.id].n_candidates}개 중 대표값)"
        out.provenance.append(line)
    out.material.declared_properties = declared_rows
    out.adjusted = fix if synthesize else None
    if fix and synthesize:
        # 항복·인장은 합성 곡선에만 쓰인다 — 탄성 덱 머리에 이 말이 서면 무엇을 바꿨는지
        # 모른다.
        out.provenance.append(fix)
    if out.unmapped:
        out.provenance.append(
            "사내 물성 항목과 이어지지 않아 안 실은 문헌 값: "
            + ", ".join(sorted(set(out.unmapped)))
            + " — 기준정보 > 사내 물성 항목(물성 매핑)에서 이으면 실립니다."
        )
    return out
