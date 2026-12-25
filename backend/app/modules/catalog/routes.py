"""물성 카탈로그 읽기 — **쓰는 길은 API 에 없다.**

카탈로그 데이터는 이관 스크립트(`scripts/import_materialtwin.py`)로만 들어온다
(ADR 0027). 화면에서 값을 만들거나 고칠 수 있으면 「출처+등급이 붙은 채굴
데이터」 라는 성격이 무너진다 — 사내 실측은 시험→처리→카드 경로가 따로 있다.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import ColumnElement, Float, Row, case, cast, exists, func, or_, select
from sqlalchemy.orm import Session

from app import version
from app.database import get_db
from app.modules.accounts.models import User
from app.modules.catalog import (
    batches,
    contribute,
    criteria,
    links,
    local_definitions,
    mapping,
    material_links,
    parameters,
    spans,
)
from app.modules.catalog.models import (
    CatalogBatch,
    CatalogDefinition,
    CatalogLink,
    CatalogMaterial,
    CatalogSeries,
    CatalogSource,
    CatalogValue,
)
from app.modules.catalog.ontology_models import (
    ALIAS_SOURCES,
    LINK_KINDS,
    AliasCandidate,
    PropertyAlias,
    PropertyLink,
)
from app.modules.catalog.schemas import (
    AliasCandidateAccept,
    AliasCandidateOut,
    AliasSuggestionOut,
    AshbyAxisOut,
    AshbyOut,
    AshbyPointOut,
    CatalogBatchBundleIn,
    CatalogBatchDeleteOut,
    CatalogBatchImportOut,
    CatalogBatchOut,
    CatalogBatchWarningOut,
    CatalogCompareCellOut,
    CatalogCompareOut,
    CatalogCompareRowOut,
    CatalogConditionFieldOut,
    CatalogCoverageOut,
    CatalogDefinitionOut,
    CatalogLinkIn,
    CatalogLinkOut,
    CatalogMatchedOut,
    CatalogMaterialCreate,
    CatalogMaterialDetailOut,
    CatalogMaterialOut,
    CatalogMaterialPage,
    CatalogMaterialPreviewOut,
    CatalogParameterSetOut,
    CatalogParameterTermOut,
    CatalogPropertyCreate,
    CatalogPropertyDeprecate,
    CatalogPropertyMigrateIn,
    CatalogPropertyMigrateOut,
    CatalogPropertyPreviewOut,
    CatalogPropertyUpdate,
    CatalogSeriesBriefOut,
    CatalogSeriesColumnOut,
    CatalogSeriesCreate,
    CatalogSeriesCreatedOut,
    CatalogSeriesOut,
    CatalogSeriesPointOut,
    CatalogSeriesPointsOut,
    CatalogSourceOut,
    CatalogSummaryOut,
    CatalogValueCreate,
    CatalogValueCreatedOut,
    CatalogValueOut,
    CatalogValuePreviewOut,
    CriteriaMaterialOut,
    CriteriaModeOut,
    CriteriaModesOut,
    CriteriaOut,
    CriteriaRowOut,
    DeckBuildIn,
    DeckBuiltOut,
    DeckCandidateOut,
    DeckFormatOut,
    DeckMatchIn,
    DeckMatchRowOut,
    DeckSkippedOut,
    LinkCandidateOut,
    LinkCandidatesPageOut,
    MaterialLinkCandidatesOut,
    PropertyAdoptableOut,
    PropertyAliasCreate,
    PropertyAliasOut,
    PropertyCandidateOut,
    PropertyDictionaryEntryOut,
    PropertyDictionaryOut,
    PropertyHitOut,
    PropertyLinkCreate,
    PropertyLinkOut,
    PropertyMappingOut,
    PropertyMappingRowOut,
    PropertyMeasuredOut,
    PropertyResolveOut,
    PropertySearchOut,
    PropertySuggestionOut,
    PropertyUnlinkedItemOut,
    SyntheticCurvePreviewOut,
    SyntheticInputOut,
)
from app.modules.materials.models import Material
from app.modules.vocabulary.models import VocabularyTerm
from app.shared import (
    alias_candidates,
    audit,
    exports,
    permissions,
    property_names,
    property_search,
    representative,
    unit_systems,
)
from app.shared import litdeck as deck_builder
from app.shared.auth import current_user, require_system_admin
from app.shared.errors import AppError, NotFound
from app.shared.pagination import Page, clamp_limit
from app.shared.permissions import (
    editor,
    require_edit,
    visible_material_ids,
    visible_materials,
)
from app.shared.property_search import ValueRange
from app.shared.property_search import value_range as _value_range
from app.shared.text import clean, compare_key
from matcore import export, registry, units
from matcore.export.systems import UnitSystem

router = APIRouter(prefix="/catalog", tags=["catalog"])


@router.get("/summary", response_model=CatalogSummaryOut)
def summary(
    _user: User = Depends(current_user), db: Session = Depends(get_db)
) -> CatalogSummaryOut:
    """전체 규모와 패싯 분포 — 목록 화면의 필터 축이 여기서 나온다."""

    def counted(column: Any) -> dict[Any, int]:
        rows = db.execute(
            select(column, func.count()).select_from(column.class_).group_by(column)
        )
        return {key if key is not None else "": count for key, count in rows}

    domains: dict[str, int] = {
        domain: count
        for domain, count in db.execute(
            select(CatalogDefinition.domain, func.count(CatalogValue.id))
            .join(CatalogValue, CatalogValue.property_key == CatalogDefinition.key)
            .group_by(CatalogDefinition.domain)
        )
    }
    # 목록의 「분야」 거르개는 **재료**를 센다 — 위의 값 수로 적으면 「열 7,859」 를 누르고
    # 재료 1,528종을 받는다.
    materials_by_domain: dict[str, int] = {
        domain: count
        for domain, count in db.execute(
            select(
                CatalogDefinition.domain, func.count(func.distinct(CatalogValue.material_id))
            )
            .join(CatalogValue, CatalogValue.property_key == CatalogDefinition.key)
            .group_by(CatalogDefinition.domain)
        )
    }
    # 제조사는 자유 문장이라 같은 회사가 대소문자만 달리 적혀 있다(「ZEON CORPORATION」 ·
    # 「ZEON Corporation」) — 하나로 센다. 거르기도 같은 규칙이다(`_catalog_filters`).
    manufacturers: dict[str, int] = {
        name: count
        for name, count in db.execute(
            select(func.min(CatalogMaterial.manufacturer), func.count())
            .where(CatalogMaterial.manufacturer.is_not(None))
            .group_by(func.lower(func.trim(CatalogMaterial.manufacturer)))
        )
        if name and name.strip()
    }
    return CatalogSummaryOut(
        materials=db.scalar(select(func.count()).select_from(CatalogMaterial)) or 0,
        values=db.scalar(select(func.count()).select_from(CatalogValue)) or 0,
        sources=db.scalar(select(func.count()).select_from(CatalogSource)) or 0,
        definitions=db.scalar(select(func.count()).select_from(CatalogDefinition)) or 0,
        subsystems=counted(CatalogMaterial.subsystem),
        categories=counted(CatalogMaterial.category),
        domains=domains,
        materials_by_domain=materials_by_domain,
        manufacturers=manufacturers,
        tiers=counted(CatalogValue.quality_tier),
    )


#: 내보낸 파일이 스스로를 설명하는 이름.
EXPORT_KIND = "matnexus.catalog"


@router.get("/export")
def export_catalog(
    q: str | None = Query(default=None),
    subsystem: str | None = Query(default=None),
    category: str | None = Query(default=None),
    manufacturer: str | None = Query(default=None),
    domain: str | None = Query(default=None),
    value_key: str | None = Query(default=None),
    value_unit: str | None = Query(default=None),
    value_min: float | None = Query(default=None),
    value_max: float | None = Query(default=None),
    units: str | None = Query(
        default=None,
        description="값의 단위계. 비우면 mm·N·tonne(ADR 0036) — SI 는 `si`.",
    ),
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """문헌 물성을 **JSON 파일로** 내려준다 — 재료·값·출처를 함께.

    ## 거르는 규칙은 목록과 한 벌이다

    `_catalog_filters` 를 함께 쓴다. 두 곳에 적으면 「화면에서 본 것」 과 「받아 간
    파일」 이 달라지고, 받아 간 쪽이 틀렸다는 것을 알아챌 방법이 없다.

    ## 대표 표시를 붙여 낸다

    같은 물성에 값이 여럿인 것이 이 카탈로그의 성질이다. 대표 표시 없이 값만
    내보내면 받은 사람은 **아무거나 고르게 된다** — `representative` 를 두는
    이유가 바로 그것을 막는 것이라, 상세 화면과 같은 함수로 붙인다.

    ## 크기

    전부 담으면 값 4만여 건에 20MB 안팎이다. 나눠 받게 하지 않는다 — 이어 붙이는
    일을 사람에게 시키면 그 자리에서 빠뜨린다. 좁혀 받고 싶으면 목록과 같은
    조건(`q`·`category`·`subsystem`·`manufacturer`·`domain`·`value_*`)을 준다.

    ## 값은 고른 단위계로 — 기본 mm·N·tonne (ADR 0036)

    `value_num`·`unit` 이 그 계이고, 저장된 값은 `value_si`·`si_unit` 으로 곁에 둔다. 문헌에는
    그 계가 기호를 정해 두지 않은 물리량(저항률·에너지·경도 …)이 많다 — 그것은 받은 그대로
    두고 `kept_units` 에 적는다.
    """
    system = unit_systems.resolve(db, units, code="MNX-CATALOG-0053")
    kept: set[str] = set()
    conditions = _catalog_filters(
        q,
        subsystem,
        category,
        manufacturer=manufacturer,
        domain=domain,
        value_range=_value_range(db, value_key, value_unit, value_min, value_max),
    )
    materials = list(
        db.scalars(select(CatalogMaterial).where(*conditions).order_by(CatalogMaterial.name))
    )
    ids = [one.id for one in materials]

    # **한 번에 읽고 재료별로 나눈다.** 재료마다 물으면 2,663번이 된다.
    grouped: dict[uuid.UUID, list[Any]] = {one: [] for one in ids}
    if ids:
        for row in db.execute(
            select(CatalogValue, CatalogDefinition, CatalogSource)
            .join(CatalogDefinition, CatalogDefinition.key == CatalogValue.property_key)
            .outerjoin(CatalogSource, CatalogSource.id == CatalogValue.source_id)
            .where(CatalogValue.material_id.in_(ids))
            .order_by(CatalogDefinition.domain, CatalogDefinition.key, CatalogValue.mt_id)
        ).all():
            grouped[row[0].material_id].append(row)

    # **출처는 한 번만 적는다.** 3,013개가 값 42,209건에 통째로 박히면 그것만
    # 13MB 다. 같은 논문을 500번 되풀이해 적는 것은 파일을 키우기만 하는 게 아니라,
    # 「출처가 4만 개」 라고 말하는 셈이다 — 출처는 3천 개다.
    sources: dict[str, dict[str, Any]] = {}

    rows_out: list[dict[str, Any]] = []
    for item in materials:
        # 대표 표시는 **한 재료 안에서** 정해진다 — 재료를 섞어 넣으면 남의 값과
        # 견주게 되고, 그러면 대표가 엉뚱하게 붙는다.
        values: list[dict[str, Any]] = []
        for one in _values_out(grouped.get(item.id, [])):
            said = one.model_dump(mode="json")
            found = said.pop("source", None)
            if found:
                sources.setdefault(found["id"], found)
                said["source_id"] = found["id"]
            values.append(_value_in_units(said, system, kept))
        rows_out.append(
            {
                "id": str(item.id),
                "name": item.name,
                "material_code": item.material_code,
                "category": item.category,
                "subsystem": item.subsystem,
                "role": item.role,
                "manufacturer": item.manufacturer,
                "grade": item.grade,
                "material_class": item.material_class,
                "description": item.description,
                "value_count": len(values),
                "values": values,
            }
        )

    payload = {
        "kind": EXPORT_KIND,
        "app_version": version.current(),
        "exported_at": datetime.now(UTC).isoformat(),
        "filters": {
            key: value
            for key, value in (("q", q), ("subsystem", subsystem), ("category", category))
            if value is not None and value != ""
        },
        "count": len(rows_out),
        "value_count": sum(len(one["values"]) for one in rows_out),
        # **숫자를 읽기 전에 볼 자리** — 계와, 그 계로 못 옮겨 그대로 둔 단위.
        "unit_system": unit_systems.describe(system),
        "units_note": UNITS_NOTE,
        "kept_units": sorted(kept),
        # 값의 `source_id` 가 여기를 가리킨다. 값마다 통째로 박지 않는 이유는
        # 위 주석에 있다.
        "sources": list(sources.values()),
        "materials": rows_out,
    }
    return exports.json_file(
        payload, f"matnexus_catalog_{datetime.now(UTC):%Y%m%d}_{system.key}.json", pretty=False
    )


#: 내보낸 파일이 제 단위를 설명하는 한 줄. 재료 내보내기와 같은 말이다.
UNITS_NOTE = (
    "값(`value`·`value_num`·`density`·`spec_thickness`)은 `unit_system` 의 계로 적었고, "
    "이름에 si 가 든 칸(`value_si`·`density_si`)은 저장된 SI 다. `kept_units` 의 단위는 "
    "이 계에 기호가 없어 받은 그대로 뒀다. 모델 파라미터의 항(`parameter_sets`·`term`)은 "
    "자기 단위다."
)


def _value_in_units(
    said: dict[str, Any], system: UnitSystem, kept: set[str]
) -> dict[str, Any]:
    """문헌 값 하나를 고른 계로 — `value_num`·`unit` 이 그 계, `value_si`·`si_unit` 이
    저장된 값이다.

    **모델 파라미터의 한 항(`term`)은 옮기지 않는다** — 그 값은 정의의 단위가 아니라 제
    단위(`term_unit`, 대개 MPa·1/s·K)로 적혀 있어, SI 로 여겨 옮기면 틀린다.
    """
    value, unit = said.get("value_num"), said.get("unit")
    said["value_si"], said["si_unit"] = value, unit
    if value is None or said.get("term"):
        return said
    moved = unit_systems.convert(system, float(value), unit)
    if not moved.converted:
        # 파일에 적힌 표기 그대로 적는다 — 머리의 목록으로 값을 찾을 수 있게.
        if unit:
            kept.add(str(unit))
        return said

    def scaled(number: Any) -> Any:
        """같은 단위의 곁값(불확도·요약)도 같은 계로 — 오프셋 단위는 안 옮기니 선형이다."""
        if not isinstance(number, int | float) or isinstance(number, bool):
            return number
        return unit_systems.convert(system, float(number), unit).value

    said["value_num"], said["unit"] = moved.value, moved.unit
    said["uncertainty"] = scaled(said.get("uncertainty"))
    summary = said.get("summary")
    if isinstance(summary, dict):
        said["summary"] = {
            key: scaled(number) if key in ("median", "min", "max") else number
            for key, number in summary.items()
        }
    return said


def _catalog_filters(
    q: str | None,
    subsystem: str | None,
    category: str | None,
    *,
    manufacturer: str | None = None,
    domain: str | None = None,
    value_range: ValueRange | None = None,
) -> list[ColumnElement[bool]]:
    """목록이 거르는 규칙. **내보내기와 한 벌로 쓴다.**

    두 곳에 적으면 한쪽만 고쳐지고, 그때 「화면에서 본 것」 과 「받아 간 파일」 이
    달라진다 — 받아 간 쪽이 틀렸다는 것을 알아챌 방법이 없다.
    """
    conditions: list[ColumnElement[bool]] = []
    if q:
        # **이름만 보면 긴 이름을 못 찾는다** — 「Ecoflex 00-30 (Smooth-On silicone)」 을
        # 등급 · 제조사로 찾지 못했다(ADR 0068). 등급 · 코드 · 제조사 · 규격명(속성)도 본다.
        pattern = f"%{q}%"
        conditions.append(
            or_(
                CatalogMaterial.name.ilike(pattern),
                CatalogMaterial.grade.ilike(pattern),
                CatalogMaterial.material_code.ilike(pattern),
                CatalogMaterial.manufacturer.ilike(pattern),
                CatalogMaterial.attributes["designation"].astext.ilike(pattern),
            )
        )
    if subsystem is not None:
        # 빈 문자열은 「미분류」 를 뜻한다 — 분류 안 된 것을 찾는 것도 일이다.
        conditions.append(
            CatalogMaterial.subsystem.is_(None)
            if subsystem == ""
            else CatalogMaterial.subsystem == subsystem
        )
    if category:
        conditions.append(CatalogMaterial.category == category)
    if manufacturer and manufacturer.strip():
        # 대소문자 · 앞뒤 공백만 다른 것은 같은 회사다 — 요약의 제조사 수와 같은 규칙.
        conditions.append(
            func.lower(func.trim(CatalogMaterial.manufacturer)) == manufacturer.strip().lower()
        )
    if domain:
        # **그 분야의 값이 하나라도 있는 재료.** 재료에는 분야가 없다 — 물성이 분야를 갖는다.
        conditions.append(
            exists().where(
                CatalogValue.material_id == CatalogMaterial.id,
                CatalogValue.property_key == CatalogDefinition.key,
                CatalogDefinition.domain == domain,
            )
        )
    if value_range is not None:
        conditions.append(
            exists().where(
                CatalogValue.material_id == CatalogMaterial.id, *value_range.clauses()
            )
        )
    return conditions


@router.get("/materials", response_model=CatalogMaterialPage)
def list_materials(
    q: str | None = Query(default=None),
    subsystem: str | None = Query(default=None),
    category: str | None = Query(default=None),
    manufacturer: str | None = Query(default=None, description="대소문자는 안 가린다"),
    domain: str | None = Query(default=None, description="이 분야의 값이 있는 재료만"),
    value_key: str | None = Query(default=None, description="값 범위로 거를 물성 키"),
    value_unit: str | None = Query(default=None, description="범위의 단위 — 필수"),
    value_min: float | None = Query(default=None),
    value_max: float | None = Query(default=None),
    limit: int | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogMaterialPage:
    """카탈로그 재료 목록. 물성 많은 순 — 쓸 것이 많은 재료가 먼저다.

    값 범위로 걸렀으면 재료마다 **걸린 값**(몇 건 · 최소~최대, 물은 단위로)을 함께 싣는다 —
    안 실으면 사람은 왜 이 재료가 섰는지 상세를 하나씩 열어 본다.
    """
    value_range = _value_range(db, value_key, value_unit, value_min, value_max)
    conditions = _catalog_filters(
        q,
        subsystem,
        category,
        manufacturer=manufacturer,
        domain=domain,
        value_range=value_range,
    )

    value_count = (
        select(func.count())
        .select_from(CatalogValue)
        .where(CatalogValue.material_id == CatalogMaterial.id)
        .scalar_subquery()
    )
    base = select(CatalogMaterial, value_count.label("value_count")).where(*conditions)
    total = (
        db.scalar(select(func.count()).select_from(CatalogMaterial).where(*conditions)) or 0
    )
    limit = clamp_limit(limit)
    rows = db.execute(
        base.order_by(value_count.desc(), CatalogMaterial.name).limit(limit).offset(offset)
    ).all()
    matched: dict[uuid.UUID, CatalogMatchedOut] = {}
    if value_range is not None and rows:
        # 한 번에 묻는다 — 재료마다 물으면 한 쪽에 50번이다.
        for material_id, low, high, count in db.execute(
            select(
                CatalogValue.material_id,
                func.min(CatalogValue.value_num),
                func.max(CatalogValue.value_num),
                func.count(),
            )
            .where(
                CatalogValue.material_id.in_([one.id for one, _ in rows]),
                *value_range.clauses(),
            )
            .group_by(CatalogValue.material_id)
        ):
            matched[material_id] = CatalogMatchedOut(
                count=count,
                low=value_range.shown(low),
                high=value_range.shown(high),
                unit=value_range.unit,
            )
    return CatalogMaterialPage(
        total=total,
        limit=limit,
        offset=offset,
        items=[
            CatalogMaterialOut.model_validate(
                {
                    **one.__dict__,
                    "value_count": count,
                    "origin": contribute.origin_of(one),
                    "matched": matched.get(one.id),
                },
                from_attributes=False,
            )
            for one, count in rows
        ],
    )


def _my_material(db: Session, user: User, material_id: uuid.UUID) -> Material:
    """보이는 사내 재료 — 가시 범위(`permissions.visible_materials`)를 지킨다."""
    item = db.scalar(visible_materials(db, user).where(Material.id == material_id))
    if item is None:
        raise NotFound("MNX-CATALOG-0002", "재료를 찾을 수 없습니다.")
    return item


@router.get("/links/{material_id}", response_model=CatalogLinkOut)
def get_link(
    material_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogLinkOut:
    """이 사내 재료의 문헌 연결. **없어도 200 이다** — 비어 있는 상태가 정상이라
    404 로 만들면 화면이 오류와 「아직 없음」 을 구별 못 한다."""
    _my_material(db, user, material_id)
    row = db.execute(
        select(CatalogLink, CatalogMaterial)
        .join(CatalogMaterial, CatalogMaterial.id == CatalogLink.catalog_material_id)
        .where(CatalogLink.material_id == material_id)
    ).first()
    if row is None:
        return CatalogLinkOut()
    _link, linked = row
    count = (
        db.scalar(
            select(func.count())
            .select_from(CatalogValue)
            .where(CatalogValue.material_id == linked.id)
        )
        or 0
    )
    return CatalogLinkOut(
        catalog_material_id=linked.id,
        name=linked.name,
        category=linked.category,
        subsystem=linked.subsystem,
        value_count=count,
    )


@router.put("/links/{material_id}", response_model=CatalogLinkOut)
def put_link(
    material_id: uuid.UUID,
    payload: CatalogLinkIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogLinkOut:
    """연결하거나 바꾼다 — 재료당 하나라 다시 걸면 교체다.

    권한은 재료 편집과 **같은 함수**다(ADR 0035) — 연결이 채택의 기본 대상이 되므로
    아무나 걸면 남의 재료 물성이 엉뚱한 문헌으로 채워진다. 전에는 재료 편집(부서
    멤버)과 규칙이 달라서(부서 관리자), 카탈로그에서 재료를 만들고 연결까지 하면
    재료만 생기고 연결은 막혔다.
    """
    material = _my_material(db, user, material_id)
    require_edit(db, user, material, code="MNX-CATALOG-0003")
    linked = db.get(CatalogMaterial, payload.catalog_material_id)
    if linked is None:
        raise NotFound("MNX-CATALOG-0001", "카탈로그에 없는 재료입니다.")
    row = db.scalar(select(CatalogLink).where(CatalogLink.material_id == material_id))
    before = row.catalog_material_id if row is not None else None
    if row is None:
        db.add(CatalogLink(material_id=material_id, catalog_material_id=linked.id))
    else:
        row.catalog_material_id = linked.id
    audit.record_by_client(
        db,
        action=audit.CATALOG_LINK_SET_BY_CLIENT,
        actor=user,
        target_table="materials",
        target_id=material.id,
        target_label=material.record_name,
        changes={
            "catalog_material_id": {
                "before": str(before) if before is not None else None,
                "after": str(linked.id),
            },
            "catalog_material": linked.name,
        },
    )
    db.commit()
    return get_link(material_id, user, db)


def _candidate_out(one: material_links.Candidate) -> LinkCandidateOut:
    return LinkCandidateOut(
        catalog_material_id=one.catalog_material_id,
        name=one.name,
        category=one.category,
        manufacturer=one.manufacturer,
        subsystem=one.subsystem,
        role=one.role,
        value_count=one.value_count,
        matched_by=one.matched_by,
        matched_on=one.matched_on,
        matched_text=one.matched_text,
    )


@router.get("/links/{material_id}/candidates", response_model=list[LinkCandidateOut])
def get_link_candidates(
    material_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[LinkCandidateOut]:
    """이 사내 재료에 **이을 만한 문헌 재료** — 등급 · 별칭이 코드 · 이름과 같거나 이름이
    그것으로 시작하는 것만(`material_links`). 잇지는 않는다. 이미 이어진 문헌 재료는 뺀다."""
    material = _my_material(db, user, material_id)
    linked = db.scalar(
        select(CatalogLink.catalog_material_id).where(CatalogLink.material_id == material_id)
    )
    found = material_links.for_materials(db, [material])[material.id]
    return [_candidate_out(one) for one in found if one.catalog_material_id != linked]


#: 연결 후보 목록에 한 번에 싣는 재료 수의 기본 · 상한. 재료마다 후보가 다섯까지라
#: 행이 다섯 배다.
LINK_CANDIDATES_DEFAULT = 50
LINK_CANDIDATES_MAX = 200


@router.get("/link-candidates", response_model=LinkCandidatesPageOut)
def list_link_candidates(
    limit: int = Query(LINK_CANDIDATES_DEFAULT, ge=1),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> LinkCandidatesPageOut:
    """**아직 문헌과 안 이어진** 보이는 사내 재료마다 연결 후보. 후보가 있는 재료만 싣는다.

    잇는 것은 사람이 한 건씩 누른다(`PUT /links/{id}`) — 후보가 확실해도 일괄로 잇지 않는다.
    `prefix` 후보에는 열처리 · 충전재가 다른 재료가 섞이고, 연결은 BOM 덱이 문헌 값을 그대로
    가져가는 입구라서다. 확정은 운영에서 한다 — 개발 DB 재료로 이은 것은 운영에 안 간다.
    """
    cap = min(limit, LINK_CANDIDATES_MAX)
    linked = select(CatalogLink.material_id)
    rows = list(
        db.scalars(
            visible_materials(db, user)
            .where(Material.deleted_at.is_(None), Material.id.not_in(linked))
            .order_by(Material.record_name)
        )
    )
    found = material_links.for_materials(db, rows)
    who = editor(db, user)
    with_candidates = [one for one in rows if found[one.id]]
    return LinkCandidatesPageOut(
        items=[
            MaterialLinkCandidatesOut(
                material_id=one.id,
                code=one.code,
                record_name=one.record_name,
                family=one.family,
                category=one.category,
                grade=one.grade,
                alias=one.alias,
                can_edit=who.allows(one),
                candidates=[_candidate_out(each) for each in found[one.id]],
            )
            for one in with_candidates[:cap]
        ],
        unlinked=len(rows),
        with_candidates=len(with_candidates),
    )


@router.delete("/links/{material_id}", status_code=204)
def delete_link(
    material_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    material = _my_material(db, user, material_id)
    require_edit(db, user, material, code="MNX-CATALOG-0003")
    row = db.scalar(select(CatalogLink).where(CatalogLink.material_id == material_id))
    if row is not None:
        db.delete(row)
        db.commit()


#: 비교에 세울 수 있는 재료 수. 그 이상은 표가 옆으로 무너진다(MT 실측 8).
COMPARE_MAX = 8


def _representative_values(
    db: Session, material_ids: list[uuid.UUID], keys: list[str] | None = None
) -> dict[tuple[uuid.UUID, str], CatalogValue]:
    """재료별·물성별 대표값 — 상세 화면과 **같은 선택**이다.

    한 쿼리로 값을 다 받아 재료 단위로 갈라 대표를 고른다 — 재료마다 쿼리를
    치면 Ashby(2,663종)에서 N+1 이 된다.

    산점의 점은 안 읽고 곡선 점은 벌마다 앞선 하나만 넘긴다 — 대표는 같고(ADR 0072), S-N 점
    수천 개 때문에 비교 · Ashby 피로축이 1 초를 넘었다(2026-10-24 실측).

    벌의 점은 **순위에 드는 칸만 읽어** 앞선 점을 고르고 그 점만 객체로 받는다 — 상세와 같은
    방법. 점 5천 개를 ORM 으로 지으면 비교 시간의 절반이었다(2026-10-26).
    """
    where = [CatalogValue.material_id.in_(material_ids), CatalogValue.scatter_point.is_(False)]
    if keys is not None:
        where.append(CatalogValue.property_key.in_(keys))
    loose = list(
        db.scalars(select(CatalogValue).where(*where, CatalogValue.series_id.is_(None)))
    )
    ahead = representative.leaders(
        db.execute(
            select(
                CatalogValue.id,
                CatalogValue.series_id,
                CatalogValue.property_key,
                CatalogValue.conditions,
                CatalogValue.quality_tier,
                CatalogValue.value_num,
                CatalogValue.mt_id,
                CatalogValue.source_missing_at,
                CatalogValue.scatter_point,
            ).where(*where, CatalogValue.series_id.is_not(None))
        ).all(),
        lambda one: one.series_id,
    )
    if ahead:
        loose += db.scalars(
            select(CatalogValue).where(CatalogValue.id.in_([one.id for one in ahead]))
        )
    by_material: dict[uuid.UUID, list[CatalogValue]] = {}
    for value in loose:
        by_material.setdefault(value.material_id, []).append(value)
    out: dict[tuple[uuid.UUID, str], CatalogValue] = {}
    for material_id, values in by_material.items():
        marks = representative.annotate(values)
        for value in values:
            # 변수 값은 항마다 따로 대표가 선다 — 「그 물성의 값」 자리에는 스칼라만.
            if marks[value.id].representative and not representative.is_term(value):
                out[(material_id, value.property_key)] = value
    return out


def _candidate_counts(
    db: Session, material_ids: list[uuid.UUID]
) -> dict[tuple[uuid.UUID, str], int]:
    rows = db.execute(
        select(
            CatalogValue.material_id,
            CatalogValue.property_key,
            # 곡선 한 벌은 후보 하나로 — 상세가 벌마다 앞선 점 하나로 고르는 것과 같다
            # (ADR 0072).
            func.count(func.distinct(func.coalesce(CatalogValue.series_id, CatalogValue.id))),
        )
        .where(
            CatalogValue.material_id.in_(material_ids),
            # 산점의 점은 대표 후보가 아니다(ADR 0068).
            CatalogValue.scatter_point.is_(False),
            # 대표값과 같은 무리만 센다 — 식의 변수 값은 그 칸의 후보가 아니다
            # (`representative.is_term` 의 SQL: `term` 과 한 벌의 표지가 함께 있을 때).
            or_(
                CatalogValue.conditions.is_(None),
                ~representative.term_clause(CatalogValue.conditions),
            ),
        )
        .group_by(CatalogValue.material_id, CatalogValue.property_key)
    )
    return {(material_id, key): count for material_id, key, count in rows}


@router.get("/compare", response_model=CatalogCompareOut)
def compare(
    ids: str = Query(description="쉼표로 이은 카탈로그 재료 id (2~8)"),
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogCompareOut:
    """재료 나란히 보기 — 물성마다 각 재료의 대표값 한 줄.

    **후보 수를 함께 준다.** 칸의 숫자가 N개 중 하나라는 사실 자체가 사용자가
    알아야 할 정보다(상세 화면과 같은 원칙).
    """
    try:
        material_ids = [uuid.UUID(one.strip()) for one in ids.split(",") if one.strip()]
    except ValueError:
        raise AppError(
            "MNX-CATALOG-0006", "재료 id 가 올바르지 않습니다.", status=422
        ) from None
    if not 2 <= len(material_ids) <= COMPARE_MAX:
        raise AppError(
            "MNX-CATALOG-0006",
            f"비교는 2~{COMPARE_MAX}종입니다 — 지금 {len(material_ids)}종.",
            status=422,
        )
    found = {
        one.id: one
        for one in db.scalars(
            select(CatalogMaterial).where(CatalogMaterial.id.in_(material_ids))
        )
    }
    missing = [str(one) for one in material_ids if one not in found]
    if missing:
        raise NotFound("MNX-CATALOG-0001", f"카탈로그에 없는 재료입니다: {', '.join(missing)}")

    reps = _representative_values(db, material_ids)
    counts = _candidate_counts(db, material_ids)
    keys = sorted({key for _, key in reps})
    definitions = {
        one.key: one
        for one in db.scalars(select(CatalogDefinition).where(CatalogDefinition.key.in_(keys)))
    }
    rows = [
        CatalogCompareRowOut(
            property_key=key,
            name=definitions[key].name,
            domain=definitions[key].domain,
            symbol=definitions[key].symbol,
            unit=definitions[key].si_unit,
            cells=[
                (
                    CatalogCompareCellOut(
                        value_num=rep.value_num,
                        value_text=rep.value_text,
                        quality_tier=rep.quality_tier,
                        n_candidates=counts.get((material_id, key), 0),
                        conditions=representative.semantic_conditions(rep.conditions) or None,
                    )
                    if (rep := reps.get((material_id, key))) is not None
                    else CatalogCompareCellOut()
                )
                for material_id in material_ids
            ],
        )
        for key in sorted(keys, key=lambda one: (definitions[one].domain, one))
    ]
    return CatalogCompareOut(
        materials=[
            CatalogMaterialOut.model_validate(
                {
                    **found[one].__dict__,
                    "value_count": 0,
                    "origin": contribute.origin_of(found[one]),
                },
                from_attributes=False,
            )
            for one in material_ids
        ],
        rows=rows,
    )


@router.get("/axes", response_model=list[AshbyAxisOut])
def axes(
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[AshbyAxisOut]:
    """Ashby 축 후보 — 수치값을 가진 재료 수가 많은 물성부터.

    재료 5종 미만인 축은 뺀다 — 점 서넛으로는 지도가 아니라 소음이다.
    """
    rows = db.execute(
        select(
            CatalogValue.property_key,
            func.count(func.distinct(CatalogValue.material_id)),
        )
        .where(CatalogValue.value_num.is_not(None))
        .group_by(CatalogValue.property_key)
        .having(func.count(func.distinct(CatalogValue.material_id)) >= 5)
    ).all()
    definitions = {
        one.key: one
        for one in db.scalars(
            select(CatalogDefinition).where(
                CatalogDefinition.key.in_([key for key, _ in rows])
            )
        )
    }
    return sorted(
        (
            AshbyAxisOut(
                key=key,
                name=definitions[key].name,
                domain=definitions[key].domain,
                unit=definitions[key].si_unit,
                material_count=count,
            )
            for key, count in rows
        ),
        key=lambda one: -one.material_count,
    )


@router.get("/ashby", response_model=AshbyOut)
def ashby(
    x: str = Query(),
    y: str = Query(),
    color: str = Query(default="category", pattern="^(category|subsystem)$"),
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AshbyOut:
    """물성-물성 산점도 — 두 축의 수치 대표값을 다 가진 재료만 점이 된다."""
    definitions = {
        one.key: one
        for one in db.scalars(
            select(CatalogDefinition).where(CatalogDefinition.key.in_([x, y]))
        )
    }
    for key in (x, y):
        if key not in definitions:
            raise NotFound("MNX-CATALOG-0007", f"모르는 물성입니다: {key}")

    material_ids = list(
        db.scalars(
            select(CatalogValue.material_id)
            .where(CatalogValue.property_key.in_([x, y]), CatalogValue.value_num.is_not(None))
            .group_by(CatalogValue.material_id)
            .having(func.count(func.distinct(CatalogValue.property_key)) == 2)
        )
    )
    reps = _representative_values(db, material_ids, keys=[x, y])
    materials = {
        one.id: one
        for one in db.scalars(
            select(CatalogMaterial).where(CatalogMaterial.id.in_(material_ids))
        )
    }
    points = []
    for material_id in material_ids:
        x_rep = reps.get((material_id, x))
        y_rep = reps.get((material_id, y))
        if x_rep is None or y_rep is None:
            continue
        if x_rep.value_num is None or y_rep.value_num is None:
            continue
        one = materials[material_id]
        group = (one.category if color == "category" else one.subsystem) or "미분류"
        points.append(
            AshbyPointOut(
                id=material_id,
                name=one.name,
                group=group,
                x=x_rep.value_num,
                y=y_rep.value_num,
                tier=max(x_rep.quality_tier, y_rep.quality_tier),
            )
        )
    return AshbyOut(
        x_unit=definitions[x].si_unit, y_unit=definitions[y].si_unit, points=points
    )


@router.get("/coverage", response_model=CatalogCoverageOut)
def coverage(
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogCoverageOut:
    """계통-도메인 값 수 격자 — 이 카탈로그가 어디에 두껍고 어디가 비었나."""
    rows = db.execute(
        select(
            CatalogMaterial.subsystem,
            CatalogDefinition.domain,
            func.count(),
        )
        .select_from(CatalogValue)
        .join(CatalogMaterial, CatalogMaterial.id == CatalogValue.material_id)
        .join(CatalogDefinition, CatalogDefinition.key == CatalogValue.property_key)
        .group_by(CatalogMaterial.subsystem, CatalogDefinition.domain)
    ).all()
    cells: dict[str, dict[str, int]] = {}
    for subsystem, domain, count in rows:
        cells.setdefault(subsystem or "", {})[domain] = count
    domains = sorted({domain for _, domain, _ in rows})
    # 값 많은 계통부터 — 미분류("")는 맨 뒤.
    subsystems = sorted(
        cells,
        key=lambda one: (one == "", -sum(cells[one].values())),
    )
    return CatalogCoverageOut(domains=domains, subsystems=subsystems, cells=cells)


@router.post("/deck/match", response_model=list[DeckMatchRowOut])
def deck_match(
    payload: DeckMatchIn,
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[DeckMatchRowOut]:
    """BOM 붙여넣기 → 줄마다 문헌 재료 후보. **고르는 것은 사람이다.**"""
    try:
        lines = deck_builder.parse_lines(payload.text)
    except export.ExportError as refused:
        raise AppError("MNX-CATALOG-0004", str(refused), status=422) from refused
    return [
        DeckMatchRowOut(
            query=line.query,
            mid=line.mid,
            candidates=[
                DeckCandidateOut(
                    id=one.id,
                    name=one.name,
                    category=one.category,
                    value_count=count,
                    score=score,
                )
                for one, count, score in deck_builder.candidates(db, line.query)
            ],
        )
        for line in lines
    ]


@router.get("/deck/formats", response_model=list[DeckFormatOut])
def deck_formats(
    _user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[DeckFormatOut]:
    """문헌 재료로 낼 수 있는 형식 — **카드 내보내기와 같은 목록**(코드판 + 해석용 물성
    정의, 사용 중단 제외)에서 문헌이 채울 수 있는 물성만 요구하는 것.

    전에는 `dyna_elastic`·`dyna_thermal` 둘이 화면과 서버에 따로 박혀 있었다. 지금은
    판정이라 새 형식·새 정의가 저절로 따라온다. 곡선이 필요한 형식은 여기 없다 — 문헌
    값에는 곡선이 없다(BOM 덱의 「곡선 합성」 은 따로).
    """
    return [
        DeckFormatOut(
            key=one.key,
            label=one.label,
            solver=deck_builder.solver_of(one),
            extension=one.extension,
            describe=one.describe,
        )
        for one in deck_builder.literature_formats(db)
    ]


@router.post("/deck/build", response_model=DeckBuiltOut)
def deck_build(
    payload: DeckBuildIn,
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeckBuiltOut:
    """확정된 목록 → 솔버 덱 한 파일. 문헌 값은 사내 물성 매핑을 거쳐 실리고, 쓰인 값마다
    출처 각주가 덱 머리에 들어간다. 모자란 재료는 거르지 않고 알린다."""
    try:
        built = deck_builder.build(
            db,
            [(item.mid, item.catalog_material_id) for item in payload.items],
            payload.format,
            payload.units,
        )
    except export.ExportError as refused:
        raise AppError("MNX-CATALOG-0005", str(refused), status=422) from refused
    target = built.target
    assert target is not None
    units_key = payload.units or unit_systems.DEFAULT
    return DeckBuiltOut(
        filename=f"matnexus_catalog{target.suffix}_{units_key}.{target.extension}",
        text=built.text,
        material_count=built.material_count,
        solver=deck_builder.solver_of(target),
        skipped=[
            DeckSkippedOut(mid=one.mid, name=one.name, missing=list(one.missing))
            for one in built.skipped
        ],
        notes=list(built.notes),
    )


def _term_name(raw: object) -> str | None:
    """항 이름. **숫자로 들어온 것도 이름으로 받는다.**

    대개 `A`·`h0`·`Rp0.2` 같은 글자인데, Ogden 초탄성처럼 **항 번호가 곧 이름**인
    모델에서는 `1`·`2` 로 들어온다(실측 2026-09-10: 4,453건 중 4건). 그것을 막으면
    그 재료는 상세 화면도 500 이 난다 — 내보내기를 만들다 드러났다.

    숫자를 글자로 바꾸는 것이지 값을 지어내는 것이 아니다. 항 이름은 애초에
    사람이 읽는 딱지라, `1` 과 `"1"` 은 같은 뜻이다.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        return raw
    if isinstance(raw, int | float):
        # 1.0 을 "1.0" 으로 적으면 화면과 검색이 갈린다 — 정수는 정수로 적는다.
        return str(int(raw)) if float(raw).is_integer() else str(raw)
    return str(raw)


