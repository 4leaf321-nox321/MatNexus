"""적합과 물성 카드 — **해석에 들어가는 값을 만든다.**

입력은 통계가 낸 대표 곡선이다. 시편 하나가 아니라 여러 개의 평균이어야 하는
이유는 간단하다 — 시편 하나의 물성은 그 시편의 물성이다.

**어느 식이 맞는지 고르지 않는다.** 여러 식을 같은 데이터에 맞춰 나란히 주고
상대 RMSE 로 정렬만 한다. 적합 구간에서 비슷한 두 식이 그 밖에서 갈리므로(Swift 는
계속 올라가고 Voce 는 포화한다), 어디까지 쓸 것인지가 선택을 바꾸고 그것은
해석하는 사람이 안다.
"""

from __future__ import annotations

import io
import math
import uuid
import zipfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app import version
from app.database import get_db
from app.modules.accounts.models import User
from app.modules.catalog.models import CatalogMaterial
from app.modules.fitting import blocks, bundle, card_tiers, lineage, readiness, renderers
from app.modules.fitting.models import (
    REMARK_COMMENT,
    REMARK_PUBLISH_REQUESTED,
    CardBlock,
    ExportFormatHold,
    ExportProfile,
    PropertyCard,
    PropertyCardRemark,
    UnitSystemDef,
)
from app.modules.fitting.schemas import (
    BlockPlotOut,
    BlockSpecOut,
    BomDeckFallbackOut,
    BomDeckIn,
    BomDeckOut,
    BomDeckRowIn,
    BomDeckRowOut,
    BomDeckSkippedOut,
    BuiltinFormatOut,
    CardBlockCreate,
    CardBlockOut,
    CardBlockUpdate,
    CardBundleRequest,
    CardFacetOut,
    CardFacetsOut,
    CardLineageOut,
    CardRemarkIn,
    CardRemarkOut,
    CardSlotIn,
    CardValueOut,
    CardWarningOut,
    CurveBasisIn,
    DeckCheckItemOut,
    DeckCheckOut,
    DeckCheckRequest,
    DeckGrammarOut,
    DeckKeyOut,
    DeckKeysOut,
    DeckLayoutOut,
    DeckLayoutSkippedOut,
    DeckLayoutSpanOut,
    DeckLayoutValueOut,
    DeckLineageIn,
    DeckLineageItemOut,
    DeckLineageOut,
    DeckPreviewIn,
    DeckPreviewOut,
    DeckReadinessOut,
    DeckScanIn,
    DeckScanOut,
    DeckTableOut,
    DeclaredBlockOptionOut,
    DeclaredCardPreviewOut,
    DeclaredCardSaveRequest,
    DeclaredSlotOut,
    DmaPreviewTableOut,
    DmaTemperatureCardPreviewRequest,
    DmaTemperatureCardSaveRequest,
    DmaTemperaturePreviewOut,
    ExportFormatOut,
    ExportProfileActiveRequest,
    ExportProfileCreateRequest,
    ExportProfileOut,
    ExportProfileSaveRequest,
    FamilyOut,
    FitOut,
    FitPreviewOut,
    FitPreviewRequest,
    FittedParameterOut,
    FormatHoldIn,
    FormatHoldOut,
    GroupCardSaveRequest,
    InheritedValueOut,
    LineageRunOut,
    LineageValueOut,
    LveCardSaveRequest,
    MemberCurveOut,
    PairedFormatsOut,
    PowerLineOut,
    PropertyCardOut,
    PropertyCardSaveRequest,
    PropertyCardUpdateRequest,
    PublishAskIn,
    PublishAskOut,
    RateCardSaveRequest,
    ResampleMethodOut,
    ShortRunOut,
    SyntheticPlasticOut,
    UnitSystemBaseUnitsOut,
    UnitSystemCreate,
    UnitSystemDeriveIn,
    UnitSystemOut,
    ViscoelasticCardSaveRequest,
)
from app.modules.grouping.models import GroupResult
from app.modules.materials import declared
from app.modules.materials.models import Material, MaterialParameterSet, Sample, Specimen
from app.modules.processing.models import ProcessingResult
from app.modules.statistics import services as statistics_services
from app.modules.tests.models import TestRun, TestType
from app.modules.viscoelastic.models import MasterCurve, ModulusTable, PronyFit
from app.modules.workspaces.models import Workspace
from app.shared import (
    audit,
    card_notes,
    codes,
    conditions,
    curve_origins,
    curvedata,
    deckmap,
    declared_card,
    declared_slots,
    definition_keys,
    filestore,
    holds,
    hyperelastic_sets,
    litdeck,
    pagination,
    permissions,
    result_staleness,
    steward_notice,
    tiers,
    unit_systems,
)
from app.shared.access import AccessBook, EditAccessOut, access_of
from app.shared.auth import current_user, require_system_admin
from app.shared.declared_card import (
    INHERITED_UNITS,
    Inherited,
)
from app.shared.declared_card import constants as _constants
from app.shared.declared_card import declared as _declared
from app.shared.declared_card import declared_items as _declared_items
from app.shared.declared_card import declared_row as _declared_row
from app.shared.declared_card import declared_table as _declared_table
from app.shared.declared_card import inherit_density as _inherit_density
from app.shared.declared_card import inherit_poisson as _inherit_poisson
from app.shared.declared_card import item_of as _item_of
from app.shared.declared_card import synthetic_plastic as _synthetic_plastic
from app.shared.declared_card import table_items as _table_items
from app.shared.declared_card import temperature_aware as _temperature_aware
from app.shared.declared_card import thermal_block as _thermal_block
from app.shared.errors import AppError, Conflict, Forbidden, NotFound
from app.shared.pagination import Page
from app.shared.request_context import get_client
from matcore import (
    cards,
    curves,
    export,
    fitting,
    prony,
    registry,
    resample,
    runtime,
    statistics,
    units,
    viscoelastic,
)
from matcore.cards import viscoelastic as card_viscoelastic
from matcore.cards.hyperelastic import from_parameter_set
from matcore.export import dyna_base, scan, template, verify
from matcore.export import fallback as deck_fallback
from matcore.export import layout as export_layout
from matcore.export.systems import MM_N_TONNE, UnitSystem
from matcore.fitting import hyperelastic
from matcore.processing import dma
from matcore.processing.tensile import PLASTIC_STRAIN, TRUE_STRESS
from matcore.registry import Produced

router = APIRouter(prefix="/fitting", tags=["fitting"])

#: 적합 곡선을 그릴 점 수. 데이터와 겹쳐 보는 용도라 이 정도면 충분하다.
CURVE_POINTS = 120

#: 경화식 적합에 쓰는 축. **공칭이 아니라 진응력·진소성변형률이다** — 솔버가
#: 받는 것이 이쪽이고, 공칭으로 맞춘 파라미터를 넣으면 조용히 틀린 해석이 된다.
FIT_X = "strain_true_plastic"
FIT_Y = "stress_true"


