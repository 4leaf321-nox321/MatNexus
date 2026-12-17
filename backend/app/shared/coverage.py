"""물성 지도 — **이 재료에 어떤 물성이 어떤 조건에 어떤 등급으로 있나, 한 장.**

값 검색(`property_search`)이 「이 값 근처인 재료」 를 답하는 반대 방향이다 — 재료
하나를 놓고 무엇이 있고 무엇이 없는지를 본다. 전에는 카탈로그(`CatalogCoveragePage`)에만
있었고 사내 재료는 시험·카드·선언을 각자 열어 봐야 했다(2026-09-16, [계획] 온톨로지
고도화 §2-E).

세 세계를 **같은 줄 모양**으로 편다 — 물성 키 · 출처 · 등급 · 값(SI) · 표준 조건:

    measured   채택된 처리 결과의 스칼라 (재료·물성·방법·조건별로 묶어 평균·표본 수)
               · 묶음 결과 · DMA 온도별 탄성률 표(온도 · 주파수가 조건)
    internal   선언 물성의 점 (재료 층 + 시료 층)
    catalog    이어진 문헌 재료(`catalog_links`)의 값 — 곡선 · 산점 한 벌은 한 줄
               (점 수 · 범위), 점은 `series_points` 로 펼친다
    entered    채택된 처리 결과의 값이지만 **잰 것이 아닌 것** — 탄성계수를 「직접 입력」 의
               숫자로 넣은 결과(`modulus_origin`). 등급 4(가정)

**처리에서 넣은 탄성계수는 시험 줄이 아니다**(2026-12-17). 전에는 채택 결과의 스칼라를 모두
`measured` 로 세어, 18점 곡선이라 재료에 적은 E 를 넣은 결과가 셋이면 그 선언값이 「시험 ·
등급 1」 로 섰다 — 승인으로도 못 오르는 실측 자리다. 재료에 적은 값을 넣었으면 그 값은 이미
선언 줄로 제 등급을 달고 있으니 세우지 않고(그 선언을 지웠으면 숫자를 넣은 것과 같다 — 카드와
같은 규칙), 숫자를 넣었으면 `entered` 로 세운다.

물성 이름은 문헌 정의 키(`catalog_definitions.key`)를 공용어로 쓴다 — 시험 스칼라는
`Produced.property_key`, 선언 항목은 `property_links` 로 그 키에 이어진다. 이어지지
않은 스칼라·항목은 **빠지지 않고 `unmapped` 에 센다** — 지도에서 사라지면 없는 줄 안다.

조건은 표준 조건 키(`standard_conditions`)로만 적는다. 시험은 조건 칸의 `canonical_key`,
선언은 점의 `temperature_k` · `frequency_hz`, 문헌은 `standard_conditions.catalog_keys`(값
검색과 같은 표). 표준에 안 이어진 조건은 지도에 안 나온다 — 그것은 「이 시험만의 조건」 이다.

**권한은 부르는 쪽이 판정한다**(`visible_materials`). 여기는 값만 안다.
"""

from __future__ import annotations

import statistics
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.catalog import local_definitions
from app.modules.catalog.models import (
    CatalogDefinition,
    CatalogLink,
    CatalogMaterial,
    CatalogSeries,
    CatalogValue,
)
from app.modules.catalog.ontology_models import PropertyLink
from app.modules.grouping.models import GroupResult
from app.modules.materials.models import Material, Sample, Specimen
from app.modules.processing.models import ProcessingResult
from app.modules.tests.models import TestConditionField, TestRun
from app.modules.viscoelastic.models import ModulusTable
from app.modules.vocabulary.models import VocabularyTerm
from app.shared import (
    curve_origins,
    declared_approval,
    declared_catalog,
    declared_conditions,
    modulus_origin,
    standard_conditions,
    tiers,
)
from matcore import registry, units


@dataclass(frozen=True)
class Entry:
    origin: str
    """`measured` · `internal` · `catalog` · `entered`(처리에서 사람이 넣은 값)."""
    tier: int
    value_si: float
    count: int
    spread_si: float | None
    conditions: dict[str, float]
    """표준 조건 키 → SI 값. 비어 있으면 조건을 적지 않은 값."""
    method: str | None
    """잰 값의 방법(스칼라 키·계산 옵션) · 선언의 출처 · 문헌의 출처 요약."""
    ref_kind: str
    """`test_run` · `material` · `sample` · `catalog_value` · `catalog_series` — 누르면
    어디로 가나."""
    ref_id: str
    ref_label: str
    low_si: float | None = None
    high_si: float | None = None
    """묶인 값의 범위(SI) — 문헌 한 벌을 한 줄로 묶었을 때만(`series_id`)."""
    series_id: str | None = None
    """문헌 곡선 · 산점 한 벌을 묶은 줄이면 그 벌. 점은 `series_points` 로 펼친다."""
    series_kind: str | None = None
    series_label: str | None = None
    condition_ranges: dict[str, tuple[float, float]] = field(default_factory=dict)
    """점마다 갈리는 표준 조건의 범위(SI). 모든 점이 같은 조건은 `conditions` 에 선다."""
    axis_label: str | None = None
    """벌의 축이 표준 조건이 아닐 때(수명 · 변형률 …) 그 이름 — 축 단위로 `axis_low~axis_high`.
    펼친 점 하나면 `axis_low == axis_high` 가 그 점의 축 값이다."""
    axis_unit: str | None = None
    axis_low: float | None = None
    axis_high: float | None = None