def _values_out(
    rows: Sequence[Row[tuple[CatalogValue, CatalogDefinition, CatalogSource]]],
    creators: dict[uuid.UUID, str] | None = None,
    *,
    hide_points_of: Collection[uuid.UUID] = (),
) -> list[CatalogValueOut]:
    """문헌 값들을 **대표 표시까지 붙여** 낸다. 상세와 내보내기가 한 벌로 쓴다.

    대표 표시를 빼고 값만 내보내면, 받은 사람은 같은 물성의 값 여럿 중에서
    **아무거나 고르게 된다** — 이 카탈로그가 `representative` 를 두는 이유가
    바로 그것을 막는 것이다.

    `hide_points_of` 의 벌에 든 점은 **대표를 고르는 데는 쓰고 내지는 않는다** — 대표로 뽑힌
    점만 낸다(ADR 0072). 빼고 고르면 상세의 대표가 비교 · 덱의 대표와 갈린다. 상세는 벌마다
    앞선 점 하나만 넘긴다(`representative.leaders`).
    """
    # 같은 물성의 후보들 중 대표를 고르고 — 진 후보는 이유와 함께 그대로 낸다.
    marks = representative.annotate([value for value, _, _ in rows])
    if hide_points_of:
        hidden = set(hide_points_of)
        rows = [
            row
            for row in rows
            if row[0].series_id not in hidden or marks[row[0].id].representative
        ]
    # 무리 안에서 대표가 먼저 서도록 정렬만 바꾼다(도메인·키 차례는 유지).
    rows = sorted(
        rows,
        key=lambda row: (
            row[1].domain,
            row[1].key,
            0 if marks[row[0].id].representative else 1,
            # 직접 넣은 값(mt_id 없음)은 이관해 온 값 뒤에.
            row[0].mt_id if row[0].mt_id is not None else float("inf"),
        ),
    )

    values = [
        CatalogValueOut(
            id=value.id,
            property_key=value.property_key,
            property_name=definition.name,
            domain=definition.domain,
            symbol=definition.symbol,
            value_num=value.value_num,
            value_text=value.value_text,
            unit=value.unit,
            term=_term_name((value.conditions or {}).get(parameters.TERM)),
            term_unit=(value.conditions or {}).get(parameters.UNIT_OF_TERM),
            formula_term=representative.is_term(value),
            uncertainty=value.uncertainty,
            conditions=value.conditions,
            method=value.method,
            quality_tier=value.quality_tier,
            source=(
                CatalogSourceOut.model_validate(source, from_attributes=True)
                if source is not None
                else None
            ),
            source_detail=value.source_detail,
            notes=value.notes,
            representative=marks[value.id].representative,
            n_candidates=marks[value.id].n_candidates,
            separated_by=marks[value.id].separated_by,
            bound=marks[value.id].bound,
            distinguishing=marks[value.id].distinguishing,
            summary=marks[value.id].summary,
            origin=contribute.origin_of(value),
            source_missing_at=value.source_missing_at,
            created_by=(creators or {}).get(value.created_by_id)
            if value.created_by_id
            else None,
            series_id=value.series_id,
            source_id=value.source_id,
        )
        for value, definition, source in rows
    ]
    return values


