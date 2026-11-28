"""DMA 처리 단계 — **장비가 준 것과 우리가 낼 것을 가른다.**

DMA 는 인장과 사정이 정반대다. 인장은 하중·변위라는 날것을 받아 우리가 응력·
변형률을 만들지만, DMA 장비는 저장·손실 탄성률을 **이미 계산해서** 준다. 그래서
여기 있는 단계들은 새로 만드는 것이 아니라 **채우고 바꾸는** 일을 한다.

    파생 열     tan δ · |E*| · 위상각. 파일이 주면 그대로 쓰고, 안 주면 만든다
    주파수      ω = 2πf. 파일마다 한쪽만 있다
    Tg          정의마다 값이 다르다 — 무엇으로 쟀는지가 값과 함께 남아야 한다
    E → G       보여 주기만 한다 — 카드는 E 로 담고 덱이 카드의 ν 로 G 를 만든다

## 왜 파일이 주는 값을 다시 계산하는가

`tan_delta`·`complex_modulus`·`phase_angle` 은 DMA 시험 종류에서 **선택 채널**
이다 — 장비·표에 따라 있기도 없기도 하다(실측: 마스터커브 표에만 있는 것이
있었다). 없으면 뒤 단계가 통째로 막히므로, 정의대로 채워 두는 자리가 필요하다.

파일이 이미 준 열을 덮을 때는 **덮었다고 적는다.** 조용히 바꾸면 "장비 값인가
우리 값인가" 를 나중에 답할 수 없다.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from matcore.processing import (
    Frame,
    ProcessingError,
    Scalar,
    StepResult,
    option_float,
    option_text,
)
from matcore.registry import ParamSpec, Produced, register

#: DMA 시험 종류의 채널 키. **저장된 계약이라 코드가 이 이름으로 건다.**
STORAGE = "storage_modulus"
LOSS = "loss_modulus"
TEMPERATURE = "temperature"
FREQUENCY = "frequency"
ANGULAR = "angular_frequency"

TAN_DELTA = "tan_delta"
COMPLEX = "complex_modulus"
PHASE = "phase_angle"


#: 전단 채널(G′ · G″) — 레오미터 진동처럼 채널 이름부터 G 인 시험(2026-10-20).
SHEAR_STORAGE = "shear_storage_modulus"
SHEAR_LOSS = "shear_loss_modulus"


def _moduli(frame: Frame, options: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    # 열을 안 골랐고 E′ 열이 없으면 **G′ 열을 찾는다**(2026-10-20) — tan δ · 복소 탄성률은
    # E 든 G 든 같은 식이다. 전에는 전단 시험에서 열을 손으로 골라야만 돌았다(사용자 보고).
    # **기본값을 그대로 보낸 것도 「안 골랐다」 로 본다** — 처리 화면은 열 칸의 기본값
    # (`storage_modulus`)을 채워 보내므로, 빈 값만 보면 화면에서는 이 대체가 한 번도 안 탔다
    # (2026-10-20 검토).
    shear = STORAGE not in frame.columns and SHEAR_STORAGE in frame.columns
    asked_storage = str(options.get("storage") or "")
    asked_loss = str(options.get("loss") or "")
    storage_key = SHEAR_STORAGE if shear and asked_storage in ("", STORAGE) else asked_storage
    loss_key = SHEAR_LOSS if shear and asked_loss in ("", LOSS) else asked_loss
    storage_key = storage_key or STORAGE
    loss_key = loss_key or LOSS
    storage = frame.require(storage_key, what="저장 탄성률")
    loss = frame.require(loss_key, what="손실 탄성률")
    if np.any(storage <= 0):
        raise ProcessingError(
            "저장 탄성률에 0 이하가 있습니다. tan δ 는 저장 탄성률로 나누므로 "
            "그 점에서 무한대가 됩니다 — 먼저 그 구간을 잘라내세요."
        )
    return storage, loss


@register(
    id="dma.derived",
    kind="processing",
    label="tan δ · 복소 탄성률",
    params=(
        ParamSpec(
            name="storage", label="저장 탄성률 열", type="str", role="column", default=STORAGE
        ),
        ParamSpec(
            name="loss", label="손실 탄성률 열", type="str", role="column", default=LOSS
        ),
    ),
    applies_to=("dma_sweep",),
    # 전단 채널로 재는 시험에도 선다 — 안쪽 튜플은 「그중 하나」.
    requires_channels=((STORAGE, SHEAR_STORAGE), (LOSS, SHEAR_LOSS)),
    makes_columns=(
        Produced(
            key=TAN_DELTA,
            label="손실계수",
            si_unit="1",
            help="E″/E′. 피크 온도를 Tg 로 읽는 정의가 이 열을 씁니다.",
        ),
        Produced(
            key=COMPLEX,
            label="복소 탄성률",
            si_unit="Pa",
            help="√(E′² + E″²). 크기만 보는 자리에서 씁니다.",
        ),
        Produced(
            key=PHASE,
            label="위상각",
            si_unit="rad",
            help="atan(E″/E′). tan δ 와 같은 것을 각도로 본 값입니다.",
        ),
    ),
    order=10,
    version="1",
)
def derived(frame: Frame, options: dict[str, Any]) -> StepResult:
    """저장·손실 탄성률에서 tan δ·|E*|·위상각을 낸다.

    **정의 그대로다.** 그런데도 단계로 두는 이유는, 이 열들이 선택 채널이라 파일
    에 따라 없기 때문이다 — 없으면 Tg 판정이 통째로 막힌다.
    """
    storage, loss = _moduli(frame, options)
    tan_delta = loss / storage

    overwritten = [key for key in (TAN_DELTA, COMPLEX, PHASE) if key in frame.columns]
    notes: list[str] = []
    if overwritten:
        # **조용히 덮으면 "장비 값인가 우리 값인가" 를 못 답한다.**
        notes.append(
            f"파일이 준 열을 계산값으로 덮었습니다: {', '.join(overwritten)}. "
            f"정의(E″/E′)대로 다시 냈습니다."
        )

    return StepResult(
        frame.with_columns(
            {
                TAN_DELTA: tan_delta,
                COMPLEX: np.hypot(storage, loss),
                PHASE: np.arctan2(loss, storage),
            },
            {TAN_DELTA: "1", COMPLEX: "Pa", PHASE: "rad"},
        ),
        notes=tuple(notes),
    )


@register(
    id="dma.frequency",
    kind="processing",
    label="주파수 ↔ 각주파수",
    params=(
        ParamSpec(
            name="direction",
            label="방향",
            type="choice",
            default="to_angular",
            choices=("to_angular", "to_frequency"),
            choice_labels={
                "to_angular": "주파수 → 각주파수 (ω = 2πf)",
                "to_frequency": "각주파수 → 주파수 (f = ω/2π)",
            },
            help="파일마다 한쪽만 있습니다. 마스터커브는 주파수축을 씁니다.",
        ),
    ),
    applies_to=("dma_sweep",),
    requires_channels=(("frequency", "angular_frequency"),),
    makes_columns=(
        Produced(key=ANGULAR, label="각주파수", si_unit="rad/s"),
        Produced(key=FREQUENCY, label="주파수", si_unit="Hz"),
    ),
    order=20,
    version="1",
)
def frequency(frame: Frame, options: dict[str, Any]) -> StepResult:
    """없는 쪽을 만든다.

    **한쪽만 오는 파일이 있다.** 실측: 첫 스윕 표에만 `Frequency` 가 있고 나머지
    여섯에는 없었다. 그 상태로는 마스터커브가 못 돈다.
    """
    direction = option_text(options, "direction", ("to_angular", "to_frequency"))
    if direction == "to_angular":
        source = frame.require(FREQUENCY, what="주파수")
        return StepResult(
            frame.with_columns({ANGULAR: 2.0 * math.pi * source}, {ANGULAR: "rad/s"})
        )
    source = frame.require(ANGULAR, what="각주파수")
    return StepResult(
        frame.with_columns({FREQUENCY: source / (2.0 * math.pi)}, {FREQUENCY: "Hz"})
    )


#: 유리전이온도의 정의들. 화면의 선택지와 계산이 같은 목록을 본다.
GLASS_METHODS = ("tan_delta_peak", "loss_peak", "storage_onset", "storage_tangent_onset")

#: 자동 기준선 — 이보다 완만한 구간(가장 가파른 기울기 대비)을 유리 영역으로 본다.
BASELINE_SLOPE_RATIO = 0.1


def _finite_rows(*columns: np.ndarray) -> tuple[list[np.ndarray], int]:
    """**값이 빈(NaN) 행을 뺀다** — 남은 열들과 뺀 행 수.

    리더는 빈 셀을 NaN 으로 두는데 `np.argmax` 는 NaN 을 만나면 그 자리를 돌려준다. 그래서
    손실 탄성률 칸 하나가 빈 행이 Tg 가 됐다 — 110 ℃ 피크가 25 ℃ 로(2026-11-28 전반 점검,
    인장 · 굽힘은 11-14 · 11-15 에 막은 것과 같은 꼴)."""
    arrays = [np.asarray(one, dtype=float) for one in columns]
    keep = np.logical_and.reduce([np.isfinite(one) for one in arrays])
    return [one[keep] for one in arrays], int(keep.size - np.count_nonzero(keep))


def _tangent_onset(
    temperature: np.ndarray, storage: np.ndarray, options: dict[str, Any]
) -> tuple[float, float, tuple[str, ...]]:
    """ASTM E1640 의 저장 탄성률 온셋 — log E′ 의 **두 접선이 만나는 온도.**

    하나는 유리 영역(전이 앞 평탄부)에 맞춘 기준선, 하나는 전이에서 가장 가파른 점
    (변곡점)의 접선이다. 로그로 보는 것은 규격의 그림이 그렇기 때문이다 — E′ 가 몇 자릿수
    떨어지는 곡선을 선형으로 보면 평탄부가 0 에 붙어 접선이 뜻을 잃는다.

    **기준선 구간을 못 잡으면 짐작하지 않는다.** 스윕이 전이 한가운데서 시작하면 「평탄부」
    가 없고, 그때 첫 두 점에 선을 그으면 그럴듯한 온도가 나온다.
    """
    if np.any(storage <= 0):
        raise ProcessingError("저장 탄성률에 0 이하가 있어 로그로 볼 수 없습니다.")
    order = np.argsort(temperature, kind="stable")
    t = np.asarray(temperature, dtype=float)[order]
    y = np.log10(np.asarray(storage, dtype=float)[order])
    if np.any(np.diff(t) <= 0):
        raise ProcessingError(
            "같은 온도의 점이 여럿입니다 — 온도 스윕 하나(한 주파수)만 남기고 보세요."
        )
    slope = np.gradient(y, t)
    steepest = int(np.argmin(slope))
    if slope[steepest] >= 0:
        raise ProcessingError("저장 탄성률이 온도에 따라 떨어지는 구간이 없습니다.")
    if steepest in (0, len(t) - 1):
        raise ProcessingError(
            "가장 가파른 점이 스윕의 끝에 있습니다 — 전이가 구간 밖에 걸쳐 있습니다. "
            "온도 범위를 넓혀 다시 재세요."
        )

    start_raw = options.get("baseline_start")
    end_raw = options.get("baseline_end")
    if start_raw is None and end_raw is None:
        flat = np.abs(slope[:steepest]) <= BASELINE_SLOPE_RATIO * abs(slope[steepest])
        # 처음부터 이어진 평탄 구간만 — 중간에 잠깐 평평한 점을 기준선에 섞지 않는다.
        stop = int(np.argmin(flat)) if not flat.all() else steepest
        mask = np.zeros_like(t, dtype=bool)
        mask[:stop] = True
        how = "자동"
    else:
        low = option_float(options, "baseline_start", float(t[0]))
        high = option_float(options, "baseline_end", float(t[steepest]))
        if low >= high:
            raise ProcessingError(f"유리 영역 시작({low:g} K)이 끝({high:g} K) 이상입니다.")
        mask = (t >= low) & (t <= high) & (np.arange(len(t)) < steepest)
        how = "지정"
    if int(mask.sum()) < 3:
        raise ProcessingError(
            f"유리 영역(기준선)으로 쓸 점이 {int(mask.sum())}개뿐입니다 — 3개 이상이어야 "
            f"접선이 뜻을 갖습니다. 「유리 영역 시작 · 끝」 을 직접 주거나, 전이 앞을 더 "
            f"낮은 온도부터 재세요."
        )

    base_slope, base_intercept = np.polyfit(t[mask], y[mask], 1)
    tangent_slope = float(slope[steepest])
    tangent_intercept = float(y[steepest] - tangent_slope * t[steepest])
    if not tangent_slope < base_slope:
        raise ProcessingError(
            "변곡점의 접선이 기준선보다 가파르지 않습니다 — 전이가 아닙니다."
        )
    onset = float((tangent_intercept - base_intercept) / (base_slope - tangent_slope))
    if not t[0] <= onset <= t[steepest]:
        raise ProcessingError(
            f"두 접선이 관측 구간 앞에서 만납니다({onset:.4g} K) — 외삽한 온셋은 내지 "
            f"않습니다. 기준선 구간을 확인하세요."
        )
    modulus = float(10 ** (base_slope * onset + base_intercept))
    notes = (
        f"기준선({how}): {t[mask][0]:.5g}~{t[mask][-1]:.5g} K 의 {int(mask.sum())}점. "
        f"변곡점: {t[steepest]:.5g} K. 두 접선(log E′)이 {onset:.5g} K 에서 만납니다.",
    )
    return onset, modulus, notes


@register(
    id="dma.glass_transition",
    kind="processing",
    label="유리전이온도",
    params=(
        ParamSpec(
            name="method",
            label="정의",
            type="choice",
            default="tan_delta_peak",
            choices=GLASS_METHODS,
            choice_labels={
                "tan_delta_peak": "tan δ 피크",
                "loss_peak": "손실 탄성률 피크",
                "storage_onset": "저장 탄성률 낙폭 지점 (최댓값 대비)",
                "storage_tangent_onset": "저장 탄성률 온셋 (접선 교점, ASTM E1640)",
            },
            help=(
                "셋은 보통 몇 °C 씩 다릅니다. 어느 것으로 쟀는지를 안 적으면 "
                "다른 정의로 보고된 값과 비교할 수 없습니다."
            ),
        ),
        ParamSpec(
            name="drop",
            label="낙폭 (최댓값 대비)",
            type="float",
            unit="1",
            default=0.5,
            when={"method": ("storage_onset",)},
            help=(
                "저장 탄성률이 최댓값에서 이 비율만큼 떨어진 첫 온도를 씁니다(0.5 = 절반). "
                "접선 교점 온셋(ASTM E1640)이 아닙니다 — 낙폭을 크게 잡을수록 값이 높아집니다."
            ),
        ),
        ParamSpec(
            name="baseline_start",
            label="유리 영역 시작",
            type="float",
            unit="K",
            dimension="temperature",
            when={"method": ("storage_tangent_onset",)},
            help=(
                "기준선 접선을 그을 유리 영역(전이 앞의 평탄부). 비우면 스윕 처음부터 "
                "log E′ 기울기가 가장 가파른 곳의 10% 안쪽인 구간을 씁니다."
            ),
        ),
        ParamSpec(
            name="baseline_end",
            label="유리 영역 끝",
            type="float",
            unit="K",
            dimension="temperature",
            when={"method": ("storage_tangent_onset",)},
            help="전이가 시작되기 전까지. 시작과 함께 비우면 자동으로 잡습니다.",
        ),
        ParamSpec(
            name="temperature", label="온도 열", type="str", role="column", default=TEMPERATURE
        ),
    ),
    applies_to=("dma_sweep",),
    requires_channels=(("temperature",), ("tan_delta", "loss_modulus")),
    makes_values=(
        Produced(
            key="glass_transition",
            label="유리전이온도",
            si_unit="K",
            help="정의에 따라 값이 다릅니다. 무엇으로 쟀는지가 단계 설정에 남습니다.",
            # 문헌도 같은 키 하나에 DSC·DMA·TMA 값을 섞어 담는다 — 조건에 기법이 남는다.
            property_key="thermal.glass_transition",
        ),
        Produced(
            key="glass_transition_peak",
            label="피크에서의 값",
            si_unit="1",
            help="tan δ 피크면 그 tan δ 값. 피크가 뚜렷한지 보는 근거입니다.",
        ),
    ),
    order=60,
    # 2: 낙폭 지점을 낮은 온도 쪽에서 찾는다(전에는 파일의 점 순서를 탔다, 2026-11-15).
    version="2",
)
def glass_transition(frame: Frame, options: dict[str, Any]) -> StepResult:
    """온도 스윕에서 Tg 를 잡는다. 곡선은 안 바뀐다.

    **정의마다 값이 다르다.** tan δ 피크가 가장 높고 저장 탄성률 온셋이 가장
    낮은 것이 보통이며, 그 차이는 몇 °C 에서 십수 °C 까지 간다. 여기의 셋째 정의는
    온셋(접선 교점, ASTM E1640)이 **아니라** 최댓값에서 정한 비율만큼 떨어진 첫
    온도다 — 기본 절반이면 전이의 한가운데라 온셋보다 높다. 라벨이 오래 「온셋 (접선
    교점)」 이었다가 바로잡혔다(2026-09-30, 가이드를 코드와 대조하다 드러났다). 그
    온셋은 넷째 정의(`storage_tangent_onset`)로 따로 둔다(2026-10-04).

    하나로 박아 두면 다른 정의로 보고된 값과 비교가 안 되고, 조용히 바꾸면 예전 값과
    어긋난다 — 탄성계수 단계와 같은 판단이다.

    그리고 tan δ 피크 온도는 **모드와 주파수에 의존한다.** 규격 번호만 적힌
    보고서로는 재현이 안 된다는 것이 DMA 규격 문헌의 결론이다.
    """
    method = option_text(options, "method", GLASS_METHODS)
    temperature_key = str(options.get("temperature") or TEMPERATURE)
    temperature = frame.require(temperature_key, what="온도")

    if method == "tan_delta_peak":
        series = frame.require(TAN_DELTA, what="tan δ")
    elif method == "loss_peak":
        series = frame.require(LOSS, what="손실 탄성률")
    else:
        series = frame.require(STORAGE, what="저장 탄성률")

    (temperature, series), dropped = _finite_rows(temperature, series)
    if len(temperature) < 3:
        raise ProcessingError("온도 점이 3개 미만입니다. 스윕이 아닙니다.")
    notes: list[str] = []
    if dropped:
        notes.append(f"값이 빈 행 {dropped}개는 빼고 찾았습니다.")
    if method == "storage_tangent_onset":
        onset, modulus, said = _tangent_onset(temperature, series, options)
        return StepResult(
            frame,
            notes=(*notes, *said),
            scalars=(
                Scalar(
                    key="glass_transition",
                    label="유리전이온도",
                    value=onset,
                    si_unit="K",
                    dimension="temperature",
                ),
                Scalar(
                    key="glass_transition_peak",
                    label="피크에서의 값",
                    value=modulus,
                    si_unit="Pa",
                ),
            ),
        )
    if method == "storage_onset":
        drop = option_float(options, "drop", 0.5)
        if not 0 < drop < 1:
            raise ProcessingError(f"낙폭은 0 과 1 사이여야 합니다: {drop}")
        # 유리 영역(가장 높은 저장 탄성률)에서 그 비율만큼 떨어진 첫 점.
        target = float(np.max(series)) * (1.0 - drop)
        below = np.flatnonzero(series <= target)
        if below.size == 0:
            raise ProcessingError(
                f"저장 탄성률이 {drop:.0%} 만큼 떨어지는 지점이 없습니다. "
                f"스윕이 전이를 다 지나지 않았을 수 있습니다."
            )
        # **낮은 온도 쪽에서 처음 넘는 점**(2026-11-15 전반 점검). 배열의 첫 점을 잡으면
        # 높은 온도부터 적힌 파일(냉각 스캔)에서 스윕의 최고 온도가 Tg 가 됐다(361 K → 420 K).
        index = int(below[np.argmin(np.asarray(temperature, dtype=float)[below])])
        value = float(series[index])
    else:
        index = int(np.argmax(series))
        value = float(series[index])
        if index in (0, len(series) - 1):
            # **끝에서 잡힌 피크는 피크가 아니다.** 스윕이 전이를 안 지났거나
            # 구간을 잘못 잘랐다는 뜻인데, 값 자체는 그럴듯하게 나온다.
            notes.append(
                "피크가 스윕의 끝에서 잡혔습니다 — 전이가 구간 밖에 있을 수 "
                "있습니다. 온도 범위를 넓혀 다시 보세요."
            )

    return StepResult(
        frame,
        notes=tuple(notes),
        scalars=(
            Scalar(
                key="glass_transition",
                label="유리전이온도",
                value=float(temperature[index]),
                si_unit="K",
                dimension="temperature",
            ),
            Scalar(
                key="glass_transition_peak",
                label="피크에서의 값",
                value=value,
                si_unit="1" if method == "tan_delta_peak" else "Pa",
            ),
        ),
    )


@register(
    id="dma.to_shear",
    kind="processing",
    label="인장 → 전단 (E → G)",
    params=(
        ParamSpec(
            name="poisson_ratio",
            label="포아송비",
            type="float",
            unit="1",
            required=True,
            help=(
                "G = E / 2(1+ν). 고무는 0.5 에 가깝고 유리질 고분자는 0.35 안팎입니다. "
                "기본값을 안 두는 이유는 이 값이 결과를 그대로 바꾸기 때문입니다."
            ),
        ),
        ParamSpec(
            name="storage", label="저장 탄성률 열", type="str", role="column", default=STORAGE
        ),
        ParamSpec(
            name="loss", label="손실 탄성률 열", type="str", role="column", default=LOSS
        ),
    ),
    applies_to=("dma_sweep",),
    requires_channels=(("storage_modulus",), ("loss_modulus",)),
    makes_columns=(
        Produced(
            key="storage_modulus_shear",
            label="전단 저장 탄성률",
            si_unit="Pa",
            help=(
                "G′ = E′ / 2(1+ν). 곡선에 더해 보여 줄 뿐 — 마스터커브 · Prony 는 이 열을 "
                "안 쓴다(카드는 E 로 담고 덱이 G 를 만든다)."
            ),
        ),
        Produced(
            key="loss_modulus_shear",
            label="전단 손실 탄성률",
            si_unit="Pa",
            help="G″ = E″ / 2(1+ν).",
        ),
    ),
    order=30,
    version="1",
)
def to_shear(frame: Frame, options: dict[str, Any]) -> StepResult:
    """인장·굽힘으로 잰 E 를 전단 G 로 바꿔 **보여 준다.**

    카드로 가는 길은 이 열을 안 쓴다 — 마스터커브 · Prony 는 저장 · 손실 탄성률 채널을
    E 로 담고, 덱이 카드의 ν 로 G 를 만든다. 전단 모드로 잰 시험은 카드를 만들 때
    시험 조건 「변형 모드」 를 보고 E 로 옮긴다(`fitting` 의 `_modulus_basis`).

    **등방·선형 탄성을 가정한 변환이다.** 이방성 재료(복합재)나 큰 변형에서는
    성립하지 않는다. 그리고 ν 는 온도에 따라 변하는데 여기서는 상수로 둔다 —
    그 사실을 결과에 적어 둔다.
    """
    poisson = option_float(options, "poisson_ratio")
    if not -1.0 < poisson < 0.5:
        raise ProcessingError(
            f"포아송비는 -1 과 0.5 사이여야 합니다: {poisson}. "
            f"0.5 는 완전 비압축성이라 그 자체로는 쓸 수 없습니다."
        )
    storage, loss = _moduli(frame, options)
    factor = 2.0 * (1.0 + poisson)
    return StepResult(
        frame.with_columns(
            {
                "storage_modulus_shear": storage / factor,
                "loss_modulus_shear": loss / factor,
            },
            {"storage_modulus_shear": "Pa", "loss_modulus_shear": "Pa"},
        ),
        notes=(
            f"등방·선형 탄성을 가정하고 ν = {poisson:g} 를 상수로 썼습니다. "
            f"ν 는 온도에 따라 변하고, 이방성 재료에서는 이 식이 성립하지 않습니다.",
        ),
    )


#: 변형률 스윕이 쓰는 채널. 장비는 변형률을 %로 준다.
STRAIN = "oscillation_strain"

LVE_MODULUS = "youngs_modulus"
LVE_LIMIT = "lve_strain_limit"
LVE_POINTS = "lve_point_count"


@register(
    id="dma.lve_modulus",
    kind="processing",
    label="선형점탄성 탄성률 (변형률 스윕)",
    params=(
        ParamSpec(
            name="strain",
            label="변형률 열",
            type="str",
            role="column",
            default=STRAIN,
        ),
        ParamSpec(
            name="storage", label="저장 탄성률 열", type="str", role="column", default=STORAGE
        ),
        ParamSpec(
            name="tolerance",
            label="평탄 판정",
            type="float",
            default=0.05,
            help=(
                "가장 높은 저장 탄성률에서 이만큼 떨어지기 전까지를 선형 구간으로 "
                "봅니다. 0.05 면 5 % — ASTM D4065 가 쓰는 관행값입니다."
            ),
        ),
        ParamSpec(
            name="minimum_points",
            label="최소 점 수",
            type="int",
            default=3,
            help="이보다 적으면 평탄이라 부르지 않습니다. 두 점은 직선이지 평탄이 아닙니다.",
        ),
    ),
    applies_to=("dma_sweep",),
    # 전단 채널(레오미터 진폭 스윕)에도 선다(2026-10-20) — 카드는 그 시험이 G 를 잰 것을 보고
    # E = 2(1+ν)G 로 옮긴다(`fitting._modulus_basis`). 안쪽 튜플은 「그중 하나」.
    requires_channels=((STORAGE, SHEAR_STORAGE), (STRAIN,)),
    makes_values=(
        Produced(
            key=LVE_MODULUS,
            label="저장 탄성률 (선형 구간)",
            si_unit="Pa",
            help=(
                "선형점탄성 평탄 구간의 저장 탄성률. **탄성 블록의 E 로 그대로 "
                "간다** — 인장의 탄성계수와 같은 자리입니다."
            ),
        ),
        Produced(
            key=LVE_LIMIT,
            label="선형 한계 변형률",
            si_unit="1",
            help="평탄이 끝나는 변형률. 이보다 크게 흔들면 그 값은 선형이 아닙니다.",
        ),
        Produced(
            key=LVE_POINTS,
            label="선형 구간 점 수",
            si_unit="1",
            help="평탄으로 본 점의 수. 적으면 그 평균을 믿기 어렵습니다.",
        ),
    ),
    order=20,
    version="1",
)
def lve_modulus(frame: Frame, options: dict[str, Any]) -> StepResult:
    """변형률 스윕에서 **선형점탄성 구간의 저장 탄성률**을 낸다.

    ## 인장의 어느 자리인가

    `tensile.elastic_modulus` 와 같다. 인장은 곡선에서 **직선 구간을 찾아
    기울기**를 내고, 여기는 **평탄 구간을 찾아 높이**를 낸다 — 둘 다 "곡선에서
    믿을 수 있는 구간을 골라 한 숫자를 뽑는" 일이다. 그래서 뒤(채택 → 시편 n개
    평균 → 탄성 블록)가 통째로 같다.

    산출 키를 `youngs_modulus` 로 둔 것도 그래서다. **탄성 블록이 받는 이름**이라
    카드가 인장에서 온 것인지 DMA 에서 온 것인지 몰라도 된다.

    ## 평탄을 어떻게 고르나

    가장 높은 저장 탄성률에서 `tolerance` 만큼 떨어지기 전까지다. **낮은 변형률
    쪽부터 이어진 구간만** 본다 — 중간에 한 번 무너졌다 올라온 점은 선형이 아니고,
    그것을 주우면 평균이 조용히 올라간다.

    ## 안 되면 막는다

    평탄이 `minimum_points` 보다 짧으면 값을 내지 않는다. 두 점은 직선이지
    평탄이 아니고, 그 평균은 「E 를 쟀다」 고 부를 수 없다 — 없는 값을 만들지
    않는 것이 이 저장소의 규칙이다.
    """
    strain_key = str(options.get("strain") or STRAIN)
    # E′ 열이 없고 G′ 열이 있으면 그것 — 기본값을 채워 보낸 화면도 「안 골랐다」 로 본다
    # (`_moduli` 와 같은 판단, 2026-10-20).
    asked = str(options.get("storage") or "")
    shear = STORAGE not in frame.columns and SHEAR_STORAGE in frame.columns
    storage_key = SHEAR_STORAGE if shear and asked in ("", STORAGE) else asked or STORAGE
    strain = frame.require(strain_key, what="변형률")
    storage = frame.require(storage_key, what="저장 탄성률")
    # 빈 칸이 있으면 `np.max` 가 NaN 이 되고 `value < floor` 가 늘 거짓이라, 모든 점이 선형
    # 구간으로 세어지고 E′ 평균이 NaN 이 됐다 — 그 행을 먼저 뺀다(2026-11-28).
    (strain, storage), dropped = _finite_rows(strain, storage)

    tolerance = option_float(options, "tolerance", 0.05)
    if not 0 < tolerance < 1:
        raise ProcessingError(f"평탄 판정은 0 과 1 사이여야 합니다: {tolerance}")
    least = max(int(options.get("minimum_points") or 3), 2)

    if np.any(storage <= 0):
        raise ProcessingError("저장 탄성률에 0 이하가 있습니다. 그 점을 먼저 잘라내세요.")

    # **변형률이 커지는 순서로 본다.** 파일이 그 순서라는 보장이 없다.
    order = np.argsort(strain)
    strain, storage = strain[order], storage[order]

    plateau = float(np.max(storage))
    floor = plateau * (1.0 - tolerance)

    # **낮은 쪽부터 이어진 구간만.** 중간에 무너졌다 올라온 점을 주우면 평균이
    # 조용히 올라간다 — 그건 선형 구간이 아니다.
    count = 0
    for value in storage:
        if value < floor:
            break
        count += 1

    if count < least:
        raise ProcessingError(
            f"선형 구간이 {count}점뿐입니다(최소 {least}점). 가장 낮은 변형률에서도 "
            f"이미 무너지고 있거나, 평탄 판정({tolerance:.0%})이 너무 좁습니다."
        )

    notes: list[str] = []
    if dropped:
        notes.append(f"값이 빈 행 {dropped}개는 빼고 보았습니다.")
    if count == len(storage):
        # **끝까지 평탄이면 한계를 못 봤다.** 그 값을 「선형 한계」 라고 부르면
        # 잰 적 없는 것을 잰 것처럼 말하는 셈이다.
        notes.append(
            "끝까지 평탄합니다 — 선형 한계를 관측하지 못했습니다. 더 큰 변형률까지 "
            "재야 그 값이 나옵니다."
        )
    if storage_key == SHEAR_STORAGE:
        notes.append(
            "전단 채널(G′)의 선형 구간입니다 — 카드에 담을 때 E = 2(1+ν)G 로 "
            "옮깁니다(ADR 0057)."
        )

    return StepResult(
        frame,
        notes=tuple(notes),
        scalars=(
            Scalar(
                key=LVE_MODULUS,
                label="저장 탄성률 (선형 구간)",
                value=float(np.mean(storage[:count])),
                si_unit="Pa",
                dimension="stress",
            ),
            Scalar(
                key=LVE_LIMIT,
                label="선형 한계 변형률",
                value=float(strain[count - 1]),
                si_unit="1",
                dimension="strain",
            ),
            Scalar(
                key=LVE_POINTS,
                label="선형 구간 점 수",
                value=float(count),
                si_unit="1",
            ),
        ),
    )