@dataclass(frozen=True)
class PropertyRow:
    key: str
    name: str
    si_unit: str | None
    entries: tuple[Entry, ...]


@dataclass(frozen=True)
class Counts:
    """**「없다」 를 한 번에 답하게 하는 셈**(2026-09-18).

    기준선 4차에서 드러났다: 「시험으로 잰 값과 문헌값이 각각 뭐가 있나」 에 AI 가
    `property_coverage` 로 바로 답을 받고도 `get_statistics`·`list_test_runs`·
    `get_material` 을 더 불러 **「정말 없나」 를 확인했다**(6호출, 예산 5). 지도에
    안 보이는 것이 「없는 것」 인지 「안 이어진 것」 인지 지도만 봐서는 알 수 없었기
    때문이다 — `unmapped` 를 둔 이유와 같은 물음이고, 그 답이 이 셈이다.

    시편이 0 이면 잰 값이 없는 것이 **당연하다.** 그 줄이 있으면 사람도 AI 도 「시험
    목록을 뒤져 보자」 로 가지 않는다.
    """

    samples: int
    specimens: int
    test_runs: int
    adopted_results: int
    """채택된 결과. 시험이 있어도 채택이 없으면 처리 결과의 값은 통계에도 카드에도 안
    실린다(그 판단은 사람만 한다)."""
    measured: int
    """`origin == "measured"` 인 줄 수. **여기가 0 이면 잰 값은 없다** — 채택된 처리 결과 ·
    묶음 결과 · 온도별 탄성률 표가 모두 여기로 센다(채택이 0 이어도 표는 설 수 있다).
    처리에서 사람이 넣은 탄성계수(`entered`)는 세지 않는다 — 잰 값이 아니다."""
    internal: int
    """선언 물성에서 온 줄 수."""
    catalog: int
    """이어진 문헌 재료에서 온 줄 수."""


@dataclass(frozen=True)
class Coverage:
    material_id: str
    properties: tuple[PropertyRow, ...]
    counts: Counts
    unmapped: dict[str, list[str]] = field(default_factory=dict)
    """공용어에 안 이어진 것 — `{"scalars": [...], "items": [...]}`. 물성 매핑에서 잇는다."""


def _round_conditions(found: dict[str, float]) -> tuple[tuple[str, float], ...]:
    """묶음 키 — 296.149 와 296.151 을 한 줄로. 온도는 0.1 K, 나머지는 유효숫자 셋."""
    out = []
    for key, value in sorted(found.items()):
        if key == "temperature":
            out.append((key, round(value, 1)))
        else:
            out.append((key, float(f"{value:.3g}")))
    return tuple(out)


def _scalar_property_map() -> dict[str, str]:
    """시험 스칼라 키 → 문헌 물성 키. 계산이 선언한다(`Produced.property_key`)."""
    found: dict[str, str] = {}
    for plugin in registry.list_plugins():
        if plugin.kind not in ("processing", "grouping"):
            continue
        for made in plugin.makes_values:
            if made.property_key:
                found.setdefault(made.key, made.property_key)
    return found