@router.get("/materials/{material_id}", response_model=CatalogMaterialDetailOut)
def get_material(
    material_id: uuid.UUID,
    source_once: bool = Query(
        default=False,
        description="참이면 출처를 맨 위 `sources` 에 한 번씩, 값 · 벌에는 `source_id` 만",
    ),
    series_brief: bool = Query(
        default=False,
        description=(
            "참이면 벌 머리를 셈에 쓰는 칸만 `series_brief` 에 — 이름 · 메모 · 조건은 "
            "`GET /catalog/materials/{id}/series` 로 쪽마다"
        ),
    ),
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogMaterialDetailOut:
    """재료 하나의 모든 물성값 — 값·조건·등급·출처가 한 줄이다.

    **후보를 숨기지 않는다.** 같은 물성에 값이 여럿이면 전부 준다 — 어느 것을
    대표로 볼지는 화면(다음 단계)이 이유와 함께 보여 준다.

    **곡선 · 산점의 점은 싣지 않는다**(ADR 0072) — 대표로 뽑힌 곡선 점만 온다. 점마다
    출처 · 조건 · 갈리는 조건을 되풀이해 실어, 점 9,105개인 재료(Ti-6Al-4V L-PBF)가
    16 MB · 1.6 초였다(2026-10-24 실측). 점은 `GET /catalog/series/{id}/points`.

    **`source_once=true` 면 출처를 한 번만 싣는다**(ADR 0073) — 출처 3종이 값 · 벌 1,200개에
    되풀이돼 2.1 MB 의 490 KB 였다. 안 주면 지금 모양 그대로다(바깥에서 읽는 쪽이 깨지지 않게).

    **`series_brief=true` 면 벌 머리를 셈에 쓰는 칸만 싣는다**(ADR 0073 후속) — 벌 555개의
    머리가 872 KB 였고 절반이 메모 · 조건이었다. 화면은 벌을 보일 때 머리를 쪽으로 받는다.
    """
    item = db.get(CatalogMaterial, material_id)
    if item is None:
        raise NotFound("MNX-CATALOG-0001", "카탈로그에 없는 재료입니다.")

    series = list(
        db.scalars(
            select(CatalogSeries)
            .where(CatalogSeries.material_id == item.id)
            .order_by(CatalogSeries.created_at, CatalogSeries.id)
        )
    )
    curves = [one.id for one in series if one.kind == "curve"]
    joined = (
        select(CatalogValue, CatalogDefinition, CatalogSource)
        .join(CatalogDefinition, CatalogDefinition.key == CatalogValue.property_key)
        .outerjoin(CatalogSource, CatalogSource.id == CatalogValue.source_id)
    )
    rows = list(
        db.execute(
            joined.outerjoin(CatalogSeries, CatalogSeries.id == CatalogValue.series_id)
            .where(
                CatalogValue.material_id == item.id,
                # 낱값과 계수 묶음의 항만 — 곡선 · 산점의 점은 아래에서.
                or_(CatalogSeries.kind.is_(None), CatalogSeries.kind == "parameter_set"),
            )
            .order_by(CatalogDefinition.domain, CatalogDefinition.key, CatalogValue.mt_id)
        ).all()
    )
    if curves:
        # **곡선 점은 벌마다 앞선 점 하나만 대표 후보로** — 그 점이 대표면 그것만 실린다.
        # 순위에 드는 칸만 읽는다(점 5,051개를 ORM 으로 지으면 그것이 시간의 절반이었다).
        # 산점의 점은 대표가 될 수 없어(ADR 0068) 아예 안 읽는다.
        ahead = representative.leaders(
            db.execute(
                select(
                    CatalogValue.id,
                    CatalogValue.series_id,
                    CatalogValue.property_key,
                    CatalogValue.conditions,
                    CatalogValue.quality_tier,
                    CatalogValue.value_num,
                    CatalogValue.mt_id,
                    CatalogValue.source_missing_at,
                    CatalogValue.scatter_point,
                ).where(CatalogValue.series_id.in_(curves))
            ).all(),
            lambda one: one.series_id,
        )
        rows += db.execute(joined.where(CatalogValue.id.in_([one.id for one in ahead]))).all()
    creators = contribute.creator_names(
        db,
        {value.created_by_id for value, _, _ in rows if value.created_by_id}
        | ({item.created_by_id} if item.created_by_id else set())
        | {one.created_by_id for one in series if one.created_by_id},
    )
    values = _values_out(rows, creators, hide_points_of=curves)
    heads = _series_out(db, series, creators)
    sources: dict[uuid.UUID, CatalogSourceOut] = {}
    if source_once:
        holders: list[CatalogValueOut | CatalogSeriesOut] = [*values, *heads]
        for one in holders:
            if one.source is not None:
                sources.setdefault(one.source.id, one.source)
                one.source = None
    brief: list[CatalogSeriesBriefOut] = []
    if series_brief:
        brief = [CatalogSeriesBriefOut.model_validate(one.model_dump()) for one in heads]
        heads = []
    return CatalogMaterialDetailOut(
        id=item.id,
        name=item.name,
        material_code=item.material_code,
        category=item.category,
        description=item.description,
        subsystem=item.subsystem,
        role=item.role,
        manufacturer=item.manufacturer,
        material_class=item.material_class,
        grade=item.grade,
        attributes=item.attributes,
        origin=contribute.origin_of(item),
        source_missing_at=item.source_missing_at,
        created_by=creators.get(item.created_by_id) if item.created_by_id else None,
        values=values,
        series=heads,
        series_brief=brief,
        sources=list(sources.values()),
    )


#: 벌 머리 한 쪽의 상한 — 화면은 20벌씩 받는다.
SERIES_PAGE_MAX = 100

#: 쪽으로 받는 벌의 묶음 — 점이 상세에 안 실리는 곡선 · 산점, 그리고 계수 묶음.
SERIES_KINDS = {"points": ("curve", "scatter"), "parameter_set": ("parameter_set",)}


@router.get("/materials/{material_id}/series", response_model=Page[CatalogSeriesOut])
def list_material_series(
    material_id: uuid.UUID,
    kind: str = Query(
        default="points",
        pattern="^(points|parameter_set)$",
        description="`points`(곡선 · 산점) · `parameter_set`(계수 묶음)",
    ),
    limit: int = Query(default=20, ge=1, le=SERIES_PAGE_MAX),
    offset: int = Query(default=0, ge=0),
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Page[CatalogSeriesOut]:
    """이 재료의 **벌 머리를 쪽으로** — 이름 · 메모 · 조건 · 출처까지(ADR 0073 후속).

    상세(`series_brief=true`)는 셈에 쓰는 칸만 싣고, 화면은 벌을 보일 때 이것을 부른다. 차례는
    상세와 같다(넣은 차례).
    """
    if db.get(CatalogMaterial, material_id) is None:
        raise NotFound("MNX-CATALOG-0001", "카탈로그에 없는 재료입니다.")
    where = (
        CatalogSeries.material_id == material_id,
        CatalogSeries.kind.in_(SERIES_KINDS[kind]),
    )
    total = int(db.scalar(select(func.count()).select_from(CatalogSeries).where(*where)) or 0)
    rows = list(
        db.scalars(
            select(CatalogSeries)
            .where(*where)
            .order_by(CatalogSeries.created_at, CatalogSeries.id)
            .offset(offset)
            .limit(limit)
        )
    )
    creators = contribute.creator_names(
        db, {one.created_by_id for one in rows if one.created_by_id}
    )
    return Page[CatalogSeriesOut](
        items=_series_out(db, rows, creators), total=total, limit=limit, offset=offset
    )


# --- 직접 넣기 -----------------------------------------------------------------
#
# MaterialTwin 에 없는 물성·재료·값을 여기서 넣는다(2026-09-12). 규칙은 `contribute.py`.


def _definition_out(db: Session, one: CatalogDefinition) -> CatalogDefinitionOut:
    names = contribute.creator_names(db, {one.created_by_id} if one.created_by_id else set())
    return CatalogDefinitionOut(
        key=one.key,
        name=one.name,
        domain=one.domain,
        symbol=one.symbol,
        si_unit=one.si_unit,
        value_type=one.value_type,
        description=one.description,
        test_standard=one.test_standard,
        condition_axes=one.condition_axes,
        origin=contribute.origin_of(one),
        created_by=names.get(one.created_by_id) if one.created_by_id else None,
        deprecated=one.deprecated,
        superseded_by=one.superseded_by,
        deprecation_note=one.deprecation_note,
        is_span=spans.is_span(one.key),
    )


@router.patch("/properties/{property_key}", response_model=CatalogDefinitionOut)
def update_property(
    property_key: str,
    payload: CatalogPropertyUpdate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogDefinitionOut:
    """물성의 **정의문**을 고친다(ADR 0050). **자료 관리자 · 시스템 관리자만** —
    허브 키의 뜻은 사내 항목 · 다른 시스템 · AI 가 함께 읽는다. 카드 확정과 같은 「검토의 뜻이
    있는 일」 이다(ADR 0035 D4).

    고친 정의문은 배포가 안 덮는다 — 씨앗이 마지막으로 쓴 글과 달라지기 때문이다
    (`catalog/descriptions.py`). 원본 이관도 빈 정의문으로 안 덮는다.
    """
    permissions.require_steward(user, code="MNX-CATALOG-0054", what="물성 정의문 고치기")
    definition = db.scalar(
        select(CatalogDefinition).where(CatalogDefinition.key == property_key)
    )
    if definition is None:
        raise NotFound("MNX-CATALOG-0038", "없는 물성입니다.")
    data = payload.model_dump(exclude_unset=True)
    if "description" in data:
        before = definition.description
        after = (data["description"] or "").strip() or None
        if after != before:
            definition.description = after
            # **허브 키의 뜻이 바뀐 일**이라 사람이 해도 남긴다 — 사전을 받아 간 쪽이
            # 「언제부터 이 키의 뜻이 이렇게 적혔나」 를 물을 때 이 기록뿐이다.
            audit.record(
                db,
                action=audit.CATALOG_PROPERTY_DESCRIBED,
                actor=user,
                target_table="catalog_definitions",
                target_id=definition.id,
                target_label=f"{definition.name} ({definition.key})",
                changes={"description": {"before": before, "after": after}},
            )
    db.commit()
    return _definition_out(db, definition)


@router.post("/properties/{property_key}/deprecate", response_model=CatalogDefinitionOut)
def deprecate_property(
    property_key: str,
    payload: CatalogPropertyDeprecate,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> CatalogDefinitionOut:
    """키를 **폐기한다 — 지우지 않는다.** 값·매핑이 걸렸거나 사전이 이미 나간 키를
    물리는 길이다. 새 값을 못 달고, 채우기에서 빠지고, 이름 풀기에서 뒤로 밀리며
    후속 키를 함께 알려 준다. 사전에 `deprecated`·`superseded_by` 로 실린다.

    되돌릴 수 있어(아래 `undeprecate`) AI 가 한 것만 남긴다."""
    definition = contribute.deprecate_property(
        db, property_key, superseded_by=payload.superseded_by, note=payload.note
    )
    audit.record_by_client(
        db,
        action=audit.CATALOG_PROPERTY_DEPRECATED_BY_CLIENT,
        actor=user,
        target_table="catalog_definitions",
        target_id=definition.id,
        target_label=definition.key,
        changes={"superseded_by": payload.superseded_by},
        reason=payload.note,
    )
    db.commit()
    return _definition_out(db, definition)


@router.post("/properties/{property_key}/migrate", response_model=CatalogPropertyMigrateOut)
def migrate_property(
    property_key: str,
    payload: CatalogPropertyMigrateIn,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> CatalogPropertyMigrateOut:
    """폐기된 키에 걸린 값·매핑·별칭을 후속 키로 옮긴다 — **미리보기가 기본이다.**

    직접 넣은 값만 옮긴다. 이관해 온 값은 원본이 정본이라 못 옮긴다(다시 이관하면
    돌아온다). 단위가 다르면 같은 차원일 때만 환산한다.
    """
    plan = contribute.migrate_property(
        db, property_key, to=payload.to, dry_run=payload.dry_run
    )
    if not payload.dry_run:
        # **옮긴 일은 사람이 해도 남긴다** — 되돌릴 수 없고, 값이 원래 어느 키에 있었는지가
        # 이 기록에만 남는다.
        audit.record(
            db,
            action=audit.CATALOG_PROPERTY_MIGRATED,
            actor=user,
            target_table="catalog_definitions",
            target_id=db.scalar(
                select(CatalogDefinition.id).where(CatalogDefinition.key == plan.from_key)
            ),
            target_label=f"{plan.from_key} → {plan.to_key}",
            changes={
                "to": plan.to_key,
                "values": plan.values,
                "links": plan.links,
                "aliases": plan.aliases,
                "converted": plan.converted,
            },
        )
        db.commit()
    return CatalogPropertyMigrateOut(
        from_key=plan.from_key,
        to_key=plan.to_key,
        dry_run=payload.dry_run,
        values=plan.values,
        values_imported=plan.values_imported,
        links=plan.links,
        aliases=plan.aliases,
        converted=plan.converted,
    )


@router.delete("/properties/{property_key}/deprecate", response_model=CatalogDefinitionOut)
def undeprecate_property(
    property_key: str,
    _user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> CatalogDefinitionOut:
    """폐기를 되돌린다."""
    definition = contribute.undeprecate_property(db, property_key)
    db.commit()
    return _definition_out(db, definition)


@router.post("/properties/preview", response_model=CatalogPropertyPreviewOut)
def preview_property(
    payload: CatalogPropertyCreate,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> CatalogPropertyPreviewOut:
    """만들기 전에 **만들 때와 같은 검사**를 돌린다(2026-10-20) — 생성 코드를 그대로 돌리고
    되돌린다.

    검사를 두 벌로 두면 언젠가 어긋난다. AI 의 미리보기가 서버에 묻지 않아, 미리보기는 통과하고
    실제 생성에서 단위로 거절되는 일이 있었다(사용자 보고).
    """
    try:
        definition = contribute.create_property(db, payload, user)
        return CatalogPropertyPreviewOut(
            key=definition.key,
            name=definition.name,
            domain=definition.domain,
            si_unit=definition.si_unit,
            scale=bool(definition.si_unit)
            and units.canonical(definition.si_unit or "") is None,
            symbol=definition.symbol,
        )
    finally:
        db.rollback()


@router.post("/properties", response_model=CatalogDefinitionOut, status_code=201)
def create_property(
    payload: CatalogPropertyCreate,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> CatalogDefinitionOut:
    """문헌 물성 정의를 만든다 — 키는 `local.<domain>.<slug>`.

    시스템 관리자만. 정의는 모든 부서의 검색·매핑·사전에 걸리고, 키는 한 번 나가면
    못 바꾼다. 이름·별칭이 같은 물성이 이미 있으면 그 키를 알려 주고 거절한다(409).
    """
    definition = contribute.create_property(db, payload, user)
    db.flush()
    audit.record_by_client(
        db,
        action=audit.CATALOG_PROPERTY_CREATED_BY_CLIENT,
        actor=user,
        target_table="catalog_definitions",
        target_id=definition.id,
        target_label=definition.key,
    )
    db.commit()
    return _definition_out(db, definition)


@router.delete("/properties/{property_key}", status_code=204)
def delete_property(
    property_key: str,
    _user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> Response:
    """직접 만든 정의만, 값·매핑·별칭이 하나도 없을 때만 지운다."""
    contribute.delete_property(db, property_key)
    db.commit()
    return Response(status_code=204)


@router.post("/materials", response_model=CatalogMaterialOut, status_code=201)
def create_catalog_material(
    payload: CatalogMaterialCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogMaterialOut:
    """카탈로그 재료를 만든다 — 문헌상의 등급·제품이지 사내 lot 이 아니다.

    같은 이름이 이미 있으면 그 id 를 알려 주고 거절한다(409) — 값은 그 재료에 더한다.
    """
    material = contribute.create_material(db, payload, user)
    db.flush()
    audit.record_by_client(
        db,
        action=audit.CATALOG_MATERIAL_CREATED_BY_CLIENT,
        actor=user,
        target_table="catalog_materials",
        target_id=material.id,
        target_label=material.name,
    )
    db.commit()
    db.refresh(material)  # commit 이 속성을 비운다 — __dict__ 로 읽으려면 다시 채워야 한다
    return CatalogMaterialOut.model_validate(
        {**material.__dict__, "value_count": 0, "origin": "local"}, from_attributes=False
    )


@router.post("/materials/preview", response_model=CatalogMaterialPreviewOut)
def preview_catalog_material(
    payload: CatalogMaterialCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogMaterialPreviewOut:
    """재료를 만들기 전에 **만들 때와 같은 검사**를 돌리고 되돌린다(ADR 0068). 이름 낱말이
    겹치는 기존 재료를 함께 준다 — 운영에서 잘못 만든 재료는 MCP 로 못 지운다."""
    similar = contribute.similar_materials(db, payload.name)
    try:
        material = contribute.create_material(db, payload, user)
        out = CatalogMaterialPreviewOut(
            name=material.name,
            category=material.category,
            attributes=material.attributes,
            similar=[_material_brief(one) for one in similar],
        )
    finally:
        db.rollback()
    return out


def _material_brief(row: CatalogMaterial) -> CatalogMaterialOut:
    return CatalogMaterialOut(
        id=row.id,
        name=row.name,
        material_code=row.material_code,
        category=row.category,
        origin=contribute.origin_of(row),
        subsystem=row.subsystem,
        role=row.role,
        manufacturer=row.manufacturer,
        material_class=row.material_class,
        grade=row.grade,
        source_missing_at=row.source_missing_at,
    )


@router.delete("/materials/{material_id}", status_code=204)
def delete_catalog_material(
    material_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """직접 만든 재료만(넣은 사람·관리자), 값·연결이 없을 때만."""
    contribute.delete_material(db, material_id, user)
    db.commit()
    return Response(status_code=204)


@router.post("/materials/{material_id}/values/preview", response_model=CatalogValuePreviewOut)
def preview_catalog_value(
    material_id: uuid.UUID,
    payload: CatalogValueCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogValuePreviewOut:
    """넣기 전에 **넣을 때와 같은 검사**를 돌린다(2026-10-20) — 단위 환산 · 눈금 일치 · 출처 ·
    등급. 넣는 코드를 그대로 돌리고 되돌린다(두 벌이면 어긋난다)."""
    try:
        row, converted = contribute.create_value(db, material_id, payload, user)
        definition = db.scalar(
            select(CatalogDefinition).where(CatalogDefinition.key == row.property_key)
        )
        return CatalogValuePreviewOut(
            property_key=row.property_key,
            property_name=definition.name if definition else row.property_key,
            value_num=row.value_num,
            value_text=row.value_text,
            unit=row.unit,
            uncertainty=row.uncertainty,
            converted=converted,
            warnings=_value_warnings(db, row.property_key, payload),
        )
    finally:
        db.rollback()


def _value_warnings(
    db: Session, property_key: str, payload: CatalogValueCreate
) -> list[CatalogBatchWarningOut]:
    """적은 조건 칸 가운데 목록 밖의 이름 — 반입 묶음과 같은 판정(ADR 0071)."""
    return batches.condition_warnings(
        db, [(property_key, [property_key], payload.conditions or {})]
    )


@router.post(
    "/materials/{material_id}/values", response_model=CatalogValueCreatedOut, status_code=201
)
def create_catalog_value(
    material_id: uuid.UUID,
    payload: CatalogValueCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogValueCreatedOut:
    """문헌 값 하나를 넣는다 — **값 · 단위 · 조건 · 방법 · 등급 · 출처가 한 몸이다.**

    단위는 정의의 단위로 환산해 저장한다(같은 차원일 때만). 출처 없는 값은 안 받는다.
    computed·estimated 는 tier 4 여야 하고, tier 4 는 가정값 표지가 붙는다.
    """
    row, converted = contribute.create_value(db, material_id, payload, user)
    db.flush()
    warnings = _value_warnings(db, row.property_key, payload)
    # **AI 가 넣은 문헌 값은 남긴다.** 출처가 붙어도 「그 출처에 정말 그 값이 있나」 는 사람이
    # 확인할 일이고, 그 확인이 필요한 값을 여기서 고른다(등록자 칸은 토큰 주인이다).
    audit.record_by_client(
        db,
        action=audit.CATALOG_VALUE_ADDED_BY_CLIENT,
        actor=user,
        target_table="catalog_values",
        target_id=row.id,
        target_label=_value_label(db, row),
        changes={"tier": row.quality_tier, "method": row.method},
    )
    db.commit()
    got = db.execute(
        select(CatalogValue, CatalogDefinition, CatalogSource)
        .join(CatalogDefinition, CatalogDefinition.key == CatalogValue.property_key)
        .outerjoin(CatalogSource, CatalogSource.id == CatalogValue.source_id)
        .where(CatalogValue.id == row.id)
    ).all()
    creators = contribute.creator_names(db, {user.id})
    return CatalogValueCreatedOut(
        value=_values_out(got, creators)[0], converted=converted, warnings=warnings
    )


@router.delete("/values/{value_id}", status_code=204)
def delete_catalog_value(
    value_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """직접 넣은 값만(넣은 사람·관리자). 이관해 온 값은 원본이 정본이다.

    **지운 일은 사람이 해도 남긴다** — 되살릴 수 없고, 그 값이 이미 덱에 실렸을 수 있다.
    이름은 지우기 전에 읽어 둔다(지우고 나면 무엇이었는지 알 길이 없다)."""
    row = db.get(CatalogValue, value_id)
    label = _value_label(db, row) if row is not None else str(value_id)
    before: dict[str, Any] = {}
    if row is not None:
        before = {
            "value": row.value_num if row.value_num is not None else row.value_text,
            "unit": row.unit,
        }
    contribute.delete_value(db, value_id, user)
    audit.record(
        db,
        action=audit.CATALOG_VALUE_DELETED,
        actor=user,
        target_table="catalog_values",
        target_id=value_id,
        target_label=label,
        changes=before,
    )
    db.commit()
    return Response(status_code=204)


# --- 이어진 값 한 벌 (ADR 0067) -------------------------------------------------


def _series_out(
    db: Session, rows: Sequence[CatalogSeries], creators: dict[uuid.UUID, str] | None = None
) -> list[CatalogSeriesOut]:
    """묶음 머리들 — 열의 이름 · 단위와 열마다 점 수 · 값 범위, 축 범위까지.

    점은 상세에 안 실리므로(ADR 0072) 요약 화면이 쓸 수 · 범위를 여기서 센다.
    """
    if not rows:
        return []
    keys = {key for row in rows for key in row.columns or []}
    definitions = {
        one.key: one
        for one in db.scalars(select(CatalogDefinition).where(CatalogDefinition.key.in_(keys)))
    }
    sources = {
        one.id: one
        for one in db.scalars(
            select(CatalogSource).where(
                CatalogSource.id.in_({row.source_id for row in rows if row.source_id})
            )
        )
    }
    batches = {
        one.id: one.key
        for one in db.scalars(
            select(CatalogBatch).where(
                CatalogBatch.id.in_({row.batch_id for row in rows if row.batch_id})
            )
        )
    }
    # 축 값은 점의 조건 칸에 있고 칸 이름(x_key)은 벌마다 다르다 — 벌을 이어 그 칸을 읽는다.
    # 숫자가 아닌 축 값은 NULL 로 — 캐스트가 터지지 않게 `CASE` 로 먼저 본다.
    x = case(
        (
            func.jsonb_typeof(CatalogValue.conditions.op("->")(CatalogSeries.x_key))
            == "number",
            cast(CatalogValue.conditions.op("->>")(CatalogSeries.x_key), Float),
        ),
        else_=None,
    )
    #: 벌 → 열 → (점 수, 값 최소, 값 최대, 축 최소, 축 최대)
    stats: dict[uuid.UUID, dict[str, tuple[int, Any, Any, Any, Any]]] = {}
    for series_id, key, count, low, high, x_low, x_high in db.execute(
        select(
            CatalogValue.series_id,
            CatalogValue.property_key,
            func.count(),
            func.min(CatalogValue.value_num),
            func.max(CatalogValue.value_num),
            func.min(x),
            func.max(x),
        )
        .join(CatalogSeries, CatalogSeries.id == CatalogValue.series_id)
        .where(CatalogValue.series_id.in_([row.id for row in rows]))
        .group_by(CatalogValue.series_id, CatalogValue.property_key)
    ).all():
        stats.setdefault(series_id, {})[key] = (int(count), low, high, x_low, x_high)
    out: list[CatalogSeriesOut] = []
    for row in rows:
        source = sources.get(row.source_id) if row.source_id else None
        mine = stats.get(row.id, {})
        x_lows = [one[3] for one in mine.values() if one[3] is not None]
        x_highs = [one[4] for one in mine.values() if one[4] is not None]
        columns = []
        for key in row.columns or []:
            definition = definitions.get(key)
            count, low, high, _, _ = mine.get(key, (0, None, None, None, None))
            columns.append(
                CatalogSeriesColumnOut(
                    property_key=key,
                    property_name=definition.name if definition else key,
                    unit=definition.si_unit if definition else None,
                    domain=definition.domain if definition else None,
                    symbol=definition.symbol if definition else None,
                    count=count,
                    low=low,
                    high=high,
                )
            )
        out.append(
            CatalogSeriesOut(
                id=row.id,
                kind=row.kind,
                label=row.label,
                x_key=row.x_key,
                x_unit=contribute.X_AXIS_UNITS.get(row.x_key or ""),
                x_min=min(x_lows) if x_lows else None,
                x_max=max(x_highs) if x_highs else None,
                columns=columns,
                model=row.model,
                point_count=sum(one[0] for one in mine.values()),
                conditions=row.conditions,
                method=row.method,
                quality_tier=row.quality_tier,
                source=(
                    CatalogSourceOut.model_validate(source, from_attributes=True)
                    if source is not None
                    else None
                ),
                source_detail=row.source_detail,
                notes=row.notes,
                created_by=(creators or {}).get(row.created_by_id)
                if row.created_by_id
                else None,
                created_at=row.created_at,
                batch_key=batches.get(row.batch_id) if row.batch_id else None,
                source_id=row.source_id,
            )
        )
    return out


def _series_made_out(
    db: Session, made: contribute.SeriesMade, user: User
) -> CatalogSeriesCreatedOut:
    series = made.series
    if series.created_at is None:  # 미리보기 — 아직 DB 시각이 없다
        series.created_at = datetime.now(UTC)
    creators = contribute.creator_names(db, {user.id})
    return CatalogSeriesCreatedOut(
        series=_series_out(db, [series], creators)[0],
        points=[_point_out(point, series.x_key) for point in made.points],
        converted=made.converted,
        # 공통 조건만 본다 — 줄 조건(런아웃 · 시편)은 정해진 칸만 받는다(`ROW_CONDITIONS`).
        warnings=batches.condition_warnings(
            db, [(series.label, list(series.columns or []), series.conditions or {})]
        ),
    )


def _point_out(point: CatalogValue, x_key: str | None) -> CatalogSeriesPointOut:
    conditions = point.conditions or {}
    row = {key: conditions[key] for key in contribute.ROW_CONDITIONS if key in conditions}
    return CatalogSeriesPointOut(
        property_key=point.property_key,
        value=float(point.value_num or 0.0),
        unit=point.unit,
        x=_number(conditions.get(x_key or "")),
        term=conditions.get(parameters.TERM),
        term_unit=conditions.get(parameters.UNIT_OF_TERM),
        row_conditions=row or None,
    )


def _number(raw: Any) -> float | None:
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        return float(raw)
    return None


@router.post("/materials/{material_id}/series/preview", response_model=CatalogSeriesCreatedOut)
def preview_catalog_series(
    material_id: uuid.UUID,
    payload: CatalogSeriesCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogSeriesCreatedOut:
    """넣기 전에 **넣을 때와 같은 검사**를 돌린다 — 넣는 코드를 그대로 돌리고 되돌린다."""
    try:
        made = contribute.create_series(db, material_id, payload, user)
        return _series_made_out(db, made, user)
    finally:
        db.rollback()


@router.post(
    "/materials/{material_id}/series", response_model=CatalogSeriesCreatedOut, status_code=201
)
def create_catalog_series(
    material_id: uuid.UUID,
    payload: CatalogSeriesCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogSeriesCreatedOut:
    """**이어진 값 한 벌**을 넣는다(ADR 0067) — 곡선 · 표(축 하나 + 물성 열) 또는 계수 묶음.

    점마다 문헌 값 한 줄이 생기고 묶음 칸으로 머리에 이어진다 — 값 검색 · 물성 지도 · 사내
    재료 반영 · 덱은 그 점을 낱값처럼 읽는다. 출처 · 등급 · 방법은 벌 전체가 하나다.
    """
    made = contribute.create_series(db, material_id, payload, user)
    material = db.get(CatalogMaterial, material_id)
    audit.record_by_client(
        db,
        action=audit.CATALOG_SERIES_ADDED_BY_CLIENT,
        actor=user,
        target_table="catalog_series",
        target_id=made.series.id,
        target_label=f"{material.name if material else material_id} · {made.series.label}",
        changes={
            "kind": made.series.kind,
            "points": len(made.points),
            "tier": made.series.quality_tier,
            "method": made.series.method,
        },
    )
    db.commit()
    if made.series.kind == "parameter_set":
        # 「이 키가 계수 묶음형인가」 는 프로세스 캐시다 — 새 키가 처음 묶음이 됐을 수 있다.
        parameters.forget()
    db.refresh(made.series)
    return _series_made_out(db, made, user)


@router.get("/series/{series_id}/points", response_model=CatalogSeriesPointsOut)
def catalog_series_points(
    series_id: uuid.UUID,
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogSeriesPointsOut:
    """벌 하나의 점 — 머리와 함께, 축 차례로(ADR 0072).

    재료 상세는 점을 싣지 않는다. 화면은 그 벌을 펼칠 때 이것을 부른다. 점마다 출처 · 등급 ·
    방법을 되풀이하지 않는다 — 벌 전체가 하나다.
    """
    series = db.get(CatalogSeries, series_id)
    if series is None:
        raise NotFound("MNX-CATALOG-0071", "없는 묶음입니다.")
    points = list(
        db.scalars(
            select(CatalogValue)
            .where(CatalogValue.series_id == series.id)
            .order_by(
                CatalogValue.property_key,
                CatalogValue.conditions[parameters.TERM].astext,
                CatalogValue.id,
            )
        )
    )
    shaped = sorted(
        (_point_out(point, series.x_key) for point in points),
        key=lambda one: (one.x is None, one.x if one.x is not None else 0.0),
    )
    creators = contribute.creator_names(
        db, {series.created_by_id} if series.created_by_id else set()
    )
    return CatalogSeriesPointsOut(series=_series_out(db, [series], creators)[0], points=shaped)


@router.delete("/series/{series_id}", status_code=204)
def delete_catalog_series(
    series_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """벌을 점과 함께 지운다 — 넣은 사람 · 관리자만. **사람이 해도 남긴다**(값 지우기와
    같다)."""
    series = db.get(CatalogSeries, series_id)
    material = db.get(CatalogMaterial, series.material_id) if series is not None else None
    label = (
        f"{material.name if material else ''} · {series.label}"
        if series is not None
        else str(series_id)
    )
    removed = contribute.delete_series(db, series_id, user)
    audit.record(
        db,
        action=audit.CATALOG_SERIES_DELETED,
        actor=user,
        target_table="catalog_series",
        target_id=series_id,
        target_label=label,
        changes={"kind": removed.kind, "columns": list(removed.columns or [])},
    )
    db.commit()
    if removed.kind == "parameter_set":
        parameters.forget()
    return Response(status_code=204)


# --- 반입 묶음 (ADR 0068) ---------------------------------------------------------


@router.get("/condition-fields", response_model=list[CatalogConditionFieldOut])
def list_condition_fields(
    _user: User = Depends(current_user),
) -> list[CatalogConditionFieldOut]:
    """**문헌 조건 칸 목록** — 낱값 · 반입 묶음의 조건에 쓰는 이름(ADR 0071).

    정의의 조건축 밖이어도 이 이름이면 반입 미리보기가 경고하지 않는다. 같은 뜻을 같은 이름으로
    적어야 검색 · 비교에서 서로를 찾는다.
    """
    return [CatalogConditionFieldOut(**one) for one in local_definitions.condition_fields()]


@router.post("/batches/import", response_model=CatalogBatchImportOut)
def import_catalog_batch(
    payload: CatalogBatchBundleIn,
    dry_run: bool = Query(
        default=True, description="기본은 미리보기 — 아무것도 남기지 않는다"
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogBatchImportOut:
    """**묶음 파일 하나를 한 번에 들인다**(자료 관리자) — 전부 되거나 전부 안 된다.

    같은 외부 키 · 같은 내용이면 그대로 두고(`existing`), 내용이 다르면 문제로 낸다. 적용에서
    문제가 하나라도 있으면 422 와 함께 보고서(`details`)를 돌려주고 아무것도 적지 않는다.
    감사는 `batches.import_bundle` 이 남긴다.
    """
    return batches.import_bundle(db, payload, user, dry_run=dry_run)


@router.get("/batches", response_model=list[CatalogBatchOut])
def list_catalog_batches(
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[CatalogBatchOut]:
    """반입 묶음 목록 — 최근 것부터. 줄 수 · 라이선스 · 사내가 받아 간 값 수."""
    return batches.list_batches(db)


@router.get("/batches/{key:path}", response_model=CatalogBatchOut)
def get_catalog_batch(
    key: str,
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogBatchOut:
    return batches.summary(db, batches.batch_or_404(db, key))


@router.delete("/batches/{key:path}", response_model=CatalogBatchDeleteOut)
def delete_catalog_batch(
    key: str,
    dry_run: bool = Query(default=True, description="기본은 미리보기 — 지울 수만 센다"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CatalogBatchDeleteOut:
    """묶음째 지운다(자료 관리자). 사내가 받아 간 값 · 사내와 이은 재료가 있으면 막는다(409).
    감사는 `batches.delete_batch` 가 남긴다."""
    return batches.delete_batch(db, key, user, dry_run=dry_run)


def _value_label(db: Session, row: CatalogValue) -> str:
    """감사에 적을 이름 — `SUS304 · mechanical.yield_strength = 205 MPa`."""
    material = db.get(CatalogMaterial, row.material_id)
    name = material.name if material else str(row.material_id)
    shown = row.value_num if row.value_num is not None else (row.value_text or "")
    unit = f" {row.unit}" if row.unit else ""
    return f"{name} · {row.property_key} = {shown}{unit}"


# --- 물성 이름 사전 -----------------------------------------------------------
#
# **MCP/AI 가 값을 묻기 전에 거치는 자리다.** 「항복응력」이 어느 물성인지 모르면
# 그 뒤의 모든 질문이 틀린 물성에 답한다 — 실측(2026-09-08): 이름이 정확히
# 「항복응력」인 정의는 유변학 물성(9건, 8~20 Pa)이고, 사람이 뜻하는 금속 항복강도는
# 「항복강도」(486건)다.


@router.get("/properties/resolve", response_model=PropertyResolveOut)
def resolve_property(
    q: str = Query(min_length=1, description="사람이 부르는 이름·기호·별칭"),
    limit: int = Query(default=12, ge=1, le=50),
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyResolveOut:
    """이름 → 물성 후보들. **고르지 않고 나란히 준다.**

    `ambiguous` 가 참이면 도메인이 다른 후보가 나란히 섰다는 뜻이고, 그때 하나를
    고르면 조용히 틀린다 — 부르는 쪽이 되물어야 한다.
    """
    found = property_names.describe(property_names.resolve(db, q, limit=limit))
    if not found["candidates"]:
        # **실패를 남긴다.** 사전에 없는 말은 사람이 별칭으로 이어야 다음부터 찾힌다.
        alias_candidates.record(db, q, source="resolve")
    return PropertyResolveOut(
        query=q,
        ambiguous=bool(found["ambiguous"]),
        candidates=[PropertyCandidateOut(**one) for one in found["candidates"]],
    )


@router.get("/properties/alias-candidates", response_model=list[AliasCandidateOut])
def list_alias_candidates(
    status: str = Query(default="open", description="`open` · `accepted` · `ignored` · `all`"),
    limit: int = Query(default=100, ge=1, le=500),
    _user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> list[AliasCandidateOut]:
    """못 푼 이름들 — **많이 물은 것부터.** 관리자가 별칭으로 잇거나 무시한다.

    AI 나 사람이 「UTS」 로 찾아 빈손이면 여기 쌓인다. 전에는 그 사실이 아무 데도 남지
    않아 다음 사람도 같은 말로 다시 실패했다(2026-09-16).
    """
    query = select(AliasCandidate).order_by(
        AliasCandidate.count.desc(), AliasCandidate.last_seen_at.desc()
    )
    if status != "all":
        query = query.where(AliasCandidate.status == status)
    rows = list(db.scalars(query.limit(limit)))
    made: list[AliasCandidateOut] = []
    for one in rows:
        out = AliasCandidateOut.model_validate(one)
        # **「이것 아닐까」 를 함께 낸다**(2026-09-18). 못 푼 이름이야말로 뜻 검색이 제일 잘
        # 하는 일인데, 전에는 이름만 쌓이고 관리자가 물성 271개에서 스스로 떠올려야 했다.
        # 아직 안 정한 것(`open`)에만 — 닫힌 줄에 짐작을 붙이면 목록이 시끄러워진다.
        if one.status == "open" and one.kind == "property":
            out.suggestions = [
                AliasSuggestionOut(
                    key=hit.key,
                    name=hit.name,
                    si_unit=hit.si_unit,
                    value_count=hit.value_count,
                    matched_by=hit.matched_by,
                )
                for hit in property_names.resolve(db, one.text, limit=3)
            ]
        made.append(out)
    return made


@router.post(
    "/properties/alias-candidates/{candidate_id}/accept", response_model=AliasCandidateOut
)
def accept_alias_candidate(
    candidate_id: uuid.UUID,
    payload: AliasCandidateAccept,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> AliasCandidateOut:
    """이 말을 **그 물성의 별칭으로.** 다음부터 이름 해소가 그 물성을 찾는다.

    별칭이 이미 있으면 그것을 그대로 두고 후보만 닫는다 — 같은 별칭을 두 번 만들지
    않는다(`add_property_alias` 와 같은 판단).
    """
    candidate = db.get(AliasCandidate, candidate_id)
    if candidate is None:
        raise NotFound("MNX-CATALOG-0052", "별칭 후보를 찾을 수 없습니다.")
    definition = db.scalar(
        select(CatalogDefinition).where(CatalogDefinition.key == payload.property_key)
    )
    if definition is None:
        raise NotFound(
            "MNX-CATALOG-0021", f"'{payload.property_key}' 물성 정의를 찾을 수 없습니다."
        )
    exists = db.scalar(
        select(PropertyAlias).where(
            PropertyAlias.property_key == payload.property_key,
            PropertyAlias.normalized == candidate.normalized,
        )
    )
    if exists is None:
        db.add(
            PropertyAlias(
                property_key=payload.property_key,
                alias=candidate.text,
                normalized=candidate.normalized,
                source="manual",
                note=f"별칭 후보에서 받아들임 — {candidate.count}번 물었다",
                created_by_id=user.id,
            )
        )
    candidate.status = "accepted"
    candidate.resolved_to = payload.property_key
    candidate.resolved_by_id = user.id
    candidate.resolved_at = datetime.now(UTC)
    db.commit()
    db.refresh(candidate)
    return AliasCandidateOut.model_validate(candidate)


@router.post(
    "/properties/alias-candidates/{candidate_id}/ignore", response_model=AliasCandidateOut
)
def ignore_alias_candidate(
    candidate_id: uuid.UUID,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> AliasCandidateOut:
    """물성 이름이 아니다(오타·다른 것). 목록에서 내리되 지우지 않는다 — 다시 오면 횟수만
    오른다."""
    candidate = db.get(AliasCandidate, candidate_id)
    if candidate is None:
        raise NotFound("MNX-CATALOG-0052", "별칭 후보를 찾을 수 없습니다.")
    candidate.status = "ignored"
    candidate.resolved_by_id = user.id
    candidate.resolved_at = datetime.now(UTC)
    db.commit()
    db.refresh(candidate)
    return AliasCandidateOut.model_validate(candidate)


@router.get("/properties/{property_key}/aliases", response_model=list[PropertyAliasOut])
def list_property_aliases(
    property_key: str,
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[PropertyAliasOut]:
    rows = db.scalars(
        select(PropertyAlias)
        .where(PropertyAlias.property_key == property_key)
        .order_by(PropertyAlias.alias)
    ).all()
    return [PropertyAliasOut.model_validate(row) for row in rows]


@router.post(
    "/properties/{property_key}/aliases", response_model=PropertyAliasOut, status_code=201
)
def add_property_alias(
    property_key: str,
    payload: PropertyAliasCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyAliasOut:
    """별칭 하나를 더한다.

    **이미 있으면 그것을 돌려준다** — 409 가 아니다. 기준정보 값 추가와 같은
    판단이다: 실제로 일어난 일이 「이미 있는 것을 또 적었다」 뿐인데 화면이
    멈추면 안 된다.
    """
    if payload.source not in ALIAS_SOURCES:
        raise AppError(
            "MNX-CATALOG-0020",
            f"별칭 출처는 {', '.join(ALIAS_SOURCES)} 중 하나여야 합니다.",
            status=422,
        )
    definition = db.scalar(
        select(CatalogDefinition).where(CatalogDefinition.key == property_key)
    )
    if definition is None:
        raise NotFound("MNX-CATALOG-0021", f"'{property_key}' 물성 정의를 찾을 수 없습니다.")

    cleaned = clean(payload.alias)
    if cleaned is None:
        raise AppError("MNX-CATALOG-0022", "별칭이 비었습니다.", status=422)
    normalized = compare_key(cleaned)

    found = db.scalar(
        select(PropertyAlias).where(
            PropertyAlias.property_key == property_key,
            PropertyAlias.normalized == normalized,
        )
    )
    if found is None:
        found = PropertyAlias(
            property_key=property_key,
            alias=cleaned,
            normalized=normalized,
            source=payload.source,
            note=payload.note,
            created_by_id=user.id,
        )
        db.add(found)
        db.commit()
        db.refresh(found)
    return PropertyAliasOut.model_validate(found)


@router.delete("/properties/aliases/{alias_id}", status_code=204)
def remove_property_alias(
    alias_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    """별칭 하나를 지운다 — **넣은 사람과 관리자만**(ADR 0035, 문헌 직접 입력과 같은 규칙).

    전에는 로그인한 누구나 지울 수 있었다. 별칭은 「항복응력」 을 어느 물성으로 읽을지를
    정하므로, 남이 지우면 그 사람의 질문이 조용히 다른 물성에 답하게 된다.
    """
    row = db.get(PropertyAlias, alias_id)
    if row is None:
        raise NotFound("MNX-CATALOG-0023", "그 별칭을 찾을 수 없습니다.")
    contribute.require_contributor(row.created_by_id, user)
    db.delete(row)
    db.commit()


@router.get("/properties/links", response_model=list[PropertyLinkOut])
def list_property_links(
    _user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[PropertyLinkOut]:
    """문헌 물성 ↔ 사내 물성 항목 매핑 전부(ADR 0027 이 미뤄 둔 그 표)."""
    rows = db.execute(
        select(PropertyLink, VocabularyTerm.value)
        .join(VocabularyTerm, VocabularyTerm.id == PropertyLink.term_id)
        .order_by(PropertyLink.property_key)
    ).all()
    return [_link_out(link, item) for link, item in rows]


def _link_out(link: PropertyLink, item: str) -> PropertyLinkOut:
    return PropertyLinkOut(
        id=link.id,
        property_key=link.property_key,
        term_id=link.term_id,
        item=item,
        kind=link.kind,
        scale=link.scale,
        note=link.note,
    )


@router.get("/properties/dictionary", response_model=PropertyDictionaryOut)
def property_dictionary(
    _user: User = Depends(current_user), db: Session = Depends(get_db)
) -> PropertyDictionaryOut:
    """물성 키 사전 — 다른 시스템이 받아 가는 허브 키 목록. 파일로 저장해 쓴다."""
    definitions = list(db.scalars(select(CatalogDefinition).order_by(CatalogDefinition.key)))
    aliases: dict[str, list[str]] = {}
    for key, alias in db.execute(
        select(PropertyAlias.property_key, PropertyAlias.alias).order_by(PropertyAlias.alias)
    ).all():
        aliases.setdefault(key, []).append(alias)
    items: dict[str, list[str]] = {}
    for key, item, scale in db.execute(
        select(PropertyLink.property_key, VocabularyTerm.value, PropertyLink.scale)
        .join(VocabularyTerm, VocabularyTerm.id == PropertyLink.term_id)
        .order_by(VocabularyTerm.value, PropertyLink.scale)
    ).all():
        items.setdefault(key, []).append(f"{item} ({scale})" if scale else item)
    return PropertyDictionaryOut(
        version=version.current(),
        generated_at=datetime.now(UTC),
        count=len(definitions),
        properties=[
            PropertyDictionaryEntryOut(
                key=one.key,
                name=one.name,
                domain=one.domain,
                origin=contribute.origin_of(one),
                deprecated=one.deprecated,
                superseded_by=one.superseded_by,
                si_unit=one.si_unit,
                symbol=one.symbol,
                test_standard=one.test_standard,
                description=one.description,
                aliases=aliases.get(one.key, []),
                internal_items=items.get(one.key, []),
                measured_keys=sorted({scalar for _p, scalar in registry.measured_by(one.key)}),
            )
            for one in definitions
        ],
    )


@router.get("/properties/adoptable", response_model=list[PropertyAdoptableOut])
def property_adoptable(
    _user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[PropertyAdoptableOut]:
    """문헌값을 사내 어디에 담을 수 있는가 — **매핑 화면에서 이은 것이 곧 이 목록이다.**

    `same_as` 만 담는다. 「더 좁은 것」·「관련」 은 같은 값이 아니라 담으면 뜻이 바뀐다.
    재료 기본 칸(밀도·푸아송비)은 선언 항목이 아니라 코드 표(`mapping.PROPERTY_ITEM_MAP`)
    가 정한다.
    """
    out: list[PropertyAdoptableOut] = []
    # 폐기된 키의 값은 담지 않는다 — 그 값은 후속 키로 옮겨야 할 것이다.
    retired = set(
        db.scalars(
            select(CatalogDefinition.key).where(CatalogDefinition.deprecated_at.is_not(None))
        )
    )
    for link, item in db.execute(
        select(PropertyLink, VocabularyTerm.value)
        .join(VocabularyTerm, VocabularyTerm.id == PropertyLink.term_id)
        .where(PropertyLink.kind == "same_as", PropertyLink.property_key.not_in(retired))
        .order_by(PropertyLink.property_key, PropertyLink.scale)
    ).all():
        out.append(
            PropertyAdoptableOut(
                property_key=link.property_key, place="declared", item=item, scale=link.scale
            )
        )
    for key, target in mapping.PROPERTY_ITEM_MAP.items():
        if target.place == "column":
            out.append(
                PropertyAdoptableOut(
                    property_key=key,
                    place="column",
                    field=mapping.COLUMN_TARGETS[target.label].removesuffix("_si"),
                )
            )
    return out


@router.get("/properties/mapping", response_model=PropertyMappingOut)
def property_mapping(
    _user: User = Depends(current_user), db: Session = Depends(get_db)
) -> PropertyMappingOut:
    """물성 하나가 **세 층에서 어떻게 불리는가** — 문헌 키 · 사내 항목 · 잰 값.

    같은 물성이 세 이름으로 살고(`proof_stress` · 「항복강도」 ·
    `mechanical.yield_strength`), 그것이 이어져 있는지는 코드를 열어야 알 수
    있었다(2026-09-12). 여기서 한 표로 보인다. **빈 칸이 정보다** — 사내 항목인데
    문헌 키에 안 이어진 것은 값으로 찾기와 다른 시스템과의 매핑에서 조용히 빠진다.
    """
    definitions = list(db.scalars(select(CatalogDefinition).order_by(CatalogDefinition.key)))
    counts = {
        key: int(count)
        for key, count in db.execute(
            select(CatalogValue.property_key, func.count()).group_by(CatalogValue.property_key)
        ).all()
    }
    links_by_key: dict[str, list[PropertyLinkOut]] = {}
    linked_terms: set[uuid.UUID] = set()
    for link, item in db.execute(
        select(PropertyLink, VocabularyTerm.value)
        .join(VocabularyTerm, VocabularyTerm.id == PropertyLink.term_id)
        .order_by(VocabularyTerm.value, PropertyLink.scale)
    ).all():
        links_by_key.setdefault(link.property_key, []).append(_link_out(link, item))
        linked_terms.add(link.term_id)

    plugins = {one.id: one for one in registry.list_plugins()}
    rows = [
        PropertyMappingRowOut(
            origin=contribute.origin_of(one),
            deprecated=one.deprecated,
            superseded_by=one.superseded_by,
            deprecation_note=one.deprecation_note,
            key=one.key,
            name=one.name,
            domain=one.domain,
            si_unit=one.si_unit,
            symbol=one.symbol,
            test_standard=one.test_standard,
            description=one.description,
            is_span=spans.is_span(one.key),
            value_count=counts.get(one.key, 0),
            links=links_by_key.get(one.key, []),
            measured=[
                PropertyMeasuredOut(
                    plugin_id=plugin_id,
                    plugin_label=plugins[plugin_id].label,
                    scalar_key=scalar_key,
                )
                for plugin_id, scalar_key in registry.measured_by(one.key)
            ],
        )
        for one in definitions
    ]
    items = [
        PropertyUnlinkedItemOut(
            term_id=term.id,
            item=term.value,
            dimension=(term.attributes or {}).get("dimension"),
            scales=[
                part.strip()
                for part in str((term.attributes or {}).get("scales") or "").split(",")
                if part.strip()
            ],
        )
        for term in property_names.item_terms(db)
    ]
    unlinked = [one for one in items if one.term_id not in linked_terms]
    suggestions = [
        PropertySuggestionOut(
            term_id=one.term_id,
            item=one.item,
            property_key=one.property_key,
            name=one.name,
            domain=one.domain,
            si_unit=one.si_unit,
            value_count=one.value_count,
            matched_by=one.matched_by,
            scale=one.scale,
        )
        for one in property_names.suggest_links(db)
    ]
    return PropertyMappingOut(
        axis_slug=property_names.ITEM_AXIS,
        rows=rows,
        items=items,
        unlinked_items=unlinked,
        suggestions=suggestions,
        kinds=list(LINK_KINDS),
        summary={
            "keys": len(rows),
            "linked_keys": sum(1 for one in rows if one.links),
            "measured_keys": sum(1 for one in rows if one.measured),
            "unlinked_items": len(unlinked),
            "suggestions": len(suggestions),
        },
    )


@router.post("/properties/links", response_model=PropertyLinkOut, status_code=201)
def add_property_link(
    payload: PropertyLinkCreate,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> PropertyLinkOut:
    """매핑 하나. **`same_as` 를 함부로 쓰지 않는다** — 다른 것은 다르게 적는다.

    시스템 관리자만 — 매핑은 모든 부서의 값 검색에 걸린다."""
    if payload.kind not in LINK_KINDS:
        raise AppError(
            "MNX-CATALOG-0024",
            f"매핑 종류는 {', '.join(LINK_KINDS)} 중 하나여야 합니다.",
            status=422,
        )
    if (
        db.scalar(
            select(CatalogDefinition).where(CatalogDefinition.key == payload.property_key)
        )
        is None
    ):
        raise NotFound(
            "MNX-CATALOG-0021", f"'{payload.property_key}' 물성 정의를 찾을 수 없습니다."
        )
    term = next(
        (
            one
            for one in property_names.item_terms(db)
            if compare_key(one.value) == compare_key(payload.item)
        ),
        None,
    )
    if term is None:
        raise NotFound(
            "MNX-CATALOG-0025",
            f"'{payload.item}' 이(가) 사내 물성 항목에 없습니다. 「온톨로지 편집」 에서 먼저 "
            "만드세요.",
        )
    definition = db.scalar(
        select(CatalogDefinition).where(CatalogDefinition.key == payload.property_key)
    )
    assert definition is not None  # 위에서 없으면 404
    _check_same_dimension(definition, term, payload.kind)
    scale = clean(payload.scale or "") or None
    declared_scales = [
        part.strip()
        for part in str((term.attributes or {}).get("scales") or "").split(",")
        if part.strip()
    ]
    if scale is not None and scale not in declared_scales:
        raise AppError(
            "MNX-CATALOG-0026",
            f"'{term.value}' 항목에 '{scale}' 눈금이 없습니다"
            + (f" — 있는 눈금: {', '.join(declared_scales)}." if declared_scales else "."),
            status=422,
        )
    if scale is None and declared_scales:
        # **눈금 있는 항목은 눈금 없이 못 잇는다.** HRC 60 이 비커스 검색에 섞인다.
        raise AppError(
            "MNX-CATALOG-0027",
            f"'{term.value}' 은 눈금을 갖는 항목입니다 — 어느 눈금의 값이 "
            f"'{payload.property_key}' 인지 `scale` 로 정하세요"
            f"({', '.join(declared_scales)}).",
            status=422,
        )
    found = db.scalar(
        select(PropertyLink).where(
            PropertyLink.property_key == payload.property_key,
            PropertyLink.term_id == term.id,
            PropertyLink.scale.is_(None) if scale is None else PropertyLink.scale == scale,
        )
    )
    if found is None:
        found = PropertyLink(
            property_key=payload.property_key,
            term_id=term.id,
            kind=payload.kind,
            scale=scale,
            note=payload.note,
            created_by_id=user.id,
        )
        db.add(found)
        db.flush()
        # **AI 가 이은 것은 남긴다**(2026-09-30). 연결 하나가 모든 재료의 값 찾기 · 카드
        # 채우기 · 다른 시스템의 매핑에 한꺼번에 먹는다.
        audit.record_by_client(
            db,
            action=audit.PROPERTY_LINKED_BY_CLIENT,
            actor=user,
            target_table="property_links",
            target_id=found.id,
            target_label=f"{term.value} ↔ {payload.property_key}",
            changes={"kind": payload.kind, "scale": scale},
        )
        db.commit()
        db.refresh(found)
    return _link_out(found, term.value)


def _check_same_dimension(
    definition: CatalogDefinition, term: VocabularyTerm, kind: str
) -> None:
    """**차원이 다르면 「같은 것」 으로 못 잇는다.**

    규칙 자체는 `catalog/links.py` 에 있다 — 씨앗(기본 연결)이 같은 것을 써야 하고,
    두 벌이면 씨앗이 심은 것을 화면이 거절하는 상태가 생긴다. 여기서는 그 판정을
    사람에게 보여 줄 오류로 바꾼다.
    """
    if kind != "same_as":
        return
    why = links.dimension_conflict(definition, term)
    if why is not None:
        raise AppError("MNX-CATALOG-0029", why, status=422)


@router.delete("/properties/links/{link_id}", status_code=204)
def remove_property_link(
    link_id: uuid.UUID,
    _user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> None:
    """매핑을 푼다. 값은 안 건드린다 — 이어짐만 사라진다."""
    link = db.get(PropertyLink, link_id)
    if link is None:
        raise NotFound("MNX-CATALOG-0028", "그 매핑을 찾을 수 없습니다.")
    db.delete(link)
    db.commit()


@router.get("/properties/search", response_model=PropertySearchOut)
def search_by_property(
    q: str = Query(min_length=1, description="물성 이름 — 「항복응력」·「UTS」"),
    unit: str = Query(min_length=1, description="**필수.** 「MPa」·「GPa」"),
    near: float | None = Query(default=None, description="이 값 ±10%"),
    min_value: float | None = Query(default=None, alias="min"),
    max_value: float | None = Query(default=None, alias="max"),
    term: str | None = Query(
        default=None, description="파라미터형 물성에서 어느 변수인가 — 「A」·「h0」"
    ),
    scope: str = Query(default="all", description="`all` · `catalog` · `internal`"),
    limit: int = Query(default=50, ge=1, le=200),
    condition: str | None = Query(
        default=None,
        description=(
            "표준 조건 키 — `temperature` · `strain_rate` … "
            "(`GET /test-types/standard-conditions`)"
        ),
    ),
    condition_unit: str | None = Query(
        default=None, description="조건 값의 단위 — 「degC」·「K」"
    ),
    condition_near: float | None = Query(default=None),
    condition_min: float | None = Query(default=None),
    condition_max: float | None = Query(default=None),
    condition_tol: float | None = Query(
        default=None, description="근처의 폭(조건 단위). 비우면 조건이 정한 기본(온도 ±5 K)"
    ),
    min_tier: int | None = Query(
        default=None,
        ge=1,
        le=4,
        description="이 등급 이상만(1 이 가장 좋다). 사내 값도 등급이 있다",
    ),
    origins: str | None = Query(
        default=None,
        description=(
            "`catalog` · `internal` · `measured` · `entered` 를 쉼표로 — 이 세계만. "
            "비우면 전부"
        ),
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertySearchOut:
    """**값으로 재료를 찾는다** — 「항복응력이 200MPa 근처인 재료」.

    ## 조건 · 등급 · 세계 (2026-09-16)

    「80 °C 에서」 는 `condition=temperature&condition_unit=degC&condition_near=80` —
    조건 값도 단위가 필수다. 시험은 조건 칸의 표준 키(`canonical_key`)로, 문헌은
    `conditions` 의 별칭으로, 선언은 점의 온도로 푼다. **조건을 모르는 값은 안 걸린다** —
    「그 조건에서 잰 것」 만 답이다.

    `min_tier` 는 문헌·사내를 같은 1~4 척도로 거른다(`shared/tiers`). `origins` 는
    세계를 고른다 — 「사내 실측만」 은 `measured`. 처리에서 사람이 넣은 탄성계수(「직접
    입력」)는 잰 값이 아니라 `entered`(등급 4)다 — 2026-12-17 까지는 `measured` 로 걸렸다.

    ## 단위가 필수인 이유

    범위는 SI 로 풀어 200MPa 는 `200,000,000` 이다. 사람은 「200」 이라고
    치는데 그대로 걸면 **8 Pa 짜리가 나온다.** 짐작해서 답하면 조용히 틀린다.
    문헌 값은 정의의 단위로 저장돼 있어(물 접촉각은 deg) 그 눈금으로 옮겨 견주고,
    줄의 `value_si` 는 세계와 상관없이 SI 다.

    ## 갈리면 값을 안 찾는다

    「항복응력」 은 금속 항복강도(486건)와 유변학 항복응력(9건) 둘에 걸린다.
    어느 쪽인지 모른 채 찾은 값은 **엉뚱한 물성의 정답**이다 — 후보만 돌려주고
    부르는 쪽이 고르게 한다.
    """
    candidates = property_names.resolve(db, q, limit=5)
    if not candidates:
        alias_candidates.record(db, q, source="search")
        return PropertySearchOut(
            query=q,
            notes=[
                f"'{q}' 로 물성을 찾지 못했습니다 — 이 이름은 별칭 후보로 남겨 두었습니다. "
                "관리자가 어느 물성인지 이어 주면 다음부터 찾힙니다."
            ],
        )
    if property_names.ambiguous(candidates):
        return PropertySearchOut(
            query=q,
            ambiguous=True,
            candidates=[
                PropertyCandidateOut(**one)
                for one in property_names.describe(candidates)["candidates"]
            ],
            notes=[
                "물성이 갈립니다 — 어느 것인지 골라 주세요. 도메인이 다른 후보가 "
                "나란히 섰습니다."
            ],
        )

    chosen = candidates[0]

    # **한 키에 여러 변수가 든 물성이 있다**(ADR 0029). Anand 하나에 9개 상수가
    # 들어 있고 단위도 `1`·`1/s`·`MPa`·`K` 로 제각각이라, 변수를 안 정하고 찾으면
    # 그것들을 섞어서 답한다 — 그리고 틀렸다는 신호가 어디에도 안 남는다.
    grouped = parameters.is_parameterized(db, chosen.key)
    if grouped and not term:
        found = parameters.terms(db, chosen.key)
        raise AppError(
            "MNX-CATALOG-0034",
            f"'{chosen.name}' 은 변수 여러 개를 담고 있습니다 — 어느 변수인지 "
            f"`term` 으로 정해 주세요: "
            + " · ".join(f"{one.name}[{one.unit or '?'}]" for one in found[:12]),
            status=422,
        )
    # 파라미터형은 저장된 값이 SI 가 아니라 그 항의 원래 단위다(D2) — 환산하지 않는다.
    # **표가 모르는 눈금(HV·ShoreA)도 정의의 단위 그대로 물으면 환산 없이 견준다** —
    # 「HV 200 근처」 는 뜻이 있고, 저장된 값이 그 눈금 그대로다.
    real_unit = parameters.unit_of(db, chosen.key, term) if grouped else chosen.si_unit
    raw_scale = (
        not grouped
        and units.canonical(chosen.si_unit or "") is None
        and property_search.same_symbol(unit, chosen.si_unit)
    )
    if grouped and term and real_unit and unit.strip().lower() != real_unit.strip().lower():
        raise AppError(
            "MNX-CATALOG-0035",
            f"'{chosen.name} · {term}' 의 단위는 '{real_unit}' 입니다 — '{unit}' 로는 "
            "비교할 수 없습니다(이 값은 SI 로 저장돼 있지 않아 환산하지 않습니다).",
            status=422,
        )

    low, high = property_search.bounds(
        unit=unit,
        si_unit=chosen.si_unit,
        minimum=min_value,
        maximum=max_value,
        near=near,
        convert=not grouped and not raw_scale,
    )
    # 「근처」 로 물었으면 **가까운 순**이다 — 창의 아래쪽부터 주면 근처를 못 본다(`rank`).
    center = (low + high) / 2 if near is not None else None

    cond: property_search.ConditionFilter | None = None
    if condition is not None:
        if not condition_unit:
            raise AppError(
                "MNX-CATALOG-0051",
                "조건의 단위(condition_unit)를 주세요 — 「80」 만으로는 °C 인지 K 인지 "
                "모릅니다.",
                status=422,
            )
        cond = property_search.condition_bounds(
            key=condition,
            unit=condition_unit,
            near=condition_near,
            minimum=condition_min,
            maximum=condition_max,
            tolerance=condition_tol,
        )
    wanted_worlds: set[str] | None = None
    if origins:
        wanted_worlds = {one.strip() for one in origins.split(",") if one.strip()}
        unknown = wanted_worlds - {"catalog", "internal", *property_search.RESULT_WORLDS}
        if unknown:
            raise AppError(
                "MNX-CATALOG-0051",
                f"모르는 세계입니다: {', '.join(sorted(unknown))} — "
                "catalog · internal · measured · entered",
                status=422,
            )

    hits: list[property_search.Hit] = []
    #: 세계마다 자른 수 — 어느 하나라도 `limit` 에 닿았으면 더 있을 수 있다.
    parts: list[int] = []
    #: 줄 상한에서 먼저 잘린 세계가 있는가(`property_search.Found.cut`, 기능 점검 C4).
    cut = False
    notes: list[str] = []
    if cond is not None:
        std = cond.standard
        shown_unit = condition_unit or std.si_unit
        notes.append(
            f"조건 {std.label} {units.from_si(cond.low, shown_unit):g}"
            f"~{units.from_si(cond.high, shown_unit):g} {shown_unit} 에서 잰 값만 — "
            "조건을 적지 않은 값은 걸리지 않습니다."
        )
    if chosen.deprecated:
        notes.append(
            f"'{chosen.name}' ({chosen.key}) 은 폐기된 키입니다"
            + (
                f" — 새 값은 {chosen.superseded_by} 에 있습니다."
                if chosen.superseded_by
                else "."
            )
        )
    if scope in ("all", "catalog") and (wanted_worlds is None or "catalog" in wanted_worlds):
        part = property_search.catalog_hits(
            db,
            property_key=chosen.key,
            low=low,
            high=high,
            unit=unit,
            limit=limit,
            term=term,
            convert=not grouped and not raw_scale,
            condition=cond,
            center=center,
            min_tier=min_tier,
            # 문헌 값은 정의의 단위로 저장돼 있다 — 범위를 그 눈금으로 옮겨 건다(deg 접촉각).
            stored_unit=chosen.si_unit,
        )
        hits += part
        parts.append(len(part))
    if scope in ("all", "internal") and grouped:
        # 파라미터 집합은 아직 사내로 받아 가는 길이 열리지 않았다(ADR 0029 2단계).
        notes.append("사내 재료는 안 봤습니다 — 모델 파라미터는 아직 채택 경로가 없습니다.")
    elif scope in ("all", "internal"):
        # **시험으로 잰 값이 먼저다.** 셋 중 제일 믿을 만한 값인데 전에는 이것만 빠졌다.
        # 처리 결과에는 사람이 넣은 값(`entered`)도 있어 둘을 한 번에 읽는다.
        from_results = (
            property_search.RESULT_WORLDS
            if wanted_worlds is None
            else property_search.RESULT_WORLDS & wanted_worlds
        )
        if chosen.measured and from_results:
            got = property_search.measured_hits(
                db,
                scalar_keys=chosen.measured,
                low=low,
                high=high,
                unit=unit,
                limit=limit,
                visible=visible_material_ids(db, user),
                convert=not raw_scale,
                condition=cond,
                min_tier=min_tier,
                center=center,
                worlds=from_results,
            )
            hits += got.hits
            parts.append(len(got.hits))
            cut = cut or got.cut
        if chosen.measured and "measured" in from_results:
            # **묶음 결과도 잰 값이다**(Cowper-Symonds · Basquin · Prony …, 2026-10-08). 시험
            # 조건으로 거르면 안 본다 — 묶음에는 시험 한 건의 조건이 없다.
            got = property_search.group_hits(
                db,
                scalar_keys=chosen.measured,
                low=low,
                high=high,
                unit=unit,
                limit=limit,
                visible=visible_material_ids(db, user),
                convert=not raw_scale,
                condition=cond,
                min_tier=min_tier,
                center=center,
            )
            hits += got.hits
            parts.append(len(got.hits))
            cut = cut or got.cut
            grouped_scalars = {
                scalar
                for plugin, scalar in registry.measured_by(chosen.key)
                if registry.get(plugin).kind == "grouping"
            }
            if cond is not None and grouped_scalars & set(chosen.measured):
                notes.append(
                    "묶음 결과(여러 시험을 묶어 맞춘 값)는 시험 조건이 없어 안 봤습니다."
                )
        if chosen.item_filters and (wanted_worlds is None or "internal" in wanted_worlds):
            for item, scale in chosen.item_filters:
                got = property_search.internal_hits(
                    db,
                    item=item,
                    low=low,
                    high=high,
                    unit=unit,
                    limit=limit,
                    visible=visible_material_ids(db, user),
                    scale=scale,
                    convert=not raw_scale,
                    condition=cond,
                    min_tier=min_tier,
                    center=center,
                )
                hits += got.hits
                parts.append(len(got.hits))
                cut = cut or got.cut
        else:
            # **못 찾은 게 아니라 이어져 있지 않은 것이다.** 그 차이를 말한다.
            notes.append(
                "사내 재료는 안 봤습니다 — 이 문헌 물성이 사내 물성 항목과 아직 "
                "이어져 있지 않습니다(물성 매핑에서 이을 수 있습니다)."
            )

    # 재료에 적은 E 를 처리에 넣은 줄은 그 재료의 선언 줄이 섰으면 뺀다 — 같은 값이 두 번 선다.
    hits = property_search.without_declared_copies(hits)
    hits.sort(key=property_search.rank(center))
    return PropertySearchOut(
        query=q,
        resolved=PropertyCandidateOut(**property_names.describe([chosen])["candidates"][0]),
        unit=unit,
        range_si=[low, high],
        total=len(hits),
        truncated=cut or any(one >= limit for one in parts),
        hits=[
            PropertyHitOut(
                world=one.world,
                material_id=one.material_id,
                material_name=one.material_name,
                value=one.value_shown,
                unit=one.unit_shown,
                value_si=one.value_si,
                quality_tier=one.quality_tier,
                source_detail=one.source_detail,
                category=one.category,
                count=one.count,
                spread=(
                    units.from_si(one.spread_si, unit) - units.from_si(0.0, unit)
                    if one.spread_si is not None and not grouped
                    else one.spread_si
                ),
                method=one.method,
                low=one.low_shown,
                high=one.high_shown,
                series=one.series_label,
            )
            for one in hits[:limit]
        ],
        notes=notes,
    )


@router.get(
    "/materials/{material_id}/synthetic-curve", response_model=SyntheticCurvePreviewOut
)
def synthetic_curve_preview(
    material_id: uuid.UUID,
    _user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> SyntheticCurvePreviewOut:
    """문헌 스칼라로 지은 σ-ε 곡선 — **덱의 「곡선 합성」 과 같은 계산**(2026-10-03).

    문헌에는 곡선이 없다. 덱은 스칼라(E · 항복 · 인장 · 연신율)로 곡선을 지어 *MAT_024 에
    싣는데, 덱 파일을 열기 전에는 어떤 곡선인지 볼 길이 없었다. 지어 보고 못 지으면 그
    이유를 200 으로 돌려준다 — 못 짓는 것은 오류가 아니라 이 재료의 사실이다.
    """
    material = db.get(CatalogMaterial, material_id)
    if material is None:
        raise NotFound("MNX-CATALOG-0001", "카탈로그에 없는 재료입니다.")
    made = deck_builder.synthetic_preview(db, material)
    if isinstance(made, str):
        return SyntheticCurvePreviewOut(ok=False, why=made)
    curve = made.curve
    return SyntheticCurvePreviewOut(
        ok=True,
        model=curve.model,
        note=curve.note,
        inconsistent=curve.inconsistent,
        youngs_modulus=made.youngs_modulus,
        strain=list(curve.strain),
        stress=list(curve.stress_pa),
        table_points=len(curve.table_rows),
        inputs=[
            SyntheticInputOut(item=item, value_si=value, reference=reference, si_unit=unit)
            for item, value, reference, unit in made.inputs
        ],
        notes=made.notes,
    )


@router.get(
    "/materials/{material_id}/parameter-sets", response_model=list[CatalogParameterSetOut]
)
def catalog_parameter_sets(
    material_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[CatalogParameterSetOut]:
    """이 문헌 재료가 가진 **모델 파라미터 벌들**(ADR 0029).

    Anand 9개처럼 여럿이 한 벌이어야 뜻이 있는 값을, 값 표에 낱개로 흩지 않고
    묶어서 준다 — 사내 재료로 받아 갈 때도 이 한 벌이 단위다.
    """
    made: list[CatalogParameterSetOut] = []
    keys = db.scalars(
        select(CatalogValue.property_key)
        .where(CatalogValue.material_id == material_id)
        .distinct()
    ).all()
    for key in keys:
        if not parameters.is_parameterized(db, key):
            continue
        definition = db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == key))
        label = parameters.label(definition) if definition else key
        for one in parameters.sets(db, key=key, material_id=material_id):
            made.append(
                CatalogParameterSetOut(
                    property_key=key,
                    label=label,
                    model=one.model,
                    set_id=one.set_id,
                    quality_tier=one.quality_tier,
                    source_detail=one.source,
                    variant=one.variant,
                    distinguishing=one.distinguishing,
                    duplicated=one.duplicated,
                    terms=[CatalogParameterTermOut(**term) for term in one.terms],
                )
            )
    return made


# ── 허용치 조회 (2026-11-17, `criteria`) ─────────────────────────────────────


@router.get("/criteria/modes", response_model=CriteriaModesOut)
def criteria_modes(
    _: User = Depends(current_user), db: Session = Depends(get_db)
) -> CriteriaModesOut:
    """허용치로 읽는 물성과 고장모드 · 지표 · 하중 — `GET /catalog/criteria` 의 거르개 어휘."""
    names = dict(
        db.execute(
            select(CatalogDefinition.key, CatalogDefinition.name).where(
                CatalogDefinition.key.in_(list(criteria.MODES))
            )
        )
        .tuples()
        .all()
    )
    return CriteriaModesOut(
        failure_modes=criteria.FAILURE_MODES,
        metrics=criteria.METRICS,
        properties=[
            CriteriaModeOut(
                property_key=key,
                property=names.get(key),
                failure_mode=mode.failure_mode,
                failure_mode_label=criteria.FAILURE_MODES[mode.failure_mode],
                metric=mode.metric,
                metric_label=criteria.METRICS[mode.metric],
                loading=mode.loading,
            )
            for key, mode in criteria.MODES.items()
        ],
    )


@router.get("/criteria", response_model=CriteriaOut)
def get_criteria(
    catalog_material_id: list[uuid.UUID] = Query(default=[]),
    material_id: uuid.UUID | None = Query(
        default=None, description="사내 재료 — 이어진 문헌 재료로 푼다."
    ),
    q: str | None = Query(
        default=None, description="문헌 재료 이름 · 분류(목록과 같은 검색)."
    ),
    failure_mode: str | None = Query(default=None),
    metric: str | None = Query(default=None),
    property_key: list[str] = Query(default=[]),
    test_method: str | None = Query(default=None, description="시험규격 · 방법의 글자(포함)."),
    max_tier: int | None = Query(default=None, ge=1, le=4),
    limit: int = Query(default=200, ge=1),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CriteriaOut:
    """**허용치** — 문헌 값을 재질 · 고장모드 · 지표 · 시험법으로 묶어 대표 · 하한 · 상한으로.

    한 줄은 한 재료 · 한 물성 · 한 조건(범위 표지를 뺀 조건)이다. 하한 · 상한은 이관이 두 줄로
    나눈 범위의 끝이고 (`value_bounds`), 대표는 범위의 끝이 아닌 값 중 대표값 순위가 가장 앞선
    것이다. tier 4 도 뺀다고 하지 않으면 싣는다 — 줄마다 등급 · 출처 · 주의가 붙는다.
    """
    if failure_mode is not None and failure_mode not in criteria.FAILURE_MODES:
        raise AppError(
            "MNX-CATALOG-0080",
            f"모르는 고장모드입니다: {failure_mode} — "
            f"있는 것: {', '.join(criteria.FAILURE_MODES)}",
            status=422,
        )
    if metric is not None and metric not in criteria.METRICS:
        raise AppError(
            "MNX-CATALOG-0080",
            f"모르는 지표입니다: {metric} — 있는 것: {', '.join(criteria.METRICS)}",
            status=422,
        )
    unknown = [key for key in property_key if key not in criteria.MODES]
    if unknown:
        raise AppError(
            "MNX-CATALOG-0080",
            f"허용치로 읽지 않는 물성입니다: {', '.join(unknown)} — "
            "GET /catalog/criteria/modes",
            status=422,
        )
    notes: list[str] = []
    ids = list(dict.fromkeys(catalog_material_id))
    if material_id is not None:
        own = _my_material(db, user, material_id)
        linked = db.scalar(
            select(CatalogLink.catalog_material_id).where(CatalogLink.material_id == own.id)
        )
        if linked is None:
            notes.append(
                f"사내 재료 {own.record_name} 에 이어진 문헌 재료가 없습니다 — "
                "문헌 재료를 먼저 "
                "연결하거나 catalog_material_id · q 로 주세요."
            )
        else:
            ids.append(linked)
    if q:
        found = db.scalars(
            select(CatalogMaterial.id)
            .where(*_catalog_filters(q, None, None))
            .order_by(CatalogMaterial.name)
            .limit(criteria.MAX_MATERIALS + 1)
        ).all()
        if len(found) > criteria.MAX_MATERIALS:
            notes.append(
                f"「{q}」 에 걸린 문헌 재료가 {criteria.MAX_MATERIALS}개를 넘어 앞의 "
                f"{criteria.MAX_MATERIALS}개만 봤습니다 — 좁혀 주세요."
            )
        ids.extend(found[: criteria.MAX_MATERIALS])
    ids = list(dict.fromkeys(ids))[: criteria.MAX_MATERIALS]
    if not ids and not notes:
        raise AppError(
            "MNX-CATALOG-0081",
            "재질을 주세요 — catalog_material_id · material_id(사내) · q(이름) 중 하나.",
            status=422,
        )
    rows, total = criteria.collect(
        db,
        ids,
        failure_mode=failure_mode,
        metric=metric,
        property_keys=property_key or None,
        test_method=test_method,
        max_tier=max_tier,
        limit=min(limit, criteria.MAX_ROWS),
    )
    materials = db.scalars(select(CatalogMaterial).where(CatalogMaterial.id.in_(ids))).all()
    return CriteriaOut(
        materials=[
            CriteriaMaterialOut(id=one.id, name=one.name, category=one.category)
            for one in materials
        ],
        rows=[CriteriaRowOut.model_validate(one) for one in rows],
        total=total,
        notes=notes,
    )
