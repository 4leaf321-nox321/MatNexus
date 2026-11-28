"""적합·물성 카드 API 의 요청·응답 모양."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.shared.access import EditAccessOut
from app.shared.display import DENSITY_SI_RANGE as DENSITY_SI_RANGE
from app.shared.unit_systems import DEFAULT as DEFAULT_UNITS


def _density_in_si(value: float | None) -> float | None:
    """**표시 단위 숫자를 막는다.** 값이 틀리는 것이 아니라 단위가 틀리는 것이라
    숫자만 봐서는 안 드러난다 — 덱에 밀도 0 이 적힌 뒤에야 안다."""
    if value is None:
        return None
    low, high = DENSITY_SI_RANGE
    if not low <= value <= high:
        raise ValueError(
            f"밀도는 SI(kg/m³)로 받습니다 — {value:g} 는 그 범위({low:g}~{high:g})가 "
            "아닙니다. 7.85e-9 처럼 작으면 tonne/mm³ 표시 단위를 그대로 넘긴 것입니다 "
            "(강판은 7850)."
        )
    return value


class FamilyOut(BaseModel):
    key: str
    label: str
    describe: str
    parameter_names: list[str]
    parameter_units: list[str]
    block: str = "hardening"
    """적합 결과가 담기는 물성 블록(ADR 0012). 초탄성은 `hyperelastic` 이다."""
    x_label: str = "진소성변형률"
    y_label: str = "진응력"
    """이 식이 맞추는 축의 이름. **고무는 공칭이다** — 화면의 축 라벨이
    "진소성변형률" 이라고 붙으면 그것은 거짓말이다."""


class FittedParameterOut(BaseModel):
    name: str
    value: float
    si_unit: str
    lower: float
    upper: float
    initial: float
    """**경계와 초기값을 함께 준다.** 비선형 적합은 여기에 따라 다른 답에 수렴한다."""


class FitOut(BaseModel):
    family: str
    label: str
    parameters: list[FittedParameterOut]
    rmse: float
    relative_rmse: float
    r_squared: float
    max_residual: float
    point_count: int
    strain_min: float
    strain_max: float
    """**적합 구간.** 이 밖은 외삽이고 식마다 전혀 다른 값이 나온다."""
    notes: list[str]
    curve: list[tuple[float, float]]
    """적합된 식을 그린 것. 데이터와 겹쳐 봐야 맞는지 눈으로 판단할 수 있다."""
    extrapolated_to: float | None = None
    """늘려 그린 한계. **`strain_max` 부터 여기까지가 외삽 구간**이고, 화면은 그
    경계를 표시해야 한다 — 점이 나란히 있으면 어디까지가 시험인지 구별이 안 된다."""
    x_label: str = "진소성변형률"
    y_label: str = "진응력"
    """이 적합이 선 축의 이름. **고무는 공칭이다** — 그래프의 축이 "진소성변형률"
    이라고 붙으면 그것은 거짓말이고, 그 거짓말은 화면에서만 보인다."""
    block: str = "hardening"
    """이 식의 결과가 담기는 물성 블록(ADR 0012).

    **화면이 늘리기 칸을 잠그는 근거다.** 늘리는 것은 소성 표를 만드는 일이라
    `hardening` 에서만 뜻이 있는데, 화면이 그것을 모르면 고무를 고른 사람이
    숫자를 넣고 저장 버튼을 누른 뒤에야 422 를 받는다 — **보고 정하라고 만든
    화면에서 그러면 안 된다.**"""


class CurveBasisIn(BaseModel):
    """대표 곡선을 **무엇으로** 만들까(2026-09-29). 비우면 평균 — 전과 같다.

    해석은 평균만 쓰지 않는다 — 강도 평가는 하한, 충돌 에너지·성형 하중은 상한 곡선으로 한
    번 더 돌린다. 상·하한은 방법을 함께 준다:

        sd          점마다 평균 ± k·표준편차 — k 는 기본값이 없다(1 · 2 · 3 이 흔하다)
        tolerance   한쪽 공차 한계(B 기준 90%·95%, 시편 3개부터) — K 는 시편 수가 정한다
        envelope    점마다 최솟값·최댓값(포락선)
        specimen    가장 낮은·높은 시편 하나의 곡선 그대로

    **곡선에만 적용한다.** 탄성계수·푸아송비·밀도는 평균·물려받은 값 그대로다.
    """

    kind: Literal["mean", "median", "upper", "lower"] = "mean"
    method: Literal["sd", "tolerance", "envelope", "specimen"] | None = None
    k: float | None = Field(default=None, gt=0, le=5)


class FitPreviewRequest(BaseModel):
    material_id: uuid.UUID
    test_type_key: str
    orientation: str
    temperature_k: float | None = None
    """어느 **시험 온도** 묶음인가(K, ±2 K 로 맞춘다 — 통계 묶음의 `temperature_k`).

    2026-11-15: 묶음이 시험 종류 · 방향 · 온도로 갈린다. **안 보내면** 그 방향의 묶음이 하나일
    때만 받고(옛 화면 · MCP 그대로), 둘 이상이면 422(`MNX-STATISTICS-0007`, 있는 온도를 댄다).
    `null` 을 보내면 온도 미기재 묶음이다."""
    test_run_ids: list[uuid.UUID] | None = None
    """**이 시험들만 쓴다.** 비우면 채택된 것 전부.

    이상치 후보를 빼고 다시 뽑아 보는 것이 실무의 정상 작업인데, 지금까지는 그
    결정을 적을 자리가 없어서 **시험의 채택을 푸는 수밖에** 없었다. 그러면
    통계 화면과 나중에 만들 카드까지 전부 따라 바뀌어서, 「10건짜리」와 「8건
    짜리」를 나란히 두고 견줄 수가 없다.

    카드는 자기가 무엇으로 나왔는지 이미 들고 있다(`source.test_run_ids`) —
    그러니 고를 수만 있으면 두 장이 각자의 근거를 갖는다.
    """
    families: list[str] = []
    """비우면 등록된 식 전부를 견준다."""
    basis: CurveBasisIn | None = None
    """대표 곡선의 기준 — 평균(기본) · 중앙값 · 상한 · 하한."""
    extrapolate_to: float | None = Field(default=None, gt=0, le=10.0)
    """여기까지 늘려 **그려 준다.** 저장하지 않는다.

    **194 MPa 가 갈리는 결정을 눈으로 못 보고 내리면 안 된다.** 측정 구간에서
    거의 같은 두 식이 외삽에서 갈리는데, 저장 뒤에야 결과를 보면 판단할 자리가
    없다."""
    blend_with: str | None = None
    """`blend_primary` 와 섞어 그릴 두 번째 식."""
    blend_primary: str | None = None
    blend_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    """셋을 함께 줘야 혼합 곡선이 후보에 하나 더 붙는다."""


class InheritedValueOut(BaseModel):
    """카드가 **물려받을** 값 하나.

    화면이 이것을 미리 보여 주지 않으면 사람은 재료·시료에 이미 있는 값을 모달에
    또 적는다. 두 곳이 갈리면 그때 어느 쪽이 맞는지 판정할 근거가 없다.

    적합 응답에 싣는 이유: **카드를 만들 때 실제로 쓰는 계산과 같은 코드**가
    내야 한다. 화면이 재료 API 를 따로 불러 나름대로 판정하면 규칙이 두 벌이
    되고, 둘이 어긋나는 순간 화면이 거짓말을 한다.
    """

    key: str
    label: str
    value: float | None
    """**SI 다** — 밀도는 kg/m³, 탄성계수는 Pa. 화면은 표시 단위로 바꿔 보이고, 이
    응답을 그대로 읽는 쪽(MCP)은 `si_unit` 을 함께 본다."""
    si_unit: str
    source: str
    """`sample` | `material` | `manual` | `conflict` | `missing`."""
    detail: str | None


class MemberCurveOut(BaseModel):
    """시편 하나의 원곡선. **대표 곡선 뒤에 흐리게 깔린다.**

    대표만 보여 주면 그것이 적절한지 알 방법이 없다 — 셋이 겹쳐 있는데 하나가
    딴 데로 가서 평균이 끌려간 것인지, 애초에 흩어짐이 그만큼인지 평균값
    하나로는 같아 보인다.
    """

    test_run_id: uuid.UUID
    record_name: str
    points: list[tuple[float, float]]
    """그리기 좋게 솎은 점. **줄였다는 것은 화면이 말한다.**"""


class ShortRunOut(BaseModel):
    """x 폭이 나머지의 절반이 안 되는 시편 — **화면이 표를 달고, 빼는 것은 사람이 정한다.**

    구간이 다른 시편들은 공통 구간으로 보간해 맞추는데(`statistics.align_grids`), 일찍
    끊어진 시편 하나가 그 끝을 정하면 나머지의 뒤쪽이 통째로 잘린다. 묶음 전체에서
    본다 — 고른 것만 보면 뺀 순간 표시가 사라져 왜 뺐는지 알 수 없다.
    """

    test_run_id: uuid.UUID
    record_name: str
    span: float
    """이 시편의 x 폭(끝 - 시작), 그 축의 SI."""
    typical_span: float
    """나머지 시편 x 폭의 중앙값."""


class CardWarningOut(BaseModel):
    """카드 근거의 경고 하나 — 대표를 만든 시험의 처리 결과가 든 것 · 시험끼리 다른 조건.

    2026-11-14(VOC 53~58): 처리 경고가 채택 · 카드로 안 넘어와, 카드만 보면 그 값이 실측 치수로
    낸 것인지 · 항복점 현상을 덮은 것인지 알 수 없었다. **막지 않는다** — 카드에 남긴다.
    """

    record_name: str | None = None
    """어느 시험의 것인가. 시험끼리 견준 것(속도 차이 등)이면 비어 있다."""
    label: str
    message: str


class FitPreviewOut(BaseModel):
    source_points: list[tuple[float, float]]
    """적합에 쓴 점(소성변형률, 진응력). 대표 곡선에서 왔다."""
    basis_label: str = "평균"
    """대표 곡선이 무엇인가 — 「하한 — 평균 - 2σ」. 카드 근거에도 같은 말이 남는다."""
    reference_points: list[tuple[float, float]] = []
    """상·하한·중앙값이면 **평균 곡선**(같은 축, 같은 다듬기) — 얼마나 물러섰는지 견줘 보라고
    함께 준다. 평균이면 비어 있다."""
    members: list[MemberCurveOut] = []
    """대표를 만든 시편들의 원곡선. 같은 축이다."""
    short_runs: list[ShortRunOut] = []
    """유난히 짧은 시편들. 비면 없다."""
    sample_count: int
    temperature_k: float | None = None
    """맞춰 본 묶음의 시험 온도(K). `null` 은 미기재 — 저장하면 카드 근거
    (`source.temperature_k`)에 같은 값이 남는다."""
    fits: list[FitOut]
    elastic: list[InheritedValueOut] = []
    """비워 두면 카드에 들어갈 값들. 사람이 모달에서 덮어쓸 수 있다."""
    notes: list[str]
    warnings: list[CardWarningOut] = []
    """대표를 만든 시험들의 경고 — 저장하면 카드 근거(`source.warnings`)에 그대로 남는다."""


class PropertyCardSaveRequest(BaseModel):
    material_id: uuid.UUID
    test_type_key: str
    orientation: str
    temperature_k: float | None = None
    """어느 **시험 온도** 묶음인가(K, ±2 K 로 맞춘다 — 통계 묶음의 `temperature_k`).

    2026-11-15: 묶음이 시험 종류 · 방향 · 온도로 갈린다. **안 보내면** 그 방향의 묶음이 하나일
    때만 받고(옛 화면 · MCP 그대로), 둘 이상이면 422(`MNX-STATISTICS-0007`, 있는 온도를 댄다).
    `null` 을 보내면 온도 미기재 묶음이다."""
    test_run_ids: list[uuid.UUID] | None = None
    """**이 시험들만 쓴다.** 비우면 채택된 것 전부.

    이상치 후보를 빼고 다시 뽑아 보는 것이 실무의 정상 작업인데, 지금까지는 그
    결정을 적을 자리가 없어서 **시험의 채택을 푸는 수밖에** 없었다. 그러면
    통계 화면과 나중에 만들 카드까지 전부 따라 바뀌어서, 「10건짜리」와 「8건
    짜리」를 나란히 두고 견줄 수가 없다.

    카드는 자기가 무엇으로 나왔는지 이미 들고 있다(`source.test_run_ids`) —
    그러니 고를 수만 있으면 두 장이 각자의 근거를 갖는다.
    """
    label: str = Field(min_length=1, max_length=120)
    basis: CurveBasisIn | None = None
    """대표 곡선의 기준 — 평균(기본) · 중앙값 · 상한 · 하한. 카드 근거에 남는다
    (`source.curve_basis`)."""
    family: str | None = None
    """비우면 표만 저장한다 — 식이 안 맞는 재료에서는 표가 더 정확하다."""
    poisson_ratio: float | None = Field(default=None, gt=0, lt=0.5)
    """**인장시험이 주지 않는 값이다.** 없으면 없는 채로 둔다 — 0.3 으로 채우면
    그것이 측정값인지 기본값인지 나중에 알 수 없다."""
    density: float | None = Field(default=None, gt=0)
    """**SI(kg/m³)다.** 재료 API 는 밀도를 표시 단위(tonne/mm³)로 내지만 여기는 SI 로
    받는다 — 그 값을 그대로 옮겨 넣으면 7.85e-9 kg/m³ 인 카드가 생기고, 덱에서
    밀도가 0 이 된다(실측 2026-09-06 에 같은 사고: `density_kg_m3: 2.68e-09`).
    `check_density` 가 그 자릿수를 막는다."""

    @field_validator("density")
    @classmethod
    def check_density(cls, value: float | None) -> float | None:
        return _density_in_si(value)

    blend_with: str | None = None
    """`family` 와 섞을 두 번째 식. **외삽에서 갈리는 구간을 조정한다.**

    측정 구간에서는 두 식이 거의 같은데 외삽에서 크게 갈린다 — Swift 는 과대,
    Voce 는 과소 예측하는 경향이 알려져 있어 이 도메인에서는 둘을 섞어 쓴다.

    **적합을 좋게 하려는 것이 아니다.** 혼합의 RMSE 가 두 식 모두보다 나쁠 수 있고
    그 자체는 문제가 아니다."""
    blend_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    """`family` 쪽 비중. `blend_with` 를 주면 함께 줘야 한다.

    **기본값을 두지 않는다.** 적합 구간에서는 어느 값이든 비슷하게 맞으므로
    데이터가 못 정한다 — 얼마나 보수적으로 볼지가 정하고 그건 해석하는 사람이 안다."""
    extrapolate_to: float | None = Field(default=None, gt=0, le=10.0)
    """소성 표를 어디까지 늘릴까. **비우면 측정 구간 그대로.**

    인장시험은 네킹까지만 준다(강판이면 진소성변형률 0.1~0.25). 충돌 해석은
    0.5~1.5, 성형은 0.3~1.0 을 쓴다 — 그 사이 구멍을 안 채우면 솔버가 자기
    기본값으로 채우고(대개 마지막 응력을 붙들고 간다), **그것도 물리적 주장이다.**

    **기본값을 두지 않는다.** 얼마까지 필요한지는 무슨 해석을 하느냐가 정하고
    그건 해석하는 사람이 안다. 기본값을 두면 그 값이 곧 결정이 되는데, 아무도
    그것을 결정이라고 인식하지 않는다.

    식을 안 골랐으면(`family` 가 비었으면) 늘릴 근거가 없으므로 거절한다."""

    resample_method: str | None = None
    """소성 표의 점을 다시 고를 방법(`matcore.resample.METHODS`). **비우면 안 고른다.**

    앞 단계에서 점 수를 맞추기는 어렵다 — 장비마다 샘플링이 다르고 처리 구간도
    시험마다 다르다. 다 만들어진 곡선에서 마지막에 한 번 고르고, **카드에 굳힌다**:
    내보낼 때마다 다시 뽑으면 같은 카드가 형식마다 다른 표를 낸다."""

    resample_points: int | None = Field(default=None, ge=2, le=2000)
    """몇 점으로. 방법과 **함께** 줘야 한다 — 하나만 오면 나머지를 서버가 정하게
    되는데, 그 기본값이 곧 결정이 되고 아무도 그것을 결정이라 인식하지 않는다."""

    note: str | None = None


class ResampleMethodOut(BaseModel):
    """점을 다시 고르는 방법 하나. **뜻은 서버가 적는다** — 화면이 베껴 두면
    새 방법을 더할 때 두 곳을 고치게 된다."""

    key: str
    label: str
    help: str


class FormatHoldOut(BaseModel):
    """기본 형식을 내린 사연 — 누가·언제·왜."""

    reason: str
    held_by_name: str | None
    held_at: datetime


class BuiltinFormatOut(BaseModel):
    """기본 제공 형식(코드 렌더러) 하나 — **멈춘 것도 보인다.**

    내보내기 형식 목록(`/fitting/formats`)은 멈춘 것을 뺀다. 그런데 다시 쓰게 하려면
    멈춘 것이 어딘가에 보여야 한다 — 이 목록이 그 자리다.
    """

    key: str
    label: str
    extension: str
    describe: str
    hold: FormatHoldOut | None


class FormatHoldIn(BaseModel):
    reason: str = Field(min_length=2, max_length=500)
    """왜 내리나 — 내려받기 거절 메시지에 그대로 나온다. 「틀렸다」 만으로는 받은 사람이
    그때 받은 덱을 다시 받아야 하는지 모른다."""


class ExportFormatOut(BaseModel):
    key: str
    label: str
    extension: str
    describe: str
    requires: list[str]
    """이 형식에 반드시 있어야 하는 값. **화면이 미리 알려 줄 수 있어야 한다** —
    내려받기를 누른 뒤에 "푸아송비가 없습니다" 를 보는 것은 늦다."""
    fixed_units: str | None = None
    """**형식이 단위를 정해 두었으면** 그 단위계 key(`si`). 고른 계와 상관없이 이 계로 나가고
    파일 이름도 이 계를 말한다 — AEDT · CST · FloXML · Zemax 처럼 읽는 쪽이 단위를 정해 둔
    형식이다. 화면이 그 사실을 고르기 전에 말한다."""
    verify_kit: bool = False
    """1요소 검증 모델(`GET /cards/{id}/export/verify`)이 있는 형식인가 — 탄소성 · 초탄성 인장
    (여섯 솔버, 2026-10-12). 화면이 그때만 「검증 모델」 단추를 세운다."""


class PairedFormatsOut(BaseModel):
    """짝 카드와 합쳤을 때 **새로** 낼 수 있게 되는 형식."""

    available_formats: list[str]
    """카드 혼자로는 못 내다가 짝과 합치면 나오는 형식의 key."""
    borrowed_blocks: list[str]
    """짝 카드에서 가져온 블록 — 이 카드에 없던 것."""


class ReadinessTestWayOut(BaseModel):
    key: str
    label: str
    test_type_ids: list[uuid.UUID]


class ReadinessCatalogWayOut(BaseModel):
    property_keys: list[str]
    values_available: int


class ReadinessMissingOut(BaseModel):
    block: str
    label: str
    what: list[str]
    tests: list[ReadinessTestWayOut]
    catalog: ReadinessCatalogWayOut | None
    declarable_values: list[str]


class ReadinessFormatOut(BaseModel):
    key: str
    label: str
    extension: str
    ready: bool
    card_id: uuid.UUID | None
    card_label: str | None
    missing: list[ReadinessMissingOut]


class DeckReadinessOut(BaseModel):
    """이 재료로 어느 솔버 형식이 **나오나 · 왜 안 나오나 · 어디서 채우나.**

    연결된 플랫폼과 AI 가 덱을 시도하기 전에 본다 — 렌더 실패 메시지로 알던 것을
    질의 한 번으로(2026-09-16)."""

    material_id: uuid.UUID
    card_count: int
    formats: list[ReadinessFormatOut]
    note: str


class ExportProfileOut(BaseModel):
    """저장된 해석용 물성 정의 하나."""

    id: uuid.UUID
    key: str
    label: str
    description: str | None = None
    owner_workspace_slug: str | None = None
    owner_workspace_name: str | None = None
    """**등록한 부서** — 권한이 아니다(ADR 0035). 비면 부서 없이 올린 것이다."""
    access: EditAccessOut | None = None
    """**이 사람이** 고칠 수 있나, 못 하면 누구에게."""
    definition: dict[str, Any]
    is_active: bool
    """켜져 있나 — 꺼진 정의는 카드의 내보내기 메뉴에 안 선다."""
    twin_of: str | None = None
    """**기본 형식의 정의판이면 그 형식 key**(`abaqus_def` → `abaqus`). 정의판은 코드판을 사용
    중단했을 때 대신 켜는 비상용이다(ADR 0038 · 0047)."""
    twin_held: bool = False
    """짝인 코드판이 지금 사용 중단돼 있나. 아니면 켜는 순간 메뉴에 같은 형식이 두 줄 선다."""
    created_at: datetime
    updated_at: datetime


class ExportProfileActiveRequest(BaseModel):
    """켜기 · 끄기만 — 정의는 안 건드린다."""

    is_active: bool


class ExportProfileSaveRequest(BaseModel):
    """고칠 때 보내는 것. **등록 부서는 여기서 안 바꾼다**(장비 파일 정의와 같은 규칙).
    고칠 사람은 「권한」 에서 넘긴다(`/ownership`)."""

    label: str = Field(min_length=1, max_length=100)
    description: str | None = None
    definition: dict[str, Any]
    is_active: bool | None = None
    """**안 보내면 지금 상태 그대로**다. 전에는 안 보내면 켜짐으로 덮어써서, 꺼 둔 정의판이
    다른 길(MCP · 파일)의 저장 한 번에 조용히 켜졌다 — 켜고 끄기는 `/active` 가 한다."""


class ExportProfileCreateRequest(ExportProfileSaveRequest):
    is_active: bool | None = True
    """만들 때는 안 보내면 켜짐이다."""
    key: str | None = Field(default=None, min_length=1, max_length=50)
    """**비워 두면 서버가 짓는다**(`deck_1a2b3c4d`). key 는 전사에서 하나다(ADR 0035).
    파일로 들여올 때는 파일의 key 를 그대로 준다 — 두 번 들여오면 409 로 막히게."""
    owner_workspace_slug: str | None = None
    """등록 부서. **안 보내면 내 소속 부서**, 비워서 보내면(`null`) 부서 없이 — 그것은
    자료 관리자만(`permissions.registering_workspace`). 권한이 아니라 적어 두는 칸이다."""


class DeckScanIn(BaseModel):
    """예제 덱 하나. **저장하지 않는다** — 읽고 초안만 돌려준다."""

    text: str
    card_id: uuid.UUID | None = None
    """대조할 카드. 주면 덱의 숫자와 카드 값을 맞춰 이름을 제안한다."""


class ScannedCellOut(BaseModel):
    text: str
    value: float
    empty: bool = False
    """비운 칸인가. Nastran 자유 필드의 `,,` 가 그렇다 — **자리는 지켜야 한다.**"""
    suggested: str | None = None
    """카드의 어느 값과 같아 보이는가. **제안일 뿐이다.**"""


class ScannedLineOut(BaseModel):
    kind: str
    text: str | None = None
    prefix: str = ""
    """값 앞에 붙는 글자. ANSYS 의 `MP,EX,` · Nastran 의 `MAT1    ` 처럼."""
    cells: list[ScannedCellOut] = []
    join: str = ", "
    suffix: str = ""
    width: int | None = None
    align: str = "right"
    """`right` 는 LS-DYNA·Radioss, `left` 는 Nastran·OptiStruct 벌크."""
    precision: int | None = None
    rows: int = 0


class DeckScanOut(BaseModel):
    lines: list[ScannedLineOut] = []
    notes: list[str] = []
    """읽으면서 짐작한 자리. **숨기지 않는다.**"""
    definition: dict[str, Any] = {}
    """**바로 미리보기 · 저장에 넘길 수 있는 정의 초안**(2026-09-30). 화면은 `lines` 를 폼으로
    그리고, AI 는 이것을 쓴다. 빈 `value` 는 사람(또는 AI)이 `블록.값` 으로 채울 자리다."""


class DeckPreviewIn(BaseModel):
    """저장하기 **전에** 돌려 볼 것. 정의 한 벌 + 카드 하나.

    장비 파일 쪽 미리보기와 같은 자리다(ADR 0006) — 거기서는 실제 파일을 받아 무엇으로
    읽히는지 먼저 보여 준다. **저장하고 나서 틀린 것을 아는 것과 다르다.**
    """

    definition: dict[str, Any]
    """`matcore/export/template` 의 줄 정의. 저장된 것이 아니라 **지금 화면의 것**."""

    card_id: uuid.UUID
    """어느 카드로 시험 삼아 그려 볼까. 실물 카드라야 뜻이 있다 — 지어낸 값으로는
    「이 카드에는 밀도가 없다」 같은 것이 안 드러난다."""

    units: str = DEFAULT_UNITS


class DeckKeyOut(BaseModel):
    """덱 정의가 집을 수 있는 값 하나 — `elastic.density` 처럼 **블록.값**."""

    path: str
    block: str
    block_label: str
    key: str
    label: str
    si_unit: str | None
    value: float


class DeckTableOut(BaseModel):
    """덱 정의가 `rows` 로 반복할 수 있는 표 하나."""

    block: str
    block_label: str
    row_count: int
    columns: list[CardValueOut]


class DeckKeysOut(BaseModel):
    """이 카드로 덱을 그릴 때 **실제로 집히는 것**(2026-09-05).

    정의 편집기가 `elastic.youngs_modulus` 를 손으로 적게 했고, 고른 카드에 무엇이 들어
    있는지는 미리보기의 「없는 값」 으로만 드러났다. 미리보기와 같은 덱(`_deck_for_card`)
    에서 같은 조회 규칙(`Deck.number`·`Deck.rows`)으로 세므로, 여기 있는 것은 정의에 적으면
    반드시 집힌다.
    """

    card_id: uuid.UUID
    values: list[DeckKeyOut]
    tables: list[DeckTableOut]


class DeckCheckRequest(BaseModel):
    """뽑은 덱을 **되읽어 카드와 대조한다.**"""

    format: str
    units: str = DEFAULT_UNITS
    expect: dict[str, float] = {}
    """사람이 아는 값. `{"youngs_modulus": 205000000000.0}` 처럼 **SI 로** 준다 —
    덱의 단위계로 환산하는 일은 서버가 한다(그 환산이 검사 대상이기도 하다)."""
    with_card: uuid.UUID | None = None
    """짝 카드와 합쳐 낸 덱을 점검한다 — 내려받기의 `with_card` 와 같다(2026-11-14, VOC 42)."""
    fail_from_elongation: bool = False
    """추정 파단 변형률을 파단 칸에 넣은 덱을 점검한다 — 내려받기의 그 선택과 같다."""


class DeckCheckItemOut(BaseModel):
    """검사 하나. **실패한 것만 읽어도 되게** 이름과 사유를 함께 낸다."""

    name: str
    ok: bool
    detail: str


class DeckCheckOut(BaseModel):
    ok: bool
    format: str
    units: str
    filename: str
    line_count: int
    checks: list[DeckCheckItemOut]
    found: dict[str, float] = {}
    """덱에서 실제로 읽어 낸 값 — 이름을 붙일 수 있었던 것만."""
    notes: list[str] = []
    """내보내면서 한 말(네킹·첫 점·합성). **검사 결과와 함께 읽어야 한다.**"""


class DeckLayoutSpanOut(BaseModel):
    """덱의 한 자리 — 줄은 0 부터, 칸은 `[start, end)`."""

    line: int
    start: int
    end: int
    shared_with: list[str] = []
    """이 자리를 **함께 바꾼** 다른 값(`블록.키`). 있으면 여러 값에서 셈한 칸이다 —
    G = E/2(1+ν) 의 G 칸은 E 를 흔들어도 ν 를 흔들어도 바뀐다."""


class DeckLayoutValueOut(BaseModel):
    """카드 값 하나가 덱의 어디로 가나."""

    name: str
    """`블록.키` — 「같은 자리를 함께 바꾼 값」 이 이 이름을 가리킨다."""
    block: str
    key: str
    block_label: str
    label: str
    column: bool
    """표의 열이면 참 — 행마다 한 자리씩."""
    unit: str | None
    """**덱의 계**로 쓴 단위. 단위를 모르는 값(식의 변수 · 개수)은 비어 있다."""
    value: float | None
    """덱의 계로 옮긴 값 — 열이면 첫 행의 값."""
    rows: int = 0
    """열이면 그 표의 행 수."""
    spans: list[DeckLayoutSpanOut]


class DeckLayoutSkippedOut(BaseModel):
    name: str
    block_label: str
    label: str
    column: bool
    reason: str | None = None


class DeckLayoutOut(BaseModel):
    """덱 미리보기와 **칸 배치** — 내려받기 전에 어느 자리에 무엇이 가는지(2026-10-04).

    **못 내는 형식도 200 이다** — `ok=False` 와 `error` 가 그 까닭을 든다. 고르는 화면이
    이유를 그 자리에 보여야 한다(`DeckPreviewOut` 과 같은 판단).
    """

    ok: bool
    format: str
    units: str
    filename: str = ""
    text: str = ""
    line_count: int = 0
    truncated: bool = False
    """덱이 길어 앞의 `LAYOUT_LINES` 줄만 실었다 — 자리도 그 안의 것만."""
    values: list[DeckLayoutValueOut] = []
    unused: list[DeckLayoutSkippedOut] = []
    """카드에 있는데 이 형식이 안 쓰는 값."""
    failed: list[DeckLayoutSkippedOut] = []
    """흔들어 보니 덱이 안 나와 자리를 못 짚은 값(범위 검사)."""
    notes: list[str] = []
    """내보내면서 한 말 — 내려받은 덱의 각주와 같다."""
    fail_option: bool = False
    """「추정 파단 변형률을 파단 칸에 넣기」 를 **고를 수 있나** — 이 형식에 파단 칸이 있고
    카드에 파단 연신율이 있을 때(ADR 0059 후속). 서버가 켜고 끈 덱을 그려 보고 다르면 참이다 —
    화면이 형식 이름을 외우지 않는다."""
    fail_from_elongation: bool = False
    """이 미리보기가 그것을 켠 덱인가."""
    error: str | None = None


class DeckGrammarOut(BaseModel):
    """해석용 물성 정의의 **문법** — 정본은 `matcore/export/template.py` 의 설명이다.

    AI 가 정의를 지을 때 읽는다. 여기 따로 적으면 문법을 넓힐 때 한쪽만 고쳐진다 — 그래서
    코드의 설명을 그대로 낸다.
    """

    grammar: str
    formats: list[str]
    """칸 형식 이름(`free` · `fixed` · `fixed_left` · `spec` …). 여기 없는 이름은 거절된다."""


class DeckPreviewOut(BaseModel):
    """미리보기 결과. **덱이 안 나와도 200 이다.**

    못 낸 이유를 보여 주는 것이 미리보기의 절반이다 — 422 로 던지면 화면은 오류
    상자 하나를 띄우고, 사람은 정의의 어느 줄이 문제인지 모른 채 돌아간다.
    """

    text: str | None = None
    """나온 덱. 못 냈으면 `null`."""

    error: str | None = None
    """왜 못 냈나. 사람이 고칠 수 있는 말로."""

    missing: list[str] = []
    """이 카드에 모자라서 못 낸 값. **정의가 틀린 것과 카드가 빈 것은 다르다** —
    구별이 안 되면 정의를 고치며 시간을 버린다."""

    spans: list[list[int]] = []
    """`[정의 줄 번호, 시작 줄, 끝 줄]` — 정의의 어느 줄이 덱의 어느 줄이 됐나. 편집기가
    묶음에 마우스를 올리면 그 줄을 강조한다."""

    notes: list[str] = []
    """덱을 만들며 한 일. 조용히 하지 않았다는 증거다."""


class UnitSystemCreate(BaseModel):
    """질량·길이·시간 셋으로 계를 만든다. 나머지는 서버가 유도한다."""

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,49}$")
    label: str = Field(min_length=1, max_length=100)
    mass: str
    length: str
    time: str


class UnitSystemDeriveIn(BaseModel):
    mass: str
    length: str
    time: str


class UnitSystemBaseUnitsOut(BaseModel):
    """계를 만들 때 고를 수 있는 기본 단위 — `matcore.units` 표가 정본이다."""

    mass: list[str]
    length: list[str]
    time: list[str]


class UnitSystemOut(BaseModel):
    """덱을 쓸 수 있는 단위계 하나.

    **고른 계는 덱 머리와 파일 이름에 들어간다.** 두 계가 한 폴더에 섞이면
    어느 쪽이 어느 계인지 파일을 열어야 알게 되고, 그때 안 열어 보는 사람이
    생긴다 — 단위계가 섞인 덱은 조용히 1000배 틀린 답을 낸다.
    """

    key: str
    label: str
    declaration: str
    """덱 머리에 그대로 들어가는 줄. `tonne, mm, s, MPa`."""
    is_default: bool
    builtin: bool = True
    """코드에 박힌 계인가. 사용자가 만든 계만 지울 수 있다."""
    mass: str = ""
    length: str = ""
    time: str = ""
    symbols: dict[str, str] = {}
    """SI 단위 → 이 계의 기호. 만들기 전에 무엇이 어떻게 적힐지 보여 준다."""
    """고르지 않으면 이것으로 나간다."""


class CardValueOut(BaseModel):
    """카드에 담기는 값 하나의 이름과 뜻. **화면이 이것만으로 칸을 그린다.**

    `processing` 의 `ProducedOut` 과 같은 것을 담지만 이름을 가른다 — 같은 클래스
    이름이 둘이면 OpenAPI 가 **양쪽 다** 이름을 바꿔 버려서, 손대지 않은 처리
    화면의 타입까지 깨진다. 실제로 한 번 깨뜨리고 알았다.
    """

    key: str
    label: str
    si_unit: str
    """**저장 단위(SI)** 다. 화면은 실무 단위로 바꿔 보여 준다."""
    help: str | None = None
    property_key: str | None = None
    """이 값이 문헌 물성으로 치면 무엇인가. `ProducedOut.property_key` 와 같다."""
    is_span: bool = False
    """차이(폭)인 값 — 화면이 표시 단위의 오프셋을 빼지 않는다(WLF C2)."""


class PowerLineOut(BaseModel):
    """`y = values[coefficient] · x ^ values[exponent]`.

    `knee` · `exponent2` 가 있으면 그 x 부터 둘째 지수로 이어서(2구간 S-N, 2026-11-14)."""

    coefficient: str
    exponent: str
    knee: str | None = None
    exponent2: str | None = None


class BlockPlotOut(BaseModel):
    """블록 그래프 선언 — 점은 `rows` 의 `x` · `y`, `hollow` 가 참이면 빈 점, `line` 은 계수
    선."""

    x: str
    y: str
    log_x: bool = False
    log_y: bool = False
    hollow: str | None = None
    line: PowerLineOut | None = None


class BlockSpecOut(BaseModel):
    """물성 블록 한 갈래의 선언.

    **화면이 블록 이름을 하나도 모른다.** 그것이 새 물성을 더하는 값을
    마이그레이션 0·화면 0 으로 만드는 자리다.
    """

    key: str
    label: str
    help: str
    produces: list[CardValueOut]
    rows: list[CardValueOut]
    """표의 열 선언. 비어 있으면 이 블록에는 표가 없다."""
    in_deck: bool
    """덱에 실리는가. 경화식은 안 실린다 — 표로 나가고 식은 주석에만 남는다."""
    curve: list[str] | None = None
    """표가 점 곡선이면 `[x 열, y 열]`. 덱 정의의 표 줄이 이것으로 x·y 를 건다."""
    kind_priority: int | None = None
    """이 블록이 들어 있으면 카드의 종류가 되는가 — 작을수록 먼저, `None` 은 종류가 아님.
    화면이 이것으로 카드 목록을 가른다(블록 이름을 화면에 박지 않는다)."""
    plot: BlockPlotOut | None = None
    """그래프로 보이는 법(2026-10-22) — 있으면 화면이 이 선언대로 점과 계수 선을 그린다."""


class CardRemarkOut(BaseModel):
    """카드에 붙은 코멘트(2026-09-29). **카드의 값·근거와 따로 산다** — 확정 카드에도."""

    id: uuid.UUID
    kind: str
    """`relocated`(근거 시험이 다른 두께의 재료로 옮겨짐) · `publish_requested`(확정 요청)
    · `comment`(사람이 남긴 코멘트, 2026-10-16)."""
    message: str
    """서버가 적은 사실."""
    comment: str | None = None
    """사람이 적은 말."""
    created_by_id: uuid.UUID | None = None
    """누가 — 화면이 「내 코멘트」 에만 지우기 단추를 세운다(판정은 서버)."""
    created_by_name: str | None = None
    via: str | None = None
    """사람이 아닌 길로 들어왔으면 그 이름 — `AI(MCP)`(2026-10-16). 화면에서 쓴 것은
    비어 있다."""
    created_at: datetime


class CardRemarkIn(BaseModel):
    """카드에 남길 코멘트(2026-10-16) — 확정하지 않는 사유 · 검토 의견 · 보완 요청."""

    comment: str = Field(min_length=1, max_length=1000)


class PropertyCardOut(BaseModel):
    id: uuid.UUID
    code: str
    """**불변 고유 번호** — `C-000038`(2026-10-16). 이름은 고칠 수 있고 같은 재료에 같은 이름이
    여러 장이라, 사람이 한 장을 가리키는 손잡이는 이것이다."""
    material_id: uuid.UUID
    material_name: str
    test_type_key: str | None
    """어느 시험에서 나왔나. **빌 수 있다** — 선언 물성만으로 만든 카드다.

    자리표시를 안 넣는다: 아무 시험종류나 채우면 그 카드가 인장시험에서 나온
    것처럼 보이고, 덱을 받은 사람은 그 숫자를 잰 값으로 읽는다."""
    orientation: str | None
    label: str
    status: str
    """`draft` | `published` | `deprecated`. 전환 권한은 D8·D12 참조."""
    source: dict[str, Any]
    blocks: dict[str, Any]
    """물성 블록 묶음. 무엇이 들어 있는지는 `GET /fitting/blocks` 의 선언이 푼다."""
    available_formats: list[str] = []
    """이 카드로 **지금 낼 수 있는** 형식. 누르기 전에 알아야 한다 —
    내려받기를 누른 뒤에 "푸아송비가 없습니다" 를 보는 것은 늦다."""
    problem: str | None = None
    """이 카드를 풀지 못한 이유. 실린 블록을 만든 계산이 지금 코드에 없을 때
    채워진다 — **목록에서 없던 일로 하지 않는다.**"""
    remarks: list[CardRemarkOut] = []
    """붙은 코멘트 — 근거 시험이 다른 재료로 옮겨진 일 따위(오래된 것부터)."""
    point_count: int
    note: str | None
    owner_workspace_name: str | None = None
    """재료의 소속 부서. **카드에 따로 안 둔다** — 재료를 따라간다. 권한이 아니다."""
    published_at: datetime | None
    created_at: datetime
    access: EditAccessOut | None = None
    """지금 이 사람이 고칠 수 있나 — 못 하면 누구에게 물으면 되는지(ADR 0035)."""


class CardFacetOut(BaseModel):
    """거를 수 있는 값 하나와 **그것이 몇 장인가.**

    화면이 한 페이지에서 세면 안 된다. 50장만 받아 세면 「인장시험 12」라고
    적히는데 실제로는 40장일 수 있고, 그러면 **필터 옆의 숫자가 거짓말을 한다.**
    레시피 필터는 목록을 통째로 받으므로 화면에서 세도 됐지만, 카드는 페이지로
    온다.
    """

    key: str
    label: str
    count: int


class CardFacetsOut(BaseModel):
    """무엇으로 거를 수 있나. **지금 걸린 필터와 무관하게 전체를 센다.**

    「무엇이 있나」를 답하는 자리다 — 필터를 걸 때마다 다른 축의 숫자가 같이
    줄면, 필터를 풀기 전에는 그 축에 무엇이 있는지 알 수 없다.
    """

    statuses: list[CardFacetOut]
    test_types: list[CardFacetOut]
    """`test_type_key`. **시험 없이 만든 카드는 `none` 으로 온다** — 안 그러면
    선언 물성 카드가 어느 필터에도 안 걸려 목록에서 사라진다."""
    owners: list[CardFacetOut]
    """재료의 소속 부서. 부서가 없는 재료는 `none`."""


class DeclaredSlotOut(BaseModel):
    """적어 둔 값이 앉을 칸 하나 — **누르기 전에 보여 준다.**"""

    key: str
    label: str
    si_unit: str
    value: float
    """**SI 다.** 화면이 표시 단위로 바꿔 보인다(`InheritedValueOut` 과 같은 규약)."""
    source: str
    """`millsheet` · `standard` · `literature` · `estimate` — 등급이 여기서 갈린다."""


class DeclaredBlockOptionOut(BaseModel):
    """적어 둔 값으로 채울 수 있는 항목란 하나.

    **값이 있다고 다 싣지 않는다.** 고르는 것은 사람이다 — 이방성 카드에 열물성이
    따라 붙으면 그 카드가 무엇의 카드인지 흐려진다.
    """

    key: str
    label: str
    slots: list[DeclaredSlotOut]


class DeclaredCardPreviewOut(BaseModel):
    """적어 둔 값만으로 카드를 만들면 **무엇이 실리는가.**

    화면이 재료 API 를 따로 불러 나름대로 판정하지 않게 하려고 둔다 — 규칙이
    두 벌이 되면 어긋나는 순간 화면이 거짓말을 한다. `FitPreviewOut.elastic` 이
    같은 이유로 있다.

    **누르기 전에 알아야 한다.** 만들기를 누른 뒤에 "적어 둔 물성이 없습니다" 를
    보는 것은 늦다.
    """

    material_name: str
    values: list[InheritedValueOut]
    """실릴 값들. 선언 물성과 물려받은 푸아송비·밀도가 함께 온다."""
    blocks: list[str]
    """생길 블록 이름. 비면 카드를 만들 수 없다."""
    fillable: list[DeclaredBlockOptionOut] = []
    """**고르면 더 실을 수 있는** 항목란들. 탄성·열물성 말고 적어 둔 값이 닿는 칸이
    있는 항목란이 여기 온다 — 화면에서 만든 항목란도 포함이다."""
    synthetic: SyntheticPlasticOut | None = None
    """소성 표를 합성하면 무엇이 지어지는가 — 화면이 스위치 옆에 보여 준다."""


class SyntheticPlasticOut(BaseModel):
    """합성 소성 표의 미리보기 — 켜기 전에 무엇이 지어지는지 안다."""

    ok: bool
    model: str | None = None
    note: str | None = None
    points: int = 0
    why: str | None = None
    """ok=False 인 이유 — 근거가 모자라면 지어내지 않고 이것을 말한다."""


class DeclaredCardSaveRequest(BaseModel):
    """**시험 없이** 선언 물성만으로 카드를 만든다(ADR 0016).

    시험이 하나도 없는 재료는 대표 곡선이 없어서 `POST /cards` 를 탈 수 없었다.
    그런데 탄성계수·열물성은 인장시험이 주지 않는 값이고, 그것만으로도 열해석·
    선형 정적 해석의 덱은 나간다.

    **적합이 없으므로 식도 표도 없다.** 여기서 나오는 카드는 `elastic` 과
    `thermal` 블록만 든다 — 소성 표가 필요한 형식은 `available_formats` 에서
    저절로 빠진다(렌더러가 `Need` 로 선언한다).

    예외가 `synthesize_plastic` 이다 — 선언 스칼라(항복·인장·연신율)로 소성
    표를 **지어** 싣는다. 사람이 켜야 켜지고, 카드 근거와 덱 각주에
    「합성 — 실측이 아니다」 가 반드시 남는다.
    """

    material_id: uuid.UUID
    synthesize_plastic: bool = False
    parameter_set_ids: list[uuid.UUID] = Field(
        default=[],
        description=(
            "함께 실을 **모델 파라미터 벌**(ADR 0029). 재료가 든 것 중에서 고른다 — "
            "카드는 인용할 뿐 소유하지 않는다."
        ),
    )
    block_keys: list[str] = Field(
        default=[],
        description=(
            "함께 실을 **항목란 키**. 미리보기의 `fillable` 에서 고른다 — 적어 둔 값이 "
            "닿는 칸이 하나도 없는 항목란을 고르면 거절한다(빈 칸만 든 블록이 카드에 "
            "앉으면 그 카드가 무엇의 카드인지 흐려진다)."
        ),
    )
    label: str = Field(min_length=1, max_length=120)
    poisson_ratio: float | None = Field(default=None, gt=0, lt=0.5)
    """비우면 재료에 적힌 값을 쓴다. **없으면 없는 채로 둔다.**"""
    density: float | None = Field(default=None, gt=0)
    """**SI(kg/m³)다.** `CardCreateIn.density` 와 같은 검사."""

    @field_validator("density")
    @classmethod
    def check_density(cls, value: float | None) -> float | None:
        return _density_in_si(value)

    note: str | None = None


#: 한 묶음에 담을 수 있는 카드 수. **막는 값이 아니라 사고를 막는 값이다** —
#: 실수로 전부 고른 채 누르면 서버가 수백 장을 렌더링한다.
MAX_BUNDLE_CARDS = 100


class CardBundleRequest(BaseModel):
    """카드 여럿을 한 묶음으로 내보낸다.

    **해석 하나에 재료가 여럿 들어간다.** 한 장씩 내려받아 사람이 폴더에 모으면 그
    묶음이 무엇이었는지가 아무 데도 안 남는다 — 해석자가 「내가 받은 이 덱이 그때
    그 카드가 맞나」 를 물을 때 답할 것이 없다.
    """

    card_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_BUNDLE_CARDS)
    """담을 카드. **서버가 상한을 강제한다** — 목록 엔드포인트와 같은 규칙이다."""

    format: str = "json"
    """덱 형식. 코드 렌더러와 DB 정의 둘 다에서 찾는다."""

    units: str = DEFAULT_UNITS
    """덱의 단위계. 파일 이름과 덱 머리에 들어간다. 기본은 mm·N·tonne(ADR 0036)."""


class GroupCardSaveRequest(BaseModel):
    """묶음에서 카드 — **묶음 플러그인이 `card=` 로 블록을 선언한 것이면 무엇이든.**

    확장 폴더의 묶음(온도별 소성 곡선 …)이 중심 코드 한 줄 없이 카드까지 가는 길이다.
    재료·시험 종류·방향·구성원은 묶음이 들고 있고, 탄성계수는 구성원의 채택 결과
    (`youngs_modulus`)를 평균하고 없으면 재료에 적어 둔 값 — 속도 카드와 같은 규칙.
    """

    group_result_id: uuid.UUID
    label: str = Field(default="", max_length=200)
    poisson_ratio: float | None = Field(default=None, gt=-1, lt=0.5)
    density: float | None = Field(default=None, gt=0)
    note: str | None = Field(default=None, max_length=2000)


class RateCardSaveRequest(BaseModel):
    """속도 의존 소성 카드 — **속도별 묶음(`tensile.rate_family`)에서.**

    묶음이 재료·시험 종류·방향·구성원을 다 들고 있으므로 그 id 하나면 된다.
    탄성계수는 구성원의 채택 결과(`youngs_modulus`)를 평균하고, 없으면 재료에 적어
    둔 값을 쓴다. 푸아송비·밀도는 다른 카드와 같은 규칙으로 물려받는다.
    """

    group_result_id: uuid.UUID
    label: str = Field(default="", max_length=200)
    poisson_ratio: float | None = Field(default=None, gt=-1, lt=0.5)
    density: float | None = Field(default=None, gt=0)
    note: str | None = Field(default=None, max_length=2000)


class LveCardSaveRequest(BaseModel):
    """DMA 변형률 스윕의 선형 구간 탄성률 카드 — **통계 묶음(재료·종류·방향)에서.**

    `youngs_modulus`(선형 구간 E′)와 `lve_strain_limit` 를 낸 채택 결과들의 평균이다.
    시편 수와 변동계수를 카드에 박는다 — 1건이면 평균이 아니라 그 시편의 값이다.
    """

    material_id: uuid.UUID
    test_type_key: str
    orientation: str
    temperature_k: float | None = None
    """어느 **시험 온도** 묶음인가(K, ±2 K 로 맞춘다 — 통계 묶음의 `temperature_k`).

    2026-11-15: 묶음이 시험 종류 · 방향 · 온도로 갈린다. **안 보내면** 그 방향의 묶음이 하나일
    때만 받고(옛 화면 · MCP 그대로), 둘 이상이면 422(`MNX-STATISTICS-0007`, 있는 온도를 댄다).
    `null` 을 보내면 온도 미기재 묶음이다."""
    label: str = Field(default="", max_length=200)
    poisson_ratio: float | None = Field(default=None, gt=-1, lt=0.5)
    density: float | None = Field(default=None, gt=0)
    note: str | None = Field(default=None, max_length=2000)
    include_declared: bool = False
    """재료에 적어 둔 열물성(열팽창·열전도율·비열)을 `thermal` 블록으로 함께 싣는다
    (2026-09-05). 선형탄성구간 카드 한 장으로 진동·열응력 해석이 돌게 — 따로 재료 기본
    정보 카드를 만들어 둘을 이어 붙이지 않아도 된다. 탄성 블록의 E′ 는 그대로다."""


class ViscoelasticCardSaveRequest(BaseModel):
    """점탄성 카드를 만든다 — **시편 하나에서, 또는 묶음에서.**

    ## 둘 중 하나만 준다

    `prony_fit_id` 는 시편 하나의 적합이고, `group_result_id` 는 여럿을 묶은
    것이다(ADR 0020). 둘 다 주면 **어느 쪽이 카드의 근거인지 알 수 없으므로**
    거절한다 — 나중에 「이 값이 어디서 났나」 에 답이 둘이 되면 안 된다.

    한때 이 자리는 묶음을 아예 안 받았다. 그때는 「묶음」 이 통계 묶음뿐이었고,
    마스터커브 하나에 매달린 Prony 를 거기 끼우면 "여러 시편의 평균" 이라는 뜻이
    무너졌기 때문이다. 이제 **점탄성에 맞는 묶음이 따로 생겨** 그 이유가 사라졌다.
    """

    prony_fit_id: uuid.UUID | None = None
    """시편 하나의 적합. 재료·방향은 체인을 따라간다
    (적합 → 마스터커브 → 시험 → 시편 → 시료 → 재료)."""
    group_result_id: uuid.UUID | None = None
    """여러 시편을 묶은 것. 재료는 묶음이 들고 있다."""

    @model_validator(mode="after")
    def _exactly_one(self) -> ViscoelasticCardSaveRequest:
        given = [self.prony_fit_id, self.group_result_id]
        if sum(one is not None for one in given) != 1:
            raise ValueError(
                "prony_fit_id 와 group_result_id 중 정확히 하나를 주세요 — "
                "둘 다 주면 카드의 근거가 둘이 됩니다."
            )
        return self

    label: str = Field(min_length=1, max_length=120)
    poisson_ratio: float | None = Field(default=None, gt=0, lt=0.5)
    """**DMA 는 이것을 재지 않는다.** 재료에서 물려받거나 사람이 넣는다 —
    없으면 없는 채로 두고, `*ELASTIC` 을 못 쓴다고 그때 말한다."""
    density: float | None = Field(default=None, gt=0)
    note: str | None = None


class DmaTemperatureCardPreviewRequest(BaseModel):
    """온도별 저장 탄성률 카드의 **계산에 드는 것** — 미리보기가 이것만 받는다(2026-11-15).

    v1.285.0 보고: DMA 온도별 E′ 를 잰 물성으로 넘길 길이 없었다. 표가 재료 · 방향은 체인을
    따라간다(표 → 시험 → 시편 → 시료 → 재료). **표 여럿이면 시편 평균이다** — 같은 재료 ·
    시험 종류 · 방향 · 주파수 · 잰 것(E/G)이고 시험 하나에 표 하나여야 한다.
    """

    modulus_table_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    poisson_ratio: float | None = Field(default=None, gt=0, lt=0.5)
    """전단(G′)으로 잰 표를 E 로 옮길 때만 쓴다. 비우면 재료에서 물려받는다."""
    average: Literal["matched", "grid", "union"] = "matched"
    """표 여럿을 어떻게 평균하나(2026-11-14, VOC 48). `matched` 모든 시편에 짝(±0.5 K)이 있는
    온도만(지금), `grid` 공통 온도 격자에서 log E′ 보간 평균(온도를 올리며 잰 시험), `union`
    시편마다 잰 온도를 모두 모은 표(한 온도씩 잰 시험)."""
    grid_step_k: float = Field(default=1.0, gt=0, le=50)
    """`grid` 의 격자 간격(K)."""


class DmaTemperatureCardSaveRequest(DmaTemperatureCardPreviewRequest):
    """온도별 저장 탄성률 카드 만들기 — 계산에 드는 것 + 이름 · 메모."""

    label: str = Field(min_length=1, max_length=120)
    note: str | None = None


class DmaPreviewTableOut(BaseModel):
    """평균에 든 표 하나 — 화면이 평균 곡선 뒤에 시편마다의 곡선을 겹쳐 그린다."""

    test_run_id: uuid.UUID
    record_name: str
    specimen_name: str
    points: list[list[float]]
    """`[온도(K), 저장 탄성률(Pa)]` — 카드와 같이 G′ 는 E 로 옮긴 값이다."""


class DmaTemperaturePreviewOut(BaseModel):
    """온도별 저장 탄성률 카드를 만들면 **무엇이 나오는지**(2026-11-15, VOC 48)."""

    rows: list[dict[str, float]]
    """카드 블록의 줄 그대로 — `temperature` · `storage_modulus` · `storage_cv` ·
    `sample_count` …."""
    notes: list[str]
    """카드 근거에 실릴 메모 — 평균에서 뺀 온도 · 한 시편뿐인 줄 · 로트 섞임."""
    cautions: list[str]
    """그중 **확정 전에 볼 것**(워크벤치가 경고로 세는 것)."""
    sample_count: int
    lot_count: int
    rows_by_sample_count: dict[str, int]
    """기여 시편 수 → 그런 줄의 수. `{"3": 198, "2": 49, "1": 4}`."""
    tables: list[DmaPreviewTableOut]


class PropertyCardUpdateRequest(BaseModel):
    """**이름과 메모만.** 값은 못 바꾼다.

    카드는 불변이다 — 물성 블록을 고치는 길은 없고, 고치려면
    새로 만든다(ADR 0007 과 같은 모델). 그런데 그 원칙이 **이름 오타까지 못 고치게**
    만들고 있었다. 지우고 다시 만드는 수밖에 없었고, 그러면 적합을 다시 돌린다.

    확정된 카드는 이름도 못 바꾼다. 그 이름으로 덱이 이미 나갔을 수 있다.
    """

    label: str | None = Field(default=None, min_length=1, max_length=120)
    note: str | None = None


class PublishAskIn(BaseModel):
    """확정 요청 — 자료 관리자에게 남길 말(2026-10-15). 비어도 된다."""

    note: str | None = Field(default=None, max_length=500)


class PublishAskOut(BaseModel):
    notified: int
    """알린 자료 관리자 수. 0 이면 알릴 사람이 없다 — 요청은 카드 코멘트로만 남는다."""
    card: PropertyCardOut


class BomDeckRowIn(BaseModel):
    """BOM 한 줄의 확정 — 사내 카드가 있으면 그것, 없으면 문헌 재료.

    **재료 id 만 주어도 된다**(2026-09-16). 연결된 플랫폼은 카드 id 를 모른다 —
    재료와 시뮬레이션 안의 번호(MID)와 솔버만 안다. 서버가 그 재료의 카드 중
    그 형식으로 나오는 것을 고른다(확정된 것 먼저).
    """

    mid: int
    name: str = Field(min_length=1, max_length=200)
    """부품표의 원문 이름 — 건너뛴 줄을 사람이 알아보는 데 쓴다."""
    card_id: uuid.UUID | None = None
    material_id: uuid.UUID | None = None
    """사내 재료. `card_id` 가 없을 때 서버가 카드를 고른다."""
    catalog_material_id: uuid.UUID | None = None
    format: str | None = None
    """이 줄만 다른 형식으로. 비우면 요청의 `format`. 같은 솔버여야 한다."""
    synthesize: bool = False
    """문헌 스칼라로 곡선을 **지어** 그 파일 솔버의 탄소성 형식까지 낸다(LS-DYNA 면 *MAT_024)
    — 사람이 켜야 켜진다. 지은 곡선은 덱 각주에 「합성 — 실측이 아니다」 와 모델·주의가
    실린다."""


class BomDeckIn(BaseModel):
    rows: list[BomDeckRowIn] = Field(min_length=1, max_length=200)
    units: str | None = None
    """단위계 key. 비우면 SI."""
    format: str | None = None
    """카드에 쓸 **솔버 형식**(`GET /fitting/formats` 의 key — abaqus · openradioss · dyna …).
    비우면 전처럼 LS-DYNA 안에서 카드마다 가장 곡선다운 것을 고른다. 한 파일은 한
    솔버다 — 줄마다 다른 솔버를 섞을 수 없다."""
    lit_format: str | None = None
    """문헌 재료에 쓸 형식(`GET /catalog/deck/formats` 의 key). **비우면 이 파일 솔버의
    기본** — LS-DYNA 면 `dyna_elastic`, Abaqus 면 `abaqus_elastic` 처럼 구조(선형) 형식.
    문헌 값은 사내 물성 매핑을 거쳐 실린다(2026-09-28 — 전에는 LS-DYNA 만 됐다)."""
    on_missing_yield: Literal["elastic", "reject"] = "elastic"
    """소성 표가 없는 줄(항복이 없거나 「곡선 합성」 을 안 켠 문헌 줄)을 어떻게
    하나(2026-11-17).

    `elastic` — 전처럼 탄성 형식으로 내되 **`fallbacks` 에 빠짐없이 적는다**. `reject` — 그
    줄을 `skipped` 로 보내 덱에 탄성 재료가 하나도 안 들어간다. 항복 없이 인장강도를 평탄부로
    지은 합성 표(`yield_from_uts`)도 같다. 사람이 탄성 형식을 직접 고른 줄(`format` ·
    `lit_format`)은 대체가 아니다."""
    base_deck: str | None = Field(default=None, max_length=5_000_000)
    """받는 쪽 해석 모델의 LS-DYNA 덱(재료 카드만 있어도 된다) — `keep_deck_values` 가 읽는다.
    """
    keep_deck_values: bool = False
    """켜면 `base_deck` 에 같은 MID 가 있는 줄은 **그 덱의 ro · e · pr 을 그대로** 두고 곡선 ·
    그 밖의 값만 MatNexus 것을 싣는다(2026-11-17). 끄면 전처럼 MatNexus 값으로 나간다 — 재료를
    통째로 바꿔 넣는 쪽에서는 모델이 쓰던 세 값이 말없이 바뀐다. 첫 카드가 `MID RO E PR` 인
    키워드만 읽는다 (`matcore.export.dyna_base`)."""


class BomDeckSkippedOut(BaseModel):
    mid: int
    name: str
    why: str


class BomDeckFallbackOut(BaseModel):
    """소성 없이 나간 줄 — **조용히 탄성으로 바꾸지 않았다는 증거**(2026-11-17)."""

    mid: int
    name: str
    kind: Literal["elastic", "yield_from_uts"]
    """`elastic` 소성 표 없이 탄성 형식 · `yield_from_uts` 항복 없이 인장강도를 평탄부로 지은
    합성 표."""
    format: str
    """실제로 나간 형식의 key."""
    why: str


class BomDeckRowOut(BaseModel):
    """줄 하나가 무엇으로 나갔나 — **덱의 MID 에서 카드 · 재료 · 시험으로 거꾸로 가는
    길**(2026-11-17).

    전에는 재료 id 만 준 줄에서 서버가 어느 카드를 골랐는지가 덱 글자 안의 주석뿐이었고, 그
    주석에도 재료 · 시험 id 가 없었다. 그래서 덱 값의 출처를 되짚을 수 없었다(HWAX 연결)."""

    mid: int
    name: str
    status: Literal["rendered", "skipped"]
    format: str | None = None
    source: Literal["card", "literature"] | None = None
    card_id: uuid.UUID | None = None
    card_code: str | None = None
    card_status: str | None = None
    material_id: uuid.UUID | None = None
    material_code: str | None = None
    material_name: str | None = None
    test_run_ids: list[uuid.UUID] = []
    test_run_codes: list[str] = []
    """카드의 근거 시험 — 선언 물성 카드면 비어 있다(시험이 없다)."""
    catalog_material_id: uuid.UUID | None = None
    catalog_material_name: str | None = None
    curve_origin: str | None = None
    """문헌 줄의 곡선 출처 — `measured` · `digitized`(그림에서 읽음) · `fitted` · `synthetic` ·
    없음(`litdeck.curve_origin`)."""
    fallback: Literal["elastic", "yield_from_uts"] | None = None
    kept: dict[str, float] = {}
    """받은 덱에서 지킨 값(`ro` · `e` · `pr`, 덱의 단위) — `keep_deck_values`."""
    why: str | None = None
    """건너뛴 줄의 까닭(`skipped` 와 같다)."""


class BomDeckOut(BaseModel):
    text: str
    filename: str
    format_family: str
    """이 파일의 솔버(`dyna` · `abaqus` · `openradioss`) — 받는 쪽이 확장자로 짐작하지 않게."""
    skipped: list[BomDeckSkippedOut]
    notes: list[str]
    card_count: int
    """사내 카드로 실린 부품 수 — 문헌 수와 갈라 보여야 혼합이 보인다."""
    literature_count: int
    synthetic_count: int = 0
    """합성 곡선으로 실린 부품 수 — 문헌 스칼라 수와도 갈라 보인다."""
    measured_curve_count: int = 0
    """**문헌 실측 곡선**으로 실린 부품 수(2026-11-08) — 응력-변형률 한 벌을 소성 표로 옮겼거나
    고무의 그 곡선에 초탄성 식을 맞춘 줄. 「곡선 합성」 을 켰어도 잰 곡선을 썼으면 여기로
    센다 — 합성으로 세면 사람은 실측을 지어낸 것으로 읽는다."""
    digitized_curve_count: int = 0
    """**그림에서 읽은 문헌 곡선**으로 실린 부품 수(2026-11-28) — 실측 수에 넣지 않는다."""
    literature_format: str | None = None
    """문헌 줄에 쓴 형식 — 비워 보냈으면 서버가 고른 것이다."""
    rows: list[BomDeckRowOut] = []
    """요청 줄마다 — 무엇으로 나갔고 어디서 왔나(계보)."""
    fallbacks: list[BomDeckFallbackOut] = []
    """소성 없이 나간 줄 전부 — `on_missing_yield=elastic` 일 때. `reject` 면 그 줄은 `skipped`
    에."""


# ── 카드 항목란을 화면에서 정의한다 (ADR 0033) ────────────────────────────────


class CardSlotIn(BaseModel):
    """항목란이 담는 값 하나, 또는 표의 열 하나."""

    key: str = Field(min_length=2, max_length=40)
    label: str = Field(min_length=1, max_length=120)
    si_unit: str = Field(default="1", max_length=40)
    """**SI 정본으로 적는다**(Pa · 1 · K). 단위표에 없으면 저장이 거절된다."""
    help: str | None = Field(default=None, max_length=500)
    property_key: str | None = Field(default=None, max_length=120)
    """물성 사전의 낱말. 이어 두면 문헌값·선언값과 **같은 물성으로** 묶인다."""


class CardBlockCreate(BaseModel):
    key: str = Field(min_length=2, max_length=40)
    """카드 안의 이름이자 덱 정의가 가리키는 이름. **한 번 만들면 못 바꾼다.**"""
    label: str = Field(min_length=1, max_length=120)
    help: str = Field(default="", max_length=1000)
    produces: list[CardSlotIn] = []
    rows: list[CardSlotIn] = []
    sort_order: int = Field(default=200, ge=0, le=999)
    kind_priority: int | None = Field(default=None, ge=1, le=999)
    """이 항목란이 들어 있으면 카드의 **종류**가 되는가 — 작을수록 먼저, 비우면 아님."""
    curve_x: str | None = Field(default=None, max_length=60)
    curve_y: str | None = Field(default=None, max_length=60)
    from_tests: list[str] = []
    measured: bool = False
    """값이 시험에서 나오는가. 등급 판정이 표본 수로 등급을 매길지 정한다."""
    cross_orientation: bool = False
    """값이 **여러 방향을 함께 써서** 나오는가(ADR 0034). 켜면 그 카드는 방향 검사를
    면제받고 방향이 비워진다 — 안 켜면 세 방향을 묶은 카드가 422 로 막힌다."""


class CardBlockUpdate(BaseModel):
    """**키는 없다** — 카드가 그 키로 값을 들고 있어 못 바꾼다."""

    label: str | None = Field(default=None, min_length=1, max_length=120)
    help: str | None = Field(default=None, max_length=1000)
    produces: list[CardSlotIn] | None = None
    rows: list[CardSlotIn] | None = None
    sort_order: int | None = Field(default=None, ge=0, le=999)
    kind_priority: int | None = Field(default=None, ge=1, le=999)
    curve_x: str | None = Field(default=None, max_length=60)
    curve_y: str | None = Field(default=None, max_length=60)
    from_tests: list[str] | None = None
    measured: bool | None = None
    cross_orientation: bool | None = None
    enabled: bool | None = None


class CardBlockOut(BaseModel):
    id: uuid.UUID
    key: str
    label: str
    help: str
    produces: list[CardSlotIn]
    rows: list[CardSlotIn]
    sort_order: int
    kind_priority: int | None
    curve_x: str | None
    curve_y: str | None
    from_tests: list[str]
    measured: bool
    cross_orientation: bool
    version: int
    enabled: bool
    installed: bool
    """지금 레지스트리에 얹혀 있는가. 켜 뒀는데 거짓이면 **선언에 탈이 난 것**이다 —
    기동 로그에 이유가 남는다."""
    card_count: int
    """이 항목란을 담고 있는 카드 수. 0 이 아니면 못 지우고 끄기만 한다."""
    created_at: datetime
    updated_at: datetime


# ── 계보 — 덱 값에서 재료 · 시험으로 거꾸로 (2026-11-17) ─────────────────────────


class LineageRunOut(BaseModel):
    id: uuid.UUID
    code: str | None = None
    name: str | None = None
    adopted_result_id: uuid.UUID | None = None
    """그 시험의 채택 결과 — 카드는 이 결과의 값으로 만들어졌다(만든 뒤 바뀌었을 수 있다)."""
    deleted: bool = False
    """지워졌거나 찾을 수 없는 시험 — 근거가 휴지통에 있다."""
    curve_origin: str | None = None
    """그 시험의 **지금** 곡선 출처(`measured` · `digitized` · `deck_restored` ·
    `synthetic`)."""


class LineageValueOut(BaseModel):
    block: str
    key: str
    label: str
    value_si: float
    si_unit: str
    origin: str
    """사람이 읽는 출처 — 「이 시험들에서 잰 값」 · 「사람이 적은 값 (문헌)」 …"""
    source: str
    """출처 코드 그대로(`measured` · `declared:handbook` …)."""
    reference: str | None = None


class CardLineageOut(BaseModel):
    """카드 하나의 계보 — 덱의 값이 어느 재료 · 시험 · 근거에서 왔나."""

    card_id: uuid.UUID
    card_code: str
    card_status: str
    label: str | None = None
    test_type: str | None = None
    orientation: str | None = None
    default_mid: int
    """`mid` 를 안 주고 낸 덱의 MID — 카드 id 에서 만든 수(`export.solver_id_from`)."""
    material_id: uuid.UUID | None = None
    material_code: str | None = None
    material_name: str | None = None
    test_runs: list[LineageRunOut] = []
    sample_count: int | None = None
    declared_only: bool = False
    """시험 없이 재료에 적힌 값으로만 만든 카드."""
    basis: dict[str, Any] = {}
    """시험 말고 그 카드의 근거 — 묶음 결과 · 마스터 곡선 · Prony · 계수 묶음 id."""
    values: list[LineageValueOut] = []


class DeckLineageIn(BaseModel):
    deck: str = Field(min_length=1, max_length=5_000_000)
    """MatNexus 가 낸 덱 글자(손으로 합친 것도) — 머리 주석의 카드 · 문헌 재료 id 를 읽는다."""
    mid: int | None = None
    """주면 그 MID 의 재료만."""


class DeckLineageItemOut(BaseModel):
    mid: int | None = None
    keyword: str | None = None
    card: CardLineageOut | None = None
    catalog_material_id: uuid.UUID | None = None
    catalog_material_name: str | None = None
    note: str | None = None
    """출처를 못 찾은 까닭 — 머리 주석이 없다(손으로 고친 덱) · 볼 수 없거나 지워진 카드."""


class DeckLineageOut(BaseModel):
    materials: list[DeckLineageItemOut]