@dataclass(frozen=True)
class ItemLinks:
    """사내 물성 항목 → **같은 물성(`same_as`)으로** 이어진 문헌 키, 눈금별(`property_links`).

    **이 다리를 두 곳에 두지 않는다.** 커버리지가 「잰 값과 문헌값이 같은 물성인가」
    를 묻는 데 쓰고, 카드 채우기(`declared_slots`)가 「적어 둔 값이 어느 칸에 가나」
    를 묻는 데 쓴다 — 둘이 갈라지면 화면이 이었다고 한 것이 카드에는 안 실린다.

    **아무거나 하나를 고르지 않는다**(2026-10-04). 전에는 항목 → 키를 사전에 접어 넣어서,
    연결이 넷인 「경도」(HV · HB · HRC · HRB)가 그중 **DB 가 마지막에 준 줄**의 키 하나로
    갔다 — HRC 로 적은 경도가 비커스 자리로 갈 수 있었다. 연결 종류도 안 봐서 「더 좁은」 ·
    「관련」 연결도 같은 물성으로 읽었다(`property_names.item_meanings` 는 진작 같은 물성만
    본다). 이제 같은 물성 연결만, **값의 눈금으로** 고르고, 하나로 안 정해지면 잇지 않는다.
    """

    by_item: dict[str, dict[str | None, frozenset[str]]]

    def key_of(self, item: str, scale: str | None = None) -> str | None:
        """이 항목 · 눈금의 값이 어느 키인가. **하나로 안 정해지면 `None`** — 짐작으로
        잇지 않는다. 눈금이 같은 연결이 먼저, 없으면 눈금을 안 가리는 연결(`scale` 빈칸)이다.
        """
        scales = self.by_item.get(item) or {}
        for wanted in (scale, None) if scale else (None,):
            found = scales.get(wanted)
            if found:
                return next(iter(found)) if len(found) == 1 else None
        return None

    def keys_of(self, item: str) -> frozenset[str]:
        """이 항목이 같은 물성으로 이어진 키 전부 — 눈금을 안 가리고."""
        return frozenset().union(*(self.by_item.get(item) or {}).values())


def item_links(db: Session) -> ItemLinks:
    """사내 물성 항목 → 문헌 키 다리를 한 번에 읽는다."""
    found: dict[str, dict[str | None, set[str]]] = {}
    for item, key, scale in db.execute(
        select(VocabularyTerm.value, PropertyLink.property_key, PropertyLink.scale)
        .join(VocabularyTerm, VocabularyTerm.id == PropertyLink.term_id)
        .where(PropertyLink.kind == "same_as")
    ).all():
        found.setdefault(str(item), {}).setdefault(scale or None, set()).add(str(key))
    return ItemLinks(
        {
            item: {scale: frozenset(keys) for scale, keys in scales.items()}
            for item, scales in found.items()
        }
    )


def _catalog_condition(conditions: dict[str, Any] | None) -> dict[str, float]:
    """문헌 `conditions` 에서 표준 조건만 SI 로 — 값 검색과 같은 표를 읽는다.

    전에는 키를 소문자로 접어 별칭만 봤다 — 값 검색(대소문자를 가린다)과 답이 갈렸고,
    `frequency_MHz` 같은 이름은 어느 쪽도 못 읽었다(2026-10-04).
    """
    out: dict[str, float] = {}
    for key in standard_conditions.STANDARD:
        value = standard_conditions.read_catalog(conditions, key)
        if value is not None:
            out[key] = value
    return out


def measured_entries(
    db: Session, material_id: uuid.UUID
) -> tuple[dict[str, list[Entry]], list[str], dict[str, list[Entry]]]:
    """시험으로 잰 값을 물성별로 — 채택된 처리 결과 · **묶음 결과** · **온도별 탄성률 표**.
    이어지지 않은 스칼라 키는 따로 돌려준다.

    처리에서 사람이 넣은 탄성계수는 잰 값과 섞지 않는다(`modulus_origin`) — 숫자를 넣었으면
    `entered` 줄로 함께, 재료에 적은 값을 넣었으면 셋째 몫으로 따로(그 선언 줄이 없을 때만
    `collect` 가 세운다)."""
    scalar_map = _scalar_property_map()
    grouped = group_entries(db, material_id)
    for table_key, entries in modulus_table_entries(db, material_id).items():
        grouped.setdefault(table_key, []).extend(entries)
    rows = db.execute(
        select(TestRun, ProcessingResult)
        .join(ProcessingResult, ProcessingResult.id == TestRun.adopted_result_id)
        .join(Specimen, Specimen.id == TestRun.specimen_id)
        .join(Sample, Sample.id == Specimen.sample_id)
        .where(Sample.material_id == material_id, TestRun.deleted_at.is_(None))
    ).all()
    if not rows:
        return grouped, [], {}
    type_ids = {run.test_type_id for run, _ in rows}
    fields = db.execute(
        select(
            TestConditionField.test_type_id,
            TestConditionField.key,
            TestConditionField.canonical_key,
        )
        .where(TestConditionField.test_type_id.in_(type_ids))
        .where(TestConditionField.canonical_key.is_not(None))
    ).all()
    canonical_of: dict[uuid.UUID, dict[str, str]] = defaultdict(dict)
    for type_id, key, canonical in fields:
        canonical_of[type_id][key] = canonical

    bucket: _Bucket = defaultdict(list)
    entered: _Bucket = defaultdict(list)
    from_declared: _Bucket = defaultdict(list)
    unmapped: set[str] = set()
    for run, result in rows:
        found: dict[str, float] = {}
        for key, canonical in canonical_of.get(run.test_type_id, {}).items():
            raw = (run.conditions or {}).get(key)
            if isinstance(raw, int | float) and not isinstance(raw, bool):
                found[canonical] = float(raw)
        for scalar in result.scalars or []:
            key = str(scalar.get("key", ""))
            value = scalar.get("value")
            if not isinstance(value, int | float) or isinstance(value, bool):
                continue
            property_key = scalar_map.get(key)
            if property_key is None:
                unmapped.add(key)
                continue
            into, method = bucket, f"{key}"
            if key == modulus_origin.SCALAR:
                origin = modulus_origin.of(result)
                if origin == "manual":
                    into, method = entered, f"{key} · 처리에서 직접 넣은 값"
                elif origin == "declared":
                    into = from_declared
                    method = f"{key} · 처리에서 재료에 적은 값을 넣음(그 선언은 지금 없음)"
            into[(property_key, method, _round_conditions(found))].append((float(value), run))

    made = _bucket_entries(bucket)
    for property_key, entries in _bucket_entries(entered, origin="entered").items():
        made[property_key].extend(entries)
    for property_key, entries in grouped.items():
        made[property_key].extend(entries)
    return made, sorted(unmapped), _bucket_entries(from_declared, origin="entered")