@router.get("/families", response_model=list[FamilyOut])
def list_families(
    material_id: uuid.UUID | None = Query(default=None),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[FamilyOut]:
    """등록된 적합식. **화면이 이 응답만으로 목록을 그린다.**

    재료를 주면 그 재료군에서 뜻이 있는 것만 낸다. **금속 경화식과 고무 초탄성을
    한 목록에 섞어 RMSE 로 줄 세우면 안 된다** — 같은 물음의 답이 아니다.
    """
    fitting.load_builtin()
    material = db.get(Material, material_id) if material_id else None
    return [
        FamilyOut(
            key=family.key,
            label=family.label,
            describe=family.describe,
            parameter_names=list(family.parameter_names),
            parameter_units=list(family.parameter_units),
            block=family.block,
            x_label=family.x_label,
            y_label=family.y_label,
        )
        for family in fitting.families_for(material.family if material else None)
    ]


def _produced(item: Produced) -> CardValueOut:
    return CardValueOut(
        key=item.key,
        label=item.label,
        si_unit=item.si_unit,
        help=item.help,
        property_key=item.property_key,
        is_span=item.is_span,
    )


@router.get("/blocks", response_model=list[BlockSpecOut])
def list_blocks(user: User = Depends(current_user)) -> list[BlockSpecOut]:
    """등록된 물성 블록. **화면이 이 응답만으로 카드를 그린다.**

    화면이 `elastic`·`viscoelastic` 같은 이름을 하나도 모른다 — 그것이 새 물성을
    더하는 값을 마이그레이션 0·화면 0 으로 만드는 자리다(D7).
    """
    cards.load_builtin()
    # **어느 블록이 덱에 실리는지는 렌더러들이 안다.** 전에는 블록이 스스로
    # 선언했는데(`to_card is not None`), 실제로 쓰이는지와 어긋날 수 있었다 —
    # 지금은 등록된 솔버들이 실제로 요구하는 것에서 계산한다.
    in_decks = export.blocks_in_decks()
    return [
        BlockSpecOut(
            key=spec.key,
            label=spec.label,
            help=spec.help,
            produces=[_produced(one) for one in spec.produces],
            rows=[_produced(one) for one in spec.rows],
            in_deck=spec.key in in_decks,
            curve=list(spec.curve) if spec.curve else None,
            kind_priority=spec.kind_priority,
            plot=(
                BlockPlotOut(
                    x=spec.plot.x,
                    y=spec.plot.y,
                    log_x=spec.plot.log_x,
                    log_y=spec.plot.log_y,
                    hollow=spec.plot.hollow,
                    line=(
                        PowerLineOut(
                            coefficient=spec.plot.line.coefficient,
                            exponent=spec.plot.line.exponent,
                            knee=spec.plot.line.knee,
                            exponent2=spec.plot.line.exponent2,
                        )
                        if spec.plot.line
                        else None
                    ),
                )
                if spec.plot
                else None
            ),
        )
        for spec in cards.list_blocks()
    ]


#: 출처 코드 → 덱에 적을 말. **7850 이 실측인지 관례값인지 덱만 봐서는 모른다.**
#: 솔버 결과를 놓고 "이 물성 어디서 났나" 를 묻는 자리에서, 값만 있고 출처가
#: 없으면 되짚을 데가 없다.
SOURCE_NOTES = {
    "measured": "이 시험들에서 잰 값",
    "sample": "시료에서 잰 값",
    "material": "재료에 적힌 공칭값",
    "manual": "사람이 직접 넣은 값",
    "mixed": "잰 값과 사람이 넣은 값을 섞은 평균",
    "prony": "Prony 적합의 순간 탄성률",
    "statistics": "채택한 시험 결과들의 평균",
    "lve": "선형 점탄성 구간의 탄성률(시험 평균)",
}


def _origin(source: str) -> str:
    """출처 코드를 사람이 읽는 말로. 모르는 코드면 빈 문자열.

    선언 물성은 `declared:<어디서>` 로 온다(ADR 0016). **「적은 값」이라는
    사실이 앞에 오게 한다** — 덱만 받은 사람에게는 잰 값인지 적은 값인지가
    핸드북 이름보다 먼저 알아야 할 것이다.
    """
    if source.startswith("declared:"):
        mark = source.removeprefix("declared:")
        code, approved = tiers.split_declared(mark)
        where = declared.SOURCES.get(code)
        fetched = tiers.catalog_tier_in(mark)
        # 승인은 「누가 근거를 확인했나」 라 출처 곁에 함께 적는다(ADR 0049). 문헌 카탈로그에서
        # 받아 온 값이면 그 문헌 값의 등급도 — 덱만 받은 사람이 숫자의 무게를 되짚는 자리다.
        parts = [
            part
            for part in (
                where,
                f"문헌 카탈로그 {fetched}등급 값" if fetched else None,
                "자료 관리자 승인" if approved else None,
            )
            if part
        ]
        return f"사람이 적은 값 ({' · '.join(parts)})" if parts else "사람이 적은 값"
    if source.startswith("equivalent:"):
        what = source.removeprefix("equivalent:")
        return f"{what} 등가값 — 이 칸이 뜻하는 시험의 값이 아님(등급 3 상한)"
    if source.startswith("group:"):
        plugin_id = source.removeprefix("group:")
        try:
            label = registry.get(plugin_id).label
        except KeyError:
            label = plugin_id
        return f"묶음 「{label}」 이 시험들에서 낸 값"
    return SOURCE_NOTES.get(source, "")


def _condition_text(values: dict[str, Any], slot: str) -> str:
    """칸에 붙은 조건 — ` @ 1 GHz` · ` @ 587.6 nm`. 표가 있으면 표가 말하므로 첫 값의
    조건만."""
    frequency = values.get(f"{slot}_frequency_hz")
    if isinstance(frequency, int | float):
        for symbol in ("GHz", "MHz", "kHz"):
            shown = units.from_si(float(frequency), symbol)
            if shown >= 1:
                return f" @ {shown:.6g} {symbol}"
        return f" @ {float(frequency):.6g} Hz"
    wavelength = values.get(f"{slot}_wavelength_m")
    if isinstance(wavelength, int | float):
        return f" @ {units.from_si(float(wavelength), 'nm'):.6g} nm"
    return ""


def _declared_blocks(
    db: Session,
    material: Material,
    poisson_override: float | None,
    density_override: float | None,
) -> tuple[dict[str, Any], dict[str, Any], list[InheritedValueOut]]:
    """적어 둔 값만으로 만들 블록들과 **그 근거 목록** — 조립은 `shared/declared_card`.

    근거 목록을 화면의 모양(`InheritedValueOut`)으로 옮기는 것만 여기서 한다.
    """
    elastic, thermal, found = declared_card.declared_blocks(
        db, material, poisson_override, density_override
    )
    return (
        elastic,
        thermal,
        [
            InheritedValueOut(
                key=key,
                label=label,
                value=one.value,
                si_unit=INHERITED_UNITS[key],
                source=one.source,
                detail=one.detail,
            )
            for key, label, one in found
        ],
    )


def _samples_of(db: Session, group: statistics_services.Group) -> list[Sample]:
    """묶음에 든 시료들. **지운 것은 뺀다.**

    시편이 남아 있으면 시료를 못 지우므로 지금은 여기로 지운 시료가 들어올 길이
    없다. 그래도 거른다 — 그 전제가 깨지는 날(시편까지 지우고 시료를 지우는
    경로가 생기는 날) 이 함수는 조용히 틀린 밀도를 내놓는다.
    """
    ids = {member.specimen.sample_id for member in group.members}
    if not ids:
        return []
    return list(
        db.scalars(select(Sample).where(Sample.id.in_(ids), Sample.deleted_at.is_(None)))
    )


def _visible_material(db: Session, user: User, material_id: uuid.UUID) -> Material:
    """볼 권한이 있는 재료 하나."""
    material = db.scalar(
        permissions.visible_materials(db, user).where(Material.id == material_id)
    )
    if material is None:
        raise NotFound("MNX-MATERIALS-0001", "재료를 찾을 수 없습니다.")
    return material


#: 기대값과 카드 값이 이만큼 안에 들면 같다고 본다. 사람이 「205 GPa」 라고 말할
#: 때 카드가 204.98 GPa 인 것은 다른 값이 아니다 — 여기서 자릿수까지 맞추라고 하면
#: 이 검사는 늘 실패하고, 그러면 아무도 안 쓴다.
EXPECT_TOLERANCE = 0.01

#: 네킹을 자르는 단계와 그 옵션. **이름을 여기 적는다** — 처리 플러그인이
#: 무엇을 하는지는 부서의 데이터가 아니라 계산의 성질이다.
TRUE_PLASTIC = "tensile.true_plastic"
CUT_POLICY = "manual_index"


def _necking_plastic_strain(member: statistics_services.Member) -> float | None:
    """이 시편의 네킹 후보를 **진소성변형률로 옮긴다.** 못 옮기면 `None`.

    후보 단계(`tensile.necking_candidate`)는 **공칭**으로 재고 카드 표는 **진소성**
    이다. 같은 축으로 옮겨야 「표의 어디부터가 네킹 뒤인지」 를 셀 수 있다.

    변환은 `tensile.true_plastic` 이 하는 것과 같은 식이다 — 두 벌로 두면 언젠가
    서로 다른 경계를 말한다. 탄성계수도 그 단계가 실제로 쓴 값을 그대로 쓴다.
    """
    scalars = {str(one.get("key")): one.get("value") for one in member.result.scalars or []}
    eng_strain = scalars.get("necking_candidate_strain")
    eng_stress = scalars.get("necking_candidate_stress")
    # **탄성계수는 잰 값에서 읽는다.** 단계 옵션은 `@youngs_modulus` 처럼 앞 단계를
    # 가리키는 참조일 수 있어 숫자가 아니다(실측 2026-09-10 — 그것 때문에 경계를
    # 못 세고 「단계가 없다」 고 답했다). 옵션은 직접 넣은 숫자일 때만 쓴다.
    modulus: Any = scalars.get("youngs_modulus")
    if modulus is None:
        for step in member.result.steps_snapshot or []:
            if str(step.get("plugin")) == TRUE_PLASTIC:
                modulus = (step.get("options") or {}).get("youngs_modulus")
    if eng_strain is None or eng_stress is None or modulus is None:
        return None
    try:
        strain_value = float(eng_strain)
        stress_value = float(eng_stress)
        modulus_value = float(modulus)
    except (TypeError, ValueError):
        return None
    if strain_value <= -1 or modulus_value <= 0:
        return None
    true_strain = math.log1p(strain_value)
    true_stress = stress_value * (1.0 + strain_value)
    return true_strain - true_stress / modulus_value


def _uncut_necking(
    group: statistics_services.Group, strain: Sequence[float] | np.ndarray
) -> list[str]:
    """네킹을 안 자른 곡선이 섞여 있으면 **얼마나 섞였는지까지** 말한다.

    ## 왜 짚어야 하나

    네킹 뒤의 공칭 응력-변형률은 **균일 변형이 아니라서 진응력 변환식이 성립하지
    않는다.** 안 자르고 변환하면 그 구간의 진응력이 실제보다 낮게 나오고, 그
    표가 그대로 `*PLASTIC` 으로 간다 — **덱은 멀쩡히 돌고 재료만 무르게
    계산된다.**

    ## 왜 개수까지 세나 (실측 2026-09-10)

    처음에는 「섞여 있습니다」 까지만 말했다. 그런데 그 문장만으로는 **심각한지
    아닌지를 못 정한다** — 마지막 두 점이 걸친 것과 표의 5분의 1이 네킹 뒤인 것은
    다른 이야기다. 실제로 AI 에게 덱을 뽑게 했더니, 이 경고를 받고도 판단이 안 서서
    처리를 따로 돌려 후보 위치를 구하고 진소성변형률로 손수 환산해 「마지막 32점이
    네킹 이후」 를 스스로 계산했다. **그 계산은 여기가 이미 할 수 있는 것이다.**

    ## 경계는 **가장 이른** 후보다

    대표 곡선은 시편들의 평균이다. 한 시편이 0.14 에서 네킹했고 다른 시편이 0.16
    이면, 0.14 를 넘는 구간의 평균에는 이미 네킹 뒤 자료가 섞여 있다 — 그러니
    가장 이른 것을 경계로 본다.

    ## 왜 막지는 않나

    어디서 네킹이 시작됐는지는 곡선만 봐서는 확정할 수 없다(그래서 그 단계가
    「후보」다). 한 번 재고 해석부터 돌려 보는 것은 정상 작업이고, 막으면 사람은
    시스템 밖에서 계산해 카드 없이 덱을 만든다 — 그러면 근거가 아무 데도 안
    남는다. 초탄성의 Drucker 검사와 같은 자리다.
    """
    uncut: list[str] = []
    boundaries: list[float] = []
    for member in group.members:
        for step in member.result.steps_snapshot or []:
            if str(step.get("plugin")) != TRUE_PLASTIC:
                continue
            options = step.get("options") or {}
            if str(options.get("necking_policy") or "") != CUT_POLICY:
                uncut.append(member.run.record_name)
                found = _necking_plastic_strain(member)
                if found is not None:
                    boundaries.append(found)
    if not uncut:
        return []

    head = (
        f"네킹을 안 자른 곡선이 {len(uncut)}건 섞여 있습니다({', '.join(uncut[:3])}"
        f"{' 외' if len(uncut) > 3 else ''})."
    )
    tail = (
        "네킹 뒤는 균일 변형이 아니라 진응력 변환식이 성립하지 않습니다 — 그 구간이 "
        "소성 표에 들어가면 재료가 실제보다 무르게 계산됩니다. 처리의 "
        "'진응력·진소성변형률' 단계에서 네킹 경계를 '지정한 위치에서 자름' 으로 두고, "
        "앞 단계가 낸 후보 위치를 이어 붙이세요."
    )

    points = [float(one) for one in strain]
    if not boundaries or not points:
        # 후보 단계를 안 돌렸으면 셀 수가 없다. **그 사실을 말한다** — 숫자가
        # 없는 이유를 안 적으면 「괜찮아서 안 적었나」 로 읽힌다.
        return [
            f"{head} 얼마나 섞였는지는 세지 못했습니다 — 이 곡선들에는 '네킹 후보' "
            f"단계가 없어 경계를 계산할 자리가 없습니다. {tail}"
        ]

    boundary = min(boundaries)
    beyond = sum(1 for one in points if one > boundary)
    largest = max(points)
    if beyond == 0:
        return [
            f"{head} 다만 표는 소성변형률 {largest:.4g} 까지고 가장 이른 네킹 후보는 "
            f"{boundary:.4g} 이라, **표에 들어간 네킹 뒤 점은 없습니다.** {tail}"
        ]
    return [
        f"{head} 표는 소성변형률 {largest:.4g} 까지 가는데 가장 이른 네킹 후보는 "
        f"{boundary:.4g} 입니다 — **마지막 {beyond}점"
        f"({beyond / len(points):.0%})이 네킹 이후입니다.** {tail}"
    ]


def _thermal_notes(material: Material, thermal: dict[str, Any]) -> list[str]:
    """열물성 값마다 근거 한 줄. 블록에 실린 것만 적는다.

    **두 카드 경로가 같은 문장을 낸다.** 각자 만들면 한쪽만 고쳐지고, 그때
    같은 재료의 두 카드가 서로 다른 근거를 들게 된다.
    """
    return [
        f"{label}: {found.detail}"
        for key, label in _declared_items("thermal").items()
        if key in thermal
        for found in [_declared(material, label)]
        if found.detail
    ]


def _chosen(
    group: statistics_services.Group, wanted: list[uuid.UUID] | None
) -> statistics_services.Group:
    """고른 시험만 남긴 묶음. `wanted` 가 비면 그대로 돌려준다.

    **모르는 id 는 조용히 넘기지 않는다.** 열 건 중 둘을 빼려고 id 를 적었는데
    하나가 오타면, 말없이 아홉 건으로 카드가 만들어진다 — 그 카드는 자기가
    아홉 건짜리인 줄 알고 근거까지 그렇게 적는다.
    """
    if wanted is None:
        return group
    if not wanted:
        raise AppError("MNX-FITTING-0021", "쓸 시험을 하나도 고르지 않았습니다.", status=422)

    have = {member.run.id: member for member in group.members}
    missing = [str(one) for one in wanted if one not in have]
    if missing:
        raise AppError(
            "MNX-FITTING-0022",
            "고른 시험 중 이 묶음에 채택돼 있지 않은 것이 있습니다: " + ", ".join(missing),
            status=422,
        )

    # **적은 순서가 아니라 원래 순서를 지킨다.** 근거에 적히는 이름 차례가
    # 화면에 보인 차례와 다르면, 같은 카드인지 눈으로 확인할 수 없다.
    picked = [member for member in group.members if member.run.id in set(wanted)]
    dropped = len(group.members) - len(picked)
    return replace(
        group,
        members=picked,
        # 채택은 됐지만 이번 카드에서 뺀 것도 「빠진 수」에 함께 센다 — 화면이
        # n 이 왜 그 수인지 말할 수 있어야 한다.
        skipped_unadopted=group.skipped_unadopted + dropped,
    )


def _available_columns(db: Session, user: User, payload: FitPreviewRequest) -> set[str]:
    """이 묶음의 채택 결과가 가진 열 — 어느 식을 물릴 수 있는지 가르는 근거."""
    _, groups = statistics_services.groups_for_material(db, user, payload.material_id)
    group = statistics_services.pick_group(
        groups,
        payload.test_type_key,
        payload.orientation,
        statistics_services.requested_temperature(payload),
    )
    if group is None:
        return set()
    found: set[str] = set()
    for member in group.members:
        found.update(member.result.columns)
    return found


@dataclass(frozen=True)
class _Represented:
    """대표 곡선 — 적합에 쓸 축의 점과, 그것이 **무엇인지**(평균·하한 …)."""

    group: statistics_services.Group
    x: np.ndarray
    y: np.ndarray
    notes: list[str]
    label: str
    reference: list[tuple[float, float]]
    """평균이 아니면 평균 곡선(같은 축, 같은 다듬기). 평균이면 비어 있다."""


def _basis(payload: CurveBasisIn | None) -> statistics.CurveBasis | None:
    return (
        statistics.CurveBasis(kind=payload.kind, method=payload.method, k=payload.k)
        if payload is not None
        else None
    )


def _representative(
    db: Session,
    user: User,
    material_id: uuid.UUID,
    test_type_key: str,
    orientation: str,
    family: fitting.Family | None = None,
    test_run_ids: list[uuid.UUID] | None = None,
    basis: statistics.CurveBasis | None = None,
    temperature: statistics_services.TemperatureChoice = statistics_services.ANY_TEMPERATURE,
) -> _Represented:
    """대표 곡선에서 **그 식이 쓰는 축**을 꺼낸다.

    금속 경화식은 진응력·진소성변형률, 고무 초탄성은 공칭이다 — 축은 식이 안다
    (`Family.x_column`). 전에는 이 함수가 금속의 축을 상수로 들고 있었다.

    **여러 개의 평균이 낫다.** 하나로 적합하면 그 시편의 물성을 재료의 물성이라고
    부르는 셈이고, 그 시편이 하필 이상치였는지 알 방법이 없다.

    그렇다고 **막지는 않는다.** 한 번 재고 해석부터 돌려 보는 것은 정상 작업이고,
    막으면 사람은 시스템 밖에서 계산해 카드 없이 덱을 만든다 — 그러면 근거가
    아무 데도 안 남는다. 대신 표본 수를 카드에 박고(`source.sample_count`),
    1건이면 그 사실을 근거에 문장으로 남긴다.

    **시험 온도도 묶음의 열쇠다**(2026-11-15, `temperature`). 그 방향에 온도 묶음이 둘 이상인데
    온도를 안 주면 422 — 있는 온도를 댄다(`statistics_services.pick_group`).
    """
    _, groups = statistics_services.groups_for_material(db, user, material_id)
    group = statistics_services.pick_group(groups, test_type_key, orientation, temperature)
    if group is None:
        raise NotFound("MNX-FITTING-0001", "그 묶음을 찾을 수 없습니다.")
    if not group.members:
        raise AppError(
            "MNX-FITTING-0002",
            "채택된 시험이 없습니다. 시험 상세의 '처리' 탭에서 돌려 보고 저장한 뒤 "
            "'채택' 을 누르면 그 곡선이 여기로 들어옵니다.",
            status=422,
        )

    total = len(group.members)
    group = _chosen(group, test_run_ids)
    x_column = family.x_column if family else FIT_X
    y_column = family.y_column if family else FIT_Y
    # **구간이 달라도 맞춰서 만든다** — 그리고 맞췄다는 문장이 근거에 남는다. 전에는
    # 「레시피의 재샘플 구간을 고정한 뒤 다시 처리하세요」 로 막았고, 시편 열 개면
    # 그것이 열 번의 일이었다(2026-09-18 요청).
    curve, notes = statistics_services.curve_table(
        db, group, x=x_column, y=y_column, align=True, basis=basis
    )
    # **유난히 짧은 시편은 자동으로 빼지 않고 말한다.** 그 시편이 공통 구간의 끝을
    # 정하면 나머지의 뒤쪽이 통째로 잘린다 — 빼는 것은 사람이 정한다.
    for short in statistics_services.short_members(group, x=x_column, y=y_column):
        notes.append(
            f"'{short.member.run.record_name}' 의 '{x_column}' 폭이 {short.span:.4g} 로 "
            f"나머지(보통 {short.typical_span:.4g})의 절반이 안 됩니다 — 일찍 끊어진 시편이면 "
            f"「쓸 시험」 에서 빼세요. 넣은 채면 대표 곡선이 거기까지만 갑니다."
        )
    if len(group.members) != total:
        # **뺐다는 사실이 카드에 남아야 한다.** 표본 수만 적으면 「원래 8건이었나
        # 둘을 뺐나」 를 나중에 아무도 답할 수 없다.
        notes = [
            f"채택된 {total}건 중 {len(group.members)}건만 썼습니다"
            f" ({total - len(group.members)}건 뺌).",
            *notes,
        ]
    if curve is None:
        if basis is not None and basis.kind != "mean":
            # **기준이 못 선 것은 곡선이 없는 것과 다르다.** 열이 없다고 안내하면 레시피를
            # 뒤지게 된다 — 이유는 시편 수·흩어짐이다(`statistics.pick_curve` 의 말).
            raise AppError(
                "MNX-FITTING-0043",
                "이 기준으로 대표 곡선을 만들 수 없습니다. " + " ".join(notes),
                status=422,
            )
        raise AppError(
            "MNX-FITTING-0003",
            "대표 곡선을 만들 수 없습니다. "
            + " ".join(notes)
            + f" 레시피가 '{x_column}'·'{y_column}' 열을 만드는지 확인하세요.",
            status=422,
        )
    # **고른 기준의 곡선이 적합의 입력이다**(2026-09-29). 기준을 안 줬으면 평균 — 전과 같다.
    chosen = np.asarray(curve.get("picked", curve["mean"]), dtype=np.float64)
    label = str(curve.get("picked_label", "평균"))
    # **적합 전에 구간을 다듬는다.** 무엇을 다듬는지는 식이 안다 — 금속은 탄성
    # 구간의 자국을 걷고(안 걷으면 x 가 전부 0 인 점 수십 개가 적합을 지배해서
    # 식이 맞는데도 R² 가 0.4 로 나온다), 고무는 식이 성립하지 않는 점을 걷는다.
    prepare = (family.prepare if family else None) or fitting.plastic_branch
    strain, stress, trimmed = prepare(chosen[:, 0], chosen[:, 1])
    reference: list[tuple[float, float]] = []
    if label != "평균":
        # 평균도 **같은 다듬기**를 거쳐 곁에 둔다 — 다듬기 전의 평균을 깔면 탄성 구간의
        # 자국까지 그려져, 얼마나 물러섰는지 견줄 수가 없다.
        mean = np.asarray(curve["mean"], dtype=np.float64)
        mean_x, mean_y, _ = prepare(mean[:, 0], mean[:, 1])
        reference = [(float(px), float(py)) for px, py in zip(mean_x, mean_y, strict=True)]
    single = (
        [
            "시편 1개의 곡선으로 적합했습니다 — 재료의 대푯값이 아니라 그 시편의 "
            "값입니다. 흩어짐을 모르므로 이 파라미터가 얼마나 재현되는지도 알 수 "
            "없습니다."
        ]
        if len(group.members) == 1
        else []
    )
    return _Represented(
        group=group,
        x=strain,
        y=stress,
        notes=[*notes, *single, *trimmed],
        label=label,
        reference=reference,
    )


#: 시편마다 달라도 되는지 견주는 속도 조건 — 인장은 탄성 · 소성 구간 속도, 그 밖은 시험 속도.
SPEED_KEYS = ("speed_elastic", "speed_plastic", "test_speed", "crosshead_speed", "strain_rate")


def _card_warnings(db: Session, group: statistics_services.Group) -> list[dict[str, str]]:
    """대표를 만든 시험들의 경고 — 카드 근거에 실린다(2026-11-14, VOC 53~58).

    - 채택된 처리 결과가 든 경고(시험 점검 · 단계 경고) — 채택할 때 확인한 그것이다.
    - **속도가 시편마다 다르면**(VOC 55) — 속도에 민감한 재료면 대표 곡선이 섞인 속도의 평균이
      된다. 1 % 안은 같은 속도로 본다.
    - **낡은 채택 결과**(2026-11-15) — 그 결과를 낸 뒤 시편 치수 · 원본이 바뀌었다
      (`shared/result_staleness`). 옛 치수로 낸 응력 · 탄성률이 카드에 들어간다.
    """
    found = [
        {
            "record_name": member.run.record_name,
            "label": str(one.get("label", "")),
            "message": str(one.get("message", "")),
        }
        for member in group.members
        for one in member.result.warnings or []
        if isinstance(one, dict)
    ]
    found.extend(
        _stale_warnings(db, [(member.run, member.result) for member in group.members])
    )
    fields = {one.key: one for one in conditions.condition_fields(db, group.test_type.id)}
    for key in SPEED_KEYS:
        values = [
            (member, float(member.run.conditions[key]))
            for member in group.members
            if isinstance((member.run.conditions or {}).get(key), int | float)
        ]
        if len(values) < 2:
            continue
        low = min(value for _, value in values)
        high = max(value for _, value in values)
        if high - low <= 0.01 * max(abs(high), 1e-30):
            continue
        field = fields.get(key)
        unit = (
            (values[0][0].run.input_units or {}).get(key)
            or (field.si_unit if field else None)
            or "SI"
        )
        if unit != "SI":
            low, high = units.from_si(low, unit), units.from_si(high, unit)
        found.append(
            {
                "record_name": "",
                "label": "시험 조건",
                "message": f"{field.label if field else key} 가 시편마다 다릅니다 — "
                f"{low:.4g}~{high:.4g} {unit}. 속도에 민감한 재료면 대표 곡선이 섞인 속도의 "
                "평균입니다.",
            }
        )
    return found


def _stale_warnings(
    db: Session, used: Sequence[tuple[TestRun, ProcessingResult]]
) -> list[dict[str, str]]:
    """카드 근거의 경고 줄 — 시험마다 「낡은 결과」(`shared/result_staleness`)와 「실측이 아닌
    곡선」(`shared/curve_origins`, 2026-11-17). 없으면 빈 것. 막지 않는다 — 카드에 남긴다."""
    stale = [
        {"record_name": run.record_name, "label": result_staleness.LABEL, "message": message}
        for run, result in used
        for message in result_staleness.reasons(db, run, result)
    ]
    origin = [
        {
            "record_name": run.record_name,
            "label": curve_origins.LABEL,
            "message": curve_origins.warning(run.curve_origin),
        }
        for run in dict.fromkeys(run for run, _ in used)
        if not curve_origins.is_measured(run.curve_origin)
    ]
    return [*stale, *origin]


def _unmeasured_runs(db: Session, card: PropertyCard) -> list[TestRun]:
    """카드 근거 시험 가운데 **지금** 곡선 출처가 실측이 아닌 것 — 이름 차례."""
    ids: list[uuid.UUID] = []
    for raw in (card.source or {}).get("test_run_ids") or []:
        try:
            ids.append(uuid.UUID(str(raw)))
        except ValueError:
            continue
    if not ids:
        return []
    return [
        run
        for run in db.scalars(
            select(TestRun).where(TestRun.id.in_(ids)).order_by(TestRun.record_name)
        )
        if not curve_origins.is_measured(run.curve_origin)
    ]


def _live_source(db: Session, card: PropertyCard) -> dict[str, Any]:
    """카드 근거 — 「실측이 아닌 곡선」 경고만 **지금의 시험 출처로** 바꿔 낸다(2026-11-28 전반
    점검).

    저장된 근거는 그대로 둔다(카드는 불변). 경고는 만들 때 찍어 둔 것이라, ADR 0096 의
    흐름(곡선 점검 → 출처를 「덱 카드에서 복원」 으로 고침) 뒤에도 기존 카드에 안 섰다."""
    source = dict(card.source or {})
    kept = [
        one
        for one in source.get("warnings") or []
        if not (isinstance(one, dict) and one.get("label") == curve_origins.LABEL)
    ]
    live = [
        {
            "record_name": run.record_name,
            "label": curve_origins.LABEL,
            "message": curve_origins.warning(run.curve_origin),
        }
        for run in _unmeasured_runs(db, card)
    ]
    if kept or live or "warnings" in source:
        source["warnings"] = [*kept, *live]
    return source


def _fit_out(
    result: fitting.FitResult | fitting.Blended, *, extrapolate_to: float | None = None
) -> FitOut:
    """적합된 식을 그려 함께 준다.

    숫자만 보고는 맞는지 알 수 없다 — 데이터와 겹쳐 봐야 어디가 어긋났는지 보인다.

    `extrapolate_to` 를 주면 **적합 구간 너머까지 그린다.** 저장하지 않는다 —
    194 MPa 가 갈리는 결정을 눈으로 보고 내리라는 것이 이 값의 전부다.

    **소성 표를 만드는 식에서만 늘린다.** 초탄성은 늘려도 갈 곳이 없다(덱의
    `*HYPERELASTIC` 은 표가 아니라 계수를 받는다). 여기서 안 막으면 미리보기는
    늘어난 곡선을 그리는데 저장은 422 로 거절한다 — **보고 정하라고 만든 화면이
    보여 준 것을 저장 못 하는 것**이 이 저장소가 반복해서 데인 자리다.
    """
    spec = fitting.FAMILIES.get(
        result.family if isinstance(result, fitting.FitResult) else result.primary.family
    )
    block = spec.block if spec else "hardening"
    top = result.strain_max
    if (
        block == "hardening"
        and extrapolate_to is not None
        and extrapolate_to > result.strain_max
    ):
        top = extrapolate_to
    grid = np.linspace(result.strain_min, top, CURVE_POINTS)
    drawn = result.evaluate(grid)
    return FitOut(
        extrapolated_to=top if top > result.strain_max else None,
        x_label=spec.x_label if spec else "진소성변형률",
        y_label=spec.y_label if spec else "진응력",
        block=block,
        family=result.family,
        label=result.label,
        parameters=[
            FittedParameterOut(
                name=item.name,
                value=item.value,
                si_unit=item.si_unit,
                lower=item.lower,
                upper=item.upper,
                initial=item.initial,
            )
            for item in result.parameters
        ],
        rmse=result.rmse,
        relative_rmse=result.relative_rmse,
        r_squared=result.r_squared,
        max_residual=result.max_residual,
        point_count=result.point_count,
        strain_min=result.strain_min,
        strain_max=result.strain_max,
        notes=list(result.notes),
        curve=[(float(x), float(y)) for x, y in zip(grid, drawn, strict=True)],
    )


def _save_card(db: Session, user: User, item: PropertyCard) -> PropertyCardOut:
    """카드를 저장한다 — **사람이 아닌 길로 들어왔으면 그 사실을 함께 남긴다.**

    카드 만들기는 원래 감사 대상이 아니다(되돌릴 수 있다). 다만 「이 카드 사람이
    만든 거 맞나」 는 그 덱이 해석에 들어간 **뒤에** 물어지고, 그때 `created_by`
    만으로는 답이 안 된다 — AI 도 그 사람의 토큰으로 부르기 때문이다.

    카드 만드는 길이 여섯이라 한 함수로 모은다. 새 카드 종류가 생겨도 여기로
    오게 — 꼬리를 손으로 적게 두면 그중 하나만 안 남는다.

    **적어 둔 값이 빈 칸을 채우는 것도 여기서 한다**(`declared_slots`). 여섯 길에
    각자 적으면 그중 하나만 빠지고, 그때 사람은 「어떤 카드는 되고 어떤 카드는
    안 된다」 를 겪는다 — 감사 꼬리와 같은 이유로 같은 자리에 둔다.
    """
    stated = declared_slots.fill(db, db.get(Material, item.material_id), item.blocks or {})
    if stated:
        # **채웠으면 말한다.** 덱을 받은 사람이 「이 값은 잰 것인가」 를 물을 때,
        # 카드 안의 `_source` 와 각주가 같은 말을 해야 한다.
        source = dict(item.source or {})
        notes = list(source.get("notes") or [])
        notes.append(f"적어 둔 값으로 채운 칸: {' · '.join(stated)}.")
        source["notes"] = notes
        item.source = source
    db.add(item)
    # 감사는 **같은 트랜잭션** 안에 있어야 한다. id 는 flush 뒤에 생긴다.
    db.flush()
    audit.record_by_client(
        db,
        action=audit.CARD_CREATED_BY_CLIENT,
        actor=user,
        target_table="property_cards",
        target_id=item.id,
        target_label=item.label,
        workspace_id=_card_workspace(db, item),
        changes={"status": item.status, "point_count": item.point_count},
    )
    db.commit()
    db.refresh(item)
    return _card_out(db, item, access=access_of(db, user, item))


@router.post("/preview", response_model=FitPreviewOut)
def preview(
    payload: FitPreviewRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> FitPreviewOut:
    """**저장하지 않고** 여러 식을 견줘 본다.

    상대 RMSE 순으로 주되 **어느 것이 맞는지는 고르지 않는다.** 적합 구간에서
    비슷한 두 식이 그 밖에서 갈리고, 어디까지 쓸 것인지는 해석하는 사람이 안다.
    """
    fitting.load_builtin()
    material = db.get(Material, payload.material_id)
    notes: list[str] = []
    if payload.families:
        # **고른 식은 재료군으로 거르지 않는다.** 「탄소성 카드」 단추는 고른 것 자체가
        # 뜻이다 — 열가소성 수지도 소성 표를 내고 MAT_024 로 돌린다. 전에는 재료군에
        # 선언된 식(Polymer → 초탄성)과 교집합을 냈고, 그것이 비면 404 「고른 식이 이
        # 재료군에 없습니다」 였다(2026-09-18 실사용, EXAMPLE-MIX). 선언된 것이 아니면
        # 그 사실만 적는다.
        unknown = [key for key in payload.families if key not in fitting.FAMILIES]
        if unknown:
            raise NotFound("MNX-FITTING-0013", "모르는 적합식입니다: " + ", ".join(unknown))
        chosen = [fitting.FAMILIES[key] for key in payload.families]
        declared = {
            item.key for item in fitting.families_for(material.family if material else None)
        }
        foreign = [item for item in chosen if item.key not in declared]
        if (
            material is not None
            and material.family
            and foreign
            and len(foreign) == len(chosen)
        ):
            notes.append(
                f"'{material.family}' 재료군에 선언된 식이 아닙니다(선언된 것: "
                + ", ".join(sorted(declared))
                + ") — 고른 대로 맞췄습니다. 이 재료가 정말 소성 표로 해석되는지는 "
                "해석하는 사람이 압니다."
            )
    else:
        chosen = list(fitting.families_for(material.family if material else None))
    if not chosen:
        raise NotFound("MNX-FITTING-0013", "고른 식이 없습니다.")
    if not payload.families:
        # **식을 안 골랐으면 이 묶음의 열에 맞는 식만 견준다.** 「전부」 에는 축이 다른
        # 식이 섞여 있다 — 레오미터 묶음에 경화식을 물리면 진소성변형률이 없어서 첫
        # 식에서 422 가 나고, 맞는 식이 있어도 아무것도 못 본다.
        available = _available_columns(db, user, payload)
        if available:
            dropped = [
                item for item in chosen if not {item.x_column, item.y_column} <= available
            ]
            if dropped and len(dropped) < len(chosen):
                chosen = [item for item in chosen if item not in dropped]
                notes.append(
                    "이 묶음의 열에 맞는 식만 견줬습니다 — 뺀 식: "
                    + ", ".join(item.label for item in dropped)
                    + "."
                )

    # **축이 다르면 곡선도 다르다.** 같은 대표 곡선에서 금속은 진응력을, 고무는
    # 공칭을 꺼낸다 — 축마다 한 번씩만 꺼내고 그 축을 쓰는 식들에 함께 물린다.
    results: list[fitting.FitResult] = []
    group = None
    strain = np.asarray([], dtype=np.float64)
    stress = np.asarray([], dtype=np.float64)
    basis_label = "평균"
    reference: list[tuple[float, float]] = []
    for axes in dict.fromkeys((item.x_column, item.y_column) for item in chosen):
        same = [item for item in chosen if (item.x_column, item.y_column) == axes]
        found = _representative(
            db,
            user,
            payload.material_id,
            payload.test_type_key,
            payload.orientation,
            same[0],
            payload.test_run_ids,
            _basis(payload.basis),
            statistics_services.requested_temperature(payload),
        )
        x, y = found.x, found.y
        if group is None:
            # **점은 첫 축의 것이다.** 축이 섞이면 아래에서 그 사실을 말한다 —
            # 그래프 하나에 두 축의 점을 겹쳐 놓으면 무엇을 보는지 알 수 없다.
            group, strain, stress = found.group, x, y
            basis_label, reference = found.label, found.reference
            notes.extend(found.notes)
        # **자기 축의 곡선에 맞춘다.** 여기서 `strain`(첫 축의 점)을 넘기면 두
        # 번째 축의 식이 남의 데이터에 맞춰지고, 그 결과는 그럴듯하게 나온다.
        results.extend(fitting.compare(x, y, families=tuple(item.key for item in same)))
    # **섞은 곡선도 후보로 그린다.** 저장 모달에서 숫자만 바꾸고 눈으로 못 보면
    # 가중치를 고를 근거가 없다 — 데이터가 정해 주지 않는 값이라 더 그렇다.
    drawn: list[fitting.FitResult | fitting.Blended] = list(results)
    for key in (payload.blend_primary, payload.blend_with):
        # **조용히 빼지 않는다.** 혼합 후보의 키(`voce+swift`)를 주식으로 받으면 전에는
        # 혼합만 빠진 채 200 이 나갔고, 화면에서는 그래프와 선택이 함께 사라졌다
        # (2026-09-11 VOC). 무엇이 잘못됐는지는 여기서 말해야 한다.
        if key and "+" in key:
            raise AppError(
                "MNX-FITTING-0037",
                f"'{key}' 는 이미 섞은 곡선입니다 — 혼합을 다시 섞을 수 없습니다. "
                "식 하나를 주식으로, 다른 하나를 상대로 주세요.",
                status=422,
            )
    if payload.blend_primary and payload.blend_with and payload.blend_weight is not None:
        by_key = {item.family: item for item in results}
        first, second = by_key.get(payload.blend_primary), by_key.get(payload.blend_with)
        if first is not None and second is not None:
            try:
                drawn.append(
                    fitting.blend(first, second, payload.blend_weight, strain, stress)
                )
            except fitting.FittingError as exc:
                notes.append(str(exc))

    results.sort(key=lambda item: item.relative_rmse)
    assert group is not None
    # **첫 축의 것만 낸다.** 점(`source_points`)이 첫 축의 것이므로 뒤에 깔리는
    # 곡선도 같은 축이어야 한다 — 축이 섞이면 겹쳐 놓은 그림이 거짓말을 한다.
    # 이름을 `first` 로 두면 위 혼합 코드의 `first`(적합 결과)에 겹친다.
    axis_family = chosen[0]
    drawn_members = [
        MemberCurveOut(test_run_id=run.id, record_name=run.record_name, points=points)
        for run, points in statistics_services.member_curves(
            db, group, x=axis_family.x_column, y=axis_family.y_column
        )
    ]
    # **카드를 만들기 전에 알아야 한다.** 전에는 이 경고가 저장할 때만 떴다 —
    # 미리보기로 식을 고르는 사람(과 AI)은 무엇 위에 맞추고 있는지 모른 채 골랐다.
    notes.extend(_uncut_necking(group, strain))
    axis_pairs = {(item.x_column, item.y_column) for item in chosen}
    if len(axis_pairs) > 1:
        notes.append(
            "축이 다른 식이 섞여 있습니다 — 아래 그래프의 점은 첫 번째 축의 것이고, "
            "다른 축에 맞춘 식은 그 점 위에 겹쳐 그리면 안 됩니다. 재료군을 정하면 "
            "한 축만 남습니다."
        )
    if not results:
        raise AppError(
            "MNX-FITTING-0004",
            f"어느 식도 맞추지 못했습니다. 대표 곡선이 {len(strain)}점인데 "
            f"적합에는 {fitting.MIN_POINTS}점 이상이 필요합니다 — "
            f"레시피의 재샘플 점 수를 늘려 보세요.",
            status=422,
        )
    # **카드가 쓸 값을 미리 보여 준다.** 만들 때와 같은 계산이다 — 화면이 재료
    # API 를 따로 불러 나름대로 판정하면 규칙이 두 벌이 되고, 어긋나는 순간
    # 화면이 거짓말을 한다.
    samples = _samples_of(db, group)
    # **묶음 전체에서 본다** — 고른 것만 보면 짧은 시편을 뺀 순간 표시가 사라진다.
    _, all_groups = statistics_services.groups_for_material(db, user, payload.material_id)
    whole = (
        statistics_services.pick_group(
            all_groups,
            payload.test_type_key,
            payload.orientation,
            statistics_services.requested_temperature(payload),
        )
        or group
    )
    short_runs = [
        ShortRunOut(
            test_run_id=short.member.run.id,
            record_name=short.member.run.record_name,
            span=short.span,
            typical_span=short.typical_span,
        )
        for short in statistics_services.short_members(
            whole, x=axis_family.x_column, y=axis_family.y_column
        )
    ]
    return FitPreviewOut(
        source_points=[(float(x), float(y)) for x, y in zip(strain, stress, strict=True)],
        basis_label=basis_label,
        reference_points=reference,
        members=drawn_members,
        short_runs=short_runs,
        sample_count=len(group.members),
        temperature_k=group.temperature_k,
        warnings=[CardWarningOut(**one) for one in _card_warnings(db, group)],
        fits=[_fit_out(item, extrapolate_to=payload.extrapolate_to) for item in drawn],
        elastic=[
            InheritedValueOut(
                key=key,
                label=label,
                value=got.value,
                si_unit=INHERITED_UNITS[key],
                source=got.source,
                detail=got.detail,
            )
            for key, label, got in (
                ("poisson_ratio", "푸아송비", _inherit_poisson(group.material, None)),
                ("density", "밀도", _inherit_density(group.material, samples, None)),
            )
        ],
        notes=notes,
    )


def _deck(
    item: PropertyCard,
    *,
    name: str,
    provenance: tuple[str, ...] = (),
    blocks: dict[str, Any] | None = None,
) -> export.Deck:
    """카드 행을 솔버 덱으로. **블록을 그대로 넘긴다.** `blocks` 를 주면 그것으로(짝과 낼 때
    뺀 블록이 있을 때).

    전에는 여기서 `card_kwargs` 로 블록을 "카드 양식" 의 칸에 옮겨 담았다. 그
    양식이 없어졌으므로 옮길 일도 없다 — 무엇이 필요한지는 렌더러가 안다.
    """
    return export.Deck(
        name=name,
        solver_id=export.solver_id_from(str(item.id)),
        blocks=item.blocks if blocks is None else blocks,
        provenance=provenance,
    )


def _table_problem(deck: export.Deck) -> str | None:
    """소성 표가 덱에 실릴 수 있나 — **내려받기를 누르기 전에** 말한다.

    `available_formats` 는 「표가 있나」 만 본다. 표가 있어도 응력이 떨어지거나 첫 점이
    0 이 아니면 렌더러가 거절하는데, 그때 사람은 메뉴에서 「가능」 을 보고 눌렀다가
    422 를 본다(2026-09-05 순환 점검 — 네킹 뒤를 안 자른 곡선이 그랬다).
    """
    rows = deck.rows("table")
    if not rows or "plastic_strain" not in rows[0] or "true_stress" not in rows[0]:
        return None
    try:
        export.prepare(deck.pairs("table", "plastic_strain", "true_stress"))
    except export.ExportError as exc:
        return f"소성 표를 덱에 못 싣습니다 — {exc}"
    return None


def _remarks_of(
    db: Session, card_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[CardRemarkOut]]:
    """카드들의 코멘트를 **한 번에** — 목록이 카드마다 물으면 50장이면 50번이다."""
    found: dict[uuid.UUID, list[CardRemarkOut]] = {}
    if not card_ids:
        return found
    rows = db.execute(
        select(PropertyCardRemark, User.display_name)
        .outerjoin(User, User.id == PropertyCardRemark.created_by_id)
        .where(PropertyCardRemark.card_id.in_(card_ids))
        .order_by(PropertyCardRemark.created_at)
    ).all()
    for remark, name in rows:
        found.setdefault(remark.card_id, []).append(
            CardRemarkOut(
                id=remark.id,
                kind=remark.kind,
                message=remark.message,
                comment=remark.comment,
                created_by_id=remark.created_by_id,
                created_by_name=name,
                via=_via_label(remark.payload),
                created_at=remark.created_at,
            )
        )
    return found


def _via(client: str | None) -> dict[str, Any]:
    """코멘트 · 확정 요청이 **어느 길로** 들어왔나(2026-10-16) — 화면이면 비운다.

    카드를 보는 사람에게 「앨리스」 라고만 보이면 앨리스가 직접 쓴 말로 읽힌다. 토큰 주인의
    AI 가 쓴 말이면 그렇다고 곁에 적는다(감사의 `client` 와 같은 값)."""
    return {"client": client} if client else {}


def _via_label(payload: dict[str, Any] | None) -> str | None:
    client = (payload or {}).get("client")
    return steward_notice.client_label(str(client)) if client else None


def _card_out(
    db: Session,
    item: PropertyCard,
    *,
    material: Material | None = None,
    targets: list[export.Renderer] | None = None,
    access: EditAccessOut | None = None,
    remarks: list[CardRemarkOut] | None = None,
    live_origin: bool = True,
) -> PropertyCardOut:
    """카드 하나를 응답 모양으로.

    `material` 을 받는 이유는 **목록의 N+1 때문**이다. 한 장씩 부르면 카드마다
    재료를 다시 읽는데, 50장이면 그것만 50번이다 — 목록은 join 으로 한 번에
    끌어와 여기에 넘긴다.

    `live_origin` 이면 근거의 「실측이 아닌 곡선」 경고를 **지금의 시험 출처로** 다시 짓는다
    (`_live_source`). 목록은 끈다 — 카드마다 시험을 다시 읽게 되고, 목록은 경고를 안 그린다.
    """
    cards.load_builtin()
    material = material or db.get(Material, item.material_id)
    workspace = (
        db.get(Workspace, material.owner_workspace_id)
        if material is not None and material.owner_workspace_id is not None
        else None
    )
    # **없으면 없는 채로 낸다.** 전에는 `"?"` 를 냈는데, 그것은 "시험이 지워졌다"
    # 와 "시험에서 나온 카드가 아니다" 를 같은 모양으로 만든다.
    test_type = db.get(TestType, item.test_type_id) if item.test_type_id else None
    # **낼 수 있는 형식을 미리 말한다.** 내려받기를 누른 뒤에 "푸아송비가
    # 없습니다" 를 보는 것은 늦다.
    #
    # 모르는 블록이 실려 있으면(그 물성을 만든 계산이 지금 코드에 없으면) 목록
    # 전체가 죽지 않게 붙잡되, **없던 일로 하지는 않는다** — `problem` 에 담아
    # 화면이 그 카드만 짚을 수 있게 한다.
    strays = cards.unknown(item.blocks)
    problem = (
        f"모르는 물성 블록입니다: {', '.join(strays)}. 이 카드를 만든 계산이 지금 "
        f"코드에 없습니다."
        if strays
        else None
    )
    deck = _deck(item, name="CARD")
    # **정의로 만든 형식도 센다.** 코드 렌더러만 세면 사람이 만든 「해석용 물성
    # 정의」 는 내려받기 메뉴에서 늘 회색이다 — 만들 수는 있는데 쓸 수는 없는 것이
    # 됐다(2026-09-05 순환 점검). 목록은 한 번 만든 것을 돌려 쓴다(N+1).
    if targets is None:
        targets = renderers.all_renderers(db)
    formats = [one.key for one in targets if not export.missing_for(deck, one)]
    if problem is None:
        problem = _table_problem(deck)
    return PropertyCardOut(
        id=item.id,
        code=item.code,
        material_id=item.material_id,
        material_name=material.record_name if material else "?",
        test_type_key=test_type.key if test_type else None,
        orientation=item.orientation,
        label=item.label,
        status=item.status,
        source=_live_source(db, item) if live_origin else item.source,
        blocks=item.blocks,
        available_formats=formats,
        problem=problem,
        remarks=remarks
        if remarks is not None
        else _remarks_of(db, [item.id]).get(item.id, []),
        point_count=item.point_count,
        note=item.note,
        owner_workspace_name=workspace.name if workspace else None,
        published_at=item.published_at,
        created_at=item.created_at,
        access=access,
    )


@router.post("/cards", response_model=PropertyCardOut, status_code=201)
def create_card(
    payload: PropertyCardSaveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """물성 카드를 만든다. **초안으로 시작한다**(D8).

    **표는 언제나 저장한다.** 많은 솔버가 식보다 표를 그대로 받고, 식이 안 맞는
    재료에서는 표가 더 정확하다. 식은 골랐을 때만 함께 넣는다.
    """
    fitting.load_builtin()
    spec = fitting.FAMILIES.get(payload.family) if payload.family else None
    if payload.family and spec is None:
        raise NotFound("MNX-FITTING-0013", f"모르는 적합식입니다: {payload.family}")

    basis = _basis(payload.basis)
    represented = _representative(
        db,
        user,
        payload.material_id,
        payload.test_type_key,
        payload.orientation,
        spec,
        payload.test_run_ids,
        basis,
        statistics_services.requested_temperature(payload),
    )
    group, strain, stress, notes = (
        represented.group,
        represented.x,
        represented.y,
        represented.notes,
    )
    if basis is not None and basis.bounded:
        # **곡선에만 적용했다는 것을 카드가 말한다.** 이름만 「하한」 이면 탄성계수까지 하한인
        # 줄 안다.
        notes.append(
            f"대표 곡선은 {represented.label} 입니다 — 곡선(소성 표·식)에만 적용했고, "
            "탄성계수·푸아송비·밀도는 평균·물려받은 값 그대로입니다."
        )

    fitted: dict[str, Any] = {}
    if spec is not None:
        try:
            result = fitting.fit(spec.key, strain, stress)
        except fitting.FittingError as exc:
            raise AppError("MNX-FITTING-0004", str(exc), status=422) from exc
        # ── 두 식을 섞을까 ──────────────────────────────────────────────
        #
        # **적합을 좋게 하려는 것이 아니라 외삽을 조정하는 것이다.** 측정 구간에서는
        # 두 식이 거의 같은데 그 밖에서 크게 갈린다.
        curve: fitting.FitResult | fitting.Blended = result
        rows = [
            {
                "name": item.name,
                "value": item.value,
                "si_unit": item.si_unit,
                "lower": item.lower,
                "upper": item.upper,
                "initial": item.initial,
            }
            for item in result.parameters
        ]
        blend_values: dict[str, Any] = {}
        if payload.blend_with is not None:
            if payload.blend_weight is None:
                raise AppError(
                    "MNX-FITTING-0015",
                    "섞을 비중을 함께 주세요. 데이터가 정하지 못하는 값이라 "
                    "기본값을 두지 않습니다.",
                    status=422,
                )
            other = fitting.FAMILIES.get(payload.blend_with)
            if other is None or other.block != spec.block:
                raise AppError(
                    "MNX-FITTING-0015",
                    f"'{payload.blend_with}' 는 '{spec.label}' 과 섞을 수 있는 식이 아닙니다.",
                    status=422,
                )
            try:
                second = fitting.fit(other.key, strain, stress)
                curve = fitting.blend(result, second, payload.blend_weight, strain, stress)
            except fitting.FittingError as exc:
                raise AppError("MNX-FITTING-0015", str(exc), status=422) from exc
            # **어느 식의 계수인지 이름에 남긴다.** 둘이 섞여 들어오므로 이름만으로는
            # 구별이 안 된다.
            rows = [
                {**row, "name": f"{parent.label}·{row['name']}"}
                for parent, source in ((result, result), (second, second))
                for row in (
                    {
                        "name": item.name,
                        "value": item.value,
                        "si_unit": item.si_unit,
                        "lower": item.lower,
                        "upper": item.upper,
                        "initial": item.initial,
                    }
                    for item in source.parameters
                )
            ]
            blend_values = {
                "blend_with": second.family,
                "blend_weight": payload.blend_weight,
            }
            notes.extend(curve.notes)

        # **식이 자기 요약값을 낸다.** 초탄성의 초기 전단탄성률처럼, 식마다
        # 계산이 다른데 서로 견줄 수 있는 값이 있다. 혼합에는 파라미터 배열이
        # 하나가 아니므로 낼 수 없다.
        values = np.asarray([item.value for item in result.parameters], dtype=np.float64)
        extras = spec.extras(values) if spec.extras and payload.blend_with is None else {}
        fitted = {
            "values": {
                "family": curve.family,
                "label": curve.label,
                # **적합도를 함께 저장한다.** 파라미터만 남기면 그 값이 데이터와
                # 얼마나 맞는지 다시 알 수 없고, 그러면 카드를 믿을 근거가 사라진다.
                "rmse": curve.rmse,
                "relative_rmse": curve.relative_rmse,
                "r_squared": curve.r_squared,
                "max_residual": curve.max_residual,
                "strain_min": curve.strain_min,
                "strain_max": curve.strain_max,
                **extras,
                **blend_values,
            },
            # **행이 자기 단위를 든다.** 경화식 파라미터는 식마다 단위가 다르다 —
            # Voce 의 `b` 는 무차원이고 `q` 는 Pa 다. 열 선언 하나로는 못 적는다.
            "rows": rows,
            "notes": list(curve.notes),
        }

    modulus = next(
        (
            row["mean"]
            for row in statistics_services.scalar_table(
                group, threshold=statistics.DEFAULT_OUTLIER_THRESHOLD
            )
            if row["key"] == "youngs_modulus"
        ),
        None,
    )
    samples = _samples_of(db, group)
    modulus_item = _item_of("elastic", "youngs_modulus")
    stated = _declared(group.material, modulus_item)
    stated_row = _declared_row(group.material, modulus_item)
    modulus_origin = _modulus_source(
        [member.result for member in group.members], group.material, measured="measured"
    )
    poisson = _inherit_poisson(group.material, payload.poisson_ratio)
    density = _inherit_density(group.material, samples, payload.density)
    thermal = _thermal_block(group.material)
    uncut = _uncut_necking(group, strain)
    thermal_rows = _declared_table(group.material, _table_items("thermal"))
    inherited_notes = [
        # 잰 값이면 처리 결과가 근거를 들고 있다. 적은 값일 때만 적는다 —
        # **어느 문서에서 왔는지가 카드에 없으면 되짚을 수 없다.**
        f"탄성계수: {stated.detail}" if modulus is None and stated.value is not None else "",
        # 결과의 E 가 사람이 넣은 값이면 그것도 — 처리 결과만으로는 「직접 입력」 이 안 보인다.
        modulus_origin.note if modulus is not None else "",
        f"푸아송비: {poisson.detail}" if poisson.detail else "",
        f"밀도: {density.detail}" if density.detail else "",
        *_thermal_notes(group.material, thermal),
        # **덱을 받은 사람이 알아야 한다.** 표만 봐서는 네킹 뒤가 섞였는지
        # 구별할 방법이 없다 — 점이 나란히 있을 뿐이다.
        *uncut,
    ]

    # ── 소성 표를 어디까지 낼까 ─────────────────────────────────────────
    #
    # **측정 구간만 내보내는 것도 결정이다.** 솔버는 표 밖에서 마지막 응력을
    # 붙들고 가는데, 금속은 계속 경화하므로 그 구간에서 하중을 낮게 계산한다.
    # 지어내지 않는 것이 아니라 다른 값을 조용히 지어내는 것이다.
    table_values: dict[str, Any] = {"source": "측정", "measured_max": float(strain[-1])}
    table_rows = [
        {"plastic_strain": float(x), "true_stress": float(y)}
        for x, y in zip(strain, stress, strict=True)
    ]
    # ── 점을 다시 고를까 ────────────────────────────────────────────────
    #
    # **늘리기 전에 고른다.** 늘린 뒤에 고르면 외삽 구간까지 같은 규칙으로 나뉘어,
    # 측정한 자리와 지어낸 자리가 표에서 구별되지 않는다.
    resampled: dict[str, Any] = {}
    if payload.resample_method is not None or payload.resample_points is not None:
        if payload.resample_method is None or payload.resample_points is None:
            raise AppError(
                "MNX-FITTING-0029", "다시 고를 방법과 점 수를 함께 주세요.", status=422
            )
        if spec is not None and spec.block != "hardening":
            raise AppError(
                "MNX-FITTING-0029",
                f"'{spec.label}' 은 소성 표를 만드는 식이 아닙니다.",
                status=422,
            )
        try:
            picked = resample.resample(
                [(row["plastic_strain"], row["true_stress"]) for row in table_rows],
                method=payload.resample_method,
                count=payload.resample_points,
            )
        except resample.ResampleError as exc:
            raise AppError("MNX-FITTING-0029", str(exc), status=422) from exc
        table_rows = [{"plastic_strain": float(x), "true_stress": float(y)} for x, y in picked]
        # **무엇을 썼는지 카드가 들고 있어야 한다.** 점 수만 남으면 반년 뒤에 이 표가
        # 측정 그대로인지 다시 고른 것인지 알 수 없다.
        resampled = {
            "method": payload.resample_method,
            "method_label": resample.METHODS[payload.resample_method].label,
            "asked": payload.resample_points,
            "from": len(strain),
            "to": len(table_rows),
        }

    if payload.extrapolate_to is not None:
        if spec is None:
            raise AppError(
                "MNX-FITTING-0014",
                "늘릴 식을 안 골랐습니다. 표만 저장하면 늘릴 근거가 없습니다.",
                status=422,
            )
        if spec.block != "hardening":
            raise AppError(
                "MNX-FITTING-0014",
                f"'{spec.label}' 은 소성 표를 만드는 식이 아닙니다.",
                status=422,
            )
        try:
            # **다시 고른 표 위에서 늘린다.** 원본 배열로 늘리면 방금 고른 점들이
            # 조용히 사라지는데 `source.resample` 은 했다고 남는다 — 기록이 거짓말을
            # 한다. 측정부는 `extend_table` 이 그대로 두므로, 고른 점이 곧 측정부다.
            base = np.asarray(
                [(row["plastic_strain"], row["true_stress"]) for row in table_rows],
                dtype=np.float64,
            )
            extended = fitting.extend_table(
                curve, base[:, 0], base[:, 1], to=payload.extrapolate_to
            )
        except fitting.FittingError as exc:
            raise AppError("MNX-FITTING-0014", str(exc), status=422) from exc
        table_rows = [
            {"plastic_strain": float(x), "true_stress": float(y)} for x, y in extended.points
        ]
        table_values = {
            "source": "외삽",
            "measured_max": extended.measured_max,
            "extrapolated_to": extended.extrapolated_to,
            "family": curve.label,
            "junction_gap": extended.junction_gap,
        }
        notes.extend(extended.notes)

    elastic = {
        # **없는 값은 넣지 않는다.** 0 이나 0.3 으로 채우면 그것이 측정값인지
        # 기본값인지 나중에 알 수 없다.
        #
        # 값과 함께 **출처**를 박는다(`<키>_source`). 재료·시료를 나중에 고쳐도
        # 이 카드가 무엇을 썼는지는 그대로 남는다.
        # **측정 → 선언 순.** 시험을 한 재료는 잰 값을 쓰고, 안 한 재료는
        # 사람이 적은 문헌값을 쓴다 — 밀도가 `시료 실측 → 재료 공칭` 으로
        # 떨어지는 것과 같은 규칙이다(ADR 0016).
        **(
            {
                "youngs_modulus": modulus,
                "youngs_modulus_source": modulus_origin.source,
                **modulus_origin.extra,
            }
            if modulus is not None
            else (
                {
                    "youngs_modulus": stated.value,
                    "youngs_modulus_source": stated.source,
                    **(
                        {"youngs_modulus_reference": str(stated_row["reference"])}
                        if stated_row and stated_row.get("reference")
                        else {}
                    ),
                    # 적은 값이 **상온이 아닌 한 점**이면 그 온도를 싣는다 — 선언 카드
                    # (`declared_card.declared_blocks`)와 같은 칸(2026-11-15). 안 실으면
                    # 이 카드의 E 가 상온 값으로 읽힌다.
                    **(
                        {"youngs_modulus_temperature": off}
                        if (off := declared_card.off_room(stated_row)) is not None
                        else {}
                    ),
                }
                if stated.value is not None
                else {}
            )
        ),
        **(
            {
                "poisson_ratio": poisson.value,
                "poisson_ratio_source": poisson.source,
                **poisson.reference_of("poisson_ratio"),
            }
            if poisson.value is not None
            else {}
        ),
        **(
            {
                "density": density.value,
                "density_source": density.source,
                **density.reference_of("density"),
            }
            if density.value is not None
            else {}
        ),
    }

    # 온도를 타면 표가 붙는다. **격자가 어긋나면 여기서 멈춘다** — 조용히 한쪽을
    # 버리면 덱은 나가고 재료만 딴판이 된다.
    #
    # **잰 E 가 있으면 적어 둔 E(T) 표를 안 붙인다**(2026-11-15). 전에는 값 칸은 잰 E(195 GPa),
    # 표는 적어 둔 206/170 GPa 라, 표를 받는 솔버(Abaqus · Ansys · Nastran)와 안 받는 솔버
    # (LS-DYNA)가 다른 E 로 돌았다. 시험 온도 하나의 잰 값이 그 카드의 E 다.
    elastic_columns = _table_items("elastic")
    if modulus is not None:
        elastic_columns = {
            column: item
            for column, item in elastic_columns.items()
            if column != "youngs_modulus"
        }
    elastic_rows = _declared_table(
        group.material, elastic_columns, constants=_constants(elastic)
    )
    if (
        modulus is not None
        and stated.value is not None
        and len(declared_card.declared_points(stated_row or {})) > 1
    ):
        notes.append(
            "탄성계수: 시험으로 잰 값을 썼습니다 — 재료에 적어 둔 온도별 탄성계수 표는 싣지 "
            "않았습니다(잰 E 와 적은 E(T) 가 한 카드에 서면 솔버마다 다른 E 로 돕니다)."
        )

    item = PropertyCard(
        material_id=group.material.id,
        test_type_id=group.test_type.id,
        orientation=group.orientation,
        label=payload.label,
        status="draft",
        source={
            "sample_count": len(group.members),
            "test_run_ids": [str(member.run.id) for member in group.members],
            "record_names": [member.run.record_name for member in group.members],
            # **어느 시험 온도의 카드인가**(2026-11-15) — `null` 은 미기재.
            "temperature_k": group.temperature_k,
            "strain_min": float(strain[0]),
            "strain_max": float(strain[-1]),
            "notes": [*notes, *[line for line in inherited_notes if line]],
            # 근거 시험들의 경고 — 채택할 때 확인한 것 · 시편마다 다른 속도(VOC 53~58).
            "warnings": _card_warnings(db, group),
            # **카드가 자기 근거를 들고 있다** 는 원칙의 나머지 절반이다 —
            # 값이 무엇에서 나왔는지에 더해 **무엇 위에서 계산됐는지**.
            "runtime": runtime.manifest(),
            **({"resample": resampled} if resampled else {}),
            # **무엇으로 만든 대표 곡선인가**(2026-09-29). 안 주면 평균이라 안 적는다 — 전과
            # 같은 카드는 전과 같은 근거를 든다.
            **(
                {
                    "curve_basis": {
                        "kind": basis.kind,
                        "method": basis.method,
                        "k": basis.k,
                        "label": represented.label,
                    }
                }
                if basis is not None
                else {}
            ),
        },
        blocks={
            **_temperature_aware("elastic", elastic, elastic_rows),
            **_temperature_aware("thermal", thermal, thermal_rows),
            **({spec.block: fitted} if spec is not None and fitted else {}),
            # **소성 표는 금속 카드의 것이다.** 고무는 공칭 축에 맞췄고, 그 점을
            # `*PLASTIC` 자리에 넣으면 덱은 돌고 재료만 딴판이 된다.
            **(
                {"table": {"values": table_values, "rows": table_rows}}
                if spec is None or spec.block == "hardening"
                else {}
            ),
        },
        point_count=len(table_rows) if spec is None or spec.block == "hardening" else 0,
        note=payload.note,
        created_by_id=user.id,
    )
    return _save_card(db, user, item)


@router.get("/cards/inherited", response_model=list[InheritedValueOut])
def inherited_values(
    material_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[InheritedValueOut]:
    """카드가 빈칸으로 두면 **물려받을** 푸아송비·밀도.

    모달이 「재료에 있으면 비워 두세요」 라고만 하면 사람은 그 값이 무엇인지 모른
    채 비운다(2026-09-05). 카드를 만드는 계산과 같은 함수(`_inherit_*`)가 낸다 —
    화면이 재료 API 를 읽어 나름대로 판정하면 규칙이 두 벌이 된다.

    밀도는 재료의 **지우지 않은 시료 전부**를 본다. 묶음으로 만드는 카드는 그
    묶음의 시료만 보므로, 로트마다 밀도가 다른 재료에서는 여기의 「시료마다
    다릅니다」 가 묶음 쪽에서는 한 값으로 정해질 수 있다 — 그때는 저장 응답의
    근거가 정본이다.
    """
    material = _visible_material(db, user, material_id)
    samples = list(
        db.scalars(
            select(Sample).where(
                Sample.material_id == material.id, Sample.deleted_at.is_(None)
            )
        )
    )
    return [
        InheritedValueOut(
            key=key,
            label=label,
            value=one.value,
            si_unit=INHERITED_UNITS[key],
            source=one.source,
            detail=one.detail,
        )
        for key, label, one in (
            ("poisson_ratio", "푸아송비", _inherit_poisson(material, None)),
            ("density", "밀도", _inherit_density(material, samples, None)),
        )
    ]


@router.get("/cards/{card_id}/deck-keys", response_model=DeckKeysOut)
def deck_keys(
    card_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeckKeysOut:
    """이 카드로 덱을 그릴 때 집히는 값과 표. **미리보기와 같은 덱, 같은 조회 규칙.**"""
    cards.load_builtin()
    deck = _deck_for_card(db, user, card_id)
    values: list[DeckKeyOut] = []
    tables: list[DeckTableOut] = []
    for block_key in deck.blocks:
        try:
            spec = cards.block(block_key)
        except KeyError:
            spec = None
        block_label = spec.label if spec else block_key
        produced = {one.key: one for one in (spec.produces if spec else ())}
        for key in sorted(deck.values(block_key)):
            number = deck.number(block_key, key)
            if number is None:
                continue  # 출처·참고 같은 글자 값은 덱 자리에 못 꽂는다
            known = produced.get(key)
            values.append(
                DeckKeyOut(
                    path=f"{block_key}.{key}",
                    block=block_key,
                    block_label=block_label,
                    key=key,
                    label=known.label if known else key,
                    si_unit=known.si_unit if known else None,
                    value=float(number),
                )
            )
        rows = deck.rows(block_key)
        if rows:
            declared = {one.key: one for one in (spec.rows if spec else ())}
            seen: list[str] = []
            for row in rows:
                for column in row:
                    if column not in seen:
                        seen.append(str(column))
            tables.append(
                DeckTableOut(
                    block=block_key,
                    block_label=block_label,
                    row_count=len(rows),
                    columns=[
                        CardValueOut(
                            key=column,
                            label=declared[column].label if column in declared else column,
                            si_unit=declared[column].si_unit if column in declared else "1",
                            help=declared[column].help if column in declared else None,
                        )
                        for column in seen
                    ],
                )
            )
    return DeckKeysOut(card_id=card_id, values=values, tables=tables)


@router.get("/cards/declared/preview", response_model=DeclaredCardPreviewOut)
def preview_declared_card(
    material_id: uuid.UUID,
    synthesize_plastic: bool = Query(default=False),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeclaredCardPreviewOut:
    """적어 둔 값만으로 카드를 만들면 무엇이 실리는지.

    **카드를 만들 때 실제로 쓰는 계산과 같은 코드가 낸다.** 화면이 재료 API 를
    따로 불러 나름대로 판정하면 규칙이 두 벌이 되고, 둘이 어긋나는 순간 화면이
    거짓말을 한다 — `FitPreviewOut.elastic` 이 같은 이유로 있다.
    """
    material = _visible_material(db, user, material_id)
    elastic, thermal, found = _declared_blocks(db, material, None, None)
    synthetic: SyntheticPlasticOut | None = None
    made = _synthetic_plastic(material, elastic)
    if isinstance(made, str):
        synthetic = SyntheticPlasticOut(ok=False, why=made)
    else:
        rows, notes = made
        synthetic = SyntheticPlasticOut(
            ok=True,
            model=notes[0].split("모델: ", 1)[-1],
            # 화면은 접두어 없이 주의만 읽는다 — 라벨은 화면이 붙인다.
            note=notes[1].split("합성 주의 — ", 1)[-1],
            points=len(rows),
        )
    return DeclaredCardPreviewOut(
        material_name=material.record_name,
        values=found,
        blocks=[
            *(["elastic"] if elastic else []),
            *(["thermal"] if thermal else []),
            *(["table"] if synthesize_plastic and synthetic.ok else []),
        ],
        fillable=_fillable_options(db, material),
        synthetic=synthetic,
    )


#: 저절로 실리는 항목란 — 고르는 목록에서 뺀다.
#:
#: 탄성·열물성은 이 경로가 **이미 만든다**(`_declared_blocks`). 고를 수 있게 두면
#: 「켰는데 이미 있다」 와 「껐는데 실렸다」 가 생기고, 그때 화면이 거짓말이 된다.
_ALWAYS_DECLARED = ("elastic", "thermal")


def _fillable_options(db: Session, material: Material) -> list[DeclaredBlockOptionOut]:
    """적어 둔 값으로 **더** 실을 수 있는 항목란들.

    화면에서 만든 항목란(ADR 0033)도 여기 온다 — 그것이 이 기능의 요점이다.
    곡선이 없는 물성은 적합식으로 카드에 올릴 길이 없어서, 항목란을 만들어 두고
    값을 적어도 앉을 자리가 안 생겼다.
    """
    return [
        DeclaredBlockOptionOut(
            key=one.key,
            label=one.label,
            slots=[
                DeclaredSlotOut(
                    key=slot, label=label, si_unit=unit, value=value, source=source
                )
                for slot, label, unit, value, source in one.slots
            ],
        )
        for one in declared_slots.fillable(db, material)
        if one.key not in _ALWAYS_DECLARED
    ]


def _chosen_blocks(db: Session, material: Material, wanted: list[str]) -> list[str]:
    """고른 항목란 중 **실제로 채워질 것**만. 나머지는 이름을 대고 거절한다.

    빈 칸만 든 블록이 카드에 앉으면 목록은 「이 물성이 있다」 고 말하는데 값은
    없다 — 이 엔드포인트가 빈 카드를 막는 것과 같은 자리다. 조용히 빼지 않는
    이유는 **고른 사람이 켰다고 믿기 때문**이다.
    """
    if not wanted:
        return []
    can = {one.key for one in declared_slots.fillable(db, material)}
    empty = [key for key in wanted if key not in can]
    if empty:
        raise AppError(
            "MNX-FITTING-0016",
            f"적어 둔 값이 닿는 칸이 없는 항목란입니다: {', '.join(sorted(empty))}. "
            "항목란의 칸에 물성 키가 있는지, 그 키가 기준정보 항목과 이어져 있는지 "
            "보세요(문헌 물성의 「사내 항목 연결」).",
            status=422,
        )
    # 이미 저절로 실리는 것은 빼고 준다 — 같은 키를 두 번 얹으면 뒤엣것이 이긴다.
    return [key for key in wanted if key not in _ALWAYS_DECLARED]


def _parameter_blocks(
    db: Session, material_id: uuid.UUID, wanted: list[uuid.UUID]
) -> tuple[dict[str, Any], list[str]]:
    """고른 파라미터 벌을 카드 블록으로 — **인용이지 소유가 아니다**(ADR 0029).

    원본은 재료가 계속 든다. 카드에는 어느 벌에서 왔는지(`set`)를 행마다 적어,
    카드만 봐도 되짚을 수 있게 한다.

    **환산하지 않는다.** 이 값들은 SI 가 아니라 그 항의 원래 단위다.
    """
    if not wanted:
        return {}, []
    rows_found = db.scalars(
        select(MaterialParameterSet).where(
            MaterialParameterSet.material_id == material_id,
            MaterialParameterSet.id.in_(wanted),
        )
    ).all()
    missing = set(wanted) - {one.id for one in rows_found}
    if missing:
        raise AppError(
            "MNX-FITTING-0036",
            "그 재료에 없는 파라미터 벌을 실으려 했습니다 — 재료의 물성 탭에서 먼저 담으세요.",
            status=422,
        )

    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    for one in rows_found:
        where = f"{one.model}/{one.source_ref}" if one.source_ref else one.model
        for term in one.terms or []:
            rows.append(
                {
                    "set": where,
                    # 벌을 가르는 열쇠 — 모델 글자에 `/` 가 든 벌이 있어 `set` 을 갈라 쓰면
                    # 틀린다(문헌 Garofalo: `…exp(-C4/T)`). 같은 출처의 벌을 합칠 때 쓴다.
                    "group": one.source_ref or where,
                    "name": term.get("term"),
                    "value": term.get("value"),
                    "unit": term.get("unit") or "1",
                }
            )
        notes.append(
            f"{one.label}({where}) — 문헌에서 받은 값입니다"
            + (f": {one.source_detail}" if one.source_detail else ".")
        )
    block: dict[str, Any] = {
        "model_params": {
            "values": {
                "sets": len(rows_found),
                "models": " · ".join(sorted({one.model for one in rows_found})),
            },
            "rows": rows,
        }
    }
    # **초탄성 벌이면 초탄성 블록도**(2026-10-08) — 덱 렌더러는 그 블록을 읽는다. 옮기는 규칙은
    # 문헌 덱과 같다(`shared/hyperelastic_sets`). 사람이 고른 벌이라 고르지 않는다 — 둘이면
    # 거절.
    hyper = [
        one for one in rows_found if one.property_key == hyperelastic_sets.COEFFICIENT_KEY
    ]
    moved = []
    for one in hyper:
        made = from_parameter_set(
            one.model,
            hyperelastic_sets.terms_of(db, hyperelastic_sets.COEFFICIENT_KEY, one.terms or []),
        )
        if isinstance(made, str):
            notes.append(f"{one.label}({one.model}) 는 초탄성 덱으로 못 옮깁니다 — {made}")
        else:
            moved.append(made)
    if len(moved) > 1:
        raise AppError(
            "MNX-FITTING-0046",
            "초탄성 벌을 둘 이상 골랐습니다 — 카드의 초탄성은 한 식이라 하나만 고르세요.",
            status=422,
        )
    if moved:
        block[hyperelastic_sets.BLOCK] = hyperelastic_sets.block_of(
            moved[0], origin="파라미터 벌"
        )
        if moved[0].note:
            notes.append(moved[0].note)
        # 사람이 고른 벌이라 바꾸지 않는다 — 큰 변형에서 깨지면 근거에 적는다(2026-10-23).
        warned = hyperelastic_sets.unstable_note(moved[0])
        if warned:
            notes.append(warned)
    return block, notes


@router.post("/cards/declared", response_model=PropertyCardOut, status_code=201)
def create_declared_card(
    payload: DeclaredCardSaveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """**시험 없이** 선언 물성만으로 카드를 만든다(ADR 0016).

    ## 왜 따로 있나

    `POST /cards` 는 대표 곡선에서 시작한다 — 재료+시험종류+방향의 묶음이 없으면
    아무것도 못 만든다. 그런데 개발 DB 의 재료 94개 중 **14개는 시험이 하나도
    없다.** 그 재료의 탄성계수·열물성을 사람이 적어 두어도 지금까지는 덱까지
    가는 길이 없었다 — 넣어 두고 안 쓰는 칸이었다.

    적합이 없으므로 식도 소성 표도 없다. `elastic` 과 `thermal` 만 든다.
    소성 표를 요구하는 형식은 `available_formats` 에서 저절로 빠진다.

    ## 빈 카드를 안 만든다

    블록이 하나도 안 나오면 **거절한다.** 값이 없는 카드는 근거가 없는 것을
    넘어서, 목록에서 「이 재료는 물성이 있다」고 말하는 거짓말이 된다.

    ## 시험종류를 비워 둔다

    아무 시험종류나 채우면 그 카드가 인장시험에서 나온 것처럼 보이고, 덱을 받은
    사람은 그 숫자를 잰 값으로 읽는다. **비어 있는 것이 사실이다.**
    """
    material = _visible_material(db, user, payload.material_id)
    elastic, thermal, found = _declared_blocks(
        db, material, payload.poisson_ratio, payload.density
    )
    elastic_rows = _declared_table(
        material, _table_items("elastic"), constants=_constants(elastic)
    )
    thermal_rows = _declared_table(material, _table_items("thermal"))

    synthetic_rows: list[dict[str, Any]] = []
    synthetic_notes: list[str] = []
    if payload.synthesize_plastic:
        made_synth = _synthetic_plastic(material, elastic)
        if isinstance(made_synth, str):
            # 켰는데 못 지으면 조용히 빼지 않는다 — 만들어진 카드가 「소성까지
            # 있는 카드」 인 줄 알고 쓰게 된다.
            raise AppError(
                "MNX-FITTING-0038", f"소성 표를 합성할 수 없습니다: {made_synth}", status=422
            )
        synthetic_rows, synthetic_notes = made_synth

    parameter_blocks, parameter_notes = _parameter_blocks(
        db, material.id, payload.parameter_set_ids
    )

    chosen = _chosen_blocks(db, material, payload.block_keys)

    if not elastic and not thermal and not parameter_blocks and not chosen:
        raise AppError(
            "MNX-FITTING-0016",
            "이 재료에는 적어 둔 물성이 없습니다. 재료의 '물성' 탭에서 선언 물성을 "
            "먼저 채우세요 — 값이 없는 카드는 목록에서 '이 재료는 물성이 있다' 고 "
            "말하게 됩니다.",
            status=422,
        )

    item = PropertyCard(
        material_id=material.id,
        test_type_id=None,
        orientation=None,
        label=payload.label,
        status="draft",
        source={
            "sample_count": 0,
            "test_run_ids": [],
            "record_names": [],
            # **이 한 줄이 이 카드의 정체다.** 덱만 받은 사람이 표본 0 을 보고
            # "시험이 지워졌나" 를 묻지 않게 문장으로 적는다.
            "declared_only": True,
            **(
                {
                    "synthetic_plastic": {
                        "model": synthetic_notes[0].split("모델: ", 1)[-1],
                        "note": synthetic_notes[1].split("합성 주의 — ", 1)[-1],
                        "points": len(synthetic_rows),
                    }
                }
                if synthetic_rows
                else {}
            ),
            "notes": [
                "시험에서 나온 값이 하나도 없습니다 — 재료에 적어 둔 값으로만 만들었습니다.",
                *synthetic_notes,
                *parameter_notes,
                *[f"{item.label}: {item.detail}" for item in found if item.detail],
            ],
            "runtime": runtime.manifest(),
        },
        blocks={
            **_temperature_aware("elastic", elastic, elastic_rows),
            **_temperature_aware("thermal", thermal, thermal_rows),
            **({"table": {"rows": synthetic_rows}} if synthetic_rows else {}),
            **parameter_blocks,
            # **빈 채로 올려 두면 `_save_card` 가 채운다.** 여기서 값을 적으면
            # 채우는 규칙이 두 벌이 되고, 둘이 어긋나는 날 카드가 조용히 달라진다.
            **{key: {"values": {}} for key in chosen},
        },
        point_count=len(synthetic_rows),
        note=payload.note,
        created_by_id=user.id,
    )
    return _save_card(db, user, item)


#: DMA 시험의 변형 모드 조건(`tests/definitions.py` 의 dma_sweep).
DEFORMATION_MODE = "deformation_mode"


@dataclass(frozen=True)
class _ModulusBasis:
    """잰 탄성률이 E 인가 G 인가 — 카드에 담기 전에 곱할 배수와 카드에 남길 말."""

    factor: float
    note: str
    label: str = "E′ (인장 · 굽힘)"
    """블록의 「잰 탄성률」 칸(2026-10-20) — 카드는 E 로 담지만 **무엇을 잰 것인지**는
    남긴다."""


#: 전단 채널(G′)로 재는 시험 종류를 부르는 이름 — 변형 모드 조건이 없는 레오미터 진동 등.
SHEAR_CHANNEL_MODE = "전단 채널(G′)"


def _modulus_basis(db: Session, runs: Sequence[TestRun], poisson: Inherited) -> _ModulusBasis:
    """**카드는 E 로 담는다** — 덱이 카드의 E 와 같은 ν 로 G = E/2(1+ν) 를 만든다.

    전단 모드로 잰 G′ 는 여기서 E = 2(1+ν)G 로 옮긴다. 안 옮기면 덱이 G′ 를 E 로 읽어
    2(1+ν) 로 한 번 더 나눠, 고무가 약 3 배 무르게 나갔다(2026-09-30 가이드 대조).

    모드가 안 적힌 시험은 지금까지처럼 E 로 보되 **그렇게 봤다고 적는다.** 전단과 다른
    것이 섞이면 막는다 — E 와 G 의 평균은 어느 쪽도 아니다.

    **시험 종류가 전단 채널(`shear_storage_modulus`)로 재면 모드를 안 적어도 G 다**
    (2026-10-20). 레오미터 진동 시험은 변형 모드 조건이 없어 E 로 읽혔고, 덱이 2(1+ν) 로
    한 번 더 나눠 이중 환산이 됐다(사용자 보고).
    """
    channel_shear = {run.id for run in runs if curvedata.measures_shear_channels(db, run)}
    modes = sorted(
        {
            SHEAR_CHANNEL_MODE
            if run.id in channel_shear
            else str((run.conditions or {}).get(DEFORMATION_MODE) or "")
            for run in runs
        }
    )
    shear = {
        True if mode == SHEAR_CHANNEL_MODE else viscoelastic.measures_shear(mode or None)
        for mode in modes
    }
    named = ", ".join(mode for mode in modes if mode) or "없음"
    if True in shear and len(shear) > 1:
        raise AppError(
            "MNX-FITTING-0013",
            f"변형 모드가 섞여 있습니다({named}, 안 적힌 것 포함). 전단으로 잰 G′ 와 "
            f"인장 · 굽힘으로 잰 E′ 를 한 카드에 담을 수 없습니다 — 시험 조건의 "
            f"「변형 모드」 를 확인하세요.",
            status=422,
        )
    if shear == {True}:
        if poisson.value is None:
            raise AppError(
                "MNX-FITTING-0045",
                f"전단 모드({named})로 잰 G′ 를 카드의 E 로 옮기려면 푸아송비가 필요합니다 — "
                f"재료에 적거나 카드를 만들 때 넣으세요.",
                status=422,
            )
        try:
            factor = viscoelastic.youngs_from_shear(poisson.value)
        except viscoelastic.ViscoelasticError as exc:
            raise AppError("MNX-FITTING-0045", str(exc), status=422) from exc
        return _ModulusBasis(
            factor,
            f"전단 모드({named})로 잰 G′ 입니다 — E = 2(1+ν)G, ν = {poisson.value:g} 로 "
            f"옮겨 담았습니다. 덱이 같은 ν 로 G 를 다시 만들므로 전단 탄성률은 잰 값 "
            f"그대로 실립니다.",
            f"G′ (전단, {named}) → E = 2(1+ν)G, ν = {poisson.value:g}",
        )
    if None in shear:
        return _ModulusBasis(
            1.0,
            "변형 모드가 안 적힌 시험이 있어 인장 · 굽힘으로 잰 E′ 로 봤습니다 — 전단으로 "
            "잰 G′ 였다면 이 카드는 2(1+ν) 배(고무면 약 3 배) 무릅니다. 시험 조건의 "
            "「변형 모드」 를 적고 다시 만드세요.",
            "E′ 로 봄 (변형 모드 안 적힘)",
        )
    return _ModulusBasis(1.0, "", f"E′ (인장 · 굽힘, {named})" if named != "없음" else "E′")


@dataclass(frozen=True)
class _ViscoelasticSource:
    """점탄성 카드의 근거 — **시편 하나든 묶음이든 같은 모양으로.**

    두 길이 이 하나로 모이므로, 카드를 짓는 코드는 어느 쪽에서 왔는지 몰라도 된다.
    """

    series: prony.PronySeries
    material: Material
    samples: list[Sample]
    runs: list[TestRun]
    """쓴 시험들. 변형 모드(E 인가 G 인가)를 여기서 읽는다."""
    test_type_id: uuid.UUID
    orientation: str
    reference_temperature_k: float
    provenance: dict[str, Any]
    notes: list[str]
    extra_values: dict[str, Any]
    curve_notes: list[str]


def _from_prony_fit(db: Session, user: User, fit_id: uuid.UUID) -> _ViscoelasticSource:
    """시편 하나의 적합. 재료·방향은 체인을 따라간다."""
    fit = db.get(PronyFit, fit_id)
    if fit is None:
        raise NotFound("MNX-FITTING-0011", "Prony 적합을 찾을 수 없습니다.")
    curve = db.get(MasterCurve, fit.master_curve_id)
    if curve is None:
        raise NotFound("MNX-FITTING-0011", "마스터커브를 찾을 수 없습니다.")
    run = permissions.get_run(db, user, curve.test_run_id)  # 볼 권한이 있는가
    # **보류 중인 시험으로는 카드를 못 만든다**(VOC 60) — 미리보기 · 저장이 같은 길을 탄다.
    holds.require_usable(run, code="MNX-FITTING-0054")
    specimen = db.get(Specimen, run.specimen_id)
    sample = db.get(Sample, specimen.sample_id) if specimen else None
    material = db.get(Material, sample.material_id) if sample else None
    if specimen is None or sample is None or material is None:
        raise NotFound("MNX-FITTING-0011", "이 적합이 어느 재료의 것인지 따라갈 수 없습니다.")

    return _ViscoelasticSource(
        series=prony.PronySeries(
            equilibrium_pa=fit.equilibrium_pa,
            terms=tuple(
                prony.PronyTerm(
                    modulus_pa=float(term["modulus_pa"]),
                    relaxation_time_s=float(term["relaxation_time_s"]),
                )
                for term in fit.terms
            ),
            normalized_rmse=fit.normalized_rmse,
            bic=fit.bic,
            at_bound=tuple(fit.at_bound),
        ),
        material=material,
        samples=[sample],
        runs=[run],
        test_type_id=run.test_type_id,
        orientation=specimen.orientation,
        reference_temperature_k=curve.reference_temperature_k,
        provenance={
            "sample_count": 1,
            "test_run_ids": [str(run.id)],
            "record_names": [run.record_name],
            "prony_fit_id": str(fit.id),
            "master_curve_id": str(curve.id),
        },
        notes=[
            f"시편 {specimen.record_name} 한 건의 마스터커브에서 만들었습니다 — "
            f"재료의 대푯값이 아니라 그 시편의 값입니다.",
        ],
        # **이동 상수도 카드로**(2026-10-07) — 전에는 방법 이름만 실려, 덱이 다른 온도의 이동을
        # 적을 수 없었다. 상수 · 맞춘 온도 범위는 마스터커브 기록에서 온다.
        extra_values={
            "shift_method": curve.method,
            **viscoelastic.shift_card_values(
                curve.method, curve.parameters or {}, curve.shifts or []
            ),
        },
        curve_notes=list(curve.notes),
    )


def _from_group(db: Session, user: User, group_id: uuid.UUID) -> _ViscoelasticSource:
    """묶음(ADR 0020). **재료는 묶음이 들고 있다.**

    방향·시험 종류는 구성원에서 따라간다 — 섞여 있으면 막는다. 방향이 다른
    시편을 한 카드에 담으면 그 카드가 어느 방향의 물성인지 말할 수 없다.
    """
    row = db.get(GroupResult, group_id)
    if row is None:
        raise NotFound("MNX-FITTING-0011", "묶음을 찾을 수 없습니다.")
    material = db.scalar(
        permissions.visible_materials(db, user).where(Material.id == row.material_id)
    )
    if material is None:
        raise NotFound("MNX-FITTING-0011", "이 묶음의 재료를 볼 수 없습니다.")

    terms = row.detail.get("terms") or []
    if not terms:
        raise AppError(
            "MNX-FITTING-0012",
            "이 묶음에는 Prony 항이 없습니다. 점탄성 카드로 만들 수 없습니다.",
            status=422,
        )

    # **쓴 것만 따라간다.** 대표를 골랐으면 하나뿐이고, 그때 카드가 「다섯을
    # 묶었다」 고 말하면 거짓말이 된다.
    used = set(row.used)
    runs = [
        permissions.get_run(db, user, uuid.UUID(str(item["test_run_id"])))
        for item in row.members
        if not used or item.get("label") in used
    ]
    if not runs:
        raise NotFound("MNX-FITTING-0011", "묶음의 시험을 따라갈 수 없습니다.")
    for run in runs:
        holds.require_usable(run, code="MNX-FITTING-0054")

    specimens = [db.get(Specimen, run.specimen_id) for run in runs]
    if any(one is None for one in specimens):
        raise NotFound("MNX-FITTING-0011", "묶음의 시편을 따라갈 수 없습니다.")
    _refuse_moved_members(db, row, runs, [one for one in specimens if one is not None])
    orientations = {one.orientation for one in specimens if one}
    if len(orientations) != 1:
        raise AppError(
            "MNX-FITTING-0013",
            f"방향이 {len(orientations)}가지 섞여 있습니다"
            f"({', '.join(sorted(orientations))}). 카드는 방향 하나의 물성입니다.",
            status=422,
        )
    types = {run.test_type_id for run in runs}
    if len(types) != 1:
        raise AppError("MNX-FITTING-0013", "시험 종류가 섞여 있습니다.", status=422)
    samples = [
        one
        for one in (db.get(Sample, item.sample_id) for item in specimens if item)
        if one is not None
    ]

    method = str(row.options.get("method") or row.detail.get("method") or "")
    return _ViscoelasticSource(
        series=prony.PronySeries(
            equilibrium_pa=float(row.values["equilibrium_pa"]),
            terms=tuple(
                prony.PronyTerm(
                    modulus_pa=float(term["modulus_pa"]),
                    relaxation_time_s=float(term["relaxation_time_s"]),
                )
                for term in terms
            ),
            normalized_rmse=float(row.values.get("normalized_rmse", 0.0)),
            bic=float("nan"),
        ),
        material=material,
        samples=samples,
        runs=runs,
        test_type_id=next(iter(types)),
        orientation=next(iter(orientations)),
        reference_temperature_k=float(row.values["reference_temperature_k"]),
        provenance={
            "sample_count": len(runs),
            "test_run_ids": [str(run.id) for run in runs],
            "record_names": [run.record_name for run in runs],
            "group_result_id": str(row.id),
            "group_method": method,
        },
        notes=[
            f"시편 {len(runs)}건을 '{method}' 방법으로 묶어 만들었습니다.",
            *row.warnings,
        ],
        extra_values={
            "group_method": method,
            # 묶음이 시편들의 이동을 모아 다시 맞춘 것(`matcore.groups.prony._group_shift`).
            # 옛 묶음 결과에는 없다 — 그 카드는 전처럼 기준 온도에서만 유효하다.
            **(
                {"shift_method": str(row.detail["shift_method"])}
                if row.detail.get("shift_method")
                else {}
            ),
            **{
                key: float(row.values[key])
                for key in viscoelastic.SHIFT_KEYS
                if isinstance(row.values.get(key), int | float)
            },
        },
        curve_notes=[],
    )


@router.post("/cards/viscoelastic", response_model=PropertyCardOut, status_code=201)
def create_viscoelastic_card(
    payload: ViscoelasticCardSaveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """점탄성 카드를 만든다 — **시편 하나에서, 또는 묶음에서.**

    한때 이 자리는 묶음을 아예 안 받았다. 그때 「묶음」 은 통계 묶음뿐이었고,
    마스터커브 하나에 매달린 Prony 를 거기 끼우면 "여러 시편의 평균" 이라는 뜻이
    무너졌기 때문이다. 이제 **점탄성에 맞는 묶음이 따로 생겨**(ADR 0020) 그 이유가
    사라졌다 — 묶음이 재료를 들고 있고, 어떤 방법으로 묶었는지도 들고 있다.

    시편 1건짜리 카드는 허용한다. 막으면 사람은 시스템 밖에서 계산해 카드 없이
    덱을 만들고, 그러면 근거가 아무 데도 안 남는다. 대신 **표본 수를 카드에
    박는다** — 1건인지 다섯을 묶은 것인지가 덱까지 따라가야 한다.

    ## `*ELASTIC` 은 순간 탄성률이다

    E₀ 를 **탄성 블록에** 출처 `prony` 로 넣는다. Abaqus 는 `*VISCOELASTIC` 이
    있을 때 `*ELASTIC` 을 순간 탄성률로 읽는데, 평형 탄성률을 넣으면 재료가
    통째로 무르게 계산되고 **덱은 멀쩡히 돌고 결과도 그럴듯하다.**
    """
    cards.load_builtin()
    # 스키마의 `_exactly_one` 이 이미 걸렀다 — 타입 검사기에게만 말한다.
    if payload.prony_fit_id is not None:
        source = _from_prony_fit(db, user, payload.prony_fit_id)
    else:
        assert payload.group_result_id is not None
        source = _from_group(db, user, payload.group_result_id)
    poisson = _inherit_poisson(source.material, payload.poisson_ratio)
    basis = _modulus_basis(db, source.runs, poisson)
    # gᵢ · τᵢ 는 그대로고 탄성률만 옮긴다(ν 일정).
    series = source.series.scaled(basis.factor)
    try:
        relative = series.relative_moduli
    except prony.PronyError as exc:
        raise AppError("MNX-FITTING-0012", str(exc), status=422) from exc

    density = _inherit_density(source.material, source.samples, payload.density)
    notes = [
        # **표본 수가 덱까지 따라가야 한다.** 솔버 결과를 놓고 "이 물성 어디서
        # 났나" 를 묻는 자리에서 그 오해가 제일 비싸다.
        *source.notes,
        basis.note,
        f"푸아송비: {poisson.detail}" if poisson.detail else "",
        f"밀도: {density.detail}" if density.detail else "",
    ]
    if series.at_bound:
        # **관측 밖을 외삽하고 있다.** 조용히 넘기면 덱을 받은 사람이 모른다.
        notes.append(
            f"완화시간 {len(series.at_bound)}개가 관측 범위 경계에 붙어 있습니다 — "
            f"그만큼은 잰 범위 밖을 외삽한 값입니다."
        )

    item = PropertyCard(
        material_id=source.material.id,
        test_type_id=source.test_type_id,
        orientation=source.orientation,
        label=payload.label,
        status="draft",
        # **적합을 외래키로 잡지 않는다.** 시험을 지우면 마스터커브와 적합이
        # 함께 지워지는데(CASCADE), 그때 카드까지 못 지우게 막거나 값을 잃으면
        # 안 된다 — 카드는 **자기 근거를 들고 있는 스냅샷**이다. 가리키던 적합이
        # 사라져도 계수·기준 온도·표본 수는 카드 안에 그대로 남는다.
        source={
            **source.provenance,
            "notes": [line for line in notes if line],
            # **카드가 자기 근거를 들고 있다** 는 원칙의 나머지 절반이다 —
            # 값이 무엇에서 나왔는지에 더해 **무엇 위에서 계산됐는지**.
            "runtime": runtime.manifest(),
        },
        blocks={
            "elastic": {
                "values": {
                    # **순간 탄성률이다.** 평형 탄성률을 넣으면 재료가 무르게 계산된다.
                    "youngs_modulus": series.instantaneous_pa,
                    "youngs_modulus_source": "prony",
                    **(
                        {
                            "poisson_ratio": poisson.value,
                            "poisson_ratio_source": poisson.source,
                            **poisson.reference_of("poisson_ratio"),
                        }
                        if poisson.value is not None
                        else {}
                    ),
                    **(
                        {
                            "density": density.value,
                            "density_source": density.source,
                            **density.reference_of("density"),
                        }
                        if density.value is not None
                        else {}
                    ),
                }
            },
            "viscoelastic": {
                "values": {
                    "equilibrium_pa": series.equilibrium_pa,
                    "instantaneous_pa": series.instantaneous_pa,
                    "reference_temperature_k": source.reference_temperature_k,
                    # 무엇을 잰 것인가(E′ · G′) — 카드는 E 로 담는다(ADR 0057).
                    "modulus_basis": basis.label,
                    "normalized_rmse": series.normalized_rmse,
                    **({"bic": series.bic} if math.isfinite(series.bic) else {}),
                    **source.extra_values,
                },
                "rows": [
                    {
                        "relaxation_time_s": term.relaxation_time_s,
                        "modulus_pa": term.modulus_pa,
                        "relative_modulus": ratio,
                    }
                    for term, ratio in zip(series.terms, relative, strict=True)
                ],
                "notes": list(source.curve_notes),
            },
        },
        point_count=0,
        note=payload.note,
        created_by_id=user.id,
    )
    return _save_card(db, user, item)


#: 온도별 카드의 근거 한 줄 — 표 · 시험 · 시편 · 시료.
_DmaChain = tuple[ModulusTable, TestRun, Specimen, Sample]


def _dma_tables_mixed(chain: Sequence[_DmaChain]) -> str | None:
    """시편 평균이 될 수 있는 표들인가 — 아니면 그 까닭."""
    if len({sample.material_id for *_, sample in chain}) > 1:
        return "재료가 다른 표가 섞여 있습니다 — 카드는 재료 하나의 물성입니다."
    if len({run.test_type_id for _, run, *_ in chain}) > 1:
        return "시험 종류가 섞여 있습니다."
    orientations = sorted({str(specimen.orientation) for _, _, specimen, _ in chain})
    if len(orientations) > 1:
        return (
            f"방향이 {len(orientations)}가지 섞여 있습니다({', '.join(orientations)}). "
            "카드는 방향 하나의 물성입니다."
        )
    frequencies = sorted({table.frequency_hz for table, *_ in chain})
    if frequencies[-1] - frequencies[0] > 1e-6 * frequencies[-1]:
        shown = ", ".join(f"{one:g}" for one in frequencies)
        return f"주파수가 섞여 있습니다({shown} Hz) — 다른 주파수의 값은 평균하지 않습니다."
    if len({table.modulus_basis for table, *_ in chain}) > 1:
        return "인장 · 굽힘(E′)으로 잰 표와 전단(G′)으로 잰 표가 섞여 있습니다."
    counted = Counter(run.id for _, run, *_ in chain)
    twice = sorted({run.record_name for _, run, *_ in chain if counted[run.id] > 1})
    if twice:
        return (
            f"한 시험의 표가 둘 이상입니다({', '.join(twice)}) — 한 시편을 두 번 세면 평균이 "
            "그 시편 쪽으로 기웁니다. 시험마다 표 하나를 고르세요."
        )
    return None


def _table_rows(table: ModulusTable) -> list[viscoelastic.TableRow]:
    return [
        viscoelastic.TableRow(
            temperature_k=float(one["temperature_k"]),
            storage_pa=float(one["storage_pa"]),
            loss_pa=float(one["loss_pa"]) if one.get("loss_pa") is not None else None,
            tan_delta=float(one["tan_delta"]) if one.get("tan_delta") is not None else None,
        )
        for one in table.rows
    ]


def _dma_temperature_card(
    db: Session,
    user: User,
    payload: DmaTemperatureCardPreviewRequest,
    *,
    label: str,
    note: str | None,
) -> tuple[PropertyCard, list[_DmaChain], float]:
    """온도별 저장 탄성률 카드를 **만들기만** 한다(저장은 부르는 쪽) — `(카드, 표들, E 배수)`.

    만들기와 미리보기가 같은 계산을 쓴다(2026-11-15, VOC 48) — 미리 본 것이 곧 만들어질 카드다.

    DMA 온도별 E′ 를 잰 물성으로 넘길 길이 없어, 재료에 적어 둔 값(출처 추정)으로만 넣고
    있었다. **탄성 블록에 싣지 않는다** — 정적 탄성계수와 뜻이 다르다(사용자). 전단(G′)으로
    잰 표는 점탄성 카드와 같은 규칙으로 E = 2(1+ν)G 로 옮긴다 — tan δ 는 그대로다.

    표가 여럿이면 **시편 평균**이다 — `average` 로 방식을 고른다(`grid` 온도 격자 · `union`
    온도 모으기 · `matched` 모든 시편에 있는 온도만). 줄마다 E′ 변동계수와 기여 시편 수를
    단다. 같은 재료 · 시험 종류 · 방향 · 주파수 · 잰 것이어야 하고 시험 하나에 표 하나다.
    """
    cards.load_builtin()
    chain: list[_DmaChain] = []
    for table_id in dict.fromkeys(payload.modulus_table_ids):
        table = db.get(ModulusTable, table_id)
        if table is None:
            raise NotFound("MNX-FITTING-0011", "온도별 탄성률 표를 찾을 수 없습니다.")
        run = permissions.get_run(db, user, table.test_run_id)  # 볼 권한이 있는가
        holds.require_usable(run, code="MNX-FITTING-0054")
        specimen = db.get(Specimen, run.specimen_id)
        sample = db.get(Sample, specimen.sample_id) if specimen else None
        if specimen is None or sample is None:
            raise NotFound(
                "MNX-FITTING-0011", "이 표가 어느 재료의 것인지 따라갈 수 없습니다."
            )
        chain.append((table, run, specimen, sample))
    mixed = _dma_tables_mixed(chain)
    if mixed:
        raise AppError("MNX-FITTING-0013", mixed, status=422)
    first_table, first_run, first_specimen, first_sample = chain[0]
    material = db.get(Material, first_sample.material_id)
    if material is None:
        raise NotFound("MNX-FITTING-0011", "이 표가 어느 재료의 것인지 따라갈 수 없습니다.")
    poisson = _inherit_poisson(material, payload.poisson_ratio)
    factor = 1.0
    basis_note = "인장 · 굽힘으로 잰 E′ 입니다."
    if first_table.modulus_basis == "G":
        if poisson.value is None:
            raise AppError(
                "MNX-FITTING-0045",
                "전단(G′)으로 잰 표를 E 로 옮기려면 푸아송비가 필요합니다 — 재료에 적거나 "
                "카드를 만들 때 넣으세요.",
                status=422,
            )
        factor = viscoelastic.youngs_from_shear(poisson.value)
        basis_note = (
            f"전단(G′)으로 잰 값을 E = 2(1+ν)G 로 옮겼습니다(ν = {poisson.value:g}, "
            f"{poisson.detail or '입력'})."
        )
    tables = [_table_rows(table) for table, *_ in chain]
    if payload.average == "grid" and len(chain) > 1:
        averaged, average_notes = viscoelastic.average_grid(tables, step_k=payload.grid_step_k)
    elif payload.average == "union" and len(chain) > 1:
        averaged, average_notes = viscoelastic.average_union(tables)
    else:
        averaged, average_notes = viscoelastic.average_tables(tables)
    # **로트가 섞이면 말한다**(2026-11-14, VOC 48) — 막지 않는다. 운영 메모: 「일부 시험이 다른
    # 묶음일 수 있음」.
    lots = {sample.id for *_, sample in chain}
    if len(lots) > 1:
        average_notes = [
            *average_notes,
            f"시료(로트) {len(lots)}개의 시편을 평균했습니다 — 로트가 섞였는지 확인하세요.",
        ]
    if not averaged:
        raise AppError(
            "MNX-FITTING-0053",
            "평균할 온도가 하나도 없습니다. " + " ".join(average_notes),
            status=422,
        )
    rows = [
        {
            "temperature": one.temperature_k,
            "storage_modulus": one.storage_pa * factor,
            **({"loss_modulus": one.loss_pa * factor} if one.loss_pa is not None else {}),
            **({"tan_delta": one.tan_delta} if one.tan_delta is not None else {}),
            # 변동계수는 배수에 무관하다 — G′ 를 E 로 옮겨도 그대로다.
            **({"storage_cv": one.storage_cv} if one.storage_cv is not None else {}),
            **({"sample_count": float(one.count)} if len(chain) > 1 else {}),
        }
        for one in averaged
    ]
    frequency = first_table.frequency_hz
    if len(chain) == 1:
        head = (
            f"시편 {first_specimen.record_name} 한 건에서 {frequency:g} Hz 로 본 온도별 "
            "값입니다 — 재료의 대푯값이 아니라 그 시편의 값입니다."
        )
        table_notes = list(first_table.notes)
    else:
        names = ", ".join(specimen.record_name for _, _, specimen, _ in chain[:5])
        more = f" 외 {len(chain) - 5}개" if len(chain) > 5 else ""
        head = (
            f"시편 {len(chain)}개({names}{more})의 {frequency:g} Hz 표를 온도마다 "
            "평균했습니다. 줄마다 E′ 변동계수를 함께 둡니다."
        )
        table_notes = [
            f"{run.record_name}: {note}" for table, run, *_ in chain for note in table.notes
        ]
    item = PropertyCard(
        material_id=material.id,
        test_type_id=first_run.test_type_id,
        orientation=first_specimen.orientation,
        label=label,
        status="draft",
        # 표를 외래키로 잡지 않는다 — 카드는 자기 근거를 든 스냅샷이다(점탄성 카드와 같다).
        source={
            "sample_count": len(chain),
            "test_run_ids": [str(run.id) for _, run, *_ in chain],
            "record_names": [run.record_name for _, run, *_ in chain],
            "modulus_table_ids": [str(table.id) for table, *_ in chain],
            "notes": [head, basis_note, *average_notes, *table_notes],
            "runtime": runtime.manifest(),
        },
        blocks={
            "dma_temperature": {
                "values": {
                    "frequency_hz": frequency,
                    "modulus_basis": first_table.modulus_basis,
                    "point_count": len(rows),
                },
                "rows": rows,
                "notes": [basis_note],
            }
        },
        point_count=0,
        note=note,
        created_by_id=user.id,
    )
    return item, chain, factor


@router.post("/cards/dma-temperature", response_model=PropertyCardOut, status_code=201)
def create_dma_temperature_card(
    payload: DmaTemperatureCardSaveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """**온도별 저장 탄성률 카드** — 점탄성 탭의 표에서(2026-10-22, v1.285.0 보고).

    표가 여럿이면 **시편 평균**이다 — `average` 로 방식을 고른다(`grid` 온도 격자 · `union`
    온도 모으기 · `matched` 모든 시편에 있는 온도만). 줄마다 E′ 변동계수와 기여 시편 수를
    단다. 같은 재료 · 시험 종류 · 방향 · 주파수 · 잰 것이어야 하고 시험 하나에 표 하나다.
    만들기 전에 `…/dma-temperature/preview` 로 같은 계산을 볼 수 있다.
    """
    item, _, _ = _dma_temperature_card(
        db, user, payload, label=payload.label, note=payload.note
    )
    return _save_card(db, user, item)


@router.post("/cards/dma-temperature/preview", response_model=DmaTemperaturePreviewOut)
def preview_dma_temperature_card(
    payload: DmaTemperatureCardPreviewRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DmaTemperaturePreviewOut:
    """온도별 저장 탄성률 카드를 **만들지 않고** 본다(2026-11-15, VOC 48).

    전에는 카드를 만들어야(초안) 평균 결과가 보였다 — 초안마다 카드 번호가 쓰이고, 초안이 있는
    동안 근거 표를 못 지웠다. 평균 방식을 시험 모양과 안 맞게 고르면 그럴듯하지만 틀린 줄이
    생기는데(한 온도씩 잰 시험에 격자 → 보간 줄, 램프 시험에 모으기 → 한 시편뿐인 줄) 그것은
    평균한 줄을 봐야만 안다. **만들기와 같은 함수**라 미리 본 것이 곧 만들어질 카드다.
    """
    item, chain, factor = _dma_temperature_card(db, user, payload, label="미리보기", note=None)
    notes = [str(one) for one in (item.source or {}).get("notes", [])]
    rows = item.blocks["dma_temperature"]["rows"]
    counts: dict[str, int] = {}
    for row in rows:
        key = str(int(row.get("sample_count", 1)))
        counts[key] = counts.get(key, 0) + 1
    return DmaTemperaturePreviewOut(
        rows=rows,
        notes=notes,
        cautions=card_notes.cautions(notes),
        sample_count=len(chain),
        lot_count=len({sample.id for *_, sample in chain}),
        rows_by_sample_count=counts,
        tables=[
            DmaPreviewTableOut(
                test_run_id=run.id,
                record_name=run.record_name,
                specimen_name=specimen.record_name,
                points=[
                    [float(one["temperature_k"]), float(one["storage_pa"]) * factor]
                    for one in table.rows
                ],
            )
            for table, run, specimen, _ in chain
        ],
    )


@dataclass(frozen=True)
class _Lineage:
    """묶음이 가리키는 시험들의 계보 — 재료·시편·시료·방향·종류. **하나여야 한다.**"""

    material: Material
    runs: list[TestRun]
    specimens: list[Specimen]
    samples: list[Sample]
    test_type_id: uuid.UUID
    orientation: str | None
    """방향을 가로지르는 묶음이면 **없다** — 이방성의 r̄ 가 그렇다."""


def _refuse_moved_members(
    db: Session, row: GroupResult, runs: list[TestRun], specimens: list[Specimen]
) -> None:
    """**묶은 뒤에 다른 재료로 옮겨진 시험이 있으면 멈춘다**(2026-09-29).

    시편을 다른 두께의 재료로 옮겨도 묶음은 원 재료에 그때의 기록으로 남는다. 묶음은 재료에
    붙고 카드는 그 재료로 가므로, 그대로 만들면 **두께가 다른 근거가 조용히 섞인 카드**가 원
    재료에 선다. 옮긴 뒤의 시험으로 다시 묶게 한다.
    """
    moved = []
    for run, specimen in zip(runs, specimens, strict=True):
        sample = db.get(Sample, specimen.sample_id)
        if sample is None or sample.material_id != row.material_id:
            moved.append(run.record_name)
    if moved:
        shown = ", ".join(moved[:3]) + (" …" if len(moved) > 3 else "")
        raise AppError(
            "MNX-FITTING-0044",
            f"묶은 뒤에 다른 재료로 옮겨진 시험이 {len(moved)}건 있습니다({shown}). "
            "이 재료에 남은 시험으로 다시 묶으세요.",
            status=422,
        )


def _unadopted(row: GroupResult) -> list[str]:
    """채택 대신 고른 결과를 쓴 구성원 이름(2026-11-14, VOC 49) — 없으면 빈 것."""
    return [
        str(one.get("label") or one.get("test_run_id"))
        for one in (row.members or [])
        if isinstance(one, dict) and one.get("unadopted")
    ]


def _unadopted_note(row: GroupResult) -> str:
    """카드 근거 한 줄 — 「미채택 결과로 만든 카드」. 다 채택 결과면 빈 글자."""
    names = _unadopted(row)
    if not names:
        return ""
    return (
        f"미채택 결과로 만든 카드 — 시험 {len(names)}건은 채택(공식 물성)이 아닌 처리 결과를 "
        f"썼습니다({', '.join(names[:3])}{' 외' if len(names) > 3 else ''})."
    )


def _lineage_of_group(
    db: Session,
    user: User,
    row: GroupResult,
    *,
    mixed_orientation: bool = False,
    card_test_type: str | None = None,
) -> _Lineage:
    """묶음의 구성원을 시험 → 시편 → 시료로 따라간다. 방향·종류가 섞이면 막는다 —
    한 카드는 방향 하나·종류 하나의 물성이다.

    **예외가 하나 있다**(`mixed_orientation`). 세 방향을 함께 써야 나오는 값(이방성의
    r̄·Δr)은 애초에 방향이 없다. 그때는 섞인 것을 받고 방향을 **비운다** — 셋 중 하나를
    골라 적으면 그 카드가 그 방향의 물성인 것처럼 보인다. 그 예외를 켜는 것은 부르는
    쪽의 판단이 아니라 **블록의 선언**이다(`meta["cross_orientation"]`).

    **시험 종류를 가로지르는 묶음**(`card_test_type`, 2026-11-15, VOC 52) — 응력완화와 DMA
    마스터커브를 잇는 묶음은 두 종류를 함께 받는다. 그때 카드의 종류는 묶음이 선언한
    것(응력완화)이고, 방향도 그 종류의 시험에서 본다 — DMA 는 짧은 시간을 메우는 근거다. 켜는
    것은 **묶음의 선언**이다
    (`meta["card_test_type"]`)."""
    material = db.scalar(
        permissions.visible_materials(db, user).where(Material.id == row.material_id)
    )
    if material is None:
        raise NotFound("MNX-FITTING-0011", "이 묶음의 재료를 볼 수 없습니다.")
    used = set(row.used)
    runs = [
        permissions.get_run(db, user, uuid.UUID(str(item["test_run_id"])))
        for item in row.members
        if not used or item.get("label") in used
    ]
    if not runs:
        raise NotFound("MNX-FITTING-0011", "묶음의 시험을 따라갈 수 없습니다.")
    for run in runs:
        holds.require_usable(run, code="MNX-FITTING-0054")
    specimens = [db.get(Specimen, run.specimen_id) for run in runs]
    if any(one is None for one in specimens):
        raise NotFound("MNX-FITTING-0011", "묶음의 시편을 따라갈 수 없습니다.")
    found = [one for one in specimens if one is not None]
    _refuse_moved_members(db, row, runs, found)
    card_type_id: uuid.UUID | None = None
    if card_test_type is not None:
        card_type_id = db.scalar(
            select(TestType.id).where(
                TestType.key == card_test_type, TestType.deleted_at.is_(None)
            )
        )
        if card_type_id is None or card_type_id not in {run.test_type_id for run in runs}:
            raise AppError(
                "MNX-FITTING-0013",
                f"이 묶음은 카드를 「{card_test_type}」 시험으로 만드는데 그 시험이 묶음에 "
                "없습니다.",
                status=422,
            )
    owned = [
        specimen
        for run, specimen in zip(runs, found, strict=True)
        if card_type_id is None or run.test_type_id == card_type_id
    ]
    orientations = {one.orientation for one in owned}
    if len(orientations) != 1 and not mixed_orientation:
        raise AppError(
            "MNX-FITTING-0013",
            f"방향이 {len(orientations)}가지 섞여 있습니다"
            f"({', '.join(sorted(orientations))}). 카드는 방향 하나의 물성입니다.",
            status=422,
        )
    types = {run.test_type_id for run in runs} if card_type_id is None else {card_type_id}
    if len(types) != 1:
        raise AppError("MNX-FITTING-0013", "시험 종류가 섞여 있습니다.", status=422)
    samples = [
        one for one in (db.get(Sample, item.sample_id) for item in found) if one is not None
    ]
    return _Lineage(
        material=material,
        runs=runs,
        specimens=found,
        samples=samples,
        test_type_id=types.pop(),
        # 섞여 있으면 **비운다.** 자리표시를 넣지 않는 이유는 카드 모델의 주석과
        # 같다 — 목록이 그것을 방향 이름으로 줄 세우고, 거르는 코드가 생긴다.
        orientation=orientations.pop() if len(orientations) == 1 else None,
    )


#: 묶음 카드 근거 경고의 이름 — 묶을 때의 결과와 지금이 다른 구성원.
GROUP_BASIS_LABEL = "묶음 근거"


def _member_results(
    db: Session, row: GroupResult, runs: list[TestRun]
) -> tuple[list[tuple[TestRun, ProcessingResult]], list[dict[str, str]]]:
    """묶음이 시험마다 **쓴** 처리 결과와 근거 경고(2026-11-15).

    구성원 기록의 `result_id` 가 그 결과다 — 묶을 때 남긴다(채택이든 고른 미채택이든). 기록이
    없는 옛 묶음은 지금 채택으로 본다(전과 같다). **전에는 늘 지금 채택을 읽어**, 미채택 결과로
    묶은 카드의 E 가 묶음 값과 다른 결과(채택)에서 나왔고, 묶은 뒤 채택을 옮기면 카드의 E 만
    조용히 새 결과를 따랐다.

    경고: 기록한 결과가 지금 채택과 다르면(미채택으로 고른 것은 빼고 — 그쪽은 `_unadopted_note`
    가 말한다) · 기록한 결과가 없어졌으면.
    """
    recorded = {
        str(one.get("test_run_id")): one for one in row.members or [] if isinstance(one, dict)
    }
    wanted: dict[uuid.UUID, uuid.UUID] = {}
    notes: list[dict[str, str]] = []
    for run in runs:
        entry = recorded.get(str(run.id)) or {}
        raw = entry.get("result_id")
        if not raw:
            if run.adopted_result_id:
                wanted[run.id] = run.adopted_result_id
            continue
        result_id = uuid.UUID(str(raw))
        wanted[run.id] = result_id
        if not entry.get("unadopted") and result_id != run.adopted_result_id:
            notes.append(
                {
                    "record_name": run.record_name,
                    "label": GROUP_BASIS_LABEL,
                    "message": "묶은 뒤 채택이 바뀌었습니다 — 이 카드의 값은 묶을 때 쓴 "
                    "결과에서 나왔습니다(묶음 값 · 탄성계수 모두). 지금 채택으로 만들려면 "
                    "다시 묶으세요.",
                }
            )
    results = {
        item.id: item
        for item in db.scalars(
            select(ProcessingResult).where(ProcessingResult.id.in_(list(wanted.values())))
        )
    }
    used: list[tuple[TestRun, ProcessingResult]] = []
    for run in runs:
        chosen = wanted.get(run.id)
        if chosen is None:
            continue
        found = results.get(chosen)
        if found is None:
            notes.append(
                {
                    "record_name": run.record_name,
                    "label": GROUP_BASIS_LABEL,
                    "message": "묶을 때 쓴 처리 결과가 없어졌습니다 — 탄성계수 평균에서 "
                    "뺐습니다.",
                }
            )
            continue
        used.append((run, found))
    return used, notes


def _mean_scalar_of_results(
    used: Sequence[tuple[TestRun, ProcessingResult]], key: str
) -> tuple[float | None, int]:
    """묶음이 쓴 결과에서 스칼라 하나의 평균과 그 수. **없는 시험은 센 수에서 뺀다.**"""
    found: list[float] = []
    for _, result in used:
        for scalar in result.scalars or []:
            if str(scalar.get("key")) == key and isinstance(scalar.get("value"), int | float):
                found.append(float(scalar["value"]))
                break
    if not found:
        return None, 0
    return float(np.mean(found)), len(found)


#: 처리 결과의 `youngs_modulus` 를 내는 단계. **그 단계의 방법이 「잰 값인가」 를 말한다.**
ELASTIC_MODULUS = "tensile.elastic_modulus"
#: 재료에 적은 탄성계수를 가리키는 참조(`curvedata.declared_scalars`).
DECLARED_MODULUS = "@declared_youngs_modulus"


def _modulus_origin(result: ProcessingResult) -> str:
    """이 결과의 `youngs_modulus` 가 어디서 왔나 — `measured` · `declared` · `manual`.

    방법이 「직접 입력」 이면 그 값은 사람이 넣은 숫자다. 단계는 저장한 그때의 것
    (`steps_snapshot`)을 본다 — 참조(`@declared_youngs_modulus`)가 글자 그대로 남는 자리다.
    """
    for step in reversed(result.steps_snapshot or []):
        if str(step.get("plugin")) != ELASTIC_MODULUS:
            continue
        options = step.get("options") or {}
        if options.get("method") != "manual":
            return "measured"
        given = str(options.get("manual_modulus") or "").strip()
        return "declared" if given == DECLARED_MODULUS else "manual"
    return "measured"


@dataclass(frozen=True)
class _ModulusSource:
    """카드 탄성계수 칸의 출처 — 값은 결과들의 평균 그대로, 무엇의 평균인지만 가린다."""

    source: str
    extra: dict[str, Any]
    """출처에 딸린 칸(`youngs_modulus_reference`)."""
    note: str
    """근거 한 줄. 잰 값이면 비어 있다 — 처리 결과가 근거를 든다."""


def _modulus_source(
    results: Sequence[ProcessingResult], material: Material, *, measured: str
) -> _ModulusSource:
    """결과들의 탄성계수가 **잰 값인지 사람이 넣은 값인지** — 카드 칸 `youngs_modulus_source`.

    2026-11-28(C-000011 다시 처리, CompCore 요청): 18점 곡선이라 탄성계수를 「직접 입력」 의
    `@declared_youngs_modulus`(재료에 적은 210.6 GPa)로 돌렸는데, 카드는 결과의 E 를 언제나
    `measured`(묶음 카드는 `statistics`)로 적었다 — 적은 값을 잰 값이라고 말한다. `measured` 는
    잰 값일 때 쓸 이름이다(경로마다 다르다).
    """
    origins = Counter(
        _modulus_origin(result)
        for result in results
        if any(str(one.get("key")) == "youngs_modulus" for one in result.scalars or [])
    )
    if set(origins) <= {"measured"}:
        return _ModulusSource(measured, {}, "")
    if set(origins) == {"declared"}:
        item = _item_of("elastic", "youngs_modulus")
        stated = _declared(material, item)
        row = _declared_row(material, item)
        if stated.value is not None:
            return _ModulusSource(
                stated.source,
                {"youngs_modulus_reference": str(row["reference"])}
                if row and row.get("reference")
                else {},
                f"탄성계수: 처리에서 재료에 적은 값(`{DECLARED_MODULUS}`)을 넣었습니다 — "
                f"잰 값이 아닙니다. {stated.detail}",
            )
        # 처리한 뒤 재료에서 그 값을 지웠다 — 어느 문서인지 더는 모르니 「직접 넣은 값」 이다.
        return _ModulusSource(
            "manual", {}, "탄성계수: 처리에서 재료에 적은 값을 넣었습니다 — 잰 값이 아닙니다."
        )
    if set(origins) == {"manual"}:
        return _ModulusSource(
            "manual", {}, "탄성계수: 처리에서 사람이 직접 넣은 값입니다 — 잰 값이 아닙니다."
        )
    counted = " · ".join(
        f"{label} {origins[key]}건"
        for key, label in (
            ("measured", "잰 값"),
            ("declared", "재료에 적은 값"),
            ("manual", "직접 넣은 값"),
        )
        if origins[key]
    )
    return _ModulusSource(
        "mixed",
        {},
        f"탄성계수: 결과 {sum(origins.values())}건 가운데 {counted}의 평균입니다 — 잰 값만의 "
        "평균이 아닙니다.",
    )


@router.post("/cards/rate-dependent", response_model=PropertyCardOut, status_code=201)
def create_rate_card(
    payload: RateCardSaveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """속도 의존 소성 카드 — **속도별 묶음에서.**

    `table` 에는 기준 속도(가장 느린 묶음)의 곡선을, `rate_table` 에는 속도 전부를
    싣는다. 그래서 속도를 안 받는 솔버(보통 Abaqus·OpenRadioss)는 기준 곡선으로
    덱을 내고, 받는 솔버(Abaqus 속도 의존)는 표 전부를 낸다 — 카드 하나가 두 길을
    다 연다.

    탄성계수는 구성원의 채택 결과가 낸 `youngs_modulus` 의 평균이고, 그것이 없으면
    재료에 적어 둔 값이다. **어느 쪽인지 출처를 남긴다.**
    """
    cards.load_builtin()
    row = db.get(GroupResult, payload.group_result_id)
    if row is None:
        raise NotFound("MNX-FITTING-0011", "묶음을 찾을 수 없습니다.")
    if row.plugin_id != "tensile.rate_family":
        raise AppError(
            "MNX-FITTING-0016",
            f"이 묶음은 '{row.plugin_id}' 입니다. 속도 의존 카드는 「속도별 소성 곡선」 "
            f"묶음에서만 만듭니다.",
            status=422,
        )
    bins = list(row.detail.get("rates") or [])
    if not bins:
        raise AppError("MNX-FITTING-0016", "이 묶음에 속도별 곡선이 없습니다.", status=422)

    lineage = _lineage_of_group(db, user, row)
    material = lineage.material
    used, basis_warnings = _member_results(db, row, lineage.runs)
    modulus, modulus_count = _mean_scalar_of_results(used, "youngs_modulus")
    from_results = _modulus_source(
        [result for _, result in used], material, measured="statistics"
    )
    modulus_source, modulus_extra = from_results.source, from_results.extra
    if modulus is None:
        stated = _declared(material, _item_of("elastic", "youngs_modulus"))
        modulus, modulus_source = stated.value, stated.source
    poisson = _inherit_poisson(material, payload.poisson_ratio)
    density = _inherit_density(material, lineage.samples, payload.density)

    def rows_of(one: dict[str, Any]) -> list[dict[str, float]]:
        curve = one.get("curve") or {}
        xs = curve.get(PLASTIC_STRAIN) or []
        ys = curve.get(TRUE_STRESS) or []
        return [
            {
                "strain_rate": float(one["rate"]),
                "plastic_strain": float(x),
                "true_stress": float(y),
            }
            for x, y in zip(xs, ys, strict=True)
        ]

    reference_rows = rows_of(bins[0])
    all_rows = [entry for one in bins for entry in rows_of(one)]
    model = str(row.detail.get("model") or "none")
    fit = dict(row.detail.get("fit") or {})
    notes = [
        f"속도별 묶음 {len(bins)}개 · 시편 {len(lineage.runs)}건에서 만들었습니다. "
        f"`table` 은 기준 속도 {float(bins[0]['rate']):.3g} 1/s 의 곡선입니다.",
        (
            f"탄성계수: 묶음이 쓴 결과 {modulus_count}건의 평균입니다."
            if modulus_source == "statistics"
            else from_results.note or f"탄성계수: 재료에 적어 둔 값입니다({modulus_source})."
        ),
        f"푸아송비: {poisson.detail}" if poisson.detail else "",
        f"밀도: {density.detail}" if density.detail else "",
        *row.warnings,
    ]

    item = PropertyCard(
        material_id=material.id,
        test_type_id=lineage.test_type_id,
        orientation=lineage.orientation,
        label=payload.label,
        status="draft",
        source={
            "sample_count": len(lineage.runs),
            "test_run_ids": [str(run.id) for run in lineage.runs],
            "record_names": [run.record_name for run in lineage.runs],
            "group_result_id": str(row.id),
            "plugin_id": row.plugin_id,
            "notes": [line for line in [*notes, _unadopted_note(row)] if line],
            "unadopted": _unadopted(row),
            # 묶은 뒤 채택이 바뀐 구성원 · 낡은 결과(옛 치수 · 옛 원본) — 2026-11-15.
            "warnings": [*basis_warnings, *_stale_warnings(db, used)],
            "runtime": runtime.manifest(),
        },
        blocks={
            "elastic": {
                "values": {
                    **(
                        {
                            "youngs_modulus": modulus,
                            "youngs_modulus_source": modulus_source,
                            **modulus_extra,
                        }
                        if modulus is not None
                        else {}
                    ),
                    **(
                        {
                            "poisson_ratio": poisson.value,
                            "poisson_ratio_source": poisson.source,
                            **poisson.reference_of("poisson_ratio"),
                        }
                        if poisson.value is not None
                        else {}
                    ),
                    **(
                        {
                            "density": density.value,
                            "density_source": density.source,
                            **density.reference_of("density"),
                        }
                        if density.value is not None
                        else {}
                    ),
                }
            },
            "table": {
                "values": {
                    "source": "rate_family",
                    "measured_max": max(
                        (r["plastic_strain"] for r in reference_rows), default=0.0
                    ),
                },
                "rows": [
                    {"plastic_strain": r["plastic_strain"], "true_stress": r["true_stress"]}
                    for r in reference_rows
                ],
            },
            "rate_table": {
                "values": {
                    "source": "rate_family",
                    "rate_count": len(bins),
                    "reference_rate": float(bins[0]["rate"]),
                    "model": model,
                    **{key: float(value) for key, value in fit.items()},
                },
                "rows": all_rows,
                "notes": list(row.warnings),
            },
        },
        point_count=len(reference_rows),
        note=payload.note,
        created_by_id=user.id,
    )
    return _save_card(db, user, item)


@router.post("/cards/from-group", response_model=PropertyCardOut, status_code=201)
def create_card_from_group(
    payload: GroupCardSaveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """묶음 플러그인이 선언한 대로 카드를 만든다 — **공용 길.**

    속도·점탄성 카드는 저마다 경로가 있다(그 카드만의 규칙이 있어서). 그 밖의 묶음은
    플러그인이 `register(..., card=fn)` 으로 「값·상세·경고 → 블록」 을 선언하고, 이
    경로가 나머지 — 계보(재료·시험 종류·방향), 탄성 블록 물려받기, 출처·메모 — 를
    맡는다. 그래서 확장 폴더의 묶음이 **중심 코드 한 줄 없이** 카드까지 간다.
    """
    cards.load_builtin()
    row = db.get(GroupResult, payload.group_result_id)
    if row is None:
        raise NotFound("MNX-FITTING-0011", "묶음을 찾을 수 없습니다.")
    try:
        plugin = registry.get(row.plugin_id)
    except KeyError as exc:
        raise AppError(
            "MNX-FITTING-0016",
            f"이 묶음의 방법('{row.plugin_id}')이 지금 등록돼 있지 않습니다.",
            status=422,
        ) from exc
    builder = plugin.meta.get("card")
    if not callable(builder):
        raise AppError(
            "MNX-FITTING-0016",
            f"「{plugin.label}」 묶음은 카드를 만드는 법을 선언하지 않았습니다.",
            status=422,
        )
    try:
        blocks = builder(dict(row.values), dict(row.detail), list(row.warnings))
    except ValueError as exc:
        raise AppError("MNX-FITTING-0016", str(exc), status=422) from exc
    if not isinstance(blocks, dict) or not blocks:
        raise AppError("MNX-FITTING-0016", "묶음이 카드 블록을 내지 않았습니다.", status=422)
    known = {spec.key for spec in cards.list_blocks()}
    unknown = sorted(set(blocks) - known)
    if unknown:
        raise AppError(
            "MNX-FITTING-0016",
            f"등록되지 않은 블록입니다: {', '.join(unknown)} — "
            "확장이 `cards.register_block` 으로 먼저 등록해야 합니다.",
            status=422,
        )

    # **방향을 가로지르는 블록이 하나라도 있으면** 방향 검사를 면제한다. 위에서
    # 이미 「등록된 블록인가」 를 확인했으므로 여기서는 그 선언만 읽는다.
    crosses = any(bool(cards.block(key).meta.get("cross_orientation")) for key in blocks)
    card_type = plugin.meta.get("card_test_type")
    lineage = _lineage_of_group(
        db,
        user,
        row,
        mixed_orientation=crosses,
        card_test_type=str(card_type) if card_type else None,
    )
    material = lineage.material
    used, basis_warnings = _member_results(db, row, lineage.runs)
    modulus, modulus_count = _mean_scalar_of_results(used, "youngs_modulus")
    from_results = _modulus_source(
        [result for _, result in used], material, measured="statistics"
    )
    modulus_source, modulus_extra = from_results.source, from_results.extra
    if modulus is None:
        stated = _declared(material, _item_of("elastic", "youngs_modulus"))
        modulus, modulus_source = stated.value, stated.source
    poisson = _inherit_poisson(material, payload.poisson_ratio)
    density = _inherit_density(material, lineage.samples, payload.density)
    # **방향을 가로지르는 카드는 탄성을 물려받지 않는다**(2026-11-15). 이방성(r값) 카드의 E 는
    # 세 방향 시험의 평균이라 어느 방향의 물성도 아니고, Hill 덱은 탄성을 짝 카드(기준 방향 MD)
    # 에서 받는다 — 전에는 이 블록이 있어 블록 단위 병합(`_paired`)에서 짝의 탄성이 안 쓰였고,
    # 덱 각주는 「탄성은 짝 카드에서」 라고 적었다. 묶음이 스스로 탄성을 내면 그것은 싣는다.
    borrow_elastic = crosses and "elastic" not in blocks

    notes = [
        f"「{plugin.label}」 묶음 · 시편 {len(lineage.runs)}건에서 만들었습니다.",
        *(
            [
                "탄성: 방향을 가로지르는 카드라 탄성 블록을 싣지 않았습니다 — 덱을 낼 때 짝 "
                "카드(기준 방향)의 탄성 · 경화 곡선이 쓰입니다."
                + (
                    " 넣은 푸아송비 · 밀도도 싣지 않았습니다(짝 카드의 값이 쓰입니다)."
                    if payload.poisson_ratio is not None or payload.density is not None
                    else ""
                )
            ]
            if borrow_elastic
            else [
                (
                    f"탄성계수: 묶음이 쓴 결과 {modulus_count}건의 평균입니다."
                    if modulus_source == "statistics"
                    else from_results.note
                    or f"탄성계수: 재료에 적어 둔 값입니다({modulus_source})."
                ),
                f"푸아송비: {poisson.detail}" if poisson.detail else "",
                f"밀도: {density.detail}" if density.detail else "",
            ]
        ),
        *row.warnings,
    ]
    elastic_values: dict[str, Any] = {}
    if modulus is not None:
        elastic_values.update(
            {
                "youngs_modulus": modulus,
                "youngs_modulus_source": modulus_source,
                **modulus_extra,
            }
        )
    if poisson.value is not None:
        elastic_values.update(
            {
                "poisson_ratio": poisson.value,
                "poisson_ratio_source": poisson.source,
                **poisson.reference_of("poisson_ratio"),
            }
        )
    if density.value is not None:
        elastic_values.update(
            {
                "density": density.value,
                "density_source": density.source,
                **density.reference_of("density"),
            }
        )

    # **묶음이 탄성을 내면 그 칸이 이기고, 안 낸 칸은 물려받는다**(2026-10-12). 응력완화 묶음이
    # Prony 의 순간 탄성률을 E 로 낸다 — 점탄성 덱은 E 를 순간 값으로 읽고 gᵢ 를 그것에 곱해서,
    # 다른 E(재료에 적어 둔 값)가 서면 장기 탄성률이 조용히 다른 배수가 된다. 전에는 블록째
    # 갈아 끼워 푸아송비 · 밀도까지 사라졌다.
    given_elastic = dict((blocks.get("elastic") or {}).get("values") or {})
    if given_elastic:
        elastic_values.update(given_elastic)
        # **묶음이 낸 칸의 출처는 그 묶음이다**(2026-11-14, VOC 49 · 51 · 52). 전에는 값만
        # 덮고 출처 · 근거는 앞에서 물려받은 재료 선언값의 것을 그대로 남겨, 굽힘 등가 E 가
        # 「제품 데이터시트 등급 1」 로 찍혔다(응력완화 E0 · 폼 E 도 같은 길). 묶음이 스스로
        # 출처를 내면 그것을 쓴다.
        marks = ("_source", "_reference")
        for key in [one for one in given_elastic if not one.endswith(marks)]:
            if f"{key}_source" not in given_elastic:
                elastic_values[f"{key}_source"] = f"group:{row.plugin_id}"
            if f"{key}_reference" not in given_elastic:
                elastic_values.pop(f"{key}_reference", None)
        if "youngs_modulus" in given_elastic:
            notes = [
                f"탄성계수: 묶음이 낸 값입니다({plugin.label})."
                if line.startswith("탄성계수:")
                else line
                for line in notes
            ]
        blocks = {**blocks, "elastic": {**blocks["elastic"], "values": elastic_values}}
    table_rows = list((blocks.get("table") or {}).get("rows") or [])
    item = PropertyCard(
        material_id=material.id,
        test_type_id=lineage.test_type_id,
        orientation=lineage.orientation,
        label=payload.label,
        status="draft",
        source={
            "sample_count": len(lineage.runs),
            "test_run_ids": [str(run.id) for run in lineage.runs],
            "record_names": [run.record_name for run in lineage.runs],
            "group_result_id": str(row.id),
            "plugin_id": row.plugin_id,
            "notes": [line for line in [*notes, _unadopted_note(row)] if line],
            "unadopted": _unadopted(row),
            # 묶은 뒤 채택이 바뀐 구성원 · 낡은 결과(옛 치수 · 옛 원본) — 2026-11-15.
            "warnings": [*basis_warnings, *_stale_warnings(db, used)],
            "runtime": runtime.manifest(),
        },
        # 확장이 낸 블록이 먼저, 탄성은 확장이 안 냈을 때만 물려받은 것으로 채운다 — 방향을
        # 가로지르는 카드는 물려받지 않는다(짝 카드의 탄성이 쓰인다).
        blocks=blocks if borrow_elastic else {"elastic": {"values": elastic_values}, **blocks},
        point_count=len(table_rows),
        note=payload.note,
        created_by_id=user.id,
    )
    return _save_card(db, user, item)


@router.post("/cards/lve", response_model=PropertyCardOut, status_code=201)
def create_lve_card(
    payload: LveCardSaveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """DMA 변형률 스윕의 선형 구간 탄성률 카드 — **통계 묶음에서.**

    「선형점탄성 탄성률」 단계가 낸 E′ 와 한계 변형률을 시편들에서 평균한다. 전에는
    이 값이 처리 결과에서 끝났다 — 카드로 나갈 자리가 없어서 소변형·진동 해석에 쓸
    탄성계수를 사람이 손으로 옮겨 적었다.

    **주파수·온도를 함께 싣는다.** 스윕은 한 주파수·한 온도에서 도니까 그 값은 거기서만
    유효하다. 채택 결과의 열에서 평균을 읽는다.
    """
    cards.load_builtin()
    _, groups = statistics_services.groups_for_material(db, user, payload.material_id)
    group = statistics_services.pick_group(
        groups,
        payload.test_type_key,
        payload.orientation,
        statistics_services.requested_temperature(payload),
    )
    if group is None or not group.members:
        raise NotFound(
            "MNX-FITTING-0017",
            f"{payload.test_type_key} · {payload.orientation} 에 채택된 결과가 없습니다.",
        )

    moduli, labels, _, _ = statistics_services.scalar_values(group, dma.LVE_MODULUS)
    limits, _, _, _ = statistics_services.scalar_values(group, dma.LVE_LIMIT)
    kept = [
        (label, e, g)
        for label, e, g in zip(labels, moduli, limits, strict=True)
        if e is not None and g is not None
    ]
    if not kept:
        raise AppError(
            "MNX-FITTING-0017",
            "선형 구간 탄성률을 낸 결과가 없습니다. 변형률 스윕을 「선형점탄성 탄성률」 "
            "단계로 처리하고 채택하세요.",
            status=422,
        )
    skipped = [
        label
        for label, e, g in zip(labels, moduli, limits, strict=True)
        if e is None or g is None
    ]
    # **값을 낸 시편만 근거다**(2026-11-17) — 전에는 카드의 시험 목록에 선형 구간을 못 내 뺀
    # 시편까지
    # 들어가, 덱에서 거꾸로 찾아간 사람이 쓰지 않은 시험을 근거로 읽었다(시편 수는 뺀 뒤의
    # 수였다).
    used = [
        member
        for member, e, g in zip(group.members, moduli, limits, strict=True)
        if e is not None and g is not None
    ]
    material = group.material
    poisson = _inherit_poisson(material, payload.poisson_ratio)
    basis = _modulus_basis(db, [member.run for member in group.members], poisson)
    modulus_values = [e * basis.factor for _, e, _ in kept]
    limit_values = [g for _, _, g in kept]
    modulus = float(np.mean(modulus_values))
    limit = float(np.mean(limit_values))
    cv: float | None = None
    if len(modulus_values) >= 2:
        cv = statistics.scalar_stats(modulus_values).coefficient_of_variation

    # 스윕이 돈 주파수·온도 — 채택 결과의 열 평균. 없으면 안 적는다.
    frequencies: list[float] = []
    temperatures: list[float] = []
    for member in group.members:
        raw = curves.read_columns(filestore.read_bytes(member.result.storage_path))
        if "frequency" in raw:
            frequencies.extend(float(v) for v in raw["frequency"] if v is not None)
        elif "angular_frequency" in raw:
            frequencies.extend(
                float(v) / (2 * math.pi) for v in raw["angular_frequency"] if v is not None
            )
        if "temperature" in raw:
            temperatures.extend(float(v) for v in raw["temperature"] if v is not None)

    samples = list({one.specimen.sample_id: one for one in group.members}.values())
    sample_rows = [
        one
        for one in (db.get(Sample, m.specimen.sample_id) for m in samples)
        if one is not None
    ]
    density = _inherit_density(material, sample_rows, payload.density)
    notes = [
        (
            f"시편 {len(kept)}건의 선형 구간 E′ 평균입니다."
            if len(kept) > 1
            else f"시편 {kept[0][0]} 한 건의 값입니다 — 평균이 아니라 그 시편의 값입니다."
        ),
        basis.note,
        f"{', '.join(skipped)} 은 선형 구간을 못 내 뺐습니다." if skipped else "",
        f"푸아송비: {poisson.detail}" if poisson.detail else "",
        f"밀도: {density.detail}" if density.detail else "",
    ]

    # **재료 기본 정보를 함께 싣는다**(선택). 열물성은 시험이 안 주는 값이라 재료에 적힌
    # 것뿐이고, 이 카드 한 장으로 열응력 해석까지 돌게 하려면 여기서 데려와야 한다.
    # 탄성 블록은 건드리지 않는다 — E′ 는 잰 값이고, 적은 탄성계수가 그것을 덮으면 안 된다.
    thermal_values: dict[str, Any] = {}
    thermal_rows: list[dict[str, Any]] = []
    if payload.include_declared:
        thermal_values = _thermal_block(material)
        thermal_rows = _declared_table(material, _table_items("thermal"))
        notes.append(
            "재료 기본 정보(열물성)를 함께 실었습니다."
            if thermal_values
            else "재료 기본 정보를 함께 싣도록 했지만, 재료에 적어 둔 열물성이 없습니다."
        )

    item = PropertyCard(
        material_id=material.id,
        test_type_id=group.test_type.id,
        orientation=group.orientation,
        label=payload.label,
        status="draft",
        source={
            "sample_count": len(kept),
            "test_run_ids": [str(m.run.id) for m in used],
            "record_names": [m.run.record_name for m in used],
            "temperature_k": group.temperature_k,
            "notes": [line for line in notes if line],
            # 낡은 채택 결과(옛 치수 · 옛 원본)로 낸 값이면 그렇다고(2026-11-15).
            "warnings": _stale_warnings(db, [(m.run, m.result) for m in used]),
            "runtime": runtime.manifest(),
            "include_declared": payload.include_declared,
        },
        blocks={
            **_temperature_aware("thermal", thermal_values, thermal_rows),
            "elastic": {
                "values": {
                    "youngs_modulus": modulus,
                    "youngs_modulus_source": "lve",
                    **(
                        {
                            "poisson_ratio": poisson.value,
                            "poisson_ratio_source": poisson.source,
                            **poisson.reference_of("poisson_ratio"),
                        }
                        if poisson.value is not None
                        else {}
                    ),
                    **(
                        {
                            "density": density.value,
                            "density_source": density.source,
                            **density.reference_of("density"),
                        }
                        if density.value is not None
                        else {}
                    ),
                }
            },
            "lve": {
                "values": {
                    "youngs_modulus": modulus,
                    "lve_strain_limit": limit,
                    "sample_count": len(kept),
                    **({"coefficient_of_variation": cv} if cv is not None else {}),
                    **({"frequency_hz": float(np.mean(frequencies))} if frequencies else {}),
                    **(
                        {"temperature_k": float(np.mean(temperatures))} if temperatures else {}
                    ),
                }
            },
        },
        point_count=0,
        note=payload.note,
        created_by_id=user.id,
    )
    return _save_card(db, user, item)


#: 시험 없이 만든 카드를 가리키는 값(ADR 0016). **`null` 을 쿼리로 못 보낸다.**
#:
#: 이 값이 없으면 선언 물성 카드가 어느 시험종류 필터에도 안 걸려 **목록에서
#: 사라진다** — 거르는 축에 없는 것은 없는 것이 되고, 그러면 그 카드들은 필터를
#: 전부 푸는 사람만 볼 수 있다.
NO_TEST = "none"

#: 소속 부서가 없는 재료를 가리키는 값. 같은 이유로 둔다.
#:
#: 전에는 `global` 이었고 라벨이 「(전역)」 이었다 — 그 말을 다른 시스템이 「공식」 으로
#: 읽어서 걷었다(ADR 0035). 낡은 북마크를 위해 `global` 도 같은 뜻으로 받는다.
NO_OWNER = "none"
_LEGACY_NO_OWNER = "global"


def _cards_query(db: Session, user: User, material_id: uuid.UUID | None) -> Select[Any]:
    """볼 수 있는 카드. **재료를 안 주면 볼 수 있는 재료의 것만** 준다 —
    안 그러면 남의 부서 재료의 물성이 목록에 섞인다."""
    # **휴지통에 든 재료의 카드는 안 보인다.** 재료를 지웠는데 그 카드가 목록에
    # 남아 「재료가 있다」 로 읽히던 자리다(2026-09-05 순환 점검). 되살리면 다시 보인다.
    query = (
        select(PropertyCard, Material)
        .join(Material, Material.id == PropertyCard.material_id)
        .where(Material.deleted_at.is_(None))
    )
    if material_id:
        statistics_services.groups_for_material(db, user, material_id)  # 가시성 판정
        return query.where(PropertyCard.material_id == material_id)
    return query.where(
        PropertyCard.material_id.in_(permissions.visible_material_ids(db, user))
    )


@router.get("/cards/facets", response_model=CardFacetsOut)
def card_facets(
    material_id: uuid.UUID | None = Query(default=None),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CardFacetsOut:
    """무엇으로 거를 수 있고 **각각 몇 장인가.**

    ## 왜 서버가 세는가

    화면이 한 페이지에서 세면 「인장시험 12」라고 적히는데 실제로는 40장일 수
    있다. 레시피 필터는 목록을 통째로 받아서 화면에서 세도 됐지만, 카드는
    페이지로 온다 — **필터 옆의 숫자가 거짓말을 하면 필터 자체를 못 믿는다.**

    ## 지금 걸린 필터를 안 본다

    「무엇이 있나」를 답하는 자리다. 필터를 걸 때마다 다른 축의 숫자가 같이
    줄면, **필터를 풀기 전에는 그 축에 무엇이 있는지 알 수 없다.**
    """
    base = _cards_query(db, user, material_id).subquery()

    def tally(column: Any) -> list[tuple[Any, int]]:
        return [
            (row[0], int(row[1]))
            for row in db.execute(
                select(column, func.count()).select_from(base).group_by(column)
            ).all()
        ]

    statuses = [
        CardFacetOut(key=str(key), label=STATUS_NOTES.get(str(key), str(key)), count=count)
        for key, count in tally(base.c.status)
    ]
    labels = {row.id: (row.label, row.key) for row in db.scalars(select(TestType))}
    test_types = []
    for key, count in tally(base.c.test_type_id):
        if key is None:
            test_types.append(CardFacetOut(key=NO_TEST, label="시험 없음", count=count))
            continue
        found = labels.get(key)
        test_types.append(
            CardFacetOut(
                key=found[1] if found else str(key),
                label=found[0] if found else str(key),
                count=count,
            )
        )
    owners = []
    names = {row.id: row.name for row in db.scalars(select(Workspace))}
    for key, count in tally(base.c.owner_workspace_id):
        owners.append(
            CardFacetOut(
                key=NO_OWNER if key is None else str(key),
                label="(부서 없음)" if key is None else names.get(key, "?"),
                count=count,
            )
        )
    return CardFacetsOut(
        statuses=sorted(statuses, key=lambda one: one.key),
        test_types=sorted(test_types, key=lambda one: (one.key == NO_TEST, one.label)),
        # 「부서 없음」 은 맨 뒤다 — 시험 없음과 같은 자리.
        owners=sorted(owners, key=lambda one: (one.key == NO_OWNER, one.label)),
    )


@router.get("/cards", response_model=Page[PropertyCardOut])
def list_cards(
    material_id: uuid.UUID | None = Query(default=None),
    status: str | None = Query(default=None),
    test_type_key: str | None = Query(default=None),
    owner: str | None = Query(default=None),
    q: str | None = Query(default=None),
    asked: bool = Query(
        default=False,
        description="확정 요청이 와 있는 초안만(2026-10-16) — 큐가 아니라 거르기다",
    ),
    limit: int | None = Query(default=None, le=pagination.MAX_LIMIT),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Page[PropertyCardOut]:
    """물성 카드 목록.

    **거르는 일은 서버가 한다.** 앞 50장만 받아 화면에서 거르면 뒤엣것이 없는
    카드가 된다 — 재료 목록 패널이 같은 이유로 그렇게 되어 있다.

    `test_type_key=none` 은 **시험 없이 만든 카드**다(ADR 0016). `owner=none`
    은 소속 부서가 없는 재료의 카드다.
    """
    query = _cards_query(db, user, material_id)
    if status:
        query = query.where(PropertyCard.status == status)
    if test_type_key == NO_TEST:
        query = query.where(PropertyCard.test_type_id.is_(None))
    elif test_type_key:
        found = db.scalar(
            select(TestType).where(
                TestType.key == test_type_key, TestType.deleted_at.is_(None)
            )
        )
        # **없는 종류를 물으면 0건이다.** 필터를 무시하고 전부 주면 화면이
        # 「이 종류에 이만큼 있다」고 말하게 된다.
        query = query.where(
            PropertyCard.test_type_id == (found.id if found else None),
            PropertyCard.test_type_id.is_not(None),
        )
    if owner in (NO_OWNER, _LEGACY_NO_OWNER):
        query = query.where(Material.owner_workspace_id.is_(None))
    elif owner:
        # **손으로 고친 URL 이 500 을 내면 안 된다.** `uuid.UUID` 는 아무 문자열에나
        # ValueError 를 던지는데, 그것이 그대로 올라가면 사람은 "서버가 고장났다" 로
        # 읽는다 — 실제로는 필터 값이 틀린 것이다(낡은 북마크가 그렇게 된다).
        try:
            owner_id = uuid.UUID(owner)
        except ValueError as caught:
            raise AppError(
                "MNX-FITTING-0018",
                f"부서 값이 '{owner}' 입니다 — 부서 id 이거나 '{NO_OWNER}' 여야 합니다.",
                status=422,
            ) from caught
        query = query.where(Material.owner_workspace_id == owner_id)
    if asked:
        # **부탁받은 초안을 모아 본다**(2026-10-16) — 자료 관리자가 알림을 하나씩 열지 않게.
        # 상태가 아니라 거르기다(D8): 카드에 「확정 요청」 이 붙은 초안. 확정하지 않기로 했으면
        # 코멘트로 사유를 남기고 사용 중지하면 여기서 빠진다.
        query = query.where(
            PropertyCard.status == "draft",
            select(PropertyCardRemark.id)
            .where(
                PropertyCardRemark.card_id == PropertyCard.id,
                PropertyCardRemark.kind == PUBLISH_REQUESTED,
            )
            .exists(),
        )
    if q and (text := q.strip()):
        like = f"%{text}%"
        # **번호로도 찾는다**(2026-10-16) — 카드 번호는 그 카드, 재료 번호는 그 재료의 카드.
        # `C-38` · `c38` 도 같은 번호다(`codes`).
        card_code = codes.of_kind(text, "property_card")
        material_code = codes.of_kind(text, "material")
        query = query.where(
            or_(
                Material.record_name.ilike(like),
                PropertyCard.label.ilike(like),
                *([PropertyCard.code == card_code] if card_code else []),
                *([Material.code == material_code] if material_code else []),
            )
        )

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    size = pagination.clamp_limit(limit)
    rows = db.execute(
        query.order_by(PropertyCard.created_at.desc()).limit(size).offset(offset)
    ).all()
    targets = renderers.all_renderers(db)
    book = AccessBook(db, user).prime([card for card, _ in rows])
    remarks = _remarks_of(db, [card.id for card, _ in rows])
    return Page(
        items=[
            _card_out(
                db,
                card,
                material=material,
                targets=targets,
                access=book.of(card),
                remarks=remarks.get(card.id, []),
                live_origin=False,
            )
            for card, material in rows
        ],
        total=total,
        limit=size,
        offset=offset,
    )


@router.get("/cards/{card_id}", response_model=PropertyCardOut)
def get_card(
    card_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    item = _visible_card(db, user, card_id)
    return _card_out(db, item, access=access_of(db, user, item))


def _card_workspace(db: Session, item: PropertyCard) -> uuid.UUID | None:
    """카드가 어느 부서의 것인가. 감사 목록의 가시성 판정에 쓴다."""
    material = db.get(Material, item.material_id)
    return material.owner_workspace_id if material else None


def _visible_card(db: Session, user: User, card_id: uuid.UUID) -> PropertyCard:
    item = db.get(PropertyCard, card_id)
    if item is None:
        raise NotFound("MNX-FITTING-0005", "물성 카드를 찾을 수 없습니다.")
    statistics_services.groups_for_material(db, user, item.material_id)  # 가시성 판정
    return item


@router.get("/unit-systems", response_model=list[UnitSystemOut])
def list_unit_systems(
    user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[UnitSystemOut]:
    """덱을 쓸 수 있는 단위계. **화면이 목록을 손으로 적지 않게 한다.**

    적어 두면 계를 하나 더할 때 화면이 뒤처지고, 그때 사람은 그 계로 못 낸다는
    것을 목록에 없다는 사실로만 안다 — 오류가 아니라 부재라서 원인을 못 찾는다.
    """
    del user
    return [_system_out(item) for item in _all_systems(db)]


def _system_out(item: UnitSystem) -> UnitSystemOut:
    return UnitSystemOut(
        key=item.key,
        label=item.label,
        declaration=item.declaration,
        # **기본은 CAE 계(mm·N·tonne)다**(2026-09-05). 화면이 그 계로 보여 주는데
        # 덱만 SI 로 나가니 「단위가 이상하다」 가 됐다. 그때는 API 인자를 안 준 옛 호출을
        # SI 로 남겼는데, 해석 연동이 인자 없이 받아 SI 를 mm 모델에 넣을 뻔해서
        # (2026-09-24) API 도 같은 기본이 됐다 — ADR 0036, `shared/unit_systems.DEFAULT`.
        is_default=item.key == unit_systems.DEFAULT,
        builtin=item.builtin,
        mass=item.mass,
        length=item.length,
        time=item.time,
        symbols=dict(item.symbols),
    )


def _all_systems(db: Session) -> list[UnitSystem]:
    return unit_systems.available(db)


def _unit_system(db: Session, key: str | None) -> UnitSystem:
    """붙박이 먼저, 그다음 사용자 계. **비우면 mm·N·tonne**(ADR 0036) — 계를 고르는 자리는
    `shared/unit_systems` 하나다. 모르면 422 — 쓸 수 있는 것을 함께 말한다."""
    return unit_systems.resolve(db, key, code="MNX-FITTING-0023")


@router.get("/unit-systems/base-units", response_model=UnitSystemBaseUnitsOut)
def unit_system_base_units(user: User = Depends(current_user)) -> UnitSystemBaseUnitsOut:
    """계를 만들 때 고를 기본 단위. 표가 정본이라 화면이 적어 두지 않는다."""
    del user

    def plain(dimension: str) -> list[str]:
        # 오프셋이 있는 것(섭씨)과 ASCII 가 아닌 별칭은 뺀다 — 기본 단위가 못 된다.
        return [
            symbol
            for symbol in units.units_for(dimension)
            if units.unit_of(symbol).offset == 0 and symbol.isascii()
        ]

    return UnitSystemBaseUnitsOut(
        mass=plain("mass"), length=plain("length"), time=plain("time")
    )


@router.post("/unit-systems/derive", response_model=UnitSystemOut)
def derive_unit_system(
    payload: UnitSystemDeriveIn, user: User = Depends(current_user)
) -> UnitSystemOut:
    """저장하지 않고 **무엇이 어떻게 적힐지** 먼저 보인다 — 응력이 GPa 인지 MPa 인지."""
    del user
    try:
        made = export.systems.derive(
            "preview", "미리보기", mass=payload.mass, length=payload.length, time=payload.time
        )
    except (ValueError, units.UnknownUnit) as exc:
        raise AppError("MNX-FITTING-0024", str(exc), status=422) from exc
    return _system_out(made)


@router.post("/unit-systems", response_model=UnitSystemOut, status_code=201)
def create_unit_system(
    payload: UnitSystemCreate,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> UnitSystemOut:
    """단위계를 만든다 — 시스템 관리자. **덱의 계는 전사가 같은 것을 봐야 한다.**"""
    if any(one.key == payload.key for one in _all_systems(db)):
        raise Conflict(
            "MNX-FITTING-0025", f"같은 key 의 단위계가 이미 있습니다: {payload.key}"
        )
    try:
        made = export.systems.derive(
            payload.key,
            payload.label,
            mass=payload.mass,
            length=payload.length,
            time=payload.time,
        )
    except (ValueError, units.UnknownUnit) as exc:
        raise AppError("MNX-FITTING-0024", str(exc), status=422) from exc
    db.add(
        UnitSystemDef(
            key=payload.key,
            label=payload.label,
            mass=payload.mass,
            length=payload.length,
            time=payload.time,
            created_by_id=user.id,
        )
    )
    db.commit()
    return _system_out(made)


@router.delete("/unit-systems/{key}", status_code=204)
def delete_unit_system(
    key: str, user: User = Depends(require_system_admin), db: Session = Depends(get_db)
) -> None:
    """사용자가 만든 계만. 이미 받은 덱은 파일 머리의 선언이 정본이라 지워도 안 흔들린다."""
    del user
    if any(one.key == key for one in export.SYSTEMS):
        raise AppError("MNX-FITTING-0026", "붙박이 단위계는 지울 수 없습니다.", status=422)
    row = db.scalar(select(UnitSystemDef).where(UnitSystemDef.key == key))
    if row is None:
        raise NotFound("MNX-FITTING-0027", "그 단위계를 찾을 수 없습니다.")
    db.delete(row)
    db.commit()


def _builtin(key: str) -> export.Renderer:
    for item in export.list_renderers():
        if item.key == key:
            return item
    raise NotFound(
        "MNX-FITTING-0041",
        f"기본 제공 형식이 아닙니다: {key}. 해석용 물성 정의는 그 화면에서 멈추거나 지웁니다.",
    )


def _hold_out(db: Session, row: ExportFormatHold) -> FormatHoldOut:
    person = db.get(User, row.held_by_id) if row.held_by_id else None
    return FormatHoldOut(
        reason=row.reason,
        held_by_name=person.display_name if person else None,
        held_at=row.held_at,
    )


def _builtin_out(
    db: Session, item: export.Renderer, row: ExportFormatHold | None
) -> BuiltinFormatOut:
    return BuiltinFormatOut(
        key=item.key,
        label=item.label,
        extension=item.extension,
        describe=item.describe,
        hold=_hold_out(db, row) if row is not None else None,
    )


@router.get("/builtin-formats", response_model=list[BuiltinFormatOut])
def list_builtin_formats(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[BuiltinFormatOut]:
    """기본 제공 형식 전부 — **멈춘 것도** 사연과 함께(ADR 0037).

    내보내기 형식 목록(`/formats`)은 멈춘 것을 뺀다. 다시 쓰게 하려면 멈춘 것이 보이는
    자리가 있어야 하고, 쓰는 사람도 「어제 있던 형식이 왜 없나」 를 여기서 본다.
    """
    del user
    stopped = deckmap.holds(db)
    return [_builtin_out(db, item, stopped.get(item.key)) for item in export.list_renderers()]


@router.put("/builtin-formats/{key}/hold", response_model=BuiltinFormatOut)
def hold_builtin_format(
    key: str,
    payload: FormatHoldIn,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> BuiltinFormatOut:
    """기본 형식을 **내린다** — 시스템 관리자. 고쳐 배포할 때까지 메뉴·카드·내려받기에서
    빠진다.

    코드로 만든 형식은 화면에서 못 고친다. 틀린 것이 발견되면 배포까지 공백이 생기고, 그
    사이 사람들은 틀린 덱을 계속 받는다 — 그 공백을 막는 자리다. 이미 내려져 있으면 사유를
    고친다. 걸고 푼 일은 감사 기록에 남는다: 언제부터 언제까지 내려져 있었는지가 「그때 받은
    덱을 다시 받아야 하나」 를 가른다.
    """
    item = _builtin(key)
    reason = payload.reason.strip()
    row = db.get(ExportFormatHold, key)
    if row is None:
        row = ExportFormatHold(key=key, reason=reason, held_by_id=user.id)
        db.add(row)
    else:
        row.reason = reason
        row.held_by_id = user.id
        row.held_at = datetime.now(UTC)
    audit.record(
        db,
        action=audit.FORMAT_HELD,
        actor=user,
        target_table="export_format_holds",
        target_id=None,
        target_label=f"{item.label} ({key})",
        reason=reason,
    )
    db.commit()
    db.refresh(row)
    return _builtin_out(db, item, row)


@router.delete("/builtin-formats/{key}/hold", status_code=204)
def release_builtin_format(
    key: str,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> Response:
    """다시 쓴다 — 시스템 관리자. 고친 판이 배포된 뒤에 푼다."""
    item = _builtin(key)
    row = db.get(ExportFormatHold, key)
    if row is None:
        raise NotFound("MNX-FITTING-0042", f"사용 중단된 형식이 아닙니다: {key}")
    audit.record(
        db,
        action=audit.FORMAT_RELEASED,
        actor=user,
        target_table="export_format_holds",
        target_id=None,
        target_label=f"{item.label} ({key})",
        changes={"reason": {"before": row.reason, "after": None}},
    )
    db.delete(row)
    db.commit()
    return Response(status_code=204)


@router.get("/formats", response_model=list[ExportFormatOut])
def list_formats(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[ExportFormatOut]:
    """내보낼 수 있는 솔버. **화면이 이 응답만으로 목록을 그린다.**

    코드 렌더러와 **부서의 해석용 물성 정의**가 함께 온다(ADR 0023). 정의를 고치면 다음
    요청부터 먹는다 — 기동 때 얹지 않는 이유는 `renderers.py` 에 적었다.
    """
    # **블록 이름은 레지스트리가 안다** — 안 실려 있으면 `requires` 가 「밀도」 대신
    # `elastic.density` 로 나간다. 이 요청이 첫 요청일 수 있다(실측: 이 라우트만 도는
    # 시험이 순서에 따라 갈렸다, 2026-09-18).
    cards.load_builtin()
    return [
        ExportFormatOut(
            key=item.key,
            label=item.label,
            extension=item.extension,
            describe=item.describe,
            requires=list(export.requires_labels(item)),
            fixed_units=item.fixed_units.key if item.fixed_units else None,
            verify_kit=verify.kit_for(item.key) is not None,
        )
        for item in renderers.all_renderers(db)
    ]


def _visible_profiles(db: Session) -> Any:
    """살아 있는 정의 전부 — **전원이 전부 본다**(ADR 0035). **지운 것은 여기서 빠진다.**

    이 한 곳을 안 거르면 지운 정의가 내보내기 형식 목록에 그대로 뜬다 — 인풋
    프로파일이 같은 규칙, 같은 코드다.
    """
    return select(ExportProfile).where(ExportProfile.deleted_at.is_(None))


def _checked(definition: dict[str, Any], key: str, label: str) -> None:
    """저장하기 전에 **실제로 만들어 본다.**

    안 해 보면 「저장은 됐는데 내려받을 때 터지는」 정의가 생기고, 그때는 화면에서
    고칠 사람이 그 자리에 없다 — 해석을 돌리려던 사람이 500 을 본다.
    """
    if key in {item.key for item in export.list_renderers()}:
        # **코드 렌더러를 덮지 못한다.** 덮게 두면 코드 쪽 검증(키워드 확인·물리적
        # 타당성)을 정의 하나가 조용히 우회한다.
        raise Conflict(
            "MNX-FITTING-0026",
            f"'{key}' 는 코드로 만든 솔버 형식입니다. 다른 key 를 쓰세요 — "
            f"같은 이름으로 덮으면 그 형식의 검사가 통째로 빠집니다.",
        )
    try:
        # 행의 칸이 정본이다 — `renderers.py` 와 같은 규칙으로 넘긴다.
        template.renderer_from_definition({**definition, "key": key, "label": label})
    except export.ExportError as exc:
        raise AppError("MNX-FITTING-0025", str(exc), status=422) from exc


def _profile_out(
    db: Session,
    item: ExportProfile,
    access: EditAccessOut | None = None,
    held: set[str] | None = None,
) -> ExportProfileOut:
    """`held` 는 사용 중단된 기본 형식 key — 목록은 한 번 읽어 넘긴다(줄마다 묻지 않게)."""
    owner = db.get(Workspace, item.owner_workspace_id) if item.owner_workspace_id else None
    twin = deckmap.twin_of(item.key)
    if twin is not None and held is None:
        held = set(deckmap.holds(db))
    return ExportProfileOut(
        id=item.id,
        key=item.key,
        label=item.label,
        description=item.description,
        owner_workspace_slug=owner.slug if owner else None,
        owner_workspace_name=owner.name if owner else None,
        access=access,
        definition=item.definition,
        is_active=item.is_active,
        twin_of=twin,
        twin_held=twin is not None and twin in (held or set()),
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


@router.get("/export-profiles", response_model=list[ExportProfileOut])
def list_export_profiles(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[ExportProfileOut]:
    """모든 부서의 것 — **전원이 전부 본다**(ADR 0035). 줄마다 고칠 수 있는지를 싣는다."""
    query = _visible_profiles(db).order_by(ExportProfile.key)
    items = list(db.scalars(query))
    book = AccessBook(db, user).prime(items)
    held = set(deckmap.holds(db))
    return [_profile_out(db, item, book.of(item), held) for item in items]


def _audit_export_profile(db: Session, user: User, item: ExportProfile, *, made: bool) -> None:
    """해석용 물성 정의를 **사람이 아닌 것이** 저장했으면 남긴다(장비 파일 정의와 같은 자리).

    정의는 전 부서가 쓰는 해석 파일의 모양이다. 틀리면 값이 안 나가는 게 아니라 **다른 칸에
    나가고**, 솔버는 그것을 오류로 알려 주지 않는다 — 누가 저장했는지가 남아야 한다.
    """
    audit.record_by_client(
        db,
        action=audit.EXPORT_PROFILE_SAVED_BY_CLIENT,
        actor=user,
        target_table="export_profiles",
        target_id=item.id,
        target_label=f"{item.label} ({item.key})",
        workspace_id=item.owner_workspace_id,
        changes={"created": made, "is_active": item.is_active},
    )


@router.post("/export-profiles", response_model=ExportProfileOut, status_code=201)
def create_export_profile(
    payload: ExportProfileCreateRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ExportProfileOut:
    """누구나 만든다 — 등록자가 고치고, 필요하면 부서에 편집을 준다(ADR 0035).

    **부서마다 쓰는 솔버가 다르다.** 그리고 같은 솔버라도 사업부마다 덱 관례가
    다르다 — 어느 키워드를 쓰는지, 표를 몇 줄로 자르는지. 그 지식은 해석을
    돌리는 사람에게 있지 시스템 관리자에게 없다.

    등록 부서는 **안 보내면 내 소속**이다. 화면은 이 칸을 안 보낸다 — 전에는 그것을
    「전역」 으로 읽어서, 부서 관리자가 만들기를 누르면 403 이 났다.
    """
    owner_id = permissions.registering_workspace(
        db,
        user,
        payload.owner_workspace_slug,
        given="owner_workspace_slug" in payload.model_fields_set,
        what="해석용 물성 정의",
        code="MNX-FITTING-0027",
    )
    # **지운 것은 안 센다.** 안 거르면 지운 정의의 key 로 다시 만들 수 없으면서
    # 화면 어디에도 그것이 없다 — 되살리는 길은 휴지통이다.
    key = definition_keys.resolve(
        db,
        ExportProfile,
        payload.key,
        prefix="deck",
        what="해석용 물성 정의",
        code="MNX-FITTING-0024",
    )
    _checked(payload.definition, key, payload.label)
    item = ExportProfile(
        key=key,
        label=payload.label,
        description=payload.description,
        owner_workspace_id=owner_id,
        definition=payload.definition,
        is_active=payload.is_active,
        created_by_id=user.id,
    )
    db.add(item)
    db.flush()
    _audit_export_profile(db, user, item, made=True)
    db.commit()
    db.refresh(item)
    return _profile_out(db, item, access_of(db, user, item))


@router.put("/export-profiles/{key}", response_model=ExportProfileOut)
def update_export_profile(
    key: str,
    payload: ExportProfileSaveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ExportProfileOut:
    """해석용 물성 정의를 고친다. **이미 내보낸 덱은 안 바뀐다** — 파일로 나갔다.

    그래서 잠그지 않는다. 정의가 틀렸다는 것을 나중에 아는 것이 정상이고, 그때
    고쳐서 다시 내보내면 된다.
    """
    item = db.scalar(_visible_profiles(db).where(ExportProfile.key == key))
    if item is None:
        raise NotFound("MNX-FITTING-0025", f"해석용 물성 정의를 찾을 수 없습니다: {key}")
    permissions.require_edit(db, user, item, code="MNX-FITTING-0027")
    _checked(payload.definition, key, payload.label)
    item.label = payload.label
    item.description = payload.description
    item.definition = payload.definition
    # **안 보냈으면 그대로.** 켜고 끄기는 `/active` 의 일이다 — 고치러 온 저장이 꺼 둔 정의판을
    # 켜면 내보내기 메뉴에 같은 형식이 두 줄 선다.
    if payload.is_active is not None:
        item.is_active = payload.is_active
    _audit_export_profile(db, user, item, made=False)
    db.commit()
    db.refresh(item)
    return _profile_out(db, item, access_of(db, user, item))


@router.post("/export-profiles/{key}/active", response_model=ExportProfileOut)
def set_export_profile_active(
    key: str,
    payload: ExportProfileActiveRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> ExportProfileOut:
    """켜거나 끈다 — **정의는 안 건드린다.** 고칠 수 있는 사람만(ADR 0035; 정의판은 등록자가
    없어 자료 관리자 · 시스템 관리자).

    정의판은 코드판을 사용 중단했을 때 대신 켜는 것이다. 코드판이 살아 있는데 켜도 막지는
    않는다(같은 형식을 고쳐 견줘 보려는 일이 있다) — 대신 응답의 `twin_held` 가 그것을 말하고,
    화면이 켜기 전에 경고한다. 메뉴 전체에 걸리는 일이라 사람이 해도 남긴다.
    """
    item = db.scalar(_visible_profiles(db).where(ExportProfile.key == key))
    if item is None:
        raise NotFound("MNX-FITTING-0025", f"해석용 물성 정의를 찾을 수 없습니다: {key}")
    permissions.require_edit(db, user, item, code="MNX-FITTING-0027")
    if item.is_active != payload.is_active:
        item.is_active = payload.is_active
        if payload.is_active:
            audit.record(
                db,
                action=audit.EXPORT_PROFILE_ACTIVATED,
                actor=user,
                target_table="export_profiles",
                target_id=item.id,
                target_label=f"{item.label} ({item.key})",
                workspace_id=item.owner_workspace_id,
                changes={"is_active": {"before": False, "after": True}},
            )
        else:
            audit.record(
                db,
                action=audit.EXPORT_PROFILE_DEACTIVATED,
                actor=user,
                target_table="export_profiles",
                target_id=item.id,
                target_label=f"{item.label} ({item.key})",
                workspace_id=item.owner_workspace_id,
                changes={"is_active": {"before": True, "after": False}},
            )
    db.commit()
    db.refresh(item)
    return _profile_out(db, item, access_of(db, user, item))


@router.delete("/export-profiles/{key}", status_code=204)
def delete_export_profile(
    key: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """지운다 — **행은 남는다.** 휴지통에서 되살린다.

    매달린 것을 검사하지 않는다: 해석용 물성 정의에 딸린 데이터가 없다. 지우면 그 솔버로
    못 낼 뿐이고, 이미 나간 덱은 파일이라 그대로다.
    """
    item = db.scalar(_visible_profiles(db).where(ExportProfile.key == key))
    if item is None:
        raise NotFound("MNX-FITTING-0025", f"해석용 물성 정의를 찾을 수 없습니다: {key}")
    permissions.require_edit(db, user, item, code="MNX-FITTING-0027")
    item.deleted_at = datetime.now(UTC)
    db.commit()
    return Response(status_code=204)


@router.get("/export-profiles/grammar", response_model=DeckGrammarOut)
def deck_grammar(user: User = Depends(current_user)) -> DeckGrammarOut:
    """해석용 물성 정의의 **문법.** 정본은 `matcore/export/template.py` 의 설명이다 — 그것을
    그대로 낸다(여기 따로 적으면 문법을 넓힐 때 한쪽만 고쳐진다). AI 가 정의를 지을 때
    읽는다."""
    doc = template.__doc__ or ""
    start = doc.find("## 문법")
    return DeckGrammarOut(
        grammar=doc[start:].strip() if start >= 0 else doc.strip(),
        formats=sorted(template.FORMATS),
    )


@router.post("/export-profiles/scan", response_model=DeckScanOut)
def scan_deck(
    payload: DeckScanIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeckScanOut:
    """예제 덱을 읽어 **정의 초안**을 만든다.

    빈 폼에서 시작하면 막연하다 — 무슨 줄을 몇 개 쌓아야 하는지, 칸 폭을 얼마로
    둬야 하는지 화면 어디에도 없다. 그런데 **덱을 붙이려는 사람에게는 대개 그
    솔버의 덱 파일이 이미 있다.**

    장비 파일 정의가 같은 문제를 이미 풀었다(ADR 0006): 구조는 코드가 읽고
    **「이 값이 무엇인가」 만 사람이 정한다.** 여기도 같은 선이다.

    **아무것도 저장하지 않는다.** 카드를 주면 덱의 숫자와 카드 값을 맞춰 이름을
    제안하는데, 그것도 **짐작이라고 적어서** 돌려준다.
    """
    known: dict[str, float] = {}
    if payload.card_id is not None:
        item = _visible_card(db, user, payload.card_id)
        cards.load_builtin()
        for block, values in item.blocks.items():
            for name, value in cards.values_of(values).items():
                if isinstance(value, int | float) and not isinstance(value, bool):
                    known[f"{block}.{name}"] = float(value)
    return DeckScanOut.model_validate(scan.as_payload(scan.scan(payload.text, known)))


@router.post("/export-profiles/preview", response_model=DeckPreviewOut)
def preview_deck(
    payload: DeckPreviewIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeckPreviewOut:
    """정의를 **저장하기 전에** 실제 카드로 그려 본다 (ADR 0023 3단계).

    장비 파일 쪽 미리보기가 이미 같은 일을 한다 — 실제 파일을 받아 무엇으로 읽히는지
    먼저 보여 준다(ADR 0006). 덱 쪽에서 그것이 더 필요하다: **틀린 덱은 솔버가
    오류로 알려 주지 않는다.** 칸이 어긋나면 다른 필드로 읽히고, 해석은 그대로
    돌아서 그럴듯한 결과를 낸다.

    **아무것도 저장하지 않는다.** 그리고 **못 냈어도 200 이다** — 못 낸 이유를
    보여 주는 것이 미리보기의 절반이다. 422 로 던지면 화면은 오류 상자 하나를
    띄우고, 사람은 정의의 어느 줄이 문제인지 모른 채 돌아간다.
    """
    deck = _deck_for_card(db, user, payload.card_id)
    system = _unit_system(db, payload.units)

    try:
        target = template.renderer_from_definition({"key": "preview", **payload.definition})
    except export.ExportError as exc:
        return DeckPreviewOut(error=str(exc))

    # **정의가 틀린 것과 카드가 빈 것은 다르다.** 구별이 안 되면 사람은 멀쩡한
    # 정의를 고치며 시간을 버린다 — 실제로 필요한 것은 다른 카드를 고르는 것이다.
    missing = list(export.missing_for(deck, target))
    try:
        made = export.render(target, deck, system)
    except export.ExportError as exc:
        return DeckPreviewOut(error=str(exc), missing=missing)
    return DeckPreviewOut(
        text=made.text,
        notes=list(made.notes),
        missing=missing,
        spans=[list(one) for one in made.spans],
    )


def _deck_for_card(
    db: Session, user: User, card_id: uuid.UUID, with_card: uuid.UUID | None = None
) -> export.Deck:
    """카드 하나를 덱으로 — 이름·근거 줄까지 붙여서.

    **내려받기와 미리보기가 같은 덱을 봐야 한다.** 다르면 미리보기가 「이렇게
    나온다」 를 보여 주고 실제로 나가는 것은 다르므로, 미리보기의 뜻 자체가
    없어진다(ADR 0023 3단계).
    """
    item = _visible_card(db, user, card_id)
    material = db.get(Material, item.material_id)
    test_type = db.get(TestType, item.test_type_id) if item.test_type_id else None
    cards.load_builtin()
    # **짝과 낼 때 방향을 가로지르는 카드의 탄성은 안 싣는다**(2026-11-15). 이방성(r값) 카드에
    # 묶음이 물려준 탄성은 세 방향 시험의 평균이다 — 블록 단위 병합에서 그것이 이겨 짝 카드
    # (MD)의 탄성이 안 쓰였다. 그 전에 만든 카드(탄성이 실린 것)도 여기서 바로잡힌다.
    blocks = dict(item.blocks or {})
    dropped_elastic = (
        with_card is not None and _crosses_orientation(blocks) and "elastic" in blocks
    )
    if dropped_elastic:
        blocks.pop("elastic")

    # 솔버 덱의 이름은 재료 이름에서 만든다. 카드 이름은 한국어일 때가 많고,
    # 그러면 이름이 통째로 사라진다.
    #
    # **방향이 없으면 안 붙인다.** 선언 물성 카드에는 방향이 없는데(ADR 0016),
    # 그대로 이어 붙이면 덱 이름이 `SECC_MDOI_1.0_None` 이 된다.
    base = "_".join(
        part
        for part in (material.record_name if material else item.label, item.orientation)
        if part
    )
    elastic = cards.values_of(blocks.get("elastic"))
    hardening = cards.values_of(item.blocks.get("hardening"))
    hyper = cards.values_of(item.blocks.get("hyperelastic"))
    table = cards.values_of(item.blocks.get("table"))
    provenance = [
        # **없는 것을 `?` 로 적지 않는다.** `?` 는 "있었는데 못 찾았다" 로
        # 읽힌다 — 선언 물성 카드에는 시험도 방향도 처음부터 없다.
        " · ".join(
            part
            for part in (
                f"재료 {material.record_name if material else '?'}",
                test_type.key if test_type else None,
                item.orientation,
            )
            if part
        ),
        # **덱을 나중에 읽는 사람에게는 이 줄이 근거의 전부다.** 1개짜리를
        # '대표 곡선' 이라고 쓰면 여러 시편의 평균으로 읽힌다 — 솔버 결과를
        # 놓고 "이 물성 어디서 났나" 를 물을 때 그 오해가 제일 비싸다.
        (
            "시험에서 나온 값이 하나도 없습니다 — 재료에 적어 둔 값으로만 만들었습니다."
            if item.source.get("declared_only")
            else "시편 1개의 곡선에서 만들었습니다 — 재료의 대푯값이 아니라 "
            "그 시편의 값입니다."
            if item.source.get("sample_count") == 1
            else f"시편 {item.source.get('sample_count', '?')}개의 대표 곡선에서 만들었습니다."
        ),
        # 번호를 앞에 — 덱을 받은 사람이 「C-000038 카드」 라고 되물을 수 있게(2026-10-16).
        f"카드 {item.code} · {item.id} ({STATUS_NOTES.get(item.status, item.status)})",
        # **재료 번호와 근거 시험 코드**(2026-11-17) — 「이 시험들에서 잰 값」 의 「이
        # 시험들」 이 덱 안에 있어야 덱만 받은 사람이 되짚는다(HWAX 연결: 덱 값의 출처를
        # 거꾸로 못 찾았다).
        lineage.header_line(lineage.card_origin(db, item)),
    ]
    # **네킹을 안 잘랐다는 사실은 덱까지 따라가야 한다.** 소성 표만 봐서는
    # 구별할 방법이 없다 — 점이 나란히 있을 뿐이다.
    provenance.extend(
        line
        for line in item.source.get("notes", [])
        # 합성 소성 표라는 사실도 덱까지 따라가야 한다 — 표만 봐서는 실측과
        # 구별이 안 된다(점이 나란히 있을 뿐이다). 미채택 결과로 만든 카드도 그렇다(VOC 49).
        if str(line).startswith(("네킹을 안 자른", "합성", "미채택 결과로"))
    )
    # **실측이 아닌 곡선의 시험**(2026-11-17, ADR 0096) — 덱만 받은 사람이
    # 「이 시험들에서 잰 값」 을 실측으로 읽는다. **지금의 시험 출처로** 짓는다(2026-11-28) —
    # 카드에 찍어 둔 경고는 만들 때의 것이라, 곡선 점검을 보고 출처를 고친 뒤에도 덱에 안 섰고
    # DMA 온도 카드는 찍어 둔 경고 자체가 없었다.
    provenance.extend(
        f"{curve_origins.LABEL}: {run.record_name} — {curve_origins.warning(run.curve_origin)}"
        for run in _unmeasured_runs(db, item)
    )
    # 값마다 어디서 왔는지 한 줄씩. 없는 값은 애초에 카드에 없다.
    thermal = cards.values_of(item.blocks.get("thermal"))
    for values, key, label in (
        (elastic, "youngs_modulus", "탄성계수"),
        (elastic, "poisson_ratio", "푸아송비"),
        (elastic, "density", "밀도"),
        (thermal, "thermal_expansion", "선팽창계수(CTE)"),
        (thermal, "specific_heat", "비열"),
        (thermal, "thermal_conductivity", "열전도율"),
    ):
        origin = _origin(str(values.get(f"{key}_source", "")))
        if values.get(key) is None or not origin:
            continue
        # **근거 문서까지 낸다.** 「사람이 적은 값」 만으로는 어느 핸드북 몇
        # 판인지 알 수 없고, 값이 의심스러울 때 확인할 길이 없다.
        reference = values.get(f"{key}_reference")
        # 상온이 아닌 한 점의 E 면 **몇 도의 값인지** 덱 머리말에도(2026-11-15) — 각주는 점검 ·
        # 미리보기에만 나가서, 덱만 받은 사람은 그 E 를 상온 값으로 읽었다.
        kelvin = values.get(f"{key}_temperature") if key == "youngs_modulus" else None
        at = (
            f" · {kelvin - 273.15:.0f} °C 의 값(상온 아님)"
            if isinstance(kelvin, int | float) and not isinstance(kelvin, bool)
            else ""
        )
        provenance.append(f"{label}: {origin}{at}{f' — {reference}' if reference else ''}")
    # 전기 · 광학 블록(ADR 0052) — 칸 이름은 블록 선언에서 읽는다. **어느 주파수 · 파장의
    # 값인지**도 함께 — 1 MHz 의 Dk 를 10 GHz 해석에 쓰는지 덱만 보고 알 수 있어야 한다.
    for block_key in ("electrical", "optical"):
        found = cards.values_of(item.blocks.get(block_key))
        for slot in cards.block(block_key).produces:
            origin = _origin(str(found.get(f"{slot.key}_source", "")))
            if found.get(slot.key) is None or not origin:
                continue
            reference = found.get(f"{slot.key}_reference")
            at = _condition_text(found, slot.key)
            provenance.append(
                f"{slot.label}: {origin}{at}{f' — {reference}' if reference else ''}"
            )

    # **점탄성의 잰 시간 범위 · 순간 탄성률 외삽**(2026-11-14, VOC 52) — 응력완화 Prony 의 E₀
    # 는 첫 측정 앞을 외삽한 값이다. 덱의 순간 탄성률로 그대로 들어가므로 덱에 적는다.
    viscous = cards.values_of(item.blocks.get("viscoelastic"))
    earliest, latest = viscous.get("time_min_s"), viscous.get("time_max_s")
    if isinstance(earliest, int | float) and isinstance(latest, int | float):
        provenance.append(
            f"점탄성: 시간 {earliest:.3g} ~ {latest:.3g} s 에서 잰 값 — 그 밖은 외삽"
        )
        ratio = viscous.get("instantaneous_ratio")
        if (
            isinstance(ratio, int | float)
            and ratio > card_viscoelastic.INSTANTANEOUS_RATIO_WARN
        ):
            provenance.append(
                f"순간 탄성률: t = {earliest:.3g} s 까지만 측정 — 그 앞은 외삽"
                f"(E0 / E(t_min) = x{ratio:.2f})"
            )
    if table.get("source") == "외삽":
        # **덱만 받은 사람이 알아야 한다.** 어디까지가 시험이고 어디부터가 식인지
        # 표만 봐서는 구별이 안 된다 — 점이 나란히 있을 뿐이다.
        provenance.append(
            f"소성 표: 소성변형률 {float(table.get('measured_max', 0.0)):.5g} 까지는 측정, "
            f"그 위 {float(table.get('extrapolated_to', 0.0)):.5g} 까지는 "
            f"{table.get('family', '?')} 으로 늘렸습니다 — 외삽 구간은 시험으로 "
            f"검증되지 않았습니다."
        )
    if hyper.get("label"):
        # **단축 하나로 맞췄다는 사실이 덱까지 따라가야 한다.** 평면 전단·등이축
        # 에서는 크게 빗나갈 수 있다 — 덱만 받은 사람은 알 길이 없다.
        provenance.append(
            f"초탄성 식: {hyper['label']} · {hyper.get('mode', '?')} 데이터 · 상대 RMSE "
            f"{float(hyper.get('relative_rmse', 0.0)) * 100:.3g}% · 공칭 변형률 "
            f"{float(hyper.get('strain_min', 0.0)):.5g}~"
            f"{float(hyper.get('strain_max', 0.0)):.5g} "
            f"(그 밖은 검증되지 않았습니다)"
        )
        # 어느 모드 하나로 맞췄는지(인장 · 압축) — 그 밖의 모드는 이 계수가 보장하지 않는다.
        provenance.append(hyperelastic.only_note(hyper.get("mode")))
    if hardening.get("label"):
        # **경화식은 덱에 안 들어간다.** 표로 나간다. 그래도 어떤 식으로 봤는지는
        # 적어 둔다 — 이 표가 어디까지 검증된 것인지가 거기에 있다.
        provenance.append(
            f"경화식 참고: {hardening['label']} · 상대 RMSE "
            f"{float(hardening.get('relative_rmse', 0.0)) * 100:.3g}% · "
            f"적합 구간 소성변형률 {float(hardening.get('strain_min', 0.0)):.5g}~"
            f"{float(hardening.get('strain_max', 0.0)):.5g} (그 밖은 검증되지 않았습니다)"
        )

    # **값마다 등급** — 덱만 받은 사람이 「이 값 믿을 만한가」 를 파일 안에서 본다(2026-09-16).
    # 문헌과 같은 1~4 척도, 카드가 자기 근거에서 산출한다.
    provenance.extend(card_tiers.summary_lines(item))

    # **한글만 있는 이름은 재료 번호로, 원래 이름은 머리말에**(2026-11-14, VOC 47) — 전에는
    # 모두 「MATERIAL」 이 되어 원래 이름이 사라지고 파일 이름이 겹쳤다.
    name = export.sanitize_name(base, fallback=material.code if material else "MATERIAL")
    note = export.renamed_note(base, name)
    if note:
        provenance.insert(0, note)
    if dropped_elastic:
        provenance.append(
            "탄성: 이 카드의 탄성(방향을 가로지른 시험들의 값)은 싣지 않았습니다 — 짝 카드의 "
            "탄성을 씁니다."
        )
    deck = _deck(item, name=name, provenance=tuple(provenance), blocks=blocks)
    return deck if with_card is None else _paired(db, user, item, deck, with_card)


def _crosses_orientation(blocks: dict[str, Any]) -> bool:
    """방향을 가로지르는 블록(`meta["cross_orientation"]`)이 있는 카드인가 — 이방성(r값) 등."""
    known = {spec.key: spec for spec in cards.list_blocks()}
    return any(
        bool(known[key].meta.get("cross_orientation")) for key in blocks if key in known
    )


def _paired(
    db: Session, user: User, item: PropertyCard, deck: export.Deck, with_card: uuid.UUID
) -> export.Deck:
    """**짝 카드**의 블록으로 이 카드에 없는 자리를 채운다(ADR 0037, 2026-09-27).

    이방성(r값) 카드에는 방향이 없고 r 셋만 있다(ADR 0034). Hill 재료는 거기에 **기준
    방향의 경화 곡선과 탄성**이 한 재료 카드에 함께 들어가야 한다(*MAT_036 · LAW43) —
    그것은 MD 카드에 있다. 카드를 합쳐 새 카드를 만들면 같은 곡선이 두 카드에 생기므로,
    내보낼 때만 합친다.

    **이 카드의 블록이 이긴다** — 짝은 빈자리만 채운다. **같은 재료만** — 다른 재료의
    곡선에 이 재료의 r 을 얹으면 덱은 돌고 재료는 어느 쪽도 아니다.
    """
    if with_card == item.id:
        raise AppError(
            "MNX-FITTING-0040",
            "짝 카드로 자기 자신을 골랐습니다 — 다른 카드를 고르세요.",
            status=422,
        )
    other = _visible_card(db, user, with_card)
    if other.material_id != item.material_id:
        raise AppError(
            "MNX-FITTING-0040",
            "짝 카드는 같은 재료의 카드여야 합니다 — 다른 재료의 곡선에 이 재료의 값을 "
            "얹으면 덱은 돌고 재료는 어느 쪽도 아니게 됩니다.",
            status=422,
        )
    companion = _deck_for_card(db, user, with_card)
    borrowed = sorted(set(companion.blocks) - set(deck.blocks))
    label = other.label + (f" ({other.orientation})" if other.orientation else "")
    return replace(
        deck,
        blocks={**companion.blocks, **deck.blocks},
        provenance=(
            *deck.provenance,
            f"짝 카드 {label} — 이 카드에 없는 {', '.join(borrowed) or '(없음)'} 을 "
            f"거기서 가져왔습니다:",
            *(f"  {line}" for line in companion.provenance),
        ),
    )


def _with_choices(deck: export.Deck, fail_from_elongation: bool) -> export.Deck:
    """내보낼 때 고른 것을 덱에 싣는다(`Deck.options`). **내려받기와 미리보기가 같은 함수를
    지난다** — 미리 본 덱과 받은 덱이 갈리면 사람은 미리 본 것을 믿는다."""
    if not fail_from_elongation:
        return deck
    return replace(deck, options={**deck.options, export.FAIL_FROM_ELONGATION: True})


@router.get("/cards/{card_id}/paired-formats", response_model=PairedFormatsOut)
def paired_formats(
    card_id: uuid.UUID,
    with_card: uuid.UUID = Query(description="짝 카드. 같은 재료의 카드만."),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PairedFormatsOut:
    """짝 카드와 합치면 **새로 낼 수 있게 되는 형식** — 내려받기를 누르기 전에 말한다.

    카드 목록의 `available_formats` 는 카드 혼자의 판정이다. 이방성 카드는 혼자서는 Hill
    형식을 못 내므로, 짝을 고른 뒤의 판정을 따로 준다 — 판정은 렌더와 같은 규칙
    (`missing_for`)이다.
    """
    cards.load_builtin()
    alone = _deck_for_card(db, user, card_id)
    paired = _deck_for_card(db, user, card_id, with_card)
    targets = renderers.all_renderers(db)
    before = {one.key for one in targets if not export.missing_for(alone, one)}
    return PairedFormatsOut(
        available_formats=[
            one.key
            for one in targets
            if one.key not in before and not export.missing_for(paired, one)
        ],
        borrowed_blocks=sorted(set(paired.blocks) - set(alone.blocks)),
    )


@router.post("/cards/bundle")
def export_bundle(
    payload: CardBundleRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """카드 여럿을 **한 묶음으로** 내보낸다 — 덱 + manifest + 체크섬(ADR 0024 ②).

    해석 하나에 재료가 여럿 들어간다. 지금까지는 한 장씩 내려받아 사람이 폴더에
    모았고, **그 묶음이 무엇이었는지는 아무 데도 안 남았다.** 해석자가 물을 것은
    「내가 받은 이 덱이 그때 그 카드가 맞나」 하나인데, 답할 방법이 없으면 덱을 다시
    받는 수밖에 없고 그 사이에 카드가 바뀌었을 수도 있다.

    **한 장 내보내기와 같은 덱을 낸다.** 다른 길로 만들면 두 벌이 갈리고, 그때
    「번들로 받은 것과 낱장으로 받은 것이 다르다」 가 된다 — `_deck_for_card` 를
    그대로 쓴다.

    초안도 담는다(낱장과 같은 판단). 대신 **몇 장이 초안인지 manifest 와 응답 머리에
    적는다** — 덱 안 주석은 파일을 열어야 보이고, 안 여는 사람이 있다.
    """
    try:
        target = renderers.renderer_for(db, payload.format)
    except export.ExportError as exc:
        raise AppError("MNX-FITTING-0009", str(exc), status=422) from exc
    system = _unit_system(db, payload.units)

    items: list[bundle.BundleCard] = []
    for card_id in payload.card_ids:
        card = _visible_card(db, user, card_id)
        material = db.get(Material, card.material_id)
        items.append(
            bundle.BundleCard(
                card_id=str(card.id),
                code=card.code,
                label=card.label,
                material=material.record_name if material else "?",
                status=card.status,
                deck=_deck_for_card(db, user, card_id),
            )
        )

    try:
        made = bundle.build(
            items,
            target=target,
            system=system,
            exported_by=user.email,
            app_version=version.current(),
            now=datetime.now(UTC),
        )
    except export.ExportError as exc:
        raise AppError("MNX-FITTING-0009", str(exc), status=422) from exc

    return Response(
        content=made.content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{made.filename}"',
            # **경고를 파일 안에만 두지 않는다.** 화면이 받은 그 자리에서 보여 줄 수
            # 있어야 「초안이 섞였다」 를 압축을 풀기 전에 안다.
            "X-MatNexus-Warnings": str(len(made.warnings)),
        },
    )


@router.get("/cards/{card_id}/export")
def export_card(
    card_id: uuid.UUID,
    format: str = Query(default="json"),
    units: str = Query(
        default=unit_systems.DEFAULT,
        description="덱의 단위계. 기본은 mm·N·tonne(ADR 0036) — SI 는 `si`.",
    ),
    mid: int | None = Query(
        default=None,
        ge=1,
        le=export.MAX_SOLVER_ID,
        description="덱 안의 재료 번호. 비우면 카드 id 에서 만든 수.",
    ),
    with_card: uuid.UUID | None = Query(
        default=None,
        description=(
            "짝 카드 — 이 카드에 없는 블록을 채운다. 같은 재료의 카드만. 이방성(r값) "
            "카드에 MD 카드의 경화 곡선·탄성을 붙여 Hill 재료를 낼 때 쓴다."
        ),
    ),
    fail_from_elongation: bool = Query(
        default=False,
        description=(
            "파단 연신율로 추정한 파단 변형률 ln(1+A) 를 파단 칸(LS-DYNA FAIL · Radioss "
            "Eps_p_max)에 넣는다(ADR 0059 후속). 기본은 덱 주석으로만 적는다 — 켜면 그 "
            "변형률에서 요소가 지워진다."
        ),
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """솔버 카드를 텍스트로 만든다.

    ## 재료 번호(MID)를 받는다 (2026-09-16)

    덱 안의 번호는 **그 해석 모델 안에서만 뜻이 있는 수**다. 연결된 플랫폼은 자기
    모델의 번호를 이미 갖고 있어, 우리가 카드 id 에서 만든 수를 주면 받는 쪽이 파일을
    열어 고쳐야 한다 — 고정폭 칸에 손을 대는 일이고 한 칸 어긋나면 솔버는 다른 값을
    조용히 읽는다. 그래서 번호를 여기서 받아 서버가 박는다(BOM 덱과 같은 범위).

    **초안도 내보낼 수 있다.** 확정 전에 덱에 넣어 한 번 돌려 보는 것이 검토의
    실체다 — 돌려 보지 않고 확정하라고 하면 확정이 형식이 된다. 대신 초안이면
    카드 안에 그렇게 적어 둔다.

    ## 단위계를 고른다

    판재 CAE 는 관행이 mm·N·tonne 이고 화면도 그 단위계다. SI 덱만 내면
    해석자가 매번 손으로 환산하게 되는데, **그 손이 바로 사고의 자리**다.

    고른 계는 덱 머리와 **파일 이름에** 들어간다. 두 계가 한 폴더에 섞이면
    어느 쪽이 어느 계인지 파일을 열어야 알게 되고, 그때 안 열어 보는 사람이
    생긴다.
    """
    deck = _with_choices(_deck_for_card(db, user, card_id, with_card), fail_from_elongation)
    if mid is not None:
        deck = replace(deck, solver_id=mid)
    system = _unit_system(db, units)
    try:
        target = renderers.renderer_for(db, format)
        # **형식이 단위를 정했으면 그 계다** — 파일 이름이 내용과 같은 계를 말해야 한다.
        system = export.effective_system(target, system)
        rendered = export.render(target, deck, system)
    except export.ExportError as exc:
        raise AppError("MNX-FITTING-0009", str(exc), status=422) from exc

    return Response(
        content=rendered.text,
        media_type=target.media_type,
        headers={
            # **형식마다 이름이 달라야 한다.** 한 카드가 `/MAT/LAW36` 과
            # `/HEAT/MAT` 을 함께 내는데 둘 다 `.rad` 라, 이름이 같으면 받는
            # 쪽에 `(1)` 이 붙고 어느 쪽이 열인지 알 수 없게 된다.
            "Content-Disposition": (
                f'attachment; filename="{deck.name}{target.suffix}'
                f'_{system.key}.{target.extension}"'
            )
        },
    )


#: 계보에 싣는 블록 — 값마다 출처(`*_source`)를 드는 것들.
_LINEAGE_BLOCKS = ("elastic", "thermal", "electrical", "optical")


def _card_lineage(db: Session, user: User, card: PropertyCard) -> CardLineageOut:
    """카드 하나의 계보 — 덱 머리 각주와 같은 출처 문구(`_origin`)를 값마다."""
    cards.load_builtin()
    made = lineage.describe(db, card)
    origin = made["origin"]
    test_type = db.get(TestType, card.test_type_id) if card.test_type_id else None
    values: list[LineageValueOut] = []
    for block_key in _LINEAGE_BLOCKS:
        found = cards.values_of((card.blocks or {}).get(block_key))
        if not found:
            continue
        for slot in cards.block(block_key).produces:
            number = found.get(slot.key)
            source = str(found.get(f"{slot.key}_source") or "")
            if not isinstance(number, int | float) or isinstance(number, bool) or not source:
                continue
            reference = found.get(f"{slot.key}_reference")
            values.append(
                LineageValueOut(
                    block=block_key,
                    key=slot.key,
                    label=slot.label,
                    value_si=float(number),
                    si_unit=slot.si_unit,
                    origin=_origin(source) or source,
                    source=source,
                    reference=str(reference) if reference else None,
                )
            )
    return CardLineageOut(
        card_id=card.id,
        card_code=card.code,
        card_status=card.status,
        label=card.label,
        test_type=test_type.key if test_type else None,
        orientation=card.orientation,
        default_mid=export.solver_id_from(str(card.id)),
        material_id=origin.material_id,
        material_code=origin.material_code,
        material_name=origin.material_name,
        test_runs=[LineageRunOut(**one) for one in made["runs"]],
        sample_count=made["sample_count"],
        declared_only=made["declared_only"],
        basis=made["basis"],
        values=values,
    )


@router.get("/cards/{card_id}/lineage", response_model=CardLineageOut)
def card_lineage(
    card_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CardLineageOut:
    """카드의 **계보** — 재료 · 근거 시험(채택 결과) · 그 밖의 근거 · 값마다 출처(2026-11-17).

    덱의 MID 는 카드 id 를 줄인 해시라 거꾸로 셀 수 없다. 덱 머리에 「카드 C-… · <id>」 가
    있으니 그 카드로 여기를 부르거나, 덱 글자를 통째로 `POST /fitting/decks/lineage` 에 준다.
    """
    return _card_lineage(db, user, _visible_card(db, user, card_id))


@router.post("/decks/lineage", response_model=DeckLineageOut)
def deck_lineage(
    payload: DeckLineageIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeckLineageOut:
    """덱 글자 → 재료마다 계보. **읽기만 한다** — 덱을 저장하지 않는다.

    MatNexus 가 낸 덱은 재료마다 머리 주석에 카드(`카드 C-… · <id>`) · 문헌 재료(`문헌
    카탈로그: … · <id>`)를 적는다. LS-DYNA 면 그 주석을 바로 뒤 `*MAT` 카드의 MID 에 묶는다.
    손으로 고쳐 주석이 빠진 재료는 MID 만 오고 `note` 가 그렇다고 말한다.
    """
    items: list[DeckLineageItemOut] = []
    for found in lineage.deck_sources(payload.deck):
        if payload.mid is not None and found.mid != payload.mid:
            continue
        item = DeckLineageItemOut(
            mid=found.mid,
            keyword=found.keyword,
            catalog_material_id=found.catalog_material_id,
            catalog_material_name=found.catalog_material_name,
        )
        if found.card_id is not None:
            try:
                item.card = _card_lineage(db, user, _visible_card(db, user, found.card_id))
            except AppError:
                item.note = (
                    f"카드 {found.card_code} 를 볼 수 없습니다 — "
                    "지워졌거나 볼 권한이 없습니다."
                )
        elif found.catalog_material_id is None:
            item.note = (
                "머리 주석에 출처가 없습니다 — MatNexus 가 낸 덱이 아니거나 주석이 "
                "지워졌습니다."
            )
        items.append(item)
    return DeckLineageOut(materials=items)


@router.get("/cards/{card_id}/export/verify")
def export_card_verify(
    card_id: uuid.UUID,
    format: str = Query(..., description="키트가 있는 형식 — `GET /formats` 의 `verify_kit`."),
    with_card: uuid.UUID | None = Query(
        default=None, description="짝 카드 — 내보내기와 같다."
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """1요소 검증 모델(ZIP) — 이 카드의 재료 덱을 1요소 인장 모델에 끼우고 기대 응답을 함께
    낸다(`matcore.export.verify`, 2026-10-12).

    **늘 mm·N·tonne · 재료 번호 1** — 틀의 모델이 그 계의 1 mm 정육면체다(명시 솔버가 준정적인
    시간 척도). 내보내기에서 고른 계 · 번호와 상관없이 같은 모델이 나오고, README 가 그렇게
    말한다. 파단 칸은 켜지 않는다 — 요소 하나로 파단은 검증되지 않는다.
    """
    deck = _with_choices(_deck_for_card(db, user, card_id, with_card), False)
    try:
        target = renderers.renderer_for(db, format)
        if verify.kit_for(target.key) is None:
            raise export.ExportError(
                f"'{target.label}' 은 검증 모델이 아직 없습니다 — 탄소성 · 초탄성 인장 형식"
                "(여섯 솔버)만 있습니다."
            )
        rendered = export.render(target, replace(deck, solver_id=1), MM_N_TONNE)
        kit = verify.build(target.key, target.label, deck, rendered.text, rendered.notes)
    except export.ExportError as exc:
        raise AppError("MNX-FITTING-0009", str(exc), status=422) from exc
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in kit.files.items():
            archive.writestr(name, data)
    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{deck.name}{target.suffix}_verify_mm_n_tonne.zip"'
            )
        },
    )


def _last_point_written(
    draw: Callable[[export.Deck], export.Rendered],
    deck: export.Deck,
    text: str,
    unstable: set[int],
) -> bool:
    """표의 **마지막 점**을 1 % 올려 다시 그렸을 때 덱이 바뀌나(2026-11-14, VOC 46).

    올리는 쪽이라 단조 증가 검사를 안 건드린다. 그릴 때마다 바뀌는 줄(`unstable`)은 빼고 본다.
    """
    payload = dict(deck.blocks["table"])
    rows = [dict(one) for one in payload.get("rows") or []]
    for key in ("plastic_strain", "true_stress"):
        value = rows[-1].get(key)
        if isinstance(value, int | float) and value:
            rows[-1][key] = float(value) * 1.01
    try:
        moved = draw(replace(deck, blocks={**deck.blocks, "table": {**payload, "rows": rows}}))
    except export.ExportError:
        return False
    before = [line for index, line in enumerate(text.splitlines()) if index not in unstable]
    after = [
        line for index, line in enumerate(moved.text.splitlines()) if index not in unstable
    ]
    return before != after


def _deck_known(moved: export.Deck) -> dict[str, float]:
    """덱이 **그 계로** 들고 있는 숫자들 — 되읽기 대조의 기준.

    카드는 SI 로 들고 덱은 그 계로 적힌다. 옮기지 않고 견주면 늘 어긋나고,
    **그 환산이 곧 이 검사의 요점**이다.
    """
    known: dict[str, float] = {}
    for block in moved.blocks:
        for name, value in moved.values(block).items():
            if isinstance(value, int | float) and not isinstance(value, bool):
                known[f"{block}.{name}"] = float(value)
    return known


#: 칸 배치 미리보기에 싣는 덱의 줄 수 — 속도별 · 온도별 표가 수천 줄이 될 수 있다.
LAYOUT_LINES = 1500


@router.get("/cards/{card_id}/export/layout", response_model=DeckLayoutOut)
def card_deck_layout(
    card_id: uuid.UUID,
    format: str = Query(),
    units: str = Query(default=unit_systems.DEFAULT),
    with_card: uuid.UUID | None = Query(default=None),
    fail_from_elongation: bool = Query(
        default=False,
        description=(
            "파단 연신율로 추정한 파단 변형률 ln(1+A) 를 파단 칸(LS-DYNA FAIL · Radioss "
            "Eps_p_max)에 넣는다(ADR 0059 후속). 기본은 덱 주석으로만 적는다 — 켜면 그 "
            "변형률에서 요소가 지워진다."
        ),
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeckLayoutOut:
    """덱을 **내려받기 전에** 보인다 — 어느 줄 몇째 칸에 카드의 어느 값이 가나(2026-10-04).

    「내보내기」 가 누르자마자 파일을 받던 것을, 형식을 고르면 이 배치와 덱 미리보기가 서고
    그 뒤에 받게 바꿨다. 고정폭 칸이 하나 밀리면 솔버는 다른 값을 **조용히** 읽는다 — 사람이
    받기 전에 「탄성계수가 저 칸으로 가는구나」 를 볼 수 있어야 한다.

    자리는 값을 하나씩 흔들어 다시 그려서 짚는다(`matcore.export.layout`) — 코드판이든
    정의판이든 **실제로 내려받을 덱 그대로**다. 덱 · 그리기는 내려받기(`export_card`)와 한 벌.
    """
    plain = _deck_for_card(db, user, card_id, with_card)
    deck = _with_choices(plain, fail_from_elongation)
    system = _unit_system(db, units)
    try:
        target = renderers.renderer_for(db, format)
        system = export.effective_system(target, system)
        base = export.render(target, deck, system)
        # 흔들어 다시 그리는 것은 자리만 본다 — 각주(접은 표 점검)는 위 `base` 가 든다.
        located = export_layout.locate(
            lambda one: export.render(target, one, system, check_folds=False), deck
        )
    except export.ExportError as exc:
        return DeckLayoutOut(ok=False, format=format, units=system.key, error=str(exc))
    # **고를 수 있나는 그려 보고 정한다** — 켜고 끈 덱의 글자가 다르면 그 형식에 파단 칸이 있고
    # 카드에 연신율이 있다. 형식 이름을 적어 두면 정의판 · 새 형식이 빠진다.
    try:
        other = export.render(
            target,
            _with_choices(plain, not fail_from_elongation),
            system,
            check_folds=False,
        )
        fail_option = other.text != base.text
    except export.ExportError:
        fail_option = False

    lines = base.text.splitlines()
    shown = lines[:LAYOUT_LINES]
    moved = export.to_system(deck, system)

    by_line: dict[int, list[tuple[int, int, str]]] = {}
    for one in located.placed:
        for span in one.spans:
            by_line.setdefault(span.line, []).append(
                (span.start, span.end, f"{one.block}.{one.key}")
            )

    def label_of(block: str, key: str, column: bool) -> tuple[str, str, str | None]:
        rows = moved.rows(block)
        return export_layout.describe(block, key, rows[0] if column and rows else None)

    values: list[DeckLayoutValueOut] = []
    for one in located.placed:
        name = f"{one.block}.{one.key}"
        block_label, label, si_unit = label_of(one.block, one.key, one.column)
        unit: str | None = None
        if si_unit:
            try:
                unit = system.symbol(si_unit)
            except KeyError:
                unit = si_unit
        rows = moved.rows(one.block) if one.column else []
        raw = (
            next((row.get(one.key) for row in rows if row.get(one.key) is not None), None)
            if one.column
            else moved.values(one.block).get(one.key)
        )
        values.append(
            DeckLayoutValueOut(
                name=name,
                block=one.block,
                key=one.key,
                block_label=block_label,
                label=label,
                column=one.column,
                unit=unit,
                value=float(raw) if isinstance(raw, int | float) else None,
                rows=len(rows),
                spans=[
                    DeckLayoutSpanOut(
                        line=span.line,
                        start=span.start,
                        end=span.end,
                        shared_with=sorted(
                            {
                                other
                                for start, end, other in by_line.get(span.line, [])
                                if other != name and start < span.end and span.start < end
                            }
                        ),
                    )
                    for span in one.spans
                    if span.line < LAYOUT_LINES
                ],
            )
        )

    def skipped(block: str, key: str, column: bool, reason: str | None = None) -> Any:
        block_label, label, _ = label_of(block, key, column)
        return DeckLayoutSkippedOut(
            name=f"{block}.{key}",
            block_label=block_label,
            label=label,
            column=column,
            reason=reason,
        )

    return DeckLayoutOut(
        ok=True,
        format=format,
        units=system.key,
        filename=f"{deck.name}{target.suffix}_{system.key}.{target.extension}",
        text="\n".join(shown),
        line_count=len(lines),
        truncated=len(lines) > LAYOUT_LINES,
        values=values,
        unused=[skipped(*one) for one in located.unused],
        failed=[skipped(*one) for one in located.failed],
        notes=list(base.notes),
        fail_option=fail_option,
        fail_from_elongation=fail_from_elongation,
    )


@router.post("/cards/{card_id}/export/check", response_model=DeckCheckOut)
def check_card_deck(
    card_id: uuid.UUID,
    payload: DeckCheckRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeckCheckOut:
    """뽑은 덱을 **되읽어 카드와 대조한다** — 「돌아는 갔다」 와 「맞게 나왔다」 는 다르다.

    ## 왜 필요한가 (실측 2026-09-10)

    덱을 뽑는 길이 뚫린 뒤에도 **그 파일이 그 카드와 맞는지 확인할 방법이 없었다.**
    렌더러 단위 시험이 지키는 것은 「렌더러가 옳게 짜였나」 이지 「지금 이 덱이 옳게
    나왔나」 가 아니다 — 단위계를 잘못 고르거나 엉뚱한 카드를 집으면 아무것도 안
    걸린다. 그리고 **틀린 덱은 오류 없이 돈다.**

    ## 무엇을 보나

        읽기        이 카드로 그 형식이 나오나 (안 나오면 왜)
        값          카드 값이 **그 단위계 숫자로** 덱에 있나
        표          점 수가 카드 표와 같나
        기대값       `expect` 를 주면 사람이 아는 값과 카드를 대조한다

    값 대조는 **값을 흔들어** 한다(2026-11-14) — 카드 값을 조금 바꿔 다시 그렸을 때 덱이
    바뀌면 그 값이 실린 것이다. 글자를 숫자로 되읽던 때는 부분 문자열이 우연히 맞아 실리지 않은
    값이 「찾음」 이 됐다(VOC 46 · 47).

    ## 각주를 함께 낸다

    네킹·첫 점·합성 같은 경고는 **검사 결과와 함께 읽어야 한다.** 검사가 다
    통과해도 그 덱을 그대로 쓰면 안 되는 경우가 있다.
    """
    # **내려받기와 같은 덱을 점검한다**(2026-11-14, VOC 42) — 짝 카드 · 파단 칸 선택까지.
    # 전에는 고를 칸이 없어 짝으로 합쳐 낸 덱은 점검할 길이 없었다.
    deck = _with_choices(
        _deck_for_card(db, user, card_id, payload.with_card), payload.fail_from_elongation
    )
    system = _unit_system(db, payload.units)
    try:
        target = renderers.renderer_for(db, payload.format)
        # 값 대조(`to_system` 아래)도 덱과 같은 계로 해야 한다 — SI 로 나간 덱을 mm 숫자로
        # 찾으면 하나도 못 찾는다.
        system = export.effective_system(target, system)
        rendered = export.render(target, deck, system)
    except export.ExportError as exc:
        # **못 나온 것도 검사 결과다.** 예외로 끝내면 무엇을 보려 했는지가 사라지고,
        # 부르는 쪽은 도구가 고장 난 것과 구별하지 못한다.
        return DeckCheckOut(
            ok=False,
            format=payload.format,
            units=system.key,
            filename="",
            line_count=0,
            checks=[DeckCheckItemOut(name="읽기", ok=False, detail=str(exc))],
        )

    checks = [
        DeckCheckItemOut(name="읽기", ok=True, detail=f"{target.label} 덱이 나왔습니다.")
    ]

    moved = export.to_system(deck, system)
    known = _deck_known(moved)

    # **값을 흔들어 판정한다**(2026-11-14, VOC 46 · 47). 전에는 숫자 덩어리의 **모든 부분
    # 문자열**을 숫자로 읽어 찾는 값과 같으면 「있음」 으로 봤다 — 0.5 가 「1.52E-03」 의
    # 「.5」 로도 잡혀 실리지 않은 값 76건이 「찾음」 이 됐고, 표에 총변형률을 쓰는 Nastran ·
    # OptiStruct 는 소성변형률을 못 찾아 「잘렸다」 고 했다. 카드 값을 조금 흔들어 덱을 다시
    # 그리고 글자가 바뀌면 실린 것이다 — 칸 배치 미리보기와 같은
    # 판정(`export_layout.locate`)이라 형식이 어떤 축 · 단위 · 칸 폭으로 쓰든 맞고, 형식이
    # 늘어도 고칠 데가 없다.
    def draw(one: export.Deck) -> export.Rendered:
        return export.render(target, one, system, check_folds=False)

    located = export_layout.locate(draw, deck)
    loaded = [one for one in located.placed if not one.column]
    columns = [f"{one.block}.{one.key}" for one in located.placed if one.column]
    named = {
        name: known[name]
        for name in (f"{one.block}.{one.key}" for one in loaded)
        if name in known
    }
    listed = sorted({*named, *columns})

    # **덱에 안 실리는 값도 있다.** 카드는 열물성까지 들고 있는데 *MAT_024 는 그것을
    # 안 쓴다 — 안 실린 것을 「빠졌다」 고 하면 이 검사가 늘 실패하고, 그러면 아무도
    # 안 본다. 그래서 **몇 개가 실렸나**를 말하고, 하나도 없으면 실패로 본다 — 빈 파일이
    # 「통과」 로 나가던 자리다(VOC 47, ADS · PowerSI).
    checks.append(
        DeckCheckItemOut(
            name="값",
            ok=bool(listed),
            detail=(
                f"카드 값 {len(listed)}개가 덱에 실렸습니다 — 흔들면 덱이 바뀝니다"
                f"({', '.join(listed[:5])}{' 외' if len(listed) > 5 else ''})."
                if listed
                else (
                    "카드 값이 하나도 덱에 안 실렸습니다 — 어느 값을 흔들어도 덱이 "
                    "그대로입니다. 이 형식이 이 카드의 블록을 읽지 않거나 엉뚱한 카드입니다."
                )
            ),
        )
    )

    # **잘렸는지는 끝점으로 본다.** 표의 마지막 점을 흔들어 덱이 바뀌면 끝까지 실린 것이다 —
    # 형식이 그 점을 소성변형률로 적든 총변형률로 적든 같다. 표를 안 싣는 형식(탄성만)은
    # 묻지 않는다.
    rows = moved.rows("table")
    if rows and any(one.block == "table" and one.column for one in located.placed):
        whole = _last_point_written(draw, deck, rendered.text, set(located.unstable))
        checks.append(
            DeckCheckItemOut(
                name="표",
                ok=whole,
                detail=(
                    f"표 {len(rows)}점의 마지막 점이 덱에 있습니다 — 끝까지 실렸습니다."
                    if whole
                    else (
                        f"표 {len(rows)}점 중 마지막 점을 덱에서 못 찾았습니다. "
                        f"잘렸을 수 있습니다."
                    )
                ),
            )
        )

    # **기대값은 카드와 SI 로 견준다.** 덱이 카드를 옳게 담았는지는 위의 「값」 이
    # 이미 봤다 — 여기서 묻는 것은 「그 카드가 내가 아는 값인가」 다.
    for key, value in payload.expect.items():
        block, _, name = key.partition(".")
        card_value = deck.number(block, name) if name else None
        if card_value is None:
            card_value = next(
                (
                    float(found_value)
                    for one in deck.blocks
                    for found_name, found_value in deck.values(one).items()
                    if found_name == key and isinstance(found_value, int | float)
                ),
                None,
            )
        if card_value is None:
            checks.append(
                DeckCheckItemOut(
                    name=f"기대값 {key}",
                    ok=False,
                    detail=f"이 카드에 '{key}' 가 없어 대조할 수 없습니다.",
                )
            )
            continue
        close = abs(card_value - value) <= abs(value) * EXPECT_TOLERANCE
        checks.append(
            DeckCheckItemOut(
                name=f"기대값 {key}",
                ok=close,
                detail=(
                    f"카드 {card_value:.6g} · 기대 {value:.6g} (SI)"
                    if close
                    else f"카드는 {card_value:.6g} 인데 기대한 값은 {value:.6g} 입니다 (SI)."
                ),
            )
        )

    return DeckCheckOut(
        ok=all(one.ok for one in checks),
        format=payload.format,
        units=system.key,
        filename=f"{deck.name}{target.suffix}_{system.key}.{target.extension}",
        line_count=len(rendered.text.splitlines()),
        checks=checks,
        found=named,
        # **경고는 두 군데서 온다.** 내보내며 한 말(`rendered.notes` — 첫 점·표
        # 정리)과 카드가 이미 들고 있던 것(네킹·합성)이다. 검사만 보고 「다
        # 통과했으니 쓰면 된다」 로 읽지 않도록 함께 낸다.
        # **짝 카드의 경고도** — 짝 덱의 근거 줄은 두 칸 들여 쓰여(`_paired`) 그대로는
        # 거르기에 안 걸렸다(2026-11-14 검토). 이방성 카드에 MD 카드의 경화 표를 붙이면 정작 그
        # 표의 네킹 · 합성 경고가 점검에서 빠졌다. 미채택 결과로 만든 카드(VOC 49)도 같이
        # 알린다. 두 카드가 같은 경고를 들면 한 줄로(`dict.fromkeys` — 차례는 그대로).
        notes=list(
            dict.fromkeys(
                [
                    *(
                        one.strip()
                        for one in deck.provenance
                        if one.lstrip().startswith(("네킹을 안 자른", "합성", "미채택 결과로"))
                    ),
                    *rendered.notes,
                ]
            )
        ),
    )


#: 카드 상태를 덱 주석에 적는 말. 초안인 덱이 돌아다닐 수 있다.
STATUS_NOTES = {
    "draft": "초안 — 아직 확정되지 않았습니다",
    "published": "확정",
    "deprecated": "사용 중지된 카드 — 쓰지 마세요",
}


@router.patch("/cards/{card_id}", response_model=PropertyCardOut)
def update_card(
    card_id: uuid.UUID,
    payload: PropertyCardUpdateRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """이름과 메모를 고친다. **초안일 때만.**

    값은 여기서도 못 바꾼다 — 바꾸는 길이 아예 없어야 "이 카드가 무엇으로
    나왔나" 에 항상 답할 수 있다. 다만 이름 오타 하나 때문에 카드를 지우고
    적합을 다시 돌리게 하는 것은 그 원칙이 지키려던 것과 무관하다.
    """
    item = _visible_card(db, user, card_id)
    if item.status != "draft":
        raise AppError(
            "MNX-FITTING-0009",
            "확정된 카드는 이름을 바꿀 수 없습니다. 그 이름으로 덱이 이미 "
            "나갔을 수 있습니다 — 새 카드를 만드세요.",
            status=409,
        )

    permissions.require_edit(db, user, item, code="MNX-FITTING-0039")
    data = payload.model_dump(exclude_unset=True)
    for field in ("label", "note"):
        if field in data:
            setattr(item, field, data[field])
    db.commit()
    db.refresh(item)
    return _card_out(db, item, access=access_of(db, user, item))


@router.get("/resample-methods", response_model=list[ResampleMethodOut])
def resample_methods() -> list[ResampleMethodOut]:
    """소성 표의 점을 다시 고르는 방법들.

    **화면이 적어 두지 않는다** — 새 방법을 더할 때 두 곳을 고치게 되고, 그때 한 곳을
    빠뜨린다(형식 프로파일·덱 정의·레지스트리에서 반복해 내린 판단이다).
    """
    return [ResampleMethodOut(**one) for one in resample.describe()]


@router.post("/cards/{card_id}/publish", response_model=PropertyCardOut)
def publish(
    card_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """초안을 확정한다. **자료 관리자만**(ADR 0035 — D12 의 「부서 관리자」 를 사람 역할로).

    올린 뒤에는 값을 바꿀 수 없다 — 그 값으로 해석이 돌았을 수 있다. 고치려면
    사용 중지하고(`deprecated`) 새 카드를 만든다.

    **리뷰 큐는 없다**(D8). 상태만 두고, 절차는 운영 규칙이 보인 뒤에 만든다 —
    절차를 먼저 만들면 그 절차가 일을 정의해 버린다. 부탁하는 길(`request_publish`)은
    알림과 코멘트일 뿐 큐가 아니다 — 부탁이 없어도 확정할 수 있다.
    """
    item = _visible_card(db, user, card_id)
    _require_publisher(db, user, item)

    if item.status == "published":
        raise AppError("MNX-FITTING-0007", "이미 확정된 카드입니다.", status=409)
    item.status = "published"
    item.published_by_id = user.id
    item.published_at = datetime.now(UTC)
    # **이 값으로 해석이 돌 수 있다.** 누가 언제 올렸는지가 남아야 하고, 카드를
    # 나중에 지워도 그 기록은 남는다.
    audit.record(
        db,
        action=audit.CARD_PUBLISHED,
        actor=user,
        target_table="property_cards",
        target_id=item.id,
        target_label=item.label,
        workspace_id=_card_workspace(db, item),
        changes={"status": {"before": "draft", "after": "published"}},
    )
    _notify_ai_card(db, user, item, "확정했습니다")
    _notify_answer(db, user, item, "확정됐습니다")
    db.commit()
    db.refresh(item)
    return _card_out(db, item, access=access_of(db, user, item))


def _notify_ai_card(db: Session, user: User, item: PropertyCard, verb: str) -> None:
    """**AI · 외부 프로그램이 카드 상태를 바꿨으면 자료 관리자에게 알린다**(2026-10-15).

    ADR 0061 의 남은 위험 — AI 가 확인 없이 확정해도 서버는 못 막는다. 막지 못하면 적어도
    **바로 안다**. 토큰 주인에게도 간다(제 AI 가 한 일이다). 화면에서 한 것은 알리지 않는다.
    """
    client = get_client()
    if not client:
        return
    material = db.get(Material, item.material_id)
    steward_notice.notify_stewards(
        db,
        event_kind=steward_notice.AI_CONFIRMED,
        key=f"ai-card:{item.id}:{verb}:{datetime.now(UTC).isoformat()}",
        title=f"{steward_notice.client_label(client)} 가 카드를 {verb} — {_named(item)}",
        body=(
            f"{user.display_name} 님의 토큰으로 · 재료 "
            f"{material.record_name if material else '(알 수 없음)'}"
        ),
        link=f"/materials/{item.material_id}?tab=cards",
    )


def _require_publisher(db: Session, user: User, item: PropertyCard) -> None:
    """**확정은 자료 관리자만**(ADR 0035 D4 — D12 의 「부서 관리자」 를 사람 역할로).

    카드를 만드는 것은 누구나 할 수 있다 — 만드는 것은 초안이고, 초안은 아직
    아무 해석에도 안 들어간다. 확정만 막는다. 확정된 카드는 **다른 시스템으로 넘어가는
    공식 물성**이라(ADR 0035 D3) 검토의 뜻이 있고, 그래서 등록자가 스스로 하지 않는다.

    전에는 재료 소속 부서의 관리자였다 — 누가 확정할 수 있는지가 재료의 소속에 숨어
    있어서, 막힌 사람은 누구에게 부탁해야 할지 몰랐다.
    """
    permissions.require_steward(
        user, code="MNX-FITTING-0006", what="카드 확정·내리기·되살리기"
    )


#: 카드 코멘트의 종류 — 확정 요청.
PUBLISH_REQUESTED = REMARK_PUBLISH_REQUESTED

#: 같은 카드의 확정 요청을 다시 받기까지. 거듭 누르면 자료 관리자의 수신함이 같은 말로 찬다.
PUBLISH_ASK_COOLDOWN = timedelta(hours=24)


@router.post("/cards/{card_id}/request-publish", response_model=PublishAskOut)
def request_publish(
    card_id: uuid.UUID,
    payload: PublishAskIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PublishAskOut:
    """초안의 확정을 자료 관리자에게 **부탁한다**(2026-10-15).

    확정은 자료 관리자만 한다(ADR 0035). 그런데 부탁할 길이 없어서 초안을 만든 사람은
    누구에게 말해야 할지 몰랐고, 자료 관리자는 홈의 숫자로만 대기 카드를 봤다.

    **큐는 여전히 두지 않는다**(D8). 부탁은 상태가 아니라 자료 관리자에게 가는 알림과 카드에
    붙는 코멘트 한 줄(`publish_requested`)이다 — 카드는 초안 그대로이고 확정하는 길도 그대로다.
    코멘트로 남기는 이유: 누가 언제 부탁했는지가 카드를 보는 사람에게 보여야 하고, 같은 부탁을
    하루 안에 다시 받지 않는 근거가 된다(알림의 중복 막기는 마지막 키 하나만 본다 — 사이에 다른
    요청이 끼면 다시 간다).

    고칠 수 있는 사람만 부탁한다 — 남의 초안을 아무나 「확정해 달라」 고 올리면 자료 관리자는
    누구의 뜻인지 모른다.
    """
    item = _visible_card(db, user, card_id)
    if item.status != "draft":
        raise AppError("MNX-FITTING-0047", "초안만 확정을 요청할 수 있습니다.", status=409)
    # 부탁은 카드를 고치는 일이 아니다 — 「남의 자료를 고쳤다」 기록을 안 남긴다.
    permissions.require_edit(db, user, item, code="MNX-FITTING-0039", note=False)
    last = db.scalar(
        select(PropertyCardRemark.created_at)
        .where(
            PropertyCardRemark.card_id == item.id,
            PropertyCardRemark.kind == PUBLISH_REQUESTED,
        )
        .order_by(PropertyCardRemark.created_at.desc())
        .limit(1)
    )
    if last is not None and datetime.now(UTC) - last < PUBLISH_ASK_COOLDOWN:
        raise AppError(
            "MNX-FITTING-0048",
            "이 카드는 하루 안에 이미 확정을 요청했습니다 — 카드 코멘트에서 확인하세요.",
            status=409,
        )

    note = (payload.note or "").strip() or None
    client = get_client()
    db.add(
        PropertyCardRemark(
            card_id=item.id,
            kind=PUBLISH_REQUESTED,
            message="자료 관리자에게 확정을 요청했습니다",
            comment=note,
            created_by_id=user.id,
            payload=_via(client),
        )
    )
    audit.record_by_client(
        db,
        action=audit.CARD_PUBLISH_REQUESTED_BY_CLIENT,
        actor=user,
        target_table="property_cards",
        target_id=item.id,
        target_label=_named(item),
        workspace_id=_card_workspace(db, item),
        changes={"note": note},
    )
    about = _about(db, user, item) + (
        f" · {steward_notice.client_label(client)} 경유" if client else ""
    )
    notified = steward_notice.notify_stewards(
        db,
        event_kind=steward_notice.REVIEW_REQUESTED,
        key=f"publish-request:{item.id}:{datetime.now(UTC).date().isoformat()}",
        title=f"카드 확정 요청 — {_named(item)}",
        body=f"{about}\n{note}" if note else about,
        link=f"/materials/{item.material_id}?tab=cards",
        exclude=user.id,
    )
    db.commit()
    db.refresh(item)
    return PublishAskOut(
        notified=notified, card=_card_out(db, item, access=access_of(db, user, item))
    )


#: 카드 코멘트의 종류 — 사람이 남긴 말(2026-10-16).
COMMENT = REMARK_COMMENT


def _named(item: PropertyCard) -> str:
    """알림 제목의 카드 — 번호와 이름. 같은 재료에 「인장 MD」 가 여러 장이라 이름만으로는
    어느 카드인지 모른다."""
    return f"{item.code} {item.label}"


def _requesters(db: Session, item: PropertyCard) -> list[uuid.UUID]:
    """이 카드의 확정을 부탁한 사람들(오래된 부탁부터, 겹치면 한 번)."""
    rows = db.scalars(
        select(PropertyCardRemark.created_by_id)
        .where(
            PropertyCardRemark.card_id == item.id,
            PropertyCardRemark.kind == PUBLISH_REQUESTED,
            PropertyCardRemark.created_by_id.is_not(None),
        )
        .order_by(PropertyCardRemark.created_at)
    )
    return [one for one in dict.fromkeys(rows) if one is not None]


def _about(db: Session, user: User, item: PropertyCard) -> str:
    material = db.get(Material, item.material_id)
    return (
        f"{user.display_name} 님 · 재료 {material.record_name if material else '(알 수 없음)'}"
    )


def _notify_answer(db: Session, user: User, item: PropertyCard, verb: str) -> None:
    """**확정을 부탁한 사람에게 답을 알린다**(2026-10-16).

    부탁은 한 방향이었다 — 부탁한 사람은 확정됐는지 알려면 카드를 다시 열어 봐야 했다.
    한 사람이 여러 번 부탁했어도 한 통이다. 답한 사람 자신에게는 안 보낸다. 되살린 뒤 다시
    확정하면 앞서 부탁한 사람도 받는다 — 같은 카드를 부탁했던 사람이다.
    """
    people = [one for one in _requesters(db, item) if one != user.id]
    if not people:
        return
    steward_notice.notify(
        db,
        people,
        event_kind=steward_notice.REVIEW_ANSWERED,
        key=f"card-answer:{item.id}:{verb}:{datetime.now(UTC).isoformat()}",
        title=f"요청한 카드가 {verb} — {_named(item)}",
        body=_about(db, user, item),
        link=f"/materials/{item.material_id}?tab=cards",
    )


@router.post("/cards/{card_id}/remarks", response_model=CardRemarkOut, status_code=201)
def add_card_remark(
    card_id: uuid.UUID,
    payload: CardRemarkIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CardRemarkOut:
    """카드에 **코멘트를 남긴다**(2026-10-16) — 볼 수 있는 사람 누구나, 확정 카드에도.

    전에는 코멘트를 서버만 적었다(근거 시험이 옮겨졌을 때 · 확정 요청). 카드에는 「반려」
    상태가 없어서(D8) 자료 관리자가 확정하지 않을 때 **그 사유를 남길 자리가 없었다** —
    부탁한 사람은 왜 초안으로 남아 있는지 몰랐다. 검토 의견 · 보완 요청도 같은 자리다.

    카드를 고치는 일이 아니다 — 값 · 근거는 그대로이고 말만 붙는다(불변과 가변을 섞지 않는다).
    그래서 고칠 권한을 묻지 않는다. 카드를 만든 사람과 확정을 부탁한 사람에게 알린다.
    """
    item = _visible_card(db, user, card_id)
    text = payload.comment.strip()
    if not text:
        raise AppError("MNX-FITTING-0049", "코멘트가 비었습니다.", status=422)
    remark = PropertyCardRemark(
        card_id=item.id,
        kind=COMMENT,
        message="코멘트",
        comment=text,
        created_by_id=user.id,
        payload=_via(get_client()),
    )
    db.add(remark)
    db.flush()
    audit.record_by_client(
        db,
        action=audit.CARD_REMARKED_BY_CLIENT,
        actor=user,
        target_table="property_cards",
        target_id=item.id,
        target_label=_named(item),
        workspace_id=_card_workspace(db, item),
        changes={"remark_id": str(remark.id), "comment": text},
    )
    people = [
        one
        for one in [item.created_by_id, *_requesters(db, item)]
        if one is not None and one != user.id
    ]
    if people:
        steward_notice.notify(
            db,
            people,
            event_kind=steward_notice.REVIEW_ANSWERED,
            key=f"card-remark:{remark.id}",
            title=f"{user.display_name} 님이 카드에 코멘트를 남겼습니다 — {_named(item)}",
            body=(f"({_via_label(remark.payload)} 경유) " if remark.payload else "")
            + (text if len(text) <= 300 else text[:299] + "…"),
            link=f"/materials/{item.material_id}?tab=cards",
        )
    db.commit()
    db.refresh(remark)
    return CardRemarkOut(
        id=remark.id,
        kind=remark.kind,
        message=remark.message,
        comment=remark.comment,
        created_by_id=remark.created_by_id,
        created_by_name=user.display_name,
        via=_via_label(remark.payload),
        created_at=remark.created_at,
    )


@router.delete("/cards/{card_id}/remarks/{remark_id}", status_code=204)
def remove_card_remark(
    card_id: uuid.UUID,
    remark_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """**사람이 남긴 코멘트만** 지운다 — 남긴 사람이나 자료 관리자가(2026-10-16).

    서버가 적은 것(근거 시험이 옮겨짐 · 확정 요청)은 지우지 않는다 — 카드를 보는 사람이 알아야
    하는 사실이고, 확정 요청은 하루 한 번을 막는 근거다.
    """
    item = _visible_card(db, user, card_id)
    remark = db.get(PropertyCardRemark, remark_id)
    if remark is None or remark.card_id != item.id:
        raise NotFound("MNX-FITTING-0050", "코멘트를 찾을 수 없습니다.")
    if remark.kind != COMMENT:
        raise AppError(
            "MNX-FITTING-0051",
            "서버가 남긴 기록(근거 이동 · 확정 요청)은 지울 수 없습니다.",
            status=409,
        )
    if remark.created_by_id != user.id and not permissions.is_data_steward(user):
        raise Forbidden(
            "MNX-FITTING-0052", "남긴 사람이나 자료 관리자만 코멘트를 지울 수 있습니다."
        )
    db.delete(remark)
    db.commit()
    return Response(status_code=204)


@router.post("/cards/{card_id}/restore", response_model=PropertyCardOut)
def restore(
    card_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """사용 중지한 카드를 **초안으로** 되살린다. 자료 관리자만(ADR 0035).

    ## 왜 초안까지만인가

    확정으로 바로 되돌리면 **틀려서 중지한 카드가 조용히 다시 쓰이게 된다.** 중지한
    이유는 기록에 안 남고(상태 하나뿐이다), 되살리는 사람이 그 이유를 안다는 보장도
    없다. 초안으로 두면 값은 그대로 살아나되 「쓰겠다」 는 선언은 다시 받는다.

    ## 왜 필요한가

    실수로 누를 수 있는 자리다. 여기까지 막아 두면 남는 길은 **같은 값으로 카드를
    새로 만드는 것**뿐인데, 그러면 만든 사람·만든 때가 실제와 달라지고 이력이 한 줄
    더 늘어난다 — 실수를 지우려다 기록을 더 흐린다.
    """
    item = _visible_card(db, user, card_id)
    _require_publisher(db, user, item)

    if item.status != "deprecated":
        raise AppError(
            "MNX-FITTING-0028", "사용 중지된 카드만 되살릴 수 있습니다.", status=409
        )
    item.status = "draft"
    # **누가 확정했는지는 지운다.** 다시 받아야 하는 승인이라, 옛 서명이 남아 있으면
    # 「이미 확정된 것」 으로 읽힌다.
    item.published_by_id = None
    item.published_at = None
    audit.record(
        db,
        action=audit.CARD_RESTORED,
        actor=user,
        target_table="property_cards",
        target_id=item.id,
        target_label=item.label,
        workspace_id=_card_workspace(db, item),
        changes={"status": {"before": "deprecated", "after": "draft"}},
    )
    _notify_ai_card(db, user, item, "초안으로 되살렸습니다")
    db.commit()
    db.refresh(item)
    return _card_out(db, item, access=access_of(db, user, item))


@router.post("/cards/{card_id}/deprecate", response_model=PropertyCardOut)
def deprecate(
    card_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PropertyCardOut:
    """카드를 **사용 중지**한다. 지우지 않는다 — 이 값으로 해석이 돌았을 수 있다.

    되돌릴 수 있다(`/restore`). **다만 초안으로만 돌아간다** — 틀려서 중지한 카드가
    확정 상태로 되살아나면 그 값이 조용히 다시 쓰이게 된다. 되살린 뒤에는 확정을
    한 번 더 받는다.
    """
    item = _visible_card(db, user, card_id)
    if item.status == "published":
        # 올린 사람과 같은 권한으로만 내린다. 확정된 값을 아무나 무를 수 있으면
        # 확정에 권한을 둔 뜻이 없다.
        _require_publisher(db, user, item)
    else:
        # 초안을 내리는 것은 초안을 고치는 일이다.
        permissions.require_edit(db, user, item, code="MNX-FITTING-0039")
    before = item.status
    item.status = "deprecated"
    audit.record(
        db,
        action=audit.CARD_DEPRECATED,
        actor=user,
        target_table="property_cards",
        target_id=item.id,
        target_label=item.label,
        workspace_id=_card_workspace(db, item),
        changes={"status": {"before": before, "after": "deprecated"}},
    )
    _notify_ai_card(db, user, item, "사용 중지했습니다")
    _notify_answer(db, user, item, "사용 중지됐습니다")
    db.commit()
    db.refresh(item)
    return _card_out(db, item, access=access_of(db, user, item))


@router.delete("/cards/{card_id}", status_code=204)
def remove_card(
    card_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    """**초안만 지울 수 있다.** 확정된 적이 있는 카드는 내리기만 한다."""
    item = _visible_card(db, user, card_id)
    if item.status != "draft":
        raise AppError(
            "MNX-FITTING-0008",
            "확정된 카드는 지울 수 없습니다. 내리기를 쓰세요 — "
            "이 값으로 해석이 돌았을 수 있습니다.",
            status=409,
        )
    permissions.require_edit(db, user, item, code="MNX-FITTING-0039")
    # **지워도 기록은 남는다.** 대상에 외래키를 안 건 이유가 이것이다 — 카드가
    # 사라져도 "그 카드가 있었고 누가 지웠다" 는 남아야 한다.
    audit.record(
        db,
        action=audit.CARD_DELETED,
        actor=user,
        target_table="property_cards",
        target_id=item.id,
        target_label=item.label,
        workspace_id=_card_workspace(db, item),
    )
    db.delete(item)
    db.commit()
    return Response(status_code=204)


# ── BOM 혼합 덱 — 사내 카드 우선 + 문헌 보충 (MaterialTwin 이식 2.5단계) ────────
#
# 부품표 한 벌을 한 파일로: 카드가 있는 부품은 곡선 덱(*MAT_024 등)으로, 없는
# 부품은 문헌 대표값(스칼라)으로 메꾼다. LS-DYNA 는 한 파일에 재료마다 다른
# *MAT_ 카드가 서는 것이 정상이라 텍스트 합본으로 성립한다(litdeck.combine).
# 매칭·기억·연결은 워크벤치 화면이 각 도메인 API 를 조립한다(ADR 0024).

#: 카드가 낼 형식의 우선순위 — 가장 곡선다운 것부터. 실측을 스칼라로 뭉개면
#: 카드를 만든 이유가 사라진다. 요청이 `format` 을 주면 이 목록 대신 그것 하나다.
_BOM_CARD_FORMATS = ("dyna", "dyna_viscoelastic", "dyna_elastic")


def _cards_for_material(db: Session, user: User, material_id: uuid.UUID) -> list[PropertyCard]:
    """재료의 카드 — **확정된 것 먼저**, 같은 상태면 최근 것 먼저. 가시성은 재료로 판정."""
    _visible_material(db, user, material_id)
    rows = list(
        db.scalars(
            select(PropertyCard)
            .where(PropertyCard.material_id == material_id)
            .where(PropertyCard.status != "deprecated")
            .order_by(PropertyCard.updated_at.desc())
        )
    )
    rows.sort(key=lambda one: 0 if one.status == "published" else 1)
    return rows


@dataclass(frozen=True)
class _Picked:
    card: PropertyCard
    deck: export.Deck
    target: export.Renderer
    fallback: deck_fallback.Kind | None


def _pick_card_deck(
    db: Session,
    user: User,
    cards_: list[PropertyCard],
    targets: Sequence[export.Renderer],
    mid: int,
    *,
    adjust: Callable[[export.Deck], export.Deck] = lambda deck: deck,
    server_chose: bool = False,
    reject_fallback: bool = False,
) -> _Picked | str:
    """카드 중 **그 형식으로 나오는 첫 것**. 없으면 첫 카드에 무엇이 빠졌는지(글자).

    `adjust` 는 판정 전에 덱을 고치는 손이다(받은 덱의 ro · e · pr — 밀도가 없던 카드가 그
    값으로 선다). `reject_fallback` 이면 소성 없이 나가는 짝은 건너뛴다 — 다른 카드에 소성 표가
    있으면 그것을 고른다.
    """
    fallen: _Picked | None = None
    for item in cards_:
        deck = adjust(replace(_deck_for_card(db, user, item.id), solver_id=mid))
        for target in targets:
            if export.missing_for(deck, target):
                continue
            kind = deck_fallback.kind(target, deck, server_chose=server_chose)
            if kind is not None and reject_fallback:
                fallen = fallen or _Picked(item, deck, target, kind)
                continue
            return _Picked(item, deck, target, kind)
    if not cards_:
        return "카드가 없는 재료입니다 — 문헌 재료면 catalog_material_id 로 주세요."
    if fallen is not None:
        return (
            f"소성 표가 없어 뺐습니다(on_missing_yield=reject) — 카드 {fallen.card.code} 는 "
            f"{fallen.target.label} 로만 나옵니다"
            + (
                "(항복 없이 인장강도를 평탄부로 지은 합성 표)"
                if fallen.fallback == "yield_from_uts"
                else ""
            )
            + ". 그대로 받으려면 on_missing_yield=elastic."
        )
    first = adjust(replace(_deck_for_card(db, user, cards_[0].id), solver_id=mid))
    return "카드로 낼 수 있는 형식이 없습니다 — " + "; ".join(
        export.missing_for(first, targets[0])
    )


def _fallback_why(
    kind: deck_fallback.Kind, target: export.Renderer, *, literature: bool, missing: str = ""
) -> str:
    """대체 보고 한 줄 — 무엇 대신 무엇으로 나갔고, 어떻게 하면 소성까지 나오나."""
    if kind == "yield_from_uts":
        return (
            "항복강도가 없어 인장강도를 소성 평탄부로 둔 완전소성 합성 표로 냈습니다"
            f"({target.label}) — 소성 개시를 과대평가합니다."
        )
    if literature:
        return (
            f"문헌 줄이라 탄성 형식({target.label})으로 냈습니다 — 소성 표가 없습니다. "
            "문헌 곡선 · 스칼라로 소성까지 내려면 「곡선 합성」(synthesize)을 켜세요."
        )
    return (
        f"소성 표가 없어 탄성 형식({target.label})으로 냈습니다"
        + (f" — 소성 형식에 빠진 것: {missing}" if missing else "")
        + "."
    )


@router.get("/materials/{material_id}/deck-readiness", response_model=DeckReadinessOut)
def deck_readiness(
    material_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DeckReadinessOut:
    """이 재료로 어느 형식이 나오나 — 카드마다 열어 보지 않고 한 번에.

    확정된 카드 먼저 대어 본다. 안 나오는 형식은 **빠진 블록마다 채울 길**을 붙인다:
    그 블록을 내는 시험 종류(부서에 등록된 것), 이어진 문헌 재료에서 채택할 수 있는
    값의 수, 사람이 적어 넣을 수 있는지.
    """
    cards.load_builtin()
    rows = _cards_for_material(db, user, material_id)
    decks = [(item, _deck_for_card(db, user, item.id)) for item in rows]
    made = readiness.assess(
        db,
        material_id=material_id,
        decks=decks,
        renderers=renderers.all_renderers(db),
    )
    return DeckReadinessOut.model_validate(made, from_attributes=True)


@router.post("/decks/bom", response_model=BomDeckOut)
def build_bom_deck(
    payload: BomDeckIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> BomDeckOut:
    """확정된 BOM 줄들 → 혼합 덱 한 파일.

    모자란 줄은 **거르지 않고 알린다**(문헌 덱과 같은 규율) — 조용히 빠진
    부품은 해석에서 갑자기 없는 재료다. MID 는 파일 안에서 유일해야 한다.
    """
    cards.load_builtin()  # 블록 단위 선언 — 없으면 mm 계가 SI 숫자로 나간다(실측)
    # 사용자 계도 받는다 — 전에는 붙박이만 찾아서 사용자 계면 「모르는 단위계」 였다.
    system = unit_systems.resolve(db, payload.units, code="MNX-FITTING-0032")

    # 솔버 — 한 파일은 한 솔버다. 요청이 형식을 주면 그것, 아니면 LS-DYNA 안에서 카드마다.
    # 형식은 **카드 내보내기와 같은 목록**(코드판 + 해석용 물성 정의)에서 찾는다 — 멈춘
    # 형식은 그 목록에 없다.
    if payload.format is not None:
        try:
            chosen = renderers.renderer_for(db, payload.format)
        except export.ExportError as exc:
            raise AppError("MNX-FITTING-0038", str(exc), status=422) from exc
        if "json" in chosen.media_type:
            raise AppError("MNX-FITTING-0038", "json 은 합칠 수 없는 형식입니다.", status=422)
        card_targets: list[export.Renderer] = [chosen]
    else:
        try:
            card_targets = [renderers.renderer_for(db, key) for key in _BOM_CARD_FORMATS]
        except export.ExportError as exc:
            raise AppError("MNX-FITTING-0038", str(exc), status=422) from exc
    family = litdeck.solver_of(card_targets[0])
    extension = card_targets[0].extension
    # **한 파일은 한 계다.** 형식이 단위를 정해 두었으면(AEDT · ANSYS 전기 …) 그 계로 —
    # 파일 이름도 그 계를 말한다.
    system = export.effective_system(card_targets[0], system)

    # 문헌 줄의 형식 — 주면 그것(문헌이 채울 수 있고 같은 솔버), 안 주면 이 솔버의 기본.
    # 문헌 값은 사내 물성 매핑을 거쳐 실린다(`shared/literature_material`).
    lit_target = _bom_literature_format(db, payload.lit_format, family)
    curve_target = _bom_curve_format(db, card_targets, family)

    seen: set[int] = set()
    for row in payload.rows:
        if not 1 <= row.mid <= export.MAX_SOLVER_ID:
            raise AppError(
                "MNX-FITTING-0033",
                f"MID {row.mid} — 1~{export.MAX_SOLVER_ID} 이어야 합니다.",
                status=422,
            )
        if row.mid in seen:
            raise AppError(
                "MNX-FITTING-0033",
                f"MID {row.mid} 가 두 번 있습니다 — 솔버는 중복 MID 를 조용히 덮습니다.",
                status=422,
            )
        seen.add(row.mid)

    rendered: list[str] = []
    skipped: list[BomDeckSkippedOut] = []
    notes: list[str] = []
    out_rows: list[BomDeckRowOut] = []
    fallbacks: list[BomDeckFallbackOut] = []
    card_count = 0
    literature_count = 0
    synthetic_count = 0
    measured_curve_count = 0
    digitized_curve_count = 0
    reject = payload.on_missing_yield == "reject"

    # **받은 덱의 값을 지킨다**(keep_deck_values, 2026-11-17) — 같은 MID 의 ro · e · pr 은 그
    # 덱의 것.
    base: dyna_base.BaseDeck | None = None
    if payload.keep_deck_values:
        if family != "dyna":
            raise AppError(
                "MNX-FITTING-0055",
                f"받은 덱의 값을 지키는 것은 LS-DYNA 덱만 됩니다 — 이 파일은 {family} 입니다.",
                status=422,
            )
        if not payload.base_deck:
            raise AppError(
                "MNX-FITTING-0055",
                "keep_deck_values 를 켰으면 base_deck 에 받는 쪽 덱(재료 카드)을 주세요.",
                status=422,
            )
        base = dyna_base.read(payload.base_deck)
        if base.skipped:
            notes.append(
                "받은 덱에서 칸 차례를 몰라 값을 안 읽은 재료 카드: " + ", ".join(base.skipped)
            )
    kept_by_mid: dict[int, dyna_base.Kept] = {}

    def adjust_for(mid: int) -> Callable[[export.Deck], export.Deck]:
        """그 MID 의 받은 덱 값을 넣는 손 — 없으면 그대로."""
        found = base.materials.get(mid) if base is not None else None
        if found is None:
            return lambda deck: deck

        def apply(deck: export.Deck) -> export.Deck:
            made = dyna_base.keep(deck, found, system)
            kept_by_mid[mid] = made
            return made.deck

        return apply

    def skip(row: BomDeckRowIn, why: str, **known: Any) -> None:
        skipped.append(BomDeckSkippedOut(mid=row.mid, name=row.name, why=why))
        out_rows.append(
            BomDeckRowOut(mid=row.mid, name=row.name, status="skipped", why=why, **known)
        )

    for row in payload.rows:
        # 줄마다 다른 형식 — 같은 솔버 안에서만.
        row_targets = card_targets
        if row.format is not None:
            try:
                override = renderers.renderer_for(db, row.format)
            except export.ExportError as refused:
                skip(row, str(refused))
                continue
            fixed = export.effective_system(override, system)
            if fixed.key != system.key:
                # 같은 솔버라도 단위가 정해진 형식(ANSYS 전기 — SI)을 다른 계의 파일에 섞으면
                # 한 파일 안에서 숫자의 계가 갈린다. 솔버는 그것을 오류로 알려 주지 않는다.
                skip(
                    row,
                    f"{override.label} 은 단위가 {fixed.label} 로 정해진 형식이라 "
                    f"이 파일의 계({system.label})와 섞을 수 없습니다.",
                )
                continue
            if litdeck.solver_of(override) != family:
                skip(
                    row,
                    f"{override.key} 는 다른 솔버의 형식입니다 — 이 파일은 {family} 입니다.",
                )
                continue
            row_targets = [override]

        if row.card_id is not None or row.material_id is not None:
            if row.card_id is not None:
                cards_ = [_visible_card(db, user, row.card_id)]
            else:
                assert row.material_id is not None
                cards_ = _cards_for_material(db, user, row.material_id)
            # 서버가 형식을 골랐는가 — 사람이 탄성 형식을 직접 고른 줄은 대체가 아니다.
            server_chose = payload.format is None and row.format is None
            picked = _pick_card_deck(
                db,
                user,
                cards_,
                row_targets,
                row.mid,
                adjust=adjust_for(row.mid),
                server_chose=server_chose,
                reject_fallback=reject,
            )
            if isinstance(picked, str):
                skip(row, picked, source="card", material_id=row.material_id)
                continue
            origin = lineage.card_origin(db, picked.card)
            known: dict[str, Any] = {
                "source": "card",
                "card_id": origin.card_id,
                "card_code": origin.card_code,
                "card_status": origin.card_status,
                "material_id": origin.material_id,
                "material_code": origin.material_code,
                "material_name": origin.material_name,
                "test_run_ids": origin.test_run_ids,
                "test_run_codes": origin.test_run_codes,
            }
            try:
                made = export.render(picked.target, picked.deck, system)
            except export.ExportError as refused:
                skip(row, str(refused), **known)
                continue
            rendered.append(made.text)
            notes.extend(made.notes)
            card_count += 1
            kept = kept_by_mid.get(row.mid)
            if kept is not None:
                notes.extend(kept.notes)
            if picked.fallback is not None:
                plastic = next(
                    (one for one in row_targets if deck_fallback.is_plastic(one)), None
                )
                fallbacks.append(
                    BomDeckFallbackOut(
                        mid=row.mid,
                        name=row.name,
                        kind=picked.fallback,
                        format=picked.target.key,
                        why=_fallback_why(
                            picked.fallback,
                            picked.target,
                            literature=False,
                            missing=", ".join(export.missing_for(picked.deck, plastic))
                            if plastic is not None
                            else "",
                        ),
                    )
                )
            out_rows.append(
                BomDeckRowOut(
                    mid=row.mid,
                    name=row.name,
                    status="rendered",
                    format=picked.target.key,
                    fallback=picked.fallback,
                    kept=kept.values if kept is not None else {},
                    **known,
                )
            )
            continue

        if row.catalog_material_id is not None:
            material = db.get(CatalogMaterial, row.catalog_material_id)
            if material is None:
                skip(row, "카탈로그에 없는 재료입니다.", source="literature")
                continue
            lit_known: dict[str, Any] = {
                "source": "literature",
                "catalog_material_id": material.id,
                "catalog_material_name": material.name,
            }
            lit_row_target = curve_target if row.synthesize else lit_target
            # **고무는 곡선 대신 초탄성**(2026-10-13) — 항복 = 인장강도의 탄소성 곡선은 고무의
            # 물리가 아니다. 문헌 초탄성 벌이 있으면 그것, 없으면 E 에서 Neo-Hookean
            # (`litdeck`).
            if row.synthesize and litdeck.is_rubber(material):
                rubber_target = litdeck.default_hyperelastic_format(db, family)
                if rubber_target is not None:
                    lit_row_target = rubber_target
                    notes.append(
                        f"{row.name}: 고무라 곡선 대신 초탄성 형식({rubber_target.label})으로 "
                        "냈습니다."
                    )
            if lit_row_target is None:
                skip(
                    row,
                    f"이 파일의 솔버({family})에는 "
                    + ("곡선을 합성해 낼 " if row.synthesize else "문헌 재료를 낼 ")
                    + "형식이 없습니다 — 문헌 값이 채울 수 있는 물성만 요구하는 "
                    "형식이 있어야 합니다(사용 중단된 형식은 안 씁니다).",
                    **lit_known,
                )
                continue
            # **사내 물성 매핑을 거친다** — 반영했다면 적혔을 선언 물성을 선언 카드의
            # 조립기로 짓는다(저장은 안 한다). 곡선 합성도 그 조립기의 것이다.
            deck_or_why = litdeck.literature_deck(
                db, material, row.mid, synthesize=row.synthesize, target=lit_row_target
            )
            if isinstance(deck_or_why, str):
                skip(row, deck_or_why, **lit_known)
                continue
            lit_deck = adjust_for(row.mid)(deck_or_why)
            missing = export.missing_for(lit_deck, lit_row_target)
            if missing:
                skip(row, "문헌값이 모자랍니다: " + ", ".join(missing), **lit_known)
                continue
            # 문헌 줄의 형식은 사람이 `lit_format` 으로 주지 않았으면 서버가 고른 것이다.
            lit_fallback = deck_fallback.kind(
                lit_row_target,
                lit_deck,
                server_chose=payload.lit_format is None and not row.synthesize,
            )
            if lit_fallback is not None and reject:
                skip(
                    row,
                    "소성 표가 없어 뺐습니다(on_missing_yield=reject) — "
                    + _fallback_why(lit_fallback, lit_row_target, literature=True)
                    + " 그대로 받으려면 on_missing_yield=elastic.",
                    **lit_known,
                )
                continue
            try:
                made = export.render(lit_row_target, lit_deck, system)
            except export.ExportError as refused:
                skip(row, str(refused), **lit_known)
                continue
            rendered.append(made.text)
            notes.extend(made.notes)
            kept = kept_by_mid.get(row.mid)
            if kept is not None:
                notes.extend(kept.notes)
            # 곡선이 어디서 왔는지로 센다 — 「곡선 합성」 을 켠 줄이라도 문헌의 잰 곡선을
            # 썼으면 합성이 아니다(2026-11-08).
            curve = litdeck.curve_origin(lit_deck)
            if curve == "synthetic":
                synthetic_count += 1
            elif curve == "digitized":
                digitized_curve_count += 1
            elif curve in ("measured", "fitted"):
                measured_curve_count += 1
            else:
                literature_count += 1
            if lit_fallback is not None:
                fallbacks.append(
                    BomDeckFallbackOut(
                        mid=row.mid,
                        name=row.name,
                        kind=lit_fallback,
                        format=lit_row_target.key,
                        why=_fallback_why(lit_fallback, lit_row_target, literature=True),
                    )
                )
            out_rows.append(
                BomDeckRowOut(
                    mid=row.mid,
                    name=row.name,
                    status="rendered",
                    format=lit_row_target.key,
                    curve_origin=curve,
                    fallback=lit_fallback,
                    kept=kept.values if kept is not None else {},
                    **lit_known,
                )
            )
            continue

        skip(row, "매칭이 확정되지 않았습니다.")

    if not rendered:
        # **이유를 함께 싣는다.** 「건너뛴 이유를 보세요」 라고 말하면서 그 이유를
        # 안 주면 볼 곳이 없다 — 화면은 다른 자리에서 보여 주지만 API 로 부르는
        # 쪽(MCP·스크립트)에는 아무것도 안 남았다(실측 2026-09-10).
        raise AppError(
            "MNX-FITTING-0034",
            "덱에 실을 수 있는 부품이 없습니다 — 건너뛴 이유를 보세요.",
            status=422,
            details={
                "skipped": [one.model_dump(mode="json") for one in skipped],
                "rows": [one.model_dump(mode="json") for one in out_rows],
            },
        )
    if base is not None:
        # 받은 덱에 없는 MID — 그 줄은 MatNexus 값으로 나갔다. 말없이 두면 지켰다고 믿는다.
        absent = [one.mid for one in out_rows if one.status == "rendered" and not one.kept]
        if absent:
            notes.append(
                "받은 덱에 없거나 값을 못 읽은 MID 라 MatNexus 의 ro · e · pr 로 냈습니다: "
                + ", ".join(str(one) for one in absent)
            )
    return BomDeckOut(
        text=litdeck.combine_family(rendered, family),
        filename=f"bom_deck_{system.key}.{extension}",
        format_family=family,
        skipped=skipped,
        notes=notes,
        card_count=card_count,
        literature_count=literature_count,
        synthetic_count=synthetic_count,
        measured_curve_count=measured_curve_count,
        digitized_curve_count=digitized_curve_count,
        literature_format=lit_target.key if lit_target else None,
        rows=out_rows,
        fallbacks=fallbacks,
    )


def _bom_literature_format(
    db: Session, requested: str | None, family: str
) -> export.Renderer | None:
    """BOM 의 문헌 줄에 쓸 형식. 주면 그것 — 문헌이 채울 수 있고 같은 솔버여야 한다."""
    if requested is None:
        return litdeck.default_literature_format(db, family)
    try:
        target = litdeck.find_format(db, requested)
    except export.ExportError as exc:
        raise AppError("MNX-FITTING-0038", str(exc), status=422) from exc
    if not litdeck.takes_literature(target):
        known = ", ".join(one.key for one in litdeck.literature_formats(db))
        raise AppError(
            "MNX-FITTING-0031",
            f"문헌 재료에 쓸 수 없는 형식입니다: {requested} — 문헌이 채우지 못하는 물성"
            f"(곡선 등)을 요구합니다. 있는 것: {known}",
            status=422,
        )
    if litdeck.solver_of(target) != family:
        raise AppError(
            "MNX-FITTING-0031",
            f"{requested} 는 다른 솔버의 형식입니다 — 이 파일은 {family} 입니다.",
            status=422,
        )
    return target


def _bom_curve_format(
    db: Session, card_targets: list[export.Renderer], family: str
) -> export.Renderer | None:
    """합성 곡선 줄에 쓸 형식 — 카드 형식이 곡선 형식이면 그것, 아니면 이 솔버의 곡선 기본.

    전에는 `dyna`(*MAT_024)로 박혀 있어서 다른 솔버 파일에서는 합성 줄이 못 섰다.
    """
    for one in card_targets:
        if litdeck.takes_literature(one, synthesize=True) and any(
            need.block == litdeck.SYNTHETIC_BLOCK for need in one.needs
        ):
            return one
    return litdeck.default_literature_format(db, family, curve=True)


# ── 카드 항목란을 화면에서 정의한다 (ADR 0033) ────────────────────────────────


def _block_out(db: Session, row: CardBlock) -> CardBlockOut:
    return CardBlockOut(
        id=row.id,
        key=row.key,
        label=row.label,
        help=row.help or "",
        produces=[CardSlotIn(**one) for one in row.produces or []],
        rows=[CardSlotIn(**one) for one in row.rows or []],
        sort_order=row.sort_order,
        kind_priority=row.kind_priority,
        curve_x=row.curve_x,
        curve_y=row.curve_y,
        from_tests=list(row.from_tests or []),
        measured=row.measured,
        cross_orientation=row.cross_orientation,
        version=row.version,
        enabled=row.enabled,
        installed=row.key in cards.installed(),
        card_count=blocks.cards_using(db, row),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("/block-definitions", response_model=list[CardBlockOut])
def list_block_definitions(
    user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[CardBlockOut]:
    """**표에서 만든** 항목란만. 내장 12개는 여기 없다 — `/fitting/blocks` 가 둘을
    합쳐 보여 준다(화면이 카드를 그리는 쪽은 그것을 본다).

    보는 것은 누구나. 만들고 고치는 것은 시스템 관리자다(ADR 0033 D3).
    """
    rows = db.scalars(select(CardBlock).order_by(CardBlock.sort_order, CardBlock.key)).all()
    return [_block_out(db, row) for row in rows]


def _audit_block(db: Session, user: User, row: CardBlock, *, made: bool) -> None:
    """카드 항목란을 **사람이 아닌 것이** 저장했으면 남긴다(2026-09-30).

    항목란은 전 부서 카드의 모양이고, 한 번 값이 담기면 키를 못 바꾼다 — 누가(무엇이)
    만들었는지가 남아야 한다."""
    audit.record_by_client(
        db,
        action=audit.CARD_BLOCK_SAVED_BY_CLIENT,
        actor=user,
        target_table="card_blocks",
        target_id=row.id,
        target_label=f"{row.label} ({row.key})",
        changes={"created": made, "version": row.version},
    )


@router.post("/block-definitions", response_model=CardBlockOut, status_code=201)
def create_block_definition(
    payload: CardBlockCreate,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> CardBlockOut:
    """새 항목란. **시스템 관리자만** — 덱 구조까지 흘러가고 전 부서가 공유한다.

    만든 즉시 레지스트리에 얹혀, 계산식 편집기의 「넣을 블록」 목록과 카드 화면에
    바로 나온다. 배포를 안 기다린다.
    """
    row = blocks.create(db, payload.model_dump(), user)
    _audit_block(db, user, row, made=True)
    db.commit()
    db.refresh(row)
    # **저장과 얹기를 같은 요청에서 한다.** 기동 때만 얹으면 만든 사람이 재시작을
    # 기다려야 하고, 그러면 「배포 없이」 라고 말할 수 없다(계산식과 같은 자리).
    blocks.sync(db)
    return _block_out(db, row)


@router.patch("/block-definitions/{block_id}", response_model=CardBlockOut)
def update_block_definition(
    block_id: uuid.UUID,
    payload: CardBlockUpdate,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> CardBlockOut:
    """고친다. **담기는 모양이 달라지면 판이 오른다** — 이름·설명은 안 올린다.

    **옛 카드의 값은 안 바뀐다.** 슬롯을 지워도 이미 저장된 카드는 그 값을 그대로
    들고 있고, 선언이 사라진 값은 화면에 안 뜰 뿐이다.
    """
    row = blocks.get(db, block_id)
    blocks.update(db, row, payload.model_dump(exclude_unset=True))
    _audit_block(db, user, row, made=False)
    db.commit()
    db.refresh(row)
    blocks.sync(db)
    return _block_out(db, row)


@router.delete("/block-definitions/{block_id}", status_code=204)
def delete_block_definition(
    block_id: uuid.UUID,
    user: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> Response:
    """지운다. **카드가 담고 있으면 못 지운다** — 대신 끈다.

    지우면 그 카드의 값이 「모르는 블록」이 되어 덱에서 조용히 빠진다. 끄면 선언만
    빠지고 값은 남는다.
    """
    row = blocks.get(db, block_id)
    blocks.delete(db, row)
    db.commit()
    blocks.sync(db)
    return Response(status_code=204)
