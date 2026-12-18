"""통계 — 재료 단위 물성과 앙상블 곡선.

**화면은 늘 최신을 본다. 저장은 사람이 명시적으로 한다**(ADR 0007 과 같은 모델).
시험이 하나 더 붙으면 평균이 달라지는데, 어제 보고서에 적은 값은 어제의 표본으로
나온 것이다. 그래서 조회는 매번 계산하고, 남겨야 할 때만 `EnsembleResult` 를 만든다.

**아무것도 버리지 않는다.** 이상치는 후보로 표시하고, 채택되지 않아 빠진 시험은
몇 건인지 말한다 — 조용히 빼면 n 이 왜 그 수인지 알 수 없다.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import asdict
from statistics import fmean, stdev
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, func, select, true
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.modules.accounts.models import User
from app.modules.commissions.models import Commission
from app.modules.fitting.models import (
    REMARK_PUBLISH_REQUESTED,
    PropertyCard,
    PropertyCardRemark,
)
from app.modules.materials.models import Material, Sample, Specimen
from app.modules.pipelines.models import PipelineConnector, PipelineInboxItem
from app.modules.statistics import analysis, services
from app.modules.statistics.models import EnsembleResult
from app.modules.statistics.schemas import (
    AnalysisCoverageOut,
    AnalysisDistributionOut,
    AnalysisScalarOut,
    AnalysisSpecGapOut,
    AnalysisTrendOut,
    CardItemCellOut,
    CardItemRowsOut,
    CardItemSummaryOut,
    CompareCellOut,
    CompareMaterialOut,
    CompareOut,
    CurveStatsOut,
    DistributableKeyOut,
    DistributionCandidateOut,
    DistributionGroupOut,
    DistributionReportOut,
    DivisionOverviewOut,
    DivisionTallyOut,
    EmpiricalOut,
    EnsembleResultOut,
    EnsembleSaveRequest,
    GroupOut,
    MaterialChoiceOut,
    MaterialStatisticsOut,
    MemberCurveOut,
    ObservationOut,
    OpsWarningsOut,
    OutlierOut,
    OverviewOut,
    ScalarStatsOut,
    SpecGapOut,
    SpreadOut,
    TallyOut,
    TrendPointOut,
    TrendSeriesOut,
    YearTallyOut,
)
from app.modules.tests.models import TestRun, TestType
from app.modules.workspaces.models import WorkspaceMember
from app.shared import (
    alias_candidates,
    commission_due,
    curvedata,
    ops,
    pagination,
    permissions,
)
from app.shared import divisions as divisions_order
from app.shared.auth import current_user
from app.shared.errors import AppError, NotFound
from matcore import cards, distributions, fitting, statistics

router = APIRouter(prefix="/statistics", tags=["statistics"])


def _group_out(
    db: Session,
    group: services.Group,
    *,
    threshold: float,
    siblings: Sequence[services.Group] = (),
) -> GroupOut:
    """묶음 하나의 응답. `siblings` 는 같은 재료의 다른 묶음들 — 같은 시험 종류 · 방향에 다른
    온도의 묶음이 있으면 노트가 그것을 말한다."""
    notes = [*services.setting_warnings(group), *services.sample_warnings(db, group)]
    others = [
        one.temperature_k
        for one in siblings
        if one is not group
        and one.test_type.id == group.test_type.id
        and one.orientation == group.orientation
    ]
    if others:
        # **온도가 다른 시험은 따로 묶었다**(2026-11-15) — 한 평균에 섞지 않는다. 다른 묶음이
        # 있다는 것을 말하지 않으면 n 이 왜 줄었는지 모른다.
        notes.append(
            f"시험 온도가 다른 시험은 따로 묶었습니다 — 이 묶음: "
            f"{services.temperature_text(group.temperature_k)}, 다른 묶음: "
            + ", ".join(services.temperature_text(one) for one in others)
            + "."
        )
    stale = services.stale_note(db, group)
    if stale:
        notes.append(stale)
    curve = None
    # **1건이어도 곡선은 낸다.** 그 한 곡선이 곧 대표다 — 평균을 낼 상대가
    # 없다는 것과 그릴 곡선이 없다는 것은 다르다. `curve_table` 이 1건을
    # 따로 다루고, 응답의 `sample_count` 와 안내가 그 사실을 말한다.
    if group.members:
        # **격자가 맞는 축을 고른다.** 레시피가 어느 축에서 재샘플했는지에 따라
        # 공칭이 맞을 수도 진소성이 맞을 수도 있다. 하나만 보고 포기하면
        # "적합은 되는데 곡선은 안 보인다" 가 된다 — 실제로 그렇게 나왔다.
        #
        # 정렬을 대신 하는 것이 아니라 **볼 축을 고르는 것**이다(ADR 0008).
        # 어느 축으로 그렸는지는 응답에 그대로 실린다.
        attempted: list[str] = []
        for x, y in services.axis_candidates(db, group):
            curve, curve_notes = services.curve_table(db, group, x=x, y=y)
            if curve is not None:
                # **성공한 곡선의 근거도 남긴다.** 전에는 실패했을 때만 이유를
                # 실었는데, 그러면 "이 곡선이 무엇인가"(시편 1개의 것인지,
                # 공통 구간이 어디까지인지)가 통째로 사라진다.
                notes.extend(curve_notes)
                break
            attempted.extend(curve_notes)
        if curve is None:
            notes.extend(attempted)
    if group.skipped_unadopted:
        notes.append(
            f"채택되지 않은 시험 {group.skipped_unadopted}건은 빠졌습니다. "
            f"처리한 뒤 결과 탭에서 채택하면 여기에 들어옵니다."
        )
    if group.held:
        notes.append(
            f"물성 사용 보류 중인 시험 {group.held}건은 뺐습니다 — 자료 관리자가 보류를 풀면 "
            "다시 "
            "들어옵니다."
        )
    if group.duplicates:
        # **같은 측정이 두 번 셀 수 있다**(VOC 54) — 막지 않고 말한다. 고르는 것은 사람이다.
        notes.append(
            f"같은 지문(값이 같은 곡선)을 채택한 시험 {group.duplicates}건을 빼고 셌습니다 — "
            "먼저 등록한 시험 하나만 남겼습니다."
            if group.unique
            else f"앞 시험과 같은 지문(값이 같은 곡선)을 채택한 시험이 {group.duplicates}건 "
            "있습니다 — 같은 측정이 두 번 셀 수 있습니다. 「같은 지문은 하나로」 로 한 번만 "
            "셀 수 있습니다."
        )
    if len(group.members) == 0:
        # **왜 비었는지 말한다.** 채택이 무엇인지 모르는 사람에게는 빈 화면이
        # 고장으로 보인다.
        notes.append(
            "채택된 시험이 없습니다. 시험 상세의 '처리' 탭에서 돌려 보고 저장한 뒤 "
            "'채택' 을 누르면 그 값이 이 재료의 물성이 됩니다."
        )
    elif len(group.members) == 1:
        # 값은 위에 나온다(시편 1개의 값). 여기서는 **무엇이 아직 없는지**를 적는다.
        notes.append(
            "시험 1건이라 아래는 그 시편의 값이고 흩어짐이 없습니다 — "
            "재료의 물성이라고 하려면 여러 번 재야 합니다. "
            "곡선은 그 시편의 곡선을 그대로 씁니다. "
            "2건부터 평균이, 3건부터 변동계수와 이상치가 나옵니다."
        )
    elif len(group.members) < statistics.MIN_FOR_SPREAD:
        # **화면에 뜨는 것과 안내가 어긋나면 안 된다.** 전에는 "변동계수를 내지
        # 않았습니다" 라고 적어 놓고 CV 열에는 값이 떠 있었다 — 커널은 2건부터
        # CV 를 내고, 막는 것은 이상치뿐이다.
        notes.append(
            f"시험이 {len(group.members)}건이라 이상치는 가려내지 않았습니다 "
            f"— {statistics.MIN_FOR_SPREAD}건부터 뜻이 생깁니다. "
            f"변동계수도 두 점 사이의 차이일 뿐이라 크게 흔들립니다."
        )

    # **1건이어도 값은 낸다.** 전에는 2건 미만이면 표를 통째로 비웠는데, 그러면
    # 처리하고 채택까지 한 사람이 빈 카드를 본다.
    scalars = services.scalar_table(group, threshold=threshold) if group.members else []
    # **적합이 읽는 열이 있는가.** 종류 이름이 아니라 채택 결과의 열로 판단한다 —
    # 경화식은 진소성변형률·진응력을, 유변 식은 전단율·점도를 맞춘다. 어느 축인지는
    # 등록된 식이 알고(`Family.x_column`), 그중 하나라도 이 묶음의 열에 있으면 된다.
    # 전에는 진소성변형률·진응력을 상수로 들고 있어서 레오미터 묶음이 「적합 불가」 였다.
    fitting.load_builtin()
    cards.load_builtin()
    present: set[str] = set()
    for member in group.members:
        present.update(member.result.columns)
    fit_blocks = [
        spec.key
        for spec in cards.list_blocks()
        if any(
            item.block == spec.key and {item.x_column, item.y_column} <= present
            for item in fitting.FAMILIES.values()
        )
    ]
    fittable = bool(fit_blocks)
    return GroupOut(
        test_type_key=group.test_type.key,
        test_type_label=group.test_type.label,
        orientation=group.orientation,
        temperature_k=group.temperature_k,
        fittable=fittable,
        fit_blocks=fit_blocks,
        sample_count=len(group.members),
        skipped_unadopted=group.skipped_unadopted,
        duplicate_count=group.duplicates,
        unique=group.unique,
        test_run_ids=[member.run.id for member in group.members],
        record_names=[member.run.record_name for member in group.members],
        scalars=[
            ScalarStatsOut(
                **{key: value for key, value in row.items() if key != "outliers"},
                outliers=[OutlierOut(**item) for item in row["outliers"]],
            )
            for row in scalars
        ],
        curve=(
            CurveStatsOut(
                **curve,
                # **대표만 그리면 그것이 적절한지 알 수 없다.** 축은 대표 곡선의
                # 것을 그대로 쓴다 — 다른 축을 겹쳐 놓으면 그림이 거짓말을 한다.
                members=[
                    MemberCurveOut(
                        test_run_id=run.id, record_name=run.record_name, points=points
                    )
                    for run, points in services.member_curves(
                        db, group, x=curve["x"], y=curve["y"]
                    )
                ],
            )
            if curve
            else None
        ),
        notes=notes,
    )


@router.get("/materials/{material_id}", response_model=MaterialStatisticsOut)
def material_statistics(
    material_id: uuid.UUID,
    threshold: float = Query(default=statistics.DEFAULT_OUTLIER_THRESHOLD, gt=0, le=20),
    unique: bool = Query(
        default=False, description="같은 지문의 곡선은 먼저 등록한 시험 하나만 센다(VOC 54)."
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> MaterialStatisticsOut:
    """이 재료의 물성. **묶음은 시험종류 + 방향 + 시험 온도다.**

    인장은 압연 방향에 따라 물성이 다르다 — MD 와 TD 를 한 통계로 묶으면 CV 가
    크게 나오는데 그것은 산포가 아니라 다른 것을 섞은 것이다. 온도도 같다(2026-11-15).
    """
    material, groups = services.groups_for_material(db, user, material_id, unique=unique)
    return MaterialStatisticsOut(
        material_id=material.id,
        material_name=material.record_name,
        groups=[
            _group_out(db, group, threshold=threshold, siblings=groups) for group in groups
        ],
    )


@router.post("/ensembles", response_model=EnsembleResultOut, status_code=201)
def save_ensemble(
    payload: EnsembleSaveRequest,
    threshold: float = Query(default=statistics.DEFAULT_OUTLIER_THRESHOLD, gt=0, le=20),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> EnsembleResultOut:
    """이 묶음의 통계를 남긴다. **불변이다** — 다시 저장하면 새 행이 생긴다.

    쓴 시험과 그때 채택돼 있던 결과를 함께 박아 둔다. 나중에 시험이 늘거나 채택이
    바뀌어도 이 값은 그대로다 — 그러지 않으면 "이 평균이 어디서 나왔나" 를 답할 수
    없고, 그 숫자는 근거가 없다.
    """
    material, groups = services.groups_for_material(db, user, payload.material_id)
    group = services.pick_group(
        groups,
        payload.test_type_key,
        payload.orientation,
        services.requested_temperature(payload),
    )
    if group is None:
        raise NotFound("MNX-STATISTICS-0001", "그 묶음을 찾을 수 없습니다.")
    if len(group.members) < statistics.MIN_SAMPLES:
        raise AppError(
            "MNX-STATISTICS-0002",
            f"채택된 시험이 {len(group.members)}건입니다. "
            f"{statistics.MIN_SAMPLES}건 이상이어야 통계를 남길 수 있습니다.",
            status=422,
        )

    # 화면과 같은 노트를 남긴다 — 같은 종류 · 방향에 다른 온도의 묶음이 있었다는 것까지.
    out = _group_out(db, group, threshold=threshold, siblings=groups)
    item = EnsembleResult(
        material_id=material.id,
        test_type_id=group.test_type.id,
        orientation=group.orientation,
        # **시험 온도는 묶음 열쇠라 칸에 둔다**(2026-11-15). v1.337.0 은 `curve` 안에 두었다.
        temperature_k=group.temperature_k,
        sample_count=len(group.members),
        test_run_ids=[str(member.run.id) for member in group.members],
        result_ids=[str(member.result.id) for member in group.members],
        scalars=[row.model_dump(mode="json") for row in out.scalars],
        curve=out.curve.model_dump(mode="json") if out.curve else {},
        notes=out.notes,
        created_by_id=user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return EnsembleResultOut(
        id=item.id,
        material_id=item.material_id,
        test_type_key=group.test_type.key,
        orientation=item.orientation,
        temperature_k=_ensemble_temperature(item),
        sample_count=item.sample_count,
        test_run_ids=[uuid.UUID(value) for value in item.test_run_ids],
        created_at=item.created_at,
    )


@router.get("/ensembles", response_model=list[EnsembleResultOut])
def list_ensembles(
    material_id: uuid.UUID = Query(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[EnsembleResultOut]:
    services.groups_for_material(db, user, material_id)  # 가시성 판정
    items = db.scalars(
        select(EnsembleResult)
        .where(EnsembleResult.material_id == material_id)
        .order_by(EnsembleResult.created_at.desc())
    )
    types = {item.id: item for item in db.scalars(select(TestType))}
    return [
        EnsembleResultOut(
            id=item.id,
            material_id=item.material_id,
            test_type_key=types[item.test_type_id].key if item.test_type_id in types else "?",
            orientation=item.orientation,
            temperature_k=_ensemble_temperature(item),
            sample_count=item.sample_count,
            test_run_ids=[uuid.UUID(value) for value in item.test_run_ids],
            created_at=item.created_at,
        )
        for item in items
    ]


def _ensemble_temperature(item: EnsembleResult) -> float | None:
    """남긴 통계의 시험 온도(K) — **칸을 먼저 본다.** 칸이 비었을 때만 v1.337.0 이 `curve` 안에
    두던 키를 읽는다(마이그레이션 `b8d4f2a6c913` 이 옮겨 담았으니 대개 칸에 있다)."""
    if item.temperature_k is not None:
        return float(item.temperature_k)
    value = (item.curve or {}).get("temperature_k")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


# --- 분포 ------------------------------------------------------------------
#
# **흩어짐이 얼마나 큰지와 어떤 모양인지는 다른 물음이다.** 위쪽이 평균·SD·CV 를
# 내고 여기가 모양을 묻는다. 설계가 실제로 알고 싶은 것은 대개 "하위 5% 가
# 얼마인가" 인데, 그 답은 같은 평균·같은 SD 에서도 모양에 따라 달라진다.


def _find_group(
    db: Session,
    user: User,
    material_id: uuid.UUID,
    test_type_key: str,
    orientation: str,
    temperature: str | None = None,
) -> tuple[object, services.Group]:
    material, groups = services.groups_for_material(db, user, material_id)
    group = services.pick_group(
        groups, test_type_key, orientation, services.temperature_query(temperature)
    )
    if group is None:
        raise NotFound("MNX-STATISTICS-0001", "그 묶음을 찾을 수 없습니다.")
    return material, group


@router.get("/materials/{material_id}/distributable", response_model=list[DistributableKeyOut])
def distributable(
    material_id: uuid.UUID,
    test_type_key: str = Query(...),
    orientation: str = Query(...),
    temperature_k: str | None = Query(
        default=None,
        description="어느 온도 묶음인가(K, ±2 K). 'none' 이면 온도 미기재 묶음. 안 주면 "
        "그 방향의 묶음이 하나일 때만 받는다(둘 이상이면 422).",
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[DistributableKeyOut]:
    """분포를 물어볼 수 있는 항목 목록.

    **값이 몇 개인지 함께 준다.** 화면이 미리 "이 항목은 5개뿐입니다" 를 말할 수
    있어야 한다 — 눌러 보고 나서 "모자랍니다" 를 받으면 무엇이 문제인지 알기
    어렵다(잠그는 이유를 함께 보이는 것, 시험 종류 편집과 같은 태도다).
    """
    _material, group = _find_group(
        db, user, material_id, test_type_key, orientation, temperature_k
    )
    out: list[DistributableKeyOut] = []
    for key in services.distributable_keys(group):
        values, _labels, label, unit = services.scalar_values(group, key)
        out.append(
            DistributableKeyOut(
                key=key,
                label=label,
                si_unit=unit,
                count=sum(1 for value in values if value is not None),
            )
        )
    return out


@router.get("/materials/{material_id}/distributions", response_model=DistributionReportOut)
def distribution_report(
    material_id: uuid.UUID,
    test_type_key: str = Query(...),
    orientation: str = Query(...),
    scalar_key: str = Query(...),
    temperature_k: str | None = Query(
        default=None,
        description="어느 온도 묶음인가(K, ±2 K). 'none' 이면 온도 미기재 묶음. 안 주면 "
        "그 방향의 묶음이 하나일 때만 받는다(둘 이상이면 422).",
    ),
    bootstrap: int = Query(default=distributions.BOOTSTRAP, ge=0, le=2000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DistributionReportOut:
    """정규·로그정규·와이블을 나란히 맞춘다. **고르지 않고 견줘 준다.**

    경화식과 같은 태도다(ADR 0009) — 1등만 돌려주면 2등과 얼마나 갈렸는지가
    사라지고, 그 차이가 작을 때는 데이터가 정한 것이 아니라 우리가 정한 것이 된다.

    `bootstrap` 을 낮추면 빨라지는 대신 p 값이 거칠어진다. 0 이면 p 를 안 낸다 —
    **화면을 넘기며 훑을 때** 쓰라고 열어 둔다. 기본값은 999 다.
    """
    _material, group = _find_group(
        db, user, material_id, test_type_key, orientation, temperature_k
    )
    values, labels, label, unit = services.scalar_values(group, scalar_key)
    if not any(value is not None for value in values):
        raise NotFound(
            "MNX-STATISTICS-0003",
            f"'{scalar_key}' 값을 가진 시험이 이 묶음에 없습니다.",
        )

    try:
        report = distributions.fit_all(values, bootstrap=bootstrap)
    except distributions.DistributionError as caught:
        raise AppError("MNX-STATISTICS-0004", str(caught), status=422) from caught

    return DistributionReportOut(
        material_id=material_id,
        test_type_key=test_type_key,
        orientation=orientation,
        temperature_k=group.temperature_k,
        scalar_key=scalar_key,
        scalar_label=label,
        si_unit=unit,
        count=report.count,
        observations=[
            ObservationOut(
                specimen_label=labels[item.index], status=item.status, value=item.value
            )
            for item in report.observations
        ],
        candidates=[
            DistributionCandidateOut(
                key=item.key,
                label=item.label,
                status=item.status,
                reason=item.reason,
                parameters=list(item.parameters),
                parameter_names=list(item.parameter_names),
                parameter_labels=list(item.parameter_labels),
                log_likelihood=item.log_likelihood,
                aicc=item.aicc,
                delta_aicc=item.delta_aicc,
                anderson_darling=item.anderson_darling,
                p_value=item.p_value,
                quantiles=item.quantiles,
            )
            for item in report.candidates
        ],
        best=report.best,
        empirical=(
            None if report.empirical is None else EmpiricalOut(**asdict(report.empirical))
        ),
        notes=list(report.notes),
    )


# --- 요약 ------------------------------------------------------------------
#
# **세는 일을 서버가 한다.** 목록 엔드포인트만 있으면 화면이 재료 94개를 세려고
# 94행을 받게 된다. 홈은 매일 열리는 화면이라 그 비용이 매일 든다.


def _tally(rows: Sequence[Any]) -> list[TallyOut]:
    return [TallyOut(key=str(key), label=str(key), count=int(count)) for key, count in rows]


# --- 물성 분석 -------------------------------------------------------------------
#
# 다섯 화면이 **같은 관측 하나**(`analysis.collect`)를 다르게 접는다. 각자 질의를
# 쓰면 「비교의 인장강도」 와 「분포의 인장강도」 가 다른 수를 말하는 날이 온다.


def _scalars(collected: analysis.Collected) -> list[AnalysisScalarOut]:
    return [
        AnalysisScalarOut(**one) for one in analysis.scalar_catalog(collected.observations)
    ]


def _spread_out(found: analysis.Spread | None) -> SpreadOut | None:
    return None if found is None else SpreadOut(**asdict(found))


def _pick_scalar(collected: analysis.Collected, wanted: str | None) -> str | None:
    """고른 항목. 안 고르면 **가장 많은 것** — 빈 화면으로 시작하지 않는다."""
    catalog = analysis.scalar_catalog(collected.observations)
    if wanted and any(one["key"] == wanted for one in catalog):
        return wanted
    return str(catalog[0]["key"]) if catalog else None


def _pick_scalars(collected: analysis.Collected, wanted: list[str]) -> list[AnalysisScalarOut]:
    """고른 항목들. **차례는 목록의 차례** — 화면이 고른 순서대로 열을 세우면
    같은 조합을 다시 골랐을 때 열이 뒤바뀐다. 안 고르면 가장 많은 하나."""
    catalog = [
        AnalysisScalarOut(**one) for one in analysis.scalar_catalog(collected.observations)
    ]
    if not catalog:
        return []
    picked = [one for one in catalog if one.key in set(wanted)]
    return picked or catalog[:1]


@router.get("/analysis/compare", response_model=CompareOut)
def analysis_compare(
    material_ids: list[uuid.UUID] = Query(default=[]),
    unique: bool = Query(
        default=False, description="같은 지문의 곡선은 먼저 등록한 시험 하나만 센다(VOC 54)."
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CompareOut:
    """재료 몇 개를 나란히. **항목이 열, 재료가 행이다.**

    안 고르면 빈 표를 준다 — 전체를 자동으로 세우면 94개짜리 표가 나온다.
    """
    collected = analysis.collect(db, user, material_ids=material_ids, unique=unique)
    by_material: dict[uuid.UUID, dict[str, list[analysis.Observation]]] = {}
    names: dict[uuid.UUID, tuple[str, str]] = {}
    for one in collected.observations:
        names[one.material_id] = (one.material_name, one.family)
        by_material.setdefault(one.material_id, {}).setdefault(one.scalar_key, []).append(one)

    materials = []
    for material_id, per_scalar in by_material.items():
        name, family = names[material_id]
        cells = []
        for key, items in per_scalar.items():
            values = [one.value for one in items]
            cells.append(
                CompareCellOut(
                    scalar_key=key,
                    scalar_label=items[0].scalar_label,
                    si_unit=items[0].si_unit,
                    count=len(values),
                    mean=fmean(values),
                    # **1건이면 흩어짐이 없다** — 0 은 「완벽히 일정」 으로 읽힌다.
                    sample_sd=stdev(values) if len(values) > 1 else None,
                    minimum=min(values),
                    maximum=max(values),
                )
            )
        materials.append(
            CompareMaterialOut(
                material_id=material_id,
                material_name=name,
                family=family,
                scalars=sorted(cells, key=lambda one: one.scalar_label),
            )
        )
    return CompareOut(
        materials=sorted(materials, key=lambda one: one.material_name),
        scalars=_scalars(collected),
        skipped_unadopted=collected.skipped_unadopted,
        duplicate_count=collected.duplicates,
        entered_count=collected.entered,
    )


@router.get("/analysis/materials", response_model=list[MaterialChoiceOut])
def analysis_materials(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[MaterialChoiceOut]:
    """비교에 담을 수 있는 재료 — **채택된 물성이 있는 것만.**

    전체 목록에서 고르게 하면 물성이 없는 재료를 담고 빈 줄을 본다.
    """
    collected = analysis.collect(db, user)
    return [
        MaterialChoiceOut(**one) for one in analysis.material_choices(collected.observations)
    ]


@router.get("/analysis/distribution", response_model=AnalysisDistributionOut)
def analysis_distribution(
    scalar: list[str] = Query(default=[]),
    group_by: str = Query(default="family", pattern="^(family|category)$"),
    unique: bool = Query(
        default=False, description="같은 지문의 곡선은 먼저 등록한 시험 하나만 센다(VOC 54)."
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AnalysisDistributionOut:
    """재료군·분류별 흩어짐. **이상치가 곧 재시험 후보다.**

    항목을 여럿 고르면 **열이 여럿**이 된다 — 「인장강도와 탄성계수가 같은 분류에서
    어떻게 흩어지나」 를 한 표에서 본다. 사업부는 여기 없다: 흩어짐은 재료의 성질이지
    누가 쟀는가의 성질이 아니다(사업부별 건수는 홈에 있다).
    """
    collected = analysis.collect(db, user, unique=unique)
    picked = _pick_scalars(collected, scalar)
    keys = [one.key for one in picked]

    buckets: dict[str, dict[str, list[float]]] = {}
    for one in collected.observations:
        if one.scalar_key not in keys:
            continue
        bucket = {"family": one.family, "category": one.category}[group_by]
        buckets.setdefault(bucket, {}).setdefault(one.scalar_key, []).append(one.value)

    groups = [
        DistributionGroupOut(
            group=name,
            cells={key: _spread_out(analysis.spread(per_key.get(key, []))) for key in keys},
        )
        for name, per_key in sorted(buckets.items())
    ]
    return AnalysisDistributionOut(
        group_by=group_by,
        selected=picked,
        groups=groups,
        scalars=_scalars(collected),
        skipped_unadopted=collected.skipped_unadopted,
        duplicate_count=collected.duplicates,
        entered_count=collected.entered,
    )


@router.get("/analysis/spec-gap", response_model=AnalysisSpecGapOut)
def analysis_spec_gap(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AnalysisSpecGapOut:
    """선언한 값 vs **같은 온도에서** 잰 값. **차이가 큰 것이 위로 온다.**

    잇는 열쇠는 기준정보 항목의 `measured_key` 다 — 선언은 항목 이름(`탄성계수`)이고
    잰 값은 처리 결과의 스칼라 키(`youngs_modulus`)라, 항목이 「우리가 재는 값」 으로
    그 키를 들고 있다. 전에는 라벨 문자열로 이었는데(2026-09-05 점검) 용어를 개명하거나
    플러그인이 라벨을 바꾸면 오류 없이 「매칭 안 됨」 으로 빠졌다. 키가 없는 항목은
    전처럼 라벨로 잇는다 — 못 견주는 항목은 `unmatched_items` 로 돌려준다.

    **온도를 맞춘다**(2026-11-15, `analysis.match_declared`). 선언 점의 온도 ±2 K 안의 잰 값만
    견주고, 상온 선언이면 시험 온도 미기재 값도 넣어 그 수를 센다. 전에는 그 재료의 모든
    온도의 잰 값 평균과 견줘, 23 ℃ · 80 ℃ 가 섞인 평균이 선언과의 차이로 섰다. 그 온도의 잰
    값이 없으면 줄은 「견줄 잰 값 없음」(평균 · 차이 `null`)으로 맨 아래에 남는다.
    """
    collected = analysis.collect(db, user)
    measured: dict[tuple[uuid.UUID, str], list[analysis.Observation]] = {}
    by_label: dict[tuple[uuid.UUID, str], list[analysis.Observation]] = {}
    for one in collected.observations:
        measured.setdefault((one.material_id, one.scalar_key), []).append(one)
        by_label.setdefault((one.material_id, one.scalar_label.strip()), []).append(one)
    keys = curvedata.declared_keys(db)

    rows: list[SpecGapOut] = []
    unmatched: set[str] = set()
    materials = db.scalars(
        select(Material).where(
            Material.id.in_(permissions.visible_material_ids(db, user)),
            Material.deleted_at.is_(None),
        )
    )
    for material in materials:
        for declared in material.declared_properties or []:
            item = str(declared.get("item") or "").strip()
            points = [one for one in declared.get("points") or [] if isinstance(one, dict)]
            if not item or not points:
                continue
            spec = keys.get(item)
            items = (
                measured.get((material.id, spec.measured_key))
                if spec and spec.measured_key
                else by_label.get((material.id, item))
            )
            # 견줄 선언값(숫자 · 0 아님)이 없으면 전처럼 줄을 안 세운다.
            match = analysis.match_declared(points, items or [])
            if match is None:
                continue
            if not items:
                unmatched.add(item)
                continue
            values = [one.value for one in match.measured]
            mean = fmean(values) if values else None
            rows.append(
                SpecGapOut(
                    material_id=material.id,
                    material_name=material.record_name,
                    item=item,
                    declared_si=match.declared_si,
                    declared_source=declared.get("source"),
                    declared_reference=declared.get("reference"),
                    temperature_k=match.temperature_k,
                    measured_mean=mean,
                    measured_count=len(values),
                    measured_unknown_temperature=match.unknown_temperature,
                    measured_other_temperature=match.other_temperature,
                    si_unit=(match.measured or items)[0].si_unit,
                    gap_ratio=None
                    if mean is None
                    else (mean - match.declared_si) / match.declared_si,
                )
            )
    return AnalysisSpecGapOut(
        # 견준 줄은 차이가 큰 차례, 「견줄 잰 값 없음」 은 그 아래에 재료 · 항목 차례.
        rows=sorted(
            rows,
            key=lambda one: (
                (0, -abs(one.gap_ratio), "", "")
                if one.gap_ratio is not None
                else (1, 0.0, one.material_name, one.item)
            ),
        ),
        unmatched_items=sorted(unmatched),
        entered_count=collected.entered,
    )


@router.get("/analysis/trend", response_model=AnalysisTrendOut)
def analysis_trend(
    scalar: str | None = Query(default=None),
    group_by: str = Query(default="division", pattern="^(division|material|family)$"),
    unique: bool = Query(
        default=False, description="같은 지문의 곡선은 먼저 등록한 시험 하나만 센다(VOC 54)."
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AnalysisTrendOut:
    """해가 가며 값이 흐르는가. **해는 시험일** — 등록일로 세면 이관한 해에 몰린다."""
    collected = analysis.collect(db, user, unique=unique)
    key = _pick_scalar(collected, scalar)
    mine = [one for one in collected.observations if one.scalar_key == key]

    buckets: dict[str, dict[str, list[float]]] = {}
    for one in mine:
        if one.tested_at is None:
            continue
        name = {
            "division": one.division,
            "material": one.material_name,
            "family": one.family,
        }[group_by]
        buckets.setdefault(name, {}).setdefault(str(one.tested_at.year), []).append(one.value)

    def order(name: str) -> tuple[int, str]:
        return divisions_order.rank(name) if group_by == "division" else (0, name)

    series = [
        TrendSeriesOut(
            key=name,
            label=name,
            points=[
                TrendPointOut(
                    period=period,
                    count=len(values),
                    mean=fmean(values),
                    minimum=min(values),
                    maximum=max(values),
                )
                for period, values in sorted(periods.items())
            ],
        )
        for name, periods in sorted(buckets.items(), key=lambda entry: order(entry[0]))
    ]
    return AnalysisTrendOut(
        scalar_key=key or "",
        scalar_label=mine[0].scalar_label if mine else "",
        si_unit=mine[0].si_unit if mine else "1",
        group_by=group_by,
        series=series,
        scalars=_scalars(collected),
        skipped_unadopted=collected.skipped_unadopted,
        duplicate_count=collected.duplicates,
        entered_count=collected.entered,
    )


@router.get("/analysis/coverage", response_model=AnalysisCoverageOut)
def analysis_coverage(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AnalysisCoverageOut:
    """재료-시험종류 격자. **빈 칸이 다음에 할 시험이다.**"""
    return AnalysisCoverageOut.model_validate(analysis.coverage(db, user))


@router.get("/analysis/card-items", response_model=CardItemSummaryOut)
def analysis_card_items(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CardItemSummaryOut:
    """카드 항목 요약 — 재료군·분류 x 카드 항목란. **어느 재료에서 무엇까지 볼 수 있나.**

    점탄성·경화식·소성 표는 스칼라가 아니라서 비교·분포에 안 나온다. 줄이 재료가 아니라
    분류라 재료가 1만이어도 응답이 분류 수만큼이다 — 재료 줄은 `/card-items/materials`,
    칸 하나의 값은 `/card-items/cell` 이 준다(재료마다 한 장에 싣던 첫 판은 1만 개에서
    10 MB 였다).
    """
    return CardItemSummaryOut.model_validate(analysis.card_item_summary(db, user))


@router.get("/analysis/card-items/materials", response_model=CardItemRowsOut)
def analysis_card_item_rows(
    q: str | None = Query(default=None),
    family: str | None = Query(default=None),
    category: str | None = Query(default=None),
    item: str | None = Query(default=None),
    with_sources: bool = Query(default=False),
    limit: int | None = Query(default=None, ge=1, le=pagination.MAX_LIMIT),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CardItemRowsOut:
    """카드 항목 전체 — 재료 줄. **거르고 자르는 것은 서버다.**

    `family`·`category` 는 요약에서 들어오는 길이고(같은 값), `item` 은 그 항목란이 **보이는**
    재료만이다. 시험·선언만 있는 칸은 `with_sources` 일 때만 보인다 — 줄에도 열의 수에도.
    """
    return CardItemRowsOut.model_validate(
        analysis.card_item_rows(
            db,
            user,
            q=q,
            family=family,
            category=category,
            item=item,
            with_sources=with_sources,
            limit=pagination.clamp_limit(limit),
            offset=offset,
        )
    )


@router.get("/analysis/card-items/cell", response_model=CardItemCellOut)
def analysis_card_item_cell(
    material_id: uuid.UUID = Query(),
    item: str = Query(),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CardItemCellOut:
    """칸 하나 — 카드마다 든 값, 그 항목란을 내는 시험의 채택 결과, 그 칸으로 갈 선언 물성.

    **누를 때만 받는다** — 목록이 칸마다 값을 실으면 재료 수에 비례해 응답이 는다.
    """
    return CardItemCellOut.model_validate(analysis.card_item_cell(db, user, material_id, item))


@router.get("/divisions", response_model=DivisionOverviewOut)
def divisions(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DivisionOverviewOut:
    """사업부별 현황 — 시험 수와, 그 시험이 걸친 재료·시료·시편 수.

    범위는 시험의 가시성 그대로(`visible_runs`) — 홈의 다른 숫자와 같은 규칙이다.
    사업부는 시험에만 붙으므로 재료·시편은 **그 사업부 시험이 걸친 것**을 센다 —
    사업부끼리 합치면 전체보다 클 수 있다(같은 재료를 두 사업부가 시험한다).
    """
    runs = permissions.visible_runs(db, user).subquery()
    rows = db.execute(
        select(
            TestRun.division,
            func.count(TestRun.id),
            func.count(func.distinct(TestRun.specimen_id)),
            func.count(func.distinct(Specimen.sample_id)),
            func.count(func.distinct(Sample.material_id)),
        )
        .join(Specimen, Specimen.id == TestRun.specimen_id)
        .join(Sample, Sample.id == Specimen.sample_id)
        .where(TestRun.id.in_(select(runs.c.id)))
        .group_by(TestRun.division)
    ).all()
    tallies = sorted(
        (
            DivisionTallyOut(
                division=division or divisions_order.UNSET,
                run_count=int(run_count),
                specimen_count=int(specimen_count),
                sample_count=int(sample_count),
                material_count=int(material_count),
            )
            for division, run_count, specimen_count, sample_count, material_count in rows
        ),
        key=lambda one: divisions_order.rank(one.division),
    )

    # 연간 — 해는 시험일. 옛 시험을 오늘 올리는 일이 흔해서(이관) 등록일로 세면
    # 이관한 해에 다 몰린다. 시험일이 빈 것만 등록일로 본다.
    year = func.extract("year", func.coalesce(TestRun.tested_at, TestRun.created_at))
    yearly_rows = db.execute(
        select(year, TestRun.division, func.count(TestRun.id))
        .where(TestRun.id.in_(select(runs.c.id)))
        .group_by(year, TestRun.division)
    ).all()
    yearly = sorted(
        (
            YearTallyOut(
                year=int(y), division=division or divisions_order.UNSET, run_count=int(count)
            )
            for y, division, count in yearly_rows
        ),
        key=lambda one: (one.year, divisions_order.rank(one.division)),
    )
    return DivisionOverviewOut(divisions=tallies, yearly=yearly)


@router.get("/overview", response_model=OverviewOut)
def overview(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> OverviewOut:
    """홈에 뿌리는 요약 한 벌.

    **부서 범위는 각 항목이 원래 따르는 규칙 그대로다.** 재료·시험은
    `permissions` 의 가시성을 쓰고, 카드는 재료를 따라간다. 여기서 규칙을 새로
    만들면 홈의 숫자와 목록 화면의 숫자가 갈리고, 그때 어느 쪽이 맞는지 알 방법이
    없다.
    """
    materials = permissions.visible_material_ids(db, user).subquery()
    material_ids = select(materials.c[0])

    families = _tally(
        db.execute(
            select(Material.family, func.count())
            .where(Material.id.in_(material_ids))
            .group_by(Material.family)
            .order_by(func.count().desc())
        ).all()
    )

    runs = permissions.visible_runs(db, user).subquery()
    run_ids = select(runs.c.id)
    test_types = _tally(
        db.execute(
            select(TestType.label, func.count())
            .join(TestRun, TestRun.test_type_id == TestType.id)
            .where(TestRun.id.in_(run_ids))
            .group_by(TestType.label)
            .order_by(func.count().desc())
        ).all()
    )

    cards = (
        select(PropertyCard.status, func.count())
        .where(PropertyCard.material_id.in_(material_ids))
        .group_by(PropertyCard.status)
    )
    by_status = {str(status): int(count) for status, count in db.execute(cards).all()}

    def count(query: Select[Any]) -> int:
        return int(db.scalar(select(func.count()).select_from(query.subquery())) or 0)

    connectors = permissions.visible_connectors(db, user)
    if not user.is_system_admin:
        connectors = connectors.where(
            PipelineConnector.workspace_id.in_(
                select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)
            )
        )
    my_connectors = connectors.subquery()

    return OverviewOut(
        material_count=count(select(materials.c[0])),
        families=families,
        sample_count=count(
            select(Sample.id).where(
                Sample.material_id.in_(material_ids), Sample.deleted_at.is_(None)
            )
        ),
        specimen_count=count(
            select(Specimen.id)
            .join(Sample, Sample.id == Specimen.sample_id)
            .where(Sample.material_id.in_(material_ids), Specimen.deleted_at.is_(None))
        ),
        run_count=count(select(runs.c.id)),
        test_types=test_types,
        card_total=sum(by_status.values()),
        card_published=by_status.get("published", 0),
        card_draft=by_status.get("draft", 0),
        # 그중 **확정을 부탁받은 것**(2026-10-16) — 홈이 「확정 요청 N」 으로 보낸다.
        card_asked=count(
            select(PropertyCard.id).where(
                PropertyCard.material_id.in_(material_ids),
                PropertyCard.status == "draft",
                select(PropertyCardRemark.id)
                .where(
                    PropertyCardRemark.card_id == PropertyCard.id,
                    PropertyCardRemark.kind == REMARK_PUBLISH_REQUESTED,
                )
                .exists(),
            )
        ),
        card_deprecated=by_status.get("deprecated", 0),
        materials_with_card=count(
            select(PropertyCard.material_id)
            .where(PropertyCard.material_id.in_(material_ids))
            .group_by(PropertyCard.material_id)
        ),
        # **읽혔는데 아직 채택이 없는 것.** 이것이 2단계에 남은 일이다.
        waiting_to_process=count(
            select(runs.c.id).where(
                runs.c.status == "parsed", runs.c.adopted_result_id.is_(None)
            )
        ),
        parse_failed=count(select(runs.c.id).where(runs.c.status == "failed")),
        # **운영 경고는 시스템 관리자에게만.** 다른 사람에게는 할 수 없는 경고다.
        ops=(
            OpsWarningsOut(
                disk_percent_used=ops.disk_percent_used(),
                disk_alert_percent=get_settings().disk_alert_percent,
                expired_deleted_count=ops.expired_deleted_run_count(db),
                failed_jobs=ops.failed_job_count(db),
                backup_problem=ops.backup_status().problem,
                unresolved_names=alias_candidates.open_count(db),
            )
            if user.is_system_admin
            else None
        ),
        # **의뢰 목록과 같은 가시 규칙.** 받은 것은 우리 부서가 받는 쪽인 접수 대기, 낸 것은
        # 우리 부서가 낸 쪽인 진행 중 — 시스템 관리자는 전부를 본다. 보기는 이제 전원이라
        # (ADR 0035 3단계) 「우리 부서」 로 좁히는 것은 아래 조건이 한다.
        commissions_received_waiting=count(
            select(Commission.id).where(
                Commission.id.in_(
                    permissions.visible_commissions(db, user).with_only_columns(Commission.id)
                ),
                Commission.status == "submitted",
                Commission.lab_workspace_id.in_(
                    select(WorkspaceMember.workspace_id).where(
                        WorkspaceMember.user_id == user.id
                    )
                )
                if not user.is_system_admin
                else true(),
            )
        ),
        commissions_received_testing=count(
            select(Commission.id).where(
                Commission.id.in_(
                    permissions.visible_commissions(db, user).with_only_columns(Commission.id)
                ),
                Commission.status == "in_progress",
                Commission.lab_workspace_id.in_(
                    select(WorkspaceMember.workspace_id).where(
                        WorkspaceMember.user_id == user.id
                    )
                )
                if not user.is_system_admin
                else true(),
            )
        ),
        commissions_due_soon=len(
            commission_due.due_soon(db, today=commission_due.today()).get(user.id, [])
        ),
        commissions_mine_open=count(
            select(Commission.id).where(
                Commission.id.in_(
                    permissions.visible_commissions(db, user).with_only_columns(Commission.id)
                ),
                Commission.status.in_(
                    ("submitted", "accepted", "in_progress", "on_hold", "delivered")
                ),
                Commission.requester_workspace_id.in_(
                    select(WorkspaceMember.workspace_id).where(
                        WorkspaceMember.user_id == user.id
                    )
                )
                if not user.is_system_admin
                else true(),
            )
        ),
        # **커넥터의 가시성을 그대로 쓰고, 우리 부서 커넥터로 좁힌다.** 가시성 규칙을 여기서
        # 새로 만들면 홈의 숫자와 커넥터 화면의 숫자가 갈린다. 보기는 전원이지만(ADR 0035)
        # 이 칸은 **할 일**이라 내 부서 커넥터의 것만 센다 — 수신함의 기본 범위(`mine`)와 같다.
        #
        # **서브쿼리의 열로 고른다.** 전에는 `select(PipelineConnector.id)` 에
        # `.select_from(서브쿼리)` 였는데, 그러면 SQL 이 `FROM (서브쿼리), pipeline_connectors`
        # 로 **곱해져** 서브쿼리가 하나라도 있으면 모든 커넥터(지운 것까지)가 잡혔다 — 홈의
        # 숫자가 조용히 부풀었다(2026-09-24, 렌더된 SQL 로 확인).
        inbox_waiting=count(
            select(PipelineInboxItem.id).where(
                PipelineInboxItem.status.in_(("needs_specimen", "suggested")),
                PipelineInboxItem.connector_id.in_(select(my_connectors.c.id)),
            )
        ),
    )