_Bucket = dict[tuple[str, str, tuple[tuple[str, float], ...]], list[tuple[float, TestRun]]]


def _bucket_entries(bucket: _Bucket, *, origin: str = "measured") -> dict[str, list[Entry]]:
    """(물성 · 방법 · 조건) 묶음마다 한 줄 — 평균 · 표본 수 · 표준편차.

    `entered`(처리에서 사람이 넣은 값)는 표본이 몇이든 등급 4 — 같은 숫자를 여러 번 넣었다고
    실측이 되지 않는다."""
    made: dict[str, list[Entry]] = defaultdict(list)
    for (property_key, method, cond_key), values in bucket.items():
        numbers = [one for one, _ in values]
        mean = sum(numbers) / len(numbers)
        spread = (
            (sum((one - mean) ** 2 for one in numbers) / (len(numbers) - 1)) ** 0.5
            if len(numbers) > 1
            else None
        )
        first = values[0][1]
        # **실측이 아닌 곡선의 시험**(ADR 0096)이 섞였으면 방법에 그렇다고 — 막지 않는다(잰
        # 값의 수 · 등급은 그대로). 덱 복원 곡선을 실측으로 읽지 않게.
        odd = sum(1 for _, run in values if not curve_origins.is_measured(run.curve_origin))
        said = f"{curve_origins.LABEL} {odd}건" if odd else None
        made[property_key].append(
            Entry(
                origin=origin,
                tier=(
                    tiers.measured_tier(len(numbers))
                    if origin == "measured"
                    else tiers.entered_tier()
                ),
                value_si=mean,
                count=len(numbers),
                spread_si=spread,
                conditions=dict(cond_key),
                method=" · ".join(part for part in (method, said) if part) or None,
                ref_kind="test_run",
                ref_id=str(first.id),
                ref_label=first.record_name,
            )
        )
    return made


#: 온도별 표 하나가 지도에 세우는 온도 수. 승온 램프의 표는 수백 줄이라 다 세우면 지도가
#: 그 표로 덮인다 — 고르게 솎고 방법 칸에 솎았다고 적는다. 줄 전부는 점탄성 탭 · 카드에 있다.
TABLE_ROWS_ON_MAP = 20

#: 표의 열 → 문헌 물성 키. 카드 블록 `dma_temperature` 의 행과 같은 짝이다.
_TABLE_PROPERTIES = (
    ("storage_pa", "mechanical.storage_modulus"),
    ("loss_pa", "mechanical.loss_modulus"),
    ("tan_delta", "mechanical.loss_tangent"),
)


def _thin[T](rows: list[T], limit: int) -> list[T]:
    """양 끝을 남기고 고르게 `limit` 줄 — 온도 범위가 지도에서 줄지 않게."""
    if len(rows) <= limit:
        return rows
    picked = sorted({round(index * (len(rows) - 1) / (limit - 1)) for index in range(limit)})
    return [rows[index] for index in picked]


