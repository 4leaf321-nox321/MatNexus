"""카탈로그에 직접 넣기 — **이관 밖의 물성 정의·재료·값.**

문헌 카탈로그는 MaterialTwin 스냅샷을 이관해 온 것이라, 저쪽에 없는 물성을 쓰려면
저쪽에 넣고 다시 이관해야 했다(2026-09-12). 여기서는 사람과 AI(MCP)가 정의·재료·값을
직접 넣는다. 그런 줄은 `mt_id` 가 비고 `created_by_id` 가 찬다 — 이관은 그 줄을 모른다.

## 규칙

- **정의의 키는 `local.<domain>.<slug>`** 다. 저쪽 키와 절대 안 겹치고, 사전을 받아
  가는 다른 시스템이 접두어만 보고 「MatNexus 가 만든 키」 를 안다. 키는 한 번 나가면
  안 바뀐다 — 스포크가 그 키로 잇기 때문이다.
- **이미 있는 물성을 또 만들지 않는다.** 이름·별칭이 같은 정의가 있으면 그 키를 알려
  주고 거절한다 — 같은 물성이 두 키로 살면 값 검색이 반씩 갈린다.
- **값은 정의의 단위로 저장한다**(원본 관문과 같은 규칙). 다른 단위로 오면 같은 차원일
  때만 환산한다. MPa 를 Pa 자리에 그대로 넣으면 1000배 틀린다.
- **출처 없는 값은 없다.** 원본이 0건으로 지켜 온 불변식이다. 제목·DOI·URL 중 하나는
  있어야 한다.
- **tier 4 는 근거 없는 값**(계산·추정·가정)이다. 방법이 computed·estimated 면 tier 4
  여야 하고, tier 4 는 `conditions.assumption` 을 단다 — 그래야 화면·MCP 의 경고가 붙는다.
- **지우기는 직접 넣은 줄만.** 이관해 온 줄은 원본이 정본이라 여기서 못 지운다.
- **키는 지우는 대신 폐기한다.** 값·매핑이 걸렸거나 사전이 이미 나간 키는 「그만 쓰고
  저 키를 써라」 로 표시한다. 폐기된 키에는 새 값을 못 달고, 채우기 목록에서 빠지고,
  이름 풀기에서 뒤로 밀리며 새 키를 함께 알려 준다.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.modules.accounts.models import User
from app.modules.catalog import parameters
from app.modules.catalog.models import (
    CatalogDefinition,
    CatalogMaterial,
    CatalogSeries,
    CatalogSource,
    CatalogValue,
)
from app.modules.catalog.ontology_models import PropertyAlias, PropertyLink
from app.modules.catalog.schemas import (
    CatalogMaterialCreate,
    CatalogPropertyCreate,
    CatalogSeriesCreate,
    CatalogSourceIn,
    CatalogValueCreate,
)
from app.shared import dependents, permissions
from app.shared.errors import AppError, Conflict, Forbidden, NotFound
from app.shared.text import clean, compare_key
from matcore import units

#: 직접 만든 정의의 접두어. **바꾸지 않는다** — 사전이 이미 나가 있다.
LOCAL_PREFIX = "local."

#: 원본 어휘 그대로 — 새 값을 만들지 않는다. 화면과 검색이 이 값으로 거른다.
CATEGORIES = ("metal", "polymer", "ceramic", "composite", "foam", "rubber", "molecular")
DOMAINS = (
    "mechanical",
    "thermal",
    "physical",
    "electrical",
    "magnetic",
    "optical",
    "chemical",
    "acoustic",
    "rheological",
    "surface",
    "interface",
    "structure",
)
SOURCE_KINDS = ("journal", "book", "database", "datasheet", "standard", "web", "other")
METHODS = ("measured", "handbook", "digitized", "computed", "estimated")

#: 문헌 재료의 정체를 적는 속성 칸(ADR 0068) — 이 밖의 칸은 거절한다. 규격명(`EN 1.4301`) ·
#: 형태(sheet · bar) · 상태(열처리) · 두께 · 화학식 · 외부 DB id(`{"mp": "mp-149"}`) · 조성.
MATERIAL_ATTRIBUTES = (
    "designation",
    "product_form",
    "condition",
    "thickness_mm",
    "formula",
    "external_ids",
    "composition",
)

#: 상업 이용이 안 되는 라이선스 — SPDX 의 `-NC-` 토막(CC-BY-NC-4.0 · CC-BY-NC-SA-4.0 …).
_NONCOMMERCIAL = re.compile(r"(^|[-_])NC([-_]|$)", re.IGNORECASE)
VALUE_TYPES = ("numeric", "categorical")

_SLUG = re.compile(r"^[a-z][a-z0-9_]{1,60}$")


def is_local(row: CatalogDefinition | CatalogMaterial | CatalogSource | CatalogValue) -> bool:
    return row.mt_id is None


def origin_of(row: CatalogDefinition | CatalogMaterial | CatalogSource | CatalogValue) -> str:
    """`catalog`(이관) · `local`(여기서 직접)."""
    return "local" if is_local(row) else "catalog"


# --- 정의 ---------------------------------------------------------------------


def _same_property(db: Session, name: str) -> CatalogDefinition | None:
    """이름·별칭이 같은 정의. 같은 물성을 두 키로 만들지 않기 위해 본다."""
    needle = compare_key(name)
    found = db.scalar(
        select(CatalogDefinition).where(func.lower(CatalogDefinition.name) == name.lower())
    )
    if found is not None:
        return found
    alias = db.scalar(select(PropertyAlias).where(PropertyAlias.normalized == needle))
    if alias is None:
        return None
    return db.scalar(
        select(CatalogDefinition).where(CatalogDefinition.key == alias.property_key)
    )


def create_property(
    db: Session, payload: CatalogPropertyCreate, user: User
) -> CatalogDefinition:
    """정의 하나를 만든다. 키는 `local.<domain>.<slug>`."""
    name = clean(payload.name)
    if not name:
        raise AppError("MNX-CATALOG-0036", "물성 이름이 비었습니다.", status=422)
    domain = payload.domain.strip().lower()
    if domain not in DOMAINS:
        raise AppError(
            "MNX-CATALOG-0036",
            f"도메인 '{payload.domain}' 은 카탈로그에 없습니다 — "
            f"{', '.join(DOMAINS)} 중 하나.",
            status=422,
        )
    slug = payload.slug.strip().lower()
    if not _SLUG.match(slug):
        raise AppError(
            "MNX-CATALOG-0036",
            "slug 는 영문 소문자로 시작하는 snake_case 여야 합니다 — "
            "예: flexural_modulus_wet.",
            status=422,
        )
    if payload.value_type not in VALUE_TYPES:
        raise AppError(
            "MNX-CATALOG-0036", f"value_type 은 {' · '.join(VALUE_TYPES)} 중 하나.", status=422
        )
    key = f"{LOCAL_PREFIX}{domain}.{slug}"
    if db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == key)) is not None:
        raise AppError(
            "MNX-CATALOG-0037", f"이미 있는 키입니다: {key}", status=409, details={"key": key}
        )
    same = _same_property(db, name)
    if same is not None:
        # 폐기된 키와 이름이 같으면 그 후속 키를 가리킨다 — 폐기한 것을 또 만들지 않게.
        use = same.superseded_by if same.deprecated and same.superseded_by else same.key
        raise AppError(
            "MNX-CATALOG-0037",
            f"'{name}' 은 이미 있는 물성입니다 — 키 {use} 를 쓰세요. "
            "같은 물성이 두 키로 살면 값 검색이 반씩 갈립니다.",
            status=409,
            details={"key": use},
        )

    si_unit = clean(payload.si_unit or "") or None
    if payload.value_type == "numeric":
        if si_unit is None:
            raise AppError(
                "MNX-CATALOG-0036",
                "수치 물성은 단위가 있어야 합니다 — 무차원이면 '1'.",
                status=422,
            )
        # **눈금(HV · ShoreA · IRHD …)도 받는다**(2026-10-20) — 단위가 아니라 읽음이라
        # 단위표에는 없고, 그 기호 그대로 둔다(값도 그 눈금으로만 받는다 —
        # `_to_definition_unit`). 원본의 쇼어 경도는 그렇게 들어와 있는데 새로 만들 길이
        # 없었다.
        #
        # **SI 가 아닌 단위(MPa · GPa · g/cm3)도 받고, 값도 그 단위로 저장한다.** 그래서 사내
        # 항목(SI)으로 옮기는 자리는 언제나 `shared/declared_catalog.si_number` 를 거친다 —
        # 안 거치면 단위 MPa 정의의 210000 이 선언값 210000 Pa 가 된다(2026-11-15).
        found = units.canonical(si_unit) or units.scale(si_unit)
        if found is None:
            raise AppError(
                "MNX-CATALOG-0036",
                f"단위 '{si_unit}' 은 단위표에 없습니다. SI 정본(Pa · J/(kg.K) · 1 …)이나 "
                f"눈금({' · '.join(units.SCALES)})으로 적으세요 — 값을 담고 찾을 때 이 단위로 "
                "환산합니다(눈금은 환산하지 않습니다).",
                status=422,
            )
        si_unit = found

    definition = CatalogDefinition(
        mt_id=None,
        created_by_id=user.id,
        key=key,
        domain=domain,
        name=name,
        symbol=clean(payload.symbol or "") or None,
        si_unit=si_unit,
        value_type=payload.value_type,
        description=clean(payload.description or "") or None,
        test_standard=clean(payload.test_standard or "") or None,
        condition_axes=[one for one in (payload.condition_axes or []) if one.strip()] or None,
    )
    db.add(definition)
    db.flush()
    return definition


def delete_property(db: Session, key: str) -> None:
    """직접 만든 정의만, 아무것도 안 걸려 있을 때만."""
    definition = db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == key))
    if definition is None:
        raise NotFound("MNX-CATALOG-0038", "없는 물성입니다.")
    if not is_local(definition):
        raise AppError(
            "MNX-CATALOG-0039",
            "이관해 온 물성은 여기서 못 지웁니다 — 원본(MaterialTwin)이 정본입니다.",
            status=422,
        )
    values = db.scalar(
        select(func.count()).select_from(CatalogValue).where(CatalogValue.property_key == key)
    )
    links = db.scalar(
        select(func.count()).select_from(PropertyLink).where(PropertyLink.property_key == key)
    )
    aliases = db.scalar(
        select(func.count())
        .select_from(PropertyAlias)
        .where(PropertyAlias.property_key == key)
    )
    held = [
        label
        for count, label in ((values, "값"), (links, "사내 항목 매핑"), (aliases, "별칭"))
        if count
    ]
    if held:
        raise AppError(
            "MNX-CATALOG-0040",
            f"이 물성에 {' · '.join(held)}이 걸려 있어 못 지웁니다 — 먼저 정리하세요.",
            status=409,
        )
    db.delete(definition)
    db.flush()


def deprecate_property(
    db: Session, key: str, *, superseded_by: str | None, note: str | None
) -> CatalogDefinition:
    """키를 폐기한다 — 지우지 않는다. 후속 키가 있으면 그것을 가리킨다.

    후속 키는 실재해야 하고, 자기 자신이 아니어야 하고, 그 자체가 폐기된 키면 안
    된다(사슬을 따라가게 두면 언젠가 고리가 된다).
    """
    definition = db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == key))
    if definition is None:
        raise NotFound("MNX-CATALOG-0038", "없는 물성입니다.")
    target = clean(superseded_by or "") or None
    if target is not None:
        if target == key:
            raise AppError(
                "MNX-CATALOG-0048", "자기 자신을 후속 키로 둘 수 없습니다.", status=422
            )
        successor = db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == target))
        if successor is None:
            raise AppError("MNX-CATALOG-0048", f"후속 키가 없습니다: {target}", status=422)
        if successor.deprecated:
            raise AppError(
                "MNX-CATALOG-0048",
                f"후속 키 {target} 도 폐기된 키입니다 — "
                + (
                    f"그 후속인 {successor.superseded_by} 를 쓰세요."
                    if successor.superseded_by
                    else "살아 있는 키를 고르세요."
                ),
                status=422,
            )
    definition.deprecated_at = datetime.now(UTC)
    definition.superseded_by = target
    definition.deprecation_note = clean(note or "") or None
    # 이 키를 후속으로 가리키던 것들은 그대로 둔다 — 서버가 사슬을 안 따라가므로
    # 화면·MCP 가 「후속도 폐기됨」 을 보고 사람이 다시 가리키게 한다.
    db.flush()
    return definition


@dataclass(frozen=True)
class MigratePlan:
    from_key: str
    to_key: str
    values: int
    values_imported: int
    links: int
    aliases: int
    converted: str | None


def migrate_property(db: Session, key: str, *, to: str | None, dry_run: bool) -> MigratePlan:
    """폐기된 키에 걸린 값·매핑·별칭을 후속 키로 옮긴다.

    **자동으로 하지 않는 이유**: 값은 출처·조건과 한 몸이라 「같은 물성」 이라는 판단을
    기계가 하면 조용히 틀린다. 관리자가 폐기 뒤에 목록을 보고 누른다.

    - 옮기는 값은 **직접 넣은 것만**(`mt_id IS NULL`). 이관해 온 값을 옮기면 다음
      이관이 원래 키로 되돌린다 — 그건 원본(MaterialTwin)에서 고칠 일이다.
    - 두 키의 단위가 다르면 같은 차원일 때만 환산한다. 표가 모르는 눈금은 같은 기호일
      때만 옮긴다.
    - 매핑·별칭은 후속 키에 같은 것이 이미 있으면 겹치는 쪽을 지운다.
    """
    source = db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == key))
    if source is None:
        raise NotFound("MNX-CATALOG-0038", "없는 물성입니다.")
    if not source.deprecated:
        raise AppError(
            "MNX-CATALOG-0050",
            "폐기되지 않은 키입니다 — 먼저 폐기하고 후속 키를 적으세요.",
            status=422,
        )
    target_key = clean(to or "") or source.superseded_by
    if not target_key:
        raise AppError(
            "MNX-CATALOG-0050", "옮길 곳이 없습니다 — 후속 키를 적으세요.", status=422
        )
    target = db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == target_key))
    if target is None or target.deprecated or target.key == source.key:
        raise AppError(
            "MNX-CATALOG-0050",
            f"옮길 곳 {target_key} 이 없거나 폐기된 키입니다.",
            status=422,
        )

    # 단위 — 두 정의의 단위가 다르면 값마다 환산한다.
    factor_note: str | None = None
    src_unit, dst_unit = source.si_unit, target.si_unit
    src_c = units.canonical(src_unit) if src_unit else None
    dst_c = units.canonical(dst_unit) if dst_unit else None
    if src_unit != dst_unit:
        if src_c is None or dst_c is None:
            if units.loose_key(src_unit or "") != units.loose_key(dst_unit or ""):
                raise AppError(
                    "MNX-CATALOG-0050",
                    f"단위가 다릅니다({src_unit} → {dst_unit}) — 표가 모르는 눈금이라 "
                    "환산할 수 없습니다.",
                    status=422,
                )
        elif not units.same_dimension(
            units.unit_of(src_c).dimension, units.unit_of(dst_c).dimension
        ):
            raise AppError(
                "MNX-CATALOG-0050",
                f"차원이 다릅니다({src_unit} → {dst_unit}) — 값을 옮길 수 없습니다.",
                status=422,
            )
        elif src_c != dst_c:
            factor_note = f"{src_c} → {dst_c}"

    local_values = db.scalars(
        select(CatalogValue).where(
            CatalogValue.property_key == key, CatalogValue.mt_id.is_(None)
        )
    ).all()
    imported = db.scalar(
        select(func.count())
        .select_from(CatalogValue)
        .where(CatalogValue.property_key == key, CatalogValue.mt_id.is_not(None))
    )
    links = db.scalars(select(PropertyLink).where(PropertyLink.property_key == key)).all()
    aliases = db.scalars(select(PropertyAlias).where(PropertyAlias.property_key == key)).all()

    plan = MigratePlan(
        from_key=key,
        to_key=target.key,
        values=len(local_values),
        values_imported=int(imported or 0),
        links=len(links),
        aliases=len(aliases),
        converted=factor_note,
    )
    if dry_run:
        return plan

    for value in local_values:
        if factor_note and value.value_num is not None and src_c and dst_c:

            def move(one: float, src: str = src_c, dst: str = dst_c) -> float:
                return units.from_si(units.to_si(one, src), dst)

            value.uncertainty = _spread(move, value.value_num, value.uncertainty)
            value.value_num = move(value.value_num)
            value.unit = dst_c
        value.property_key = target.key
    taken_links = {
        (link.term_id, link.scale)
        for link in db.scalars(
            select(PropertyLink).where(PropertyLink.property_key == target.key)
        )
    }
    for link in links:
        if (link.term_id, link.scale) in taken_links:
            db.delete(link)
        else:
            link.property_key = target.key
    taken_aliases = {
        alias.normalized
        for alias in db.scalars(
            select(PropertyAlias).where(PropertyAlias.property_key == target.key)
        )
    }
    for alias in aliases:
        if alias.normalized in taken_aliases:
            db.delete(alias)
        else:
            alias.property_key = target.key
    db.flush()
    return plan


def undeprecate_property(db: Session, key: str) -> CatalogDefinition:
    definition = db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == key))
    if definition is None:
        raise NotFound("MNX-CATALOG-0038", "없는 물성입니다.")
    definition.deprecated_at = None
    definition.superseded_by = None
    definition.deprecation_note = None
    db.flush()
    return definition


# --- 재료 ---------------------------------------------------------------------


def create_material(
    db: Session, payload: CatalogMaterialCreate, user: User
) -> CatalogMaterial:
    name = clean(payload.name)
    if not name:
        raise AppError("MNX-CATALOG-0041", "재료 이름이 비었습니다.", status=422)
    category = payload.category.strip().lower()
    if category not in CATEGORIES:
        raise AppError(
            "MNX-CATALOG-0041",
            f"category '{payload.category}' 는 카탈로그에 없습니다 — "
            f"{', '.join(CATEGORIES)} 중 하나.",
            status=422,
        )
    same = db.scalar(
        select(CatalogMaterial).where(func.lower(CatalogMaterial.name) == name.lower())
    )
    if same is not None:
        raise AppError(
            "MNX-CATALOG-0042",
            f"'{name}' 은 이미 카탈로그에 있습니다({same.category}) — "
            "그 재료에 값을 더하세요.",
            status=409,
            details={"catalog_material_id": str(same.id)},
        )
    material = CatalogMaterial(
        mt_id=None,
        created_by_id=user.id,
        name=name,
        material_code=clean(payload.material_code or "") or None,
        category=category,
        description=clean(payload.description or "") or None,
        manufacturer=clean(payload.manufacturer or "") or None,
        material_class=clean(payload.material_class or "") or None,
        grade=clean(payload.grade or "") or None,
        subsystem=clean(payload.subsystem or "") or None,
        attributes={**_material_attributes(payload.attributes), "origin": "local"},
    )
    db.add(material)
    db.flush()
    return material


def _material_attributes(given: dict[str, Any] | None) -> dict[str, Any]:
    """정해진 칸만 — 모르는 칸은 까닭을 대고 거절한다."""
    if not given:
        return {}
    unknown = sorted(set(given) - set(MATERIAL_ATTRIBUTES))
    if unknown:
        raise AppError(
            "MNX-CATALOG-0072",
            f"재료 속성에 모르는 칸이 있습니다: {', '.join(unknown)} — "
            f"{', '.join(MATERIAL_ATTRIBUTES)} 만 받습니다.",
            status=422,
            details={"unknown": unknown},
        )
    return {key: value for key, value in given.items() if value not in (None, "", [], {})}


#: 비슷한 재료를 찾을 때 거들떠보지 않는 낱말 — 너무 흔해 같은 재료라는 뜻이 없다.
_COMMON_WORDS = frozenset({"steel", "alloy", "sheet", "film", "the", "and", "of", "for"})


def similar_materials(db: Session, name: str, limit: int = 10) -> list[CatalogMaterial]:
    """이름 낱말이 겹치는 기존 문헌 재료 — 많이 겹치는 것부터. 같은 재료를 또 만들지 않게."""
    words = {
        one
        for one in re.split(r"[^0-9A-Za-z가-힣]+", name.lower())
        if len(one) >= 2 and one not in _COMMON_WORDS
    }
    if not words:
        return []
    clauses = [CatalogMaterial.name.ilike(f"%{one}%") for one in sorted(words)[:8]]
    rows = db.scalars(select(CatalogMaterial).where(or_(*clauses)).limit(200)).all()

    def overlap(row: CatalogMaterial) -> int:
        mine = set(re.split(r"[^0-9A-Za-z가-힣]+", row.name.lower()))
        return len(words & mine)

    return sorted(rows, key=lambda row: (-overlap(row), row.name))[:limit]


def delete_material(db: Session, material_id: uuid.UUID, user: User) -> None:
    material = db.get(CatalogMaterial, material_id)
    if material is None:
        raise NotFound("MNX-CATALOG-0001", "카탈로그에 없는 재료입니다.")
    if not is_local(material):
        raise AppError(
            "MNX-CATALOG-0039",
            "이관해 온 재료는 여기서 못 지웁니다 — 원본(MaterialTwin)이 정본입니다.",
            status=422,
        )
    require_contributor(material.created_by_id, user)
    refs = dependents.references_to(db, table="catalog_materials", pk=material.id)
    if refs:
        # 값(CASCADE)이든 사내 재료 연결(CASCADE)이든 — 조용히 같이 지우지 않는다.
        raise AppError(
            "MNX-CATALOG-0040",
            "이 재료에 "
            + " · ".join(f"{ref.label} {ref.count}건" for ref in refs)
            + " 이 걸려 있어 못 지웁니다 — 먼저 정리하세요.",
            status=409,
        )
    db.delete(material)
    db.flush()


# --- 값 -----------------------------------------------------------------------


def _find_or_make_source(db: Session, given: CatalogSourceIn, user: User) -> CatalogSource:
    """DOI 가 같으면 그 출처, 아니면 제목+연도가 같은 것, 없으면 새로."""
    return find_or_make_source(db, given, user)[0]


def find_or_make_source(
    db: Session, given: CatalogSourceIn, user: User
) -> tuple[CatalogSource, bool]:
    """`(출처, 새로 만들었나)` — 반입 묶음은 새로 만든 출처에만 묶음 표지를 단다(ADR 0068).
    있던 출처는 여러 값이 나눠 쓰는 것이라 묶음의 것이 아니다."""
    kind = given.kind.strip().lower()
    if kind not in SOURCE_KINDS:
        raise AppError(
            "MNX-CATALOG-0043",
            f"출처 종류 '{given.kind}' 는 없습니다 — {', '.join(SOURCE_KINDS)} 중 하나.",
            status=422,
        )
    doi = clean(given.doi or "") or None
    title = clean(given.title or "") or None
    url = clean(given.url or "") or None
    if not (doi or title or url):
        raise AppError(
            "MNX-CATALOG-0043",
            "출처가 비었습니다 — 제목·DOI·URL 중 하나는 있어야 합니다. "
            "출처 없는 값은 안 받습니다.",
            status=422,
        )
    license = clean(given.license or "") or None
    attribution = clean(given.attribution or "") or None
    if license and _NONCOMMERCIAL.search(license):
        raise AppError(
            "MNX-CATALOG-0073",
            f"라이선스 '{license}' 는 상업 이용이 안 됩니다(NC) — 사내에서 쓰는 카탈로그라 "
            "받지 않습니다(ADR 0068).",
            status=422,
        )
    found: CatalogSource | None = None
    if doi:
        found = db.scalar(
            select(CatalogSource).where(func.lower(CatalogSource.doi) == doi.lower())
        )
    if found is None and title:
        query = select(CatalogSource).where(func.lower(CatalogSource.title) == title.lower())
        query = (
            query.where(CatalogSource.year == given.year)
            if given.year is not None
            else query.where(CatalogSource.year.is_(None))
        )
        found = db.scalar(query)
    if found is not None:
        _fill_source(found, given, license, attribution, url)
        return found, False
    source = CatalogSource(
        mt_id=None,
        created_by_id=user.id,
        kind=kind,
        doi=doi,
        url=url,
        title=title,
        authors=clean(given.authors or "") or None,
        year=given.year,
        publisher=clean(given.publisher or "") or None,
        license=license,
        attribution=attribution,
    )
    db.add(source)
    db.flush()
    return source, True


def _fill_source(
    found: CatalogSource,
    given: CatalogSourceIn,
    license: str | None,
    attribution: str | None,
    url: str | None,
) -> None:
    """같은 출처를 다시 쓰면 **빈 칸만 채운다** — 라이선스가 이미 적혀 있고 다르면 거절한다.

    이관해 온 출처(`mt_id`)는 원본이 정본이라 채우지 않는다 — 다음 이관이 원본 값(빈칸)으로
    되돌린다.
    """
    if found.license and license and found.license.lower() != license.lower():
        raise AppError(
            "MNX-CATALOG-0074",
            f"같은 출처에 라이선스가 이미 '{found.license}' 로 적혀 있습니다 — '{license}' 와 "
            "다릅니다. 출처 쪽을 먼저 확인하세요.",
            status=409,
            details={"source_id": str(found.id), "license": found.license},
        )
    if not is_local(found):
        return
    if license and not found.license:
        found.license = license
    if attribution and not found.attribution:
        found.attribution = attribution
    if url and not found.url:
        found.url = url
    authors = clean(given.authors or "") or None
    if authors and not found.authors:
        found.authors = authors


def _to_definition_unit(
    value: float, given_unit: str | None, definition: CatalogDefinition
) -> tuple[float, str | None, str | None]:
    """값을 정의의 단위로. `(값, 단위, 환산 설명 | None)`.

    정의 단위가 표에 없는 눈금(HV)이면 같은 기호만 받는다 — 환산할 수 없다.
    """
    target = definition.si_unit
    given = clean(given_unit or "") or None
    if target is None:
        return value, given, None
    target_c = units.canonical(target)
    if given is None:
        raise AppError(
            "MNX-CATALOG-0044",
            f"단위가 비었습니다 — 이 물성의 단위는 {target} 입니다. 값 옆에 단위를 적으세요.",
            status=422,
        )
    given_c = units.canonical(given)
    if target_c is None:
        if units.loose_key(given) != units.loose_key(target):
            raise AppError(
                "MNX-CATALOG-0044",
                f"이 물성은 {target} 눈금이라 환산할 수 없습니다 — {target} 로 적으세요.",
                status=422,
            )
        return value, target, None
    if given_c is None:
        raise AppError(
            "MNX-CATALOG-0044",
            f"단위 '{given}' 은 단위표에 없습니다 — 이 물성의 단위는 {target} 입니다.",
            status=422,
        )
    if given_c == target_c:
        return value, target_c, None
    if not units.same_dimension(
        units.unit_of(given_c).dimension, units.unit_of(target_c).dimension
    ):
        raise AppError(
            "MNX-CATALOG-0044",
            f"'{given}' 은 {units.unit_of(given_c).dimension} 인데 이 물성은 "
            f"{units.unit_of(target_c).dimension}({target}) 입니다 — 차원이 다릅니다.",
            status=422,
        )
    converted = units.from_si(units.to_si(value, given_c), target_c)
    return converted, target_c, f"{value} {given} → {converted:g} {target_c}"


def _spread(
    convert: Callable[[float], float], value: float | None, spread: float | None
) -> float | None:
    """곁값(불확도)을 값과 **같은 배율로** 옮긴다 — 차이라서 오프셋은 안 받는다.

    (값 + 불확도) 와 값의 환산 차이를 낸다. 배율만 있는 단위(MPa→Pa)에서는 곱하기와 같고,
    오프셋 단위(℃→K)에서는 오프셋이 빠진다. 전에는 불확도를 그대로 둬서(2026-10-04)
    `200 ± 5 GPa` 가 `2e11 ± 5 Pa` 로 저장됐다.
    """
    if spread is None:
        return None
    base = value if value is not None else 0.0
    return convert(base + spread) - convert(base)


def _definition(db: Session, key: str) -> CatalogDefinition:
    """값을 달 수 있는 정의 — 없거나 폐기된 키면 까닭을 대고 거절한다."""
    definition = db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == key))
    if definition is None:
        raise NotFound(
            "MNX-CATALOG-0038",
            f"없는 물성 키입니다: {key} — resolve_property 로 키를 먼저 찾으세요.",
        )
    if definition.deprecated:
        raise AppError(
            "MNX-CATALOG-0049",
            f"'{definition.name}' ({definition.key}) 은 폐기된 키라 새 값을 못 답니다"
            + (
                f" — 대신 {definition.superseded_by} 에 다세요."
                if definition.superseded_by
                else "."
            ),
            status=422,
            details={"superseded_by": definition.superseded_by},
        )
    return definition


def _method(given: str, tier: int) -> str:
    method = given.strip().lower()
    if method not in METHODS:
        raise AppError(
            "MNX-CATALOG-0045", f"method 는 {' · '.join(METHODS)} 중 하나.", status=422
        )
    if method in ("computed", "estimated") and tier != 4:
        raise AppError(
            "MNX-CATALOG-0045",
            f"{method} 값은 근거 없는 값이라 quality_tier 4 여야 합니다.",
            status=422,
        )
    return method


def create_value(
    db: Session,
    material_id: uuid.UUID,
    payload: CatalogValueCreate,
    user: User,
    *,
    source: CatalogSource | None = None,
) -> tuple[CatalogValue, str | None]:
    """값 하나를 넣는다. `(값, 환산 설명 | None)`."""
    material = db.get(CatalogMaterial, material_id)
    if material is None:
        raise NotFound("MNX-CATALOG-0001", "카탈로그에 없는 재료입니다.")
    definition = _definition(db, payload.property_key)
    tier = payload.quality_tier
    method = _method(payload.method, tier)

    value_num = payload.value_num
    value_text = clean(payload.value_text or "") or None
    unit: str | None = None
    note: str | None = None
    uncertainty = payload.uncertainty
    if definition.value_type == "numeric":
        if value_num is None:
            raise AppError(
                "MNX-CATALOG-0045", "수치 물성입니다 — value_num 이 필요합니다.", status=422
            )
        uncertainty = _spread(
            lambda one: _to_definition_unit(one, payload.unit, definition)[0],
            value_num,
            uncertainty,
        )
        value_num, unit, note = _to_definition_unit(value_num, payload.unit, definition)
    elif value_text is None:
        raise AppError(
            "MNX-CATALOG-0045", "범주 물성입니다 — value_text 가 필요합니다.", status=422
        )

    conditions: dict[str, Any] = dict(payload.conditions or {})
    if tier == 4:
        conditions.setdefault("assumption", True)
    # 묶음은 출처를 먼저 정해 넘긴다(ADR 0068) — 값마다 다시 찾지 않는다.
    source = source or _find_or_make_source(db, payload.source, user)

    row = CatalogValue(
        mt_id=None,
        created_by_id=user.id,
        material_id=material.id,
        property_key=definition.key,
        value_num=value_num,
        value_text=value_text,
        unit=unit,
        uncertainty=uncertainty,
        conditions=conditions or None,
        method=method,
        quality_tier=tier,
        source_id=source.id,
        source_detail=clean(payload.source_detail or "") or None,
        notes=clean(payload.notes or "") or None,
    )
    db.add(row)
    db.flush()
    return row, note


def delete_value(db: Session, value_id: uuid.UUID, user: User) -> None:
    row = db.get(CatalogValue, value_id)
    if row is None:
        raise NotFound("MNX-CATALOG-0046", "없는 값입니다.")
    if not is_local(row):
        raise AppError(
            "MNX-CATALOG-0039",
            "이관해 온 값은 여기서 못 지웁니다 — 원본(MaterialTwin)이 정본입니다.",
            status=422,
        )
    require_contributor(row.created_by_id, user)
    _refuse_if_adopted(db, {str(row.id)}, "이 값")
    source_id = row.source_id
    db.delete(row)
    db.flush()
    _drop_orphan_source(db, source_id)


def _refuse_if_adopted(db: Session, value_ids: set[str], what: str) -> None:
    """**사내가 받아 간 값이면 지우지 않는다**(2026-11-28 전반 점검) — 반입 묶음 삭제와 같은
    규칙 (`batches.adopted_by`, `MNX-CATALOG-0079`). 넣은 사람이면 누구나 쓰는 한 건 · 한 벌
    삭제는 이 검사 없이 지워, 선언 물성의 근거(`value_ids`)가 없는 값을 가리켰다."""
    from app.modules.catalog.batches import adopted_by  # batches 가 이 모듈을 부른다

    holders = adopted_by(db, value_ids)
    if holders:
        raise Conflict(
            "MNX-CATALOG-0082",
            f"사내 재료 · 시료 {len(holders)}곳이 {what}을 선언 물성으로 받아 갔습니다 — "
            f"그 선언 물성을 먼저 고치세요: {', '.join(holders[:10])}",
            details={"holders": holders[:50]},
        )


def _drop_orphan_source(db: Session, source_id: uuid.UUID | None) -> None:
    """값을 지운 뒤 **아무 값도 안 가리키는 직접 만든 출처**는 같이 지운다.

    출처는 여러 값이 나눠 쓰므로 값과 함께 지우면 안 되고, 그렇다고 두면 값을 넣고
    지울 때마다 빈 출처가 조용히 쌓인다(실측 2026-09-12). 이관해 온 출처는 원본이
    정본이라 값이 없어도 둔다.
    """
    if source_id is None:
        return
    source = db.get(CatalogSource, source_id)
    if source is None or not is_local(source):
        return
    still = db.scalar(
        select(func.count())
        .select_from(CatalogValue)
        .where(CatalogValue.source_id == source_id)
    )
    if still:
        return
    db.delete(source)
    db.flush()


# --- 이어진 값 한 벌 (ADR 0067) ------------------------------------------------

#: 곡선 축의 단위 — 키가 단위를 말한다. 여기 있는 축만 `x_unit` 으로 환산해 받는다(°C → K).
X_AXIS_UNITS = {
    "temperature_k": "K",
    "temperature_c": "°C",
    "strain_pct": "%",
    "strain": "1",
    "strain_rate_s": "1/s",
    "frequency_hz": "Hz",
    "time_s": "s",
    "duration_h": "h",
    "wavelength_nm": "nm",
    "wavelength_m": "m",
    "humidity_pct": "%",
    "thickness_m": "m",
    "depth_um": "µm",
    "load_n": "N",
    # 균열 성장률의 ΔK(ADR 0071) — MPa·m^0.5 로 적으면 Pa·m^0.5 로 옮긴다.
    "delta_k_pa_sqrt_m": "Pa·m^0.5",
}

#: 축 키의 모양 — 조건 칸 이름이 된다.
_AXIS_KEY = re.compile(r"^[a-z][a-z0-9_]*$")

#: 한 곡선의 점 수 하한. 점 하나는 곡선이 아니다 — 낱값으로 넣는다.
MIN_CURVE_ROWS = 2
#: 산점은 시편 하나의 점도 한 벌이다(런아웃 하나만 보고한 논문이 있다).
MIN_SCATTER_ROWS = 1


@dataclass(frozen=True)
class SeriesMade:
    series: CatalogSeries
    points: list[CatalogValue]
    converted: list[str]


def _axis_value(value: float, given: str | None, x_key: str) -> float:
    """축 값을 키의 단위로. 단위를 모르는 축이면 그대로 받는다(단위를 적었으면 거절)."""
    unit = clean(given or "") or None
    target = X_AXIS_UNITS.get(x_key)
    if unit is None:
        return value
    if target is None:
        raise AppError(
            "MNX-CATALOG-0070",
            f"'{x_key}' 축은 단위를 모릅니다 — 값을 그 키의 단위로 적고 x_unit 을 비우세요.",
            status=422,
        )
    given_c = units.canonical(unit)
    target_c = units.canonical(target)
    if (
        given_c is None
        or target_c is None
        or not units.same_dimension(
            units.unit_of(given_c).dimension, units.unit_of(target_c).dimension
        )
    ):
        raise AppError(
            "MNX-CATALOG-0070",
            f"축 단위 '{unit}' 를 '{x_key}'({target}) 로 옮길 수 없습니다.",
            status=422,
        )
    return units.from_si(units.to_si(value, given_c), target_c)


def _curve_axis(x_key: str | None, definitions: list[CatalogDefinition]) -> str:
    """곡선의 축 — **정의가 말한 조건축**이어야 한다. 같은 온도를 `temperature_c` ·
    `temperature_k` 둘로 적으면 지도 · 검색에서 한 축으로 안 모인다."""
    key = clean(x_key or "") or None
    if key is None or not _AXIS_KEY.match(key):
        raise AppError(
            "MNX-CATALOG-0070",
            "곡선의 축(x_key)이 비었거나 모양이 틀립니다 — 예: temperature_k · strain_pct.",
            status=422,
        )
    for definition in definitions:
        axes = [str(one) for one in definition.condition_axes or []]
        if axes and key not in axes:
            raise AppError(
                "MNX-CATALOG-0070",
                f"'{definition.name}' 의 조건축에 '{key}' 가 없습니다 — "
                f"{', '.join(axes)} 중 하나로 적으세요.",
                status=422,
                details={"axes": axes},
            )
    return key


def _term_value(
    value: float, given: str | None, definition: CatalogDefinition
) -> tuple[float, str | None, str | None, str | None]:
    """계수 하나를 저장할 모양으로. `(값, 단위, 항 단위, 환산 설명)`.

    정의가 무차원(`1`)인 계수 묶음 키(Anand 상수 …)는 항마다 단위가 달라 **환산하지 않고**
    그 항의 단위를 `unit_of_term` 으로 남긴다(ADR 0029 D2). 그 밖은 값 하나와 같이 환산한다.
    """
    unit = _dimensionless_default(given, definition)
    if (
        definition.si_unit is not None
        and units.canonical(definition.si_unit) == "1"
        and unit is not None
        and units.canonical(unit) != "1"
    ):
        return value, definition.si_unit, unit, None
    converted, stored, note = _to_definition_unit(value, unit, definition)
    return converted, stored, None, note


def _dimensionless_default(given: str | None, definition: CatalogDefinition) -> str | None:
    """한 벌의 무차원 열 · 항(tan δ · 상대 탄성률)은 단위를 비워도 `1` 로 본다 — 수십 칸에
    「1」 을 적게 하지 않는다. 차원이 있는 열은 비우면 그대로 거절된다(값 하나와 같다)."""
    unit = clean(given or "") or None
    if unit is None and definition.si_unit and units.canonical(definition.si_unit) == "1":
        return "1"
    return unit


def create_series(
    db: Session,
    material_id: uuid.UUID,
    payload: CatalogSeriesCreate,
    user: User,
    *,
    source: CatalogSource | None = None,
) -> SeriesMade:
    """**이어진 값 한 벌**을 넣는다 — 머리 하나와 점마다 문헌 값 한 줄(ADR 0067).

    점마다 값 하나를 넣을 때와 같은 검사(정의 · 폐기 · 방법 · 등급 · 단위 환산 · 출처)를
    거친다. 출처는 한 번만 찾는다. 축 값이 겹치면 거절한다 — 한 곡선에 같은 온도가 둘이면
    어느 쪽이 그 곡선인지 모른다.
    """
    material = db.get(CatalogMaterial, material_id)
    if material is None:
        raise NotFound("MNX-CATALOG-0001", "카탈로그에 없는 재료입니다.")
    tier = payload.quality_tier
    method = _method(payload.method, tier)
    shared: dict[str, Any] = dict(payload.conditions or {})
    if tier == 4:
        shared.setdefault("assumption", True)
    label = clean(payload.label) or ""
    if not label:
        raise AppError("MNX-CATALOG-0070", "묶음 이름이 비었습니다.", status=422)

    if payload.kind in ("curve", "scatter"):
        plan = _curve_points(db, payload, shared)
    else:
        plan = _term_points(db, payload, shared)
    keys, x_key, model, rows, converted = plan

    source = source or _find_or_make_source(db, payload.source, user)
    series = CatalogSeries(
        material_id=material.id,
        kind=payload.kind,
        label=label,
        x_key=x_key,
        columns=keys,
        model=model,
        conditions=shared or None,
        method=method,
        quality_tier=tier,
        source_id=source.id,
        source_detail=clean(payload.source_detail or "") or None,
        notes=clean(payload.notes or "") or None,
        created_by_id=user.id,
    )
    db.add(series)
    db.flush()
    points: list[CatalogValue] = []
    for key, value, unit, conditions in rows:
        if payload.kind == "parameter_set":
            # 계수 묶음 읽기(`catalog.parameters`)가 이 칸으로 한 벌을 가른다.
            conditions = {**conditions, parameters.SET_ID: f"series-{series.id}"}
        point = CatalogValue(
            mt_id=None,
            created_by_id=user.id,
            material_id=material.id,
            property_key=key,
            value_num=value,
            unit=unit,
            conditions=conditions or None,
            method=method,
            quality_tier=tier,
            source_id=source.id,
            source_detail=series.source_detail,
            series_id=series.id,
            # 산점의 점은 대표값 후보에서 빠진다(ADR 0068) — S-N 점이 피로한도 대표로
            # 서지 않게.
            scatter_point=payload.kind == "scatter",
        )
        db.add(point)
        points.append(point)
    db.flush()
    return SeriesMade(series=series, points=points, converted=converted)


#: `(물성 키, 값, 단위, 조건)` — 점 하나.
_Point = tuple[str, float, str | None, dict[str, Any]]


def _curve_points(
    db: Session, payload: CatalogSeriesCreate, shared: dict[str, Any]
) -> tuple[list[str], str | None, str | None, list[_Point], list[str]]:
    if not payload.columns:
        raise AppError("MNX-CATALOG-0070", "곡선의 물성 열(columns)이 비었습니다.", status=422)
    definitions = [_definition(db, one.property_key) for one in payload.columns]
    keys = [one.key for one in definitions]
    if len(set(keys)) != len(keys):
        raise AppError("MNX-CATALOG-0070", "같은 물성 열이 둘입니다.", status=422)
    for definition in definitions:
        if definition.value_type != "numeric":
            raise AppError(
                "MNX-CATALOG-0070",
                f"'{definition.name}' 은 수치 물성이 아니라 곡선의 열이 될 수 없습니다.",
                status=422,
            )
    x_key = _curve_axis(payload.x_key, definitions)
    if x_key in shared:
        raise AppError(
            "MNX-CATALOG-0070",
            f"공통 조건에 축 '{x_key}' 가 있습니다 — 축 값은 줄마다 적습니다.",
            status=422,
        )
    scatter = payload.kind == "scatter"
    # **산점은 점 하나도 받는다**(2026-10-24, 수집기 요청 — 274벌). 산점의 점은 대표값에서
    # 빠지므로 1점이어도 피로한도 대표에 섞이지 않는다. 낱값으로 넣으면 섞인다.
    if len(payload.rows) < (MIN_SCATTER_ROWS if scatter else MIN_CURVE_ROWS):
        raise AppError(
            "MNX-CATALOG-0070",
            f"곡선은 점이 {MIN_CURVE_ROWS}개 이상이어야 합니다 — 하나면 낱값으로 넣으세요.",
            status=422,
        )
    width = 1 + len(definitions)
    extras = _row_conditions(payload.row_conditions, len(payload.rows), x_key, shared)
    seen: set[float] = set()
    rows: list[tuple[float, list[float | None], dict[str, Any]]] = []
    for number, row in enumerate(payload.rows, start=1):
        if len(row) != width:
            raise AppError(
                "MNX-CATALOG-0070",
                f"{number}번째 줄의 칸이 {len(row)}개입니다 — 축 하나와 열 "
                f"{len(definitions)}개, 모두 {width}칸이어야 합니다.",
                status=422,
            )
        raw_x, *ys = row
        if raw_x is None or not math.isfinite(raw_x):
            raise AppError(
                "MNX-CATALOG-0070", f"{number}번째 줄의 축 값이 비었습니다.", status=422
            )
        x = _axis_value(float(raw_x), payload.x_unit, x_key)
        if all(one is None for one in ys):
            raise AppError(
                "MNX-CATALOG-0070", f"{number}번째 줄에 값이 하나도 없습니다.", status=422
            )
        if any(one is not None and not math.isfinite(one) for one in ys):
            raise AppError(
                "MNX-CATALOG-0070", f"{number}번째 줄에 수가 아닌 값이 있습니다.", status=422
            )
        rounded = float(f"{x:.9g}")
        # **산점은 같은 x 가 여럿이다** — 10⁷ 에서 멈춘 런아웃 · 같은 응력 수준의 반복 시편.
        if rounded in seen and not scatter:
            raise AppError(
                "MNX-CATALOG-0070",
                f"축 값 {x:g} 가 두 번 나옵니다 — 한 곡선에 같은 {x_key} 는 하나입니다.",
                status=422,
            )
        seen.add(rounded)
        rows.append((x, ys, extras[number - 1]))
    rows.sort(key=lambda one: one[0])

    points: list[_Point] = []
    converted: list[str] = []
    for column, (given, definition) in enumerate(
        zip(payload.columns, definitions, strict=True)
    ):
        count = 0
        note: str | None = None
        for x, ys, extra in rows:
            value = ys[column]
            if value is None:
                continue
            stored, unit, said = _to_definition_unit(
                float(value), _dimensionless_default(given.unit, definition), definition
            )
            note = note or said
            count += 1
            points.append((definition.key, stored, unit, {**shared, **extra, x_key: x}))
        if note:
            converted.append(
                f"{definition.name}: {given.unit} → {definition.si_unit} ({count}점)"
            )
    return keys, x_key, None, points, converted


#: 줄마다 점에 더할 수 있는 조건(ADR 0068) — 그 밖은 거절한다. 아무 칸이나 받으면 축이 갈린다.
ROW_CONDITIONS: dict[str, type] = {"runout": bool, "specimen": str, "failure_mode": str}


def _row_conditions(
    given: list[dict[str, Any]] | None, count: int, x_key: str, shared: dict[str, Any]
) -> list[dict[str, Any]]:
    """줄마다 조건 — `rows` 와 같은 길이, 정해진 칸 · 형만."""
    if not given:
        return [{} for _ in range(count)]
    if len(given) != count:
        raise AppError(
            "MNX-CATALOG-0070",
            f"줄마다 조건(row_conditions)이 {len(given)}개인데 줄은 {count}개입니다 — "
            "같아야 합니다.",
            status=422,
        )
    out: list[dict[str, Any]] = []
    for number, one in enumerate(given, start=1):
        extra: dict[str, Any] = {}
        for key, value in (one or {}).items():
            kind = ROW_CONDITIONS.get(key)
            if kind is None or key == x_key or key in shared:
                raise AppError(
                    "MNX-CATALOG-0070",
                    f"{number}번째 줄의 조건 '{key}' 는 받지 않습니다 — "
                    f"{', '.join(ROW_CONDITIONS)} 만(공통 조건 · 축과 겹치지 않게).",
                    status=422,
                )
            if value is None:
                continue
            if not isinstance(value, kind):
                raise AppError(
                    "MNX-CATALOG-0070",
                    f"{number}번째 줄의 '{key}' 는 {kind.__name__} 여야 합니다.",
                    status=422,
                )
            extra[key] = value
        out.append(extra)
    return out


def _term_points(
    db: Session, payload: CatalogSeriesCreate, shared: dict[str, Any]
) -> tuple[list[str], str | None, str | None, list[_Point], list[str]]:
    model = clean(payload.model or "") or None
    if model is None:
        raise AppError(
            "MNX-CATALOG-0070",
            "계수 묶음에는 식 이름(model)이 필요합니다 — 예: anand · prony.",
            status=422,
        )
    if not payload.terms:
        raise AppError("MNX-CATALOG-0070", "계수 묶음의 항(terms)이 비었습니다.", status=422)
    definitions: dict[str, CatalogDefinition] = {}
    seen: set[tuple[str, str]] = set()
    points: list[_Point] = []
    converted: list[str] = []
    for one in payload.terms:
        key = clean(one.property_key or payload.property_key or "")
        if not key:
            raise AppError(
                "MNX-CATALOG-0070",
                f"항 '{one.term}' 의 물성 키가 없습니다 — property_key 를 적으세요.",
                status=422,
            )
        definition = definitions.get(key) or _definition(db, key)
        definitions[key] = definition
        term = clean(one.term) or ""
        if not term:
            raise AppError("MNX-CATALOG-0070", "항 이름(term)이 비었습니다.", status=422)
        # 대소문자를 가른다 — Anand 의 a 와 A 는 다른 상수다.
        if (definition.key, term) in seen:
            raise AppError("MNX-CATALOG-0070", f"항 '{term}' 이 두 번 나옵니다.", status=422)
        seen.add((definition.key, term))
        if not math.isfinite(one.value):
            raise AppError(
                "MNX-CATALOG-0070", f"항 '{term}' 의 값이 수가 아닙니다.", status=422
            )
        value, unit, term_unit, said = _term_value(one.value, one.unit, definition)
        if said:
            converted.append(f"{term}: {said}")
        conditions = {**shared, "model": model, "term": term}
        if term_unit is not None:
            conditions["unit_of_term"] = term_unit
        points.append((definition.key, value, unit, conditions))
    return list(definitions), None, model, points, converted


def delete_series(db: Session, series_id: uuid.UUID, user: User) -> CatalogSeries:
    """벌을 점과 함께 지운다 — 넣은 사람 · 관리자만. 지운 머리를 돌려준다(감사 이름용)."""
    series = db.get(CatalogSeries, series_id)
    if series is None:
        raise NotFound("MNX-CATALOG-0071", "없는 묶음입니다.")
    require_contributor(series.created_by_id, user)
    _refuse_if_adopted(
        db,
        {
            str(one)
            for one in db.scalars(
                select(CatalogValue.id).where(CatalogValue.series_id == series.id)
            )
        },
        "이 벌의 값",
    )
    source_id = series.source_id
    db.execute(delete(CatalogValue).where(CatalogValue.series_id == series.id))
    db.delete(series)
    db.flush()
    _drop_orphan_source(db, source_id)
    return series


def require_contributor(created_by_id: uuid.UUID | None, user: User) -> None:
    """넣은 사람이거나 관리자(시스템·자료)만 지운다 — 사내 자료와 같은 사람 기준(ADR 0035).

    부서 편집 부여는 없다. 문헌은 부서의 것이 아니라 전사의 것이다.
    """
    if permissions.is_data_steward(user) or created_by_id == user.id:
        return
    raise Forbidden("MNX-CATALOG-0047", "다른 사람이 넣은 것은 지울 수 없습니다.")


def creator_names(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = db.execute(select(User.id, User.display_name).where(User.id.in_(ids))).all()
    return {user_id: name for user_id, name in rows}


__all__ = [
    "CATEGORIES",
    "DOMAINS",
    "LOCAL_PREFIX",
    "METHODS",
    "SOURCE_KINDS",
    "create_material",
    "create_property",
    "create_value",
    "creator_names",
    "delete_material",
    "delete_property",
    "delete_value",
    "is_local",
    "origin_of",
]