def modulus_table_entries(db: Session, material_id: uuid.UUID) -> dict[str, list[Entry]]:
    """**온도별 탄성률 표**(점탄성 탭, ADR 0066)의 E′ · E″ · tan δ — 온도 · 주파수를
    조건으로(2026-10-22).

    시험마다 · 주파수마다 가장 최근 표 하나다(같은 주파수로 두 번 만든 표를 둘로 세지 않는다).
    같은 온도(0.1 K) · 주파수의 값은 시편끼리 평균한다 — 처리 결과와 같은 묶음이다.
    **전단(G′)으로 잰 표의 G′ · G″ 는 세우지 않는다** — E′ 로 옮기려면 푸아송비가 있어야 하고
    그 판단은 카드가 한다. tan δ 는 E 든 G 든 같아 세운다.
    """
    rows = db.execute(
        select(ModulusTable, TestRun)
        .join(TestRun, TestRun.id == ModulusTable.test_run_id)
        .join(Specimen, Specimen.id == TestRun.specimen_id)
        .join(Sample, Sample.id == Specimen.sample_id)
        .where(
            Sample.material_id == material_id,
            TestRun.deleted_at.is_(None),
            Specimen.deleted_at.is_(None),
        )
        .order_by(ModulusTable.created_at.desc())
    ).all()
    latest: dict[tuple[uuid.UUID, float, str], tuple[ModulusTable, TestRun]] = {}
    for table, run in rows:
        key = (run.id, float(f"{table.frequency_hz:.6g}"), table.modulus_basis)
        latest.setdefault(key, (table, run))

    bucket: _Bucket = defaultdict(list)
    for table, run in latest.values():
        picked = _thin(list(table.rows or []), TABLE_ROWS_ON_MAP)
        method = "온도별 탄성률 표"
        if len(picked) < len(table.rows):
            method += f" · {len(table.rows)}줄 중 {len(picked)}줄"
        for row in picked:
            conditions = _round_conditions(
                {"temperature": float(row["temperature_k"]), "frequency": table.frequency_hz}
            )
            for column, property_key in _TABLE_PROPERTIES:
                if table.modulus_basis == "G" and column != "tan_delta":
                    continue
                value = row.get(column)
                if not isinstance(value, int | float) or isinstance(value, bool):
                    continue
                bucket[(property_key, method, conditions)].append((float(value), run))
    return _bucket_entries(bucket)


def group_entries(db: Session, material_id: uuid.UUID) -> dict[str, list[Entry]]:
    """**묶음 결과**가 낸 값 — 재료마다 묶음 종류별 가장 최근 결과 하나(2026-10-08).

    Cowper-Symonds · Johnson-Cook · Basquin · Prony 처럼 여러 시험을 묶어 맞춘 값은 처리 결과가
    아니라 묶음 결과에 산다. 전에는 처리 결과만 읽어 문헌 키를 달아도 물성 지도에 안 섰다.
    다시 돌린 옛 결과는 세지 않는다 — 처리 결과에서 채택된 것만 보는 것과 같은 이유.
    조건은 비운다 — 묶음에는 시험 한 건의 조건이 없다.
    """
    rows = db.scalars(
        select(GroupResult)
        .where(GroupResult.material_id == material_id)
        .distinct(GroupResult.plugin_id)
        .order_by(GroupResult.plugin_id, GroupResult.created_at.desc())
    ).all()
    made: dict[str, list[Entry]] = defaultdict(list)
    for row in rows:
        try:
            plugin = registry.get(row.plugin_id)
        except KeyError:  # 등록이 사라진 확장의 옛 결과
            continue
        count = max(len(row.used or []), 1)
        for produced in plugin.makes_values:
            value = (row.values or {}).get(produced.key)
            if not produced.property_key or not isinstance(value, int | float):
                continue
            if isinstance(value, bool):
                continue
            made[produced.property_key].append(
                Entry(
                    origin="measured",
                    tier=tiers.measured_tier(count),
                    value_si=float(value),
                    count=count,
                    spread_si=None,
                    conditions={},
                    method=f"{plugin.label} · {produced.label}",
                    ref_kind="group_result",
                    ref_id=str(row.id),
                    ref_label=plugin.label,
                )
            )
    return made


#: 지도에서 한 줄로 묶는 벌 — 축을 따라 이어진 점들이다. 계수 묶음의 항(Anand 의 A · h0 …)은
#: 서로 다른 변수라 범위로 묶으면 뜻이 없어 낱값처럼 선다.
GROUPED_KINDS = ("curve", "scatter")

#: 벌 하나를 펼칠 때 서버가 주는 점의 상한 — 축을 따라 양 끝을 남기고 고르게 솎는다.
SERIES_POINTS_ON_MAP = 200

#: 지도에 쓰는 문헌 값의 칸 — 점이 수천 개인 재료에서 ORM 객체를 짓는 것이 시간의 절반이었다.
_CATALOG_COLUMNS = (
    CatalogValue.id,
    CatalogValue.series_id,
    CatalogValue.property_key,
    CatalogValue.value_num,
    CatalogValue.unit,
    CatalogValue.quality_tier,
    CatalogValue.conditions,
    CatalogValue.source_detail,
    CatalogMaterial.name.label("material_name"),
)


def _catalog_filters() -> tuple[Any, ...]:
    return (
        CatalogValue.value_num.is_not(None),
        # 원본에서 빠진 값은 「문헌이 채운다」 의 근거가 아니다(`mt_import.mark_missing`).
        CatalogValue.source_missing_at.is_(None),
    )


def _linked_catalog(material_id: uuid.UUID) -> Any:
    return select(CatalogLink.catalog_material_id).where(
        CatalogLink.material_id == material_id
    )


def _number_at(value: Any, key: str | None) -> float | None:
    raw = (value.conditions or {}).get(key or "")
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        return float(raw)
    return None


@dataclass(frozen=True)
class _Axis:
    """벌의 축이 **표준 조건이 아닐 때만** — 수명 · 변형률처럼. 온도 축은 조건으로 선다."""

    key: str
    label: str
    unit: str | None


def _axis_of(x_key: str | None, fields: dict[str, dict[str, Any]]) -> _Axis | None:
    if not x_key or _catalog_condition({x_key: 1.0}):
        return None
    found = fields.get(x_key) or {}
    return _Axis(key=x_key, label=str(found.get("label") or x_key), unit=found.get("unit"))


def _condition_fields() -> dict[str, dict[str, Any]]:
    return {str(one["key"]): one for one in local_definitions.condition_fields()}


def _catalog_si(value: Any) -> float:
    """문헌 값의 숫자를 **SI 로**(2026-11-28 전반 점검). 문헌 값은 정의의 단위로 저장되고, 직접
    만든 정의는 MPa · g/cm³ 도 받는다 — 그대로 `value_si` 에 넣어, MPa 정의의 210000 옆에 사내
    선언값 2.1e11 Pa 가 같은 줄에 섰다. 허용치 조회 · 문헌 덱과 같은
    환산(`declared_catalog.si_number`)."""
    return declared_catalog.si_number(float(value.value_num), value.unit)


def _si_symbol(unit: str | None) -> str | None:
    """정의 단위의 **SI 기호** — 줄의 값을 `_catalog_si` 로 SI 로 옮겼으니 줄 단위도 같이. 이미
    SI 인 단위(인수 1)는 정의의 표기를 그대로 둔다 — 같은 단위를 다른 글자로 바꾸지 않는다."""
    if not unit or units.scale(unit) is not None:
        return unit
    try:
        found = units.unit_of(unit)
    except units.UnknownUnit:
        return unit
    if found.factor == 1 and found.offset == 0:
        return unit
    return units.SI_UNITS.get(found.dimension, unit)


def _catalog_entry(value: Any, axis: _Axis | None = None) -> Entry:
    """문헌 값 하나 — 낱값이거나 펼친 벌의 점 하나(그때는 축 값이 `axis_low == axis_high`)."""
    at = _number_at(value, axis.key) if axis is not None else None
    return Entry(
        origin="catalog",
        tier=int(value.quality_tier),
        value_si=_catalog_si(value),
        count=1,
        spread_si=None,
        conditions=_catalog_condition(value.conditions),
        method=value.source_detail or None,
        ref_kind="catalog_value",
        ref_id=str(value.id),
        ref_label=value.material_name,
        axis_label=axis.label if axis is not None and at is not None else None,
        axis_unit=axis.unit if axis is not None and at is not None else None,
        axis_low=at,
        axis_high=at,
    )


def _series_entry(head: CatalogSeries, points: Sequence[Any], axis: _Axis | None) -> Entry:
    """**문헌 한 벌을 한 줄로**(ADR 0072 후속) — 점 수 · 값 범위 · 가운데값 · 조건 · 축 범위.

    전에는 점 하나가 한 줄이고 벌마다 20점까지만 솎았다. 1~몇 점짜리 산점이 수백 벌인 재료
    (Ti-6Al-4V L-PBF)는 솎을 것이 없어, 이어진 사내 재료의 지도가 문헌 칸 7,242개였다 — AI 도
    그 지도를 그대로 받는다(2026-10-26 실측). 모든 점이 같은 조건은 `conditions`, 점마다 갈리는
    조건은 `condition_ranges` 에 선다.
    """
    numbers = sorted(_catalog_si(one) for one in points)
    found = [_catalog_condition(one.conditions) for one in points]
    fixed: dict[str, float] = {}
    ranges: dict[str, tuple[float, float]] = {}
    for key in sorted({key for one in found for key in one}):
        seen = [one[key] for one in found if key in one]
        if len(seen) == len(found) and min(seen) == max(seen):
            fixed[key] = seen[0]
        else:
            ranges[key] = (min(seen), max(seen))
    xs = (
        [x for x in (_number_at(one, axis.key) for one in points) if x is not None]
        if axis
        else []
    )
    first = points[0]
    return Entry(
        origin="catalog",
        tier=int(head.quality_tier),
        value_si=statistics.median(numbers),
        count=len(numbers),
        spread_si=None,
        conditions=fixed,
        method=head.source_detail or first.source_detail or None,
        ref_kind="catalog_series",
        ref_id=str(head.id),
        ref_label=first.material_name,
        low_si=numbers[0],
        high_si=numbers[-1],
        series_id=str(head.id),
        series_kind=head.kind,
        series_label=head.label,
        condition_ranges=ranges,
        axis_label=axis.label if axis is not None and xs else None,
        axis_unit=axis.unit if axis is not None and xs else None,
        axis_low=min(xs) if xs else None,
        axis_high=max(xs) if xs else None,
    )


@dataclass(frozen=True)
class SeriesPoints:
    """벌 하나를 펼친 것 — 물성마다 점들(축 차례). `shown < total` 이면 솎았다."""

    series_id: str
    label: str
    total: int
    shown: int
    properties: tuple[PropertyRow, ...]


def series_points(
    db: Session, material_id: uuid.UUID, series_id: uuid.UUID
) -> SeriesPoints | None:
    """지도의 묶인 줄을 **펼친다** — 그 벌의 점을 낱값 줄 모양으로. 이 재료에 이어진 문헌
    재료의 벌이 아니면 `None`(지도에 없던 벌을 이 길로 읽지 않는다).

    점이 `SERIES_POINTS_ON_MAP` 를 넘으면 물성마다 축을 따라 양 끝을 남기고 고르게 솎는다 —
    곡선 전부는 문헌 재료의 「곡선 · 표」 탭에 있다.
    """
    head = db.scalar(
        select(CatalogSeries).where(
            CatalogSeries.id == series_id,
            CatalogSeries.material_id.in_(_linked_catalog(material_id)),
        )
    )
    if head is None:
        return None
    rows = db.execute(
        select(*_CATALOG_COLUMNS)
        .join(CatalogMaterial, CatalogMaterial.id == CatalogValue.material_id)
        .where(CatalogValue.series_id == head.id, *_catalog_filters())
    ).all()
    by_key: dict[str, list[Any]] = defaultdict(list)
    for value in sorted(rows, key=lambda one: _number_at(one, head.x_key) or 0.0):
        by_key[value.property_key].append(value)
    axis = _axis_of(head.x_key, _condition_fields())
    share = max(SERIES_POINTS_ON_MAP // max(len(by_key), 1), 2)
    picked = {
        key: [_catalog_entry(one, axis) for one in _thin(values, share)]
        for key, values in by_key.items()
    }
    return SeriesPoints(
        series_id=str(head.id),
        label=head.label,
        total=len(rows),
        shown=sum(len(entries) for entries in picked.values()),
        properties=_property_rows(db, picked, keep_order=True),
    )


def collect(db: Session, material_id: uuid.UUID) -> Coverage:
    """세 세계를 물성별로 모아 한 장으로."""
    by_property: dict[str, list[Entry]] = defaultdict(list)
    unmapped: dict[str, list[str]] = {}

    # ── 시험으로 잰 값
    measured, unmapped_scalars, from_declared = measured_entries(db, material_id)
    for key, entries in measured.items():
        by_property[key].extend(entries)
    if unmapped_scalars:
        unmapped["scalars"] = unmapped_scalars

    # ── 선언 물성 (재료 층 + 시료 층)
    links = item_links(db)
    unmapped_items: set[str] = set()
    material = db.get(Material, material_id)
    holders: list[tuple[str, str, str, list[dict[str, Any]]]] = []
    if material is not None:
        holders.append(
            (
                "material",
                str(material.id),
                material.record_name,
                material.declared_properties or [],
            )
        )
    for sample in db.scalars(
        select(Sample).where(Sample.material_id == material_id, Sample.deleted_at.is_(None))
    ):
        holders.append(
            ("sample", str(sample.id), sample.record_name, sample.declared_properties or [])
        )
    for ref_kind, ref_id, ref_label, declared in holders:
        for entry in declared:
            item = str(entry.get("item") or "")
            property_key = links.key_of(item, entry.get("scale"))
            if property_key is None:
                if item:
                    unmapped_items.add(item)
                continue
            # 승인한 값은 한 단계 위(ADR 0049) — 등급은 출처와 승인에서 센다.
            tier = declared_approval.tier(entry)
            for point in entry.get("points") or []:
                value = point.get("value_si")
                if not isinstance(value, int | float) or isinstance(value, bool):
                    continue
                # 주파수를 타는 항목(유전율)은 주파수가 조건이다 — 값 검색과 같은 짝
                # (`declared_conditions.POINT_KEY_OF_STANDARD`).
                conditions: dict[str, float] = {}
                for standard, point_key in declared_conditions.POINT_KEY_OF_STANDARD.items():
                    at = point.get(point_key)
                    if isinstance(at, int | float) and not isinstance(at, bool):
                        conditions[standard] = float(at)
                by_property[property_key].append(
                    Entry(
                        origin="internal",
                        tier=tier,
                        value_si=float(value),
                        count=1,
                        spread_si=None,
                        conditions=conditions,
                        method=" · ".join(
                            part
                            for part in (
                                str(entry.get("source") or ""),
                                str(entry.get("reference") or ""),
                            )
                            if part
                        )
                        or None,
                        ref_kind=ref_kind,
                        ref_id=ref_id,
                        ref_label=ref_label,
                    )
                )
    if unmapped_items:
        unmapped["items"] = sorted(unmapped_items)

    # ── 처리에서 재료에 적은 탄성계수를 넣은 결과 — 그 선언 줄이 같은 값을 제 등급으로 든다.
    # 선언을 지웠으면 넣은 숫자만 남는다(카드의 `_modulus_source` 와 같은 규칙).
    for key, entries in from_declared.items():
        if not any(one.origin == "internal" for one in by_property.get(key, [])):
            by_property[key].extend(entries)

    # ── 이어진 문헌 재료의 값 — 곡선 · 산점 한 벌은 한 줄로
    catalog_rows = db.execute(
        select(*_CATALOG_COLUMNS)
        .join(CatalogMaterial, CatalogMaterial.id == CatalogValue.material_id)
        .where(CatalogValue.material_id.in_(_linked_catalog(material_id)), *_catalog_filters())
    ).all()
    in_series: dict[tuple[uuid.UUID, str], list[Any]] = defaultdict(list)
    for value in catalog_rows:
        if value.series_id is None:
            by_property[value.property_key].append(_catalog_entry(value))
        else:
            in_series[(value.series_id, value.property_key)].append(value)
    if in_series:
        heads = {
            one.id: one
            for one in db.scalars(
                select(CatalogSeries).where(
                    CatalogSeries.id.in_({series_id for series_id, _ in in_series})
                )
            )
        }
        fields = _condition_fields()
        for (series_id, key), points in in_series.items():
            head = heads[series_id]
            if head.kind in GROUPED_KINDS:
                axis = _axis_of(head.x_key, fields)
                by_property[key].append(_series_entry(head, points, axis))
            else:
                by_property[key].extend(_catalog_entry(one) for one in points)

    return Coverage(
        material_id=str(material_id),
        properties=_property_rows(db, by_property),
        counts=_counts(db, material_id, by_property),
        unmapped=unmapped,
    )


def _entry_order(one: Entry) -> tuple[int, str, float]:
    return (one.tier, one.origin, one.value_si)


def _property_rows(
    db: Session, by_property: dict[str, list[Entry]], *, keep_order: bool = False
) -> tuple[PropertyRow, ...]:
    """물성마다 이름 · 단위를 붙인다. 줄은 좋은 등급 먼저 — 펼친 점은 축 차례 그대로."""
    keys = sorted(by_property)
    defs = {
        one.key: one
        for one in db.scalars(select(CatalogDefinition).where(CatalogDefinition.key.in_(keys)))
    }
    return tuple(
        PropertyRow(
            key=key,
            name=defs[key].name if key in defs else key,
            si_unit=_si_symbol(defs[key].si_unit) if key in defs else None,
            entries=tuple(
                by_property[key] if keep_order else sorted(by_property[key], key=_entry_order)
            ),
        )
        for key in keys
    )


def _counts(
    db: Session, material_id: uuid.UUID, by_property: dict[str, list[Entry]]
) -> Counts:
    """한 질의로 센다 — 지도 한 장에 셈 네 번을 더 붙이면 그것대로 비용이다."""
    row = db.execute(
        select(
            func.count(func.distinct(Sample.id)),
            func.count(func.distinct(Specimen.id)),
            func.count(func.distinct(TestRun.id)),
            func.count(func.distinct(TestRun.adopted_result_id)),
        )
        .select_from(Sample)
        .outerjoin(Specimen, (Specimen.sample_id == Sample.id) & Specimen.deleted_at.is_(None))
        .outerjoin(
            TestRun, (TestRun.specimen_id == Specimen.id) & TestRun.deleted_at.is_(None)
        )
        .where(Sample.material_id == material_id, Sample.deleted_at.is_(None))
    ).one()
    origins = [entry.origin for entries in by_property.values() for entry in entries]
    return Counts(
        samples=int(row[0] or 0),
        specimens=int(row[1] or 0),
        test_runs=int(row[2] or 0),
        adopted_results=int(row[3] or 0),
        measured=sum(1 for one in origins if one == "measured"),
        internal=sum(1 for one in origins if one == "internal"),
        catalog=sum(1 for one in origins if one == "catalog"),
    )
