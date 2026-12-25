"""시간-온도 중첩 — 여러 온도에서 잰 스윕을 한 곡선으로 겹친다.

DMA 는 한 온도에서 좁은 주파수 창(실측 0.1~20 Hz)만 훑는다. 해석이 필요한
범위는 그보다 훨씬 넓다. **온도를 바꿔 여러 번 재고 그것을 주파수 축으로 밀어
겹치면** 한 온도에서 잰 것보다 여러 자릿수 넓은 곡선이 나온다 — 그게 마스터커브다.

## 장비도 해 주는데 왜 우리가 하나

TA TRIOS 가 TTS 를 계산해 준다(`TTS - master curve (20.0 °C)`). 그것을 읽어
`derived` 곡선으로 보관하고 있다. 그런데 **그 곡선은 장비가 고른 기준 온도에
묶여 있다.** 해석을 60 °C 로 하고 싶으면 시험을 다시 하거나 우리가 겹쳐야 한다.

실제로 실파일 하나에 기준 온도를 바꿔 만든 마스터커브가 두 벌(20 °C·30 °C)
들어 있었다 — 사람이 그때그때 장비로 다시 만들고 있었다는 뜻이다.

## 부호 규약 — 65 와 반대다

65 의 구현(`viscoelastic_master_curve.py`)은 **시간영역** 전단완화 G(t) 용이라
`log10(t_r) = log10(t) - log10(a_T)` 로 민다. 여기는 **주파수영역**이라 반대다.

    log10(ω_r) = log10(ω) + log10(a_T)

같은 물리를 반대 축에서 보는 것뿐인데, **부호를 틀리면 곡선이 겹치는 대신
벌어진다.** 그런데 벌어진 것도 그럴듯한 곡선이라 그림만 봐서는 모른다. 그래서
시험이 아는 답(WLF 계수)으로 검산한다.

## 추정하지 않는다

* **겹치는 구간이 없으면 실패한다.** 억지로 늘여 붙이지 않는다 — 근거 없는
  구간을 만들어 내는 것이 이 도메인에서 가장 비싼 결함이다
* **기준 온도는 잰 온도 중에 있어야 한다.** 없으면 그 온도의 곡선을 지어내야 한다
* 맞춘 이동인자와 **관측한 이동인자를 함께 남긴다.** 둘이 벌어지면 WLF 가 이
  재료에 안 맞는다는 뜻이고, 그건 사람이 판단할 일이다
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy.optimize import least_squares, minimize_scalar

#: 기체 상수 J/(mol·K). Arrhenius 활성화 에너지를 낼 때 쓴다.
GAS_CONSTANT = 8.31446261815324

#: 이동인자를 찾을 범위(log10). 이보다 넓게 밀어야 겹친다면 그건 같은 재료의
#: 같은 물성이 아니다.
SHIFT_BOUND = 12.0

#: 두 곡선이 겹쳤다고 인정할 최소 구간. 짧은 쪽 폭의 이 비율은 겹쳐야 한다 —
#: 끝점 하나가 스치는 것을 "겹쳤다" 로 보면 이동인자가 아무 값이나 나온다.
MIN_OVERLAP_RATIO = 0.1

#: 겹침 구간을 비교할 점 수.
OVERLAP_SAMPLES = 64

#: 이동인자를 맞추려면 최소 몇 개 온도가 필요한가. WLF 는 계수가 둘이라
#: 세 점은 있어야 맞춘 것이 뜻을 갖는다.
MIN_TEMPERATURES = 3


#: 두 온도를 **다른 단**으로 볼 최소 간격(K).
#:
#: 장비가 온도를 잡는 동안 0.1 K 안팎으로 흔들리고, 같은 단을 두 번 잰 파일도
#: 있다. 1 K 는 그 흔들림보다 크고, 실제 스윕 간격(보통 5~10 K)보다 한참 작다.
LEVEL_GAP_K = 1.0


#: DMA 변형 모드 — **클램프가 무엇을 재는지 정한다.** 캔틸레버 · 굽힘 · 인장 · 압축은
#: 영률 계열(E′ · E″)을, 전단 샌드위치 · 비틀림 · 평행판은 전단 탄성률(G′ · G″)을 낸다.
#: 장비 파일의 열 이름은 둘 다 「저장 탄성률」 이라 곡선만 봐서는 못 가른다.
DMA_MODES = (
    "이중 캔틸레버",
    "단일 캔틸레버",
    "3점 굽힘",
    "인장",
    "압축",
    "전단 샌드위치",
    "비틀림",
    "평행판",
)
SHEAR_MODES = frozenset({"전단 샌드위치", "비틀림", "평행판"})

#: 저장 · 손실 탄성률 채널 한 쌍과 **그것이 무엇을 잰 것인가**(2026-10-20). 인장 · 굽힘 계열은
#: E′ · E″, 전단(레오미터 진동 · 비틀림)은 G′ · G″. 앞에 있는 것이 먼저다.
#:
#: 사용자 보고: 레오미터 진동 온도 스윕을 전단 채널(`shear_storage_modulus`)로 올렸더니 마스터
#: 커브가 「겹칠 수 있는 온도 스윕 0개」 로 거절했다 — 저장 탄성률을 `storage_modulus` 이름
#: 하나로만 찾았다. **채널 이름이 G 라고 말하면 변형 모드를 안 적어도 G 다.**
MODULUS_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("storage_modulus", "loss_modulus", "E"),
    ("shear_storage_modulus", "shear_loss_modulus", "G"),
)
SHEAR_STORAGE = "shear_storage_modulus"


def measures_shear(mode: object) -> bool | None:
    """그 모드가 전단 탄성률을 재는가. **모르는 모드는 `None`** — 짐작하지 않는다."""
    if not isinstance(mode, str) or mode not in DMA_MODES:
        return None
    return mode in SHEAR_MODES


def youngs_from_shear(poisson_ratio: float) -> float:
    """E = 2(1+ν)G 의 배수. 등방 · 선형 탄성을 가정한다(`dma.to_shear` 의 거꾸로).

    덱은 카드의 E 와 같은 ν 로 G = E/2(1+ν) 를 다시 만드므로, 전단으로 잰 값은 이
    배수를 거쳐도 **잰 G 그대로** 덱에 실린다.
    """
    if not -1.0 < poisson_ratio <= 0.5:
        raise ViscoelasticError(f"포아송비는 -1 과 0.5 사이여야 합니다: {poisson_ratio}")
    return 2.0 * (1.0 + poisson_ratio)


def count_temperature_levels(temperatures: Iterable[float]) -> int:
    """**겹칠 수 있는 온도 단이 몇인가.** 곡선마다의 대표 온도를 받는다.

    이 수가 1이면 겹칠 것이 없다 — 변형률 스윕(한 온도에서 진폭만 바꾼 것)이
    그렇다. 마스터커브는 온도가 다른 스윕이 둘 이상 있어야 만들 수 있다.

    **「할 수 있는데 안 한 것」 과 「할 수 없는 것」 을 가르려고 센다.** 재료 화면이
    「마스터커브가 없는 DMA 시험 3건」 이라고 재촉할 때, 그중 변형률 스윕이 섞여
    있으면 할 수 없는 일을 남은 일로 적는 셈이다.
    """
    levels: list[float] = []
    for value in sorted(float(one) for one in temperatures if one == one):
        if not levels or value - levels[-1] >= LEVEL_GAP_K:
            levels.append(value)
    return len(levels)


class ViscoelasticError(Exception):
    """이 계산을 이 입력에 적용할 수 없다. 메시지는 **사용자가 읽는다.**"""


@dataclass(frozen=True)
class Sweep:
    """한 온도에서 잰 주파수 스윕.

    `frequency_hz` 는 **증가 순**이어야 한다. 보간이 전부 그것을 전제한다.
    """

    temperature_k: float
    frequency_hz: np.ndarray
    storage_pa: np.ndarray
    loss_pa: np.ndarray | None = None

    def log_frequency(self) -> np.ndarray:
        return np.log10(self.frequency_hz)


@dataclass(frozen=True)
class ShiftFactor:
    """한 온도의 이동인자와 **그것을 어떻게 얻었는지.**"""

    temperature_k: float
    log10_a_t: float
    source: str
    """`reference` | `fitted` | `manual`."""
    observed_log10_a_t: float | None = None
    """겹쳐 보고 직접 잰 값. 맞춘 값과 벌어지면 그 모델이 이 재료에 안 맞는다."""
    residual: float | None = None
    """맞춘 값에서 관측값을 뺀 것."""
    overlap_rmse: float | None = None
    """겹침 구간의 정규화 잔차. 클수록 두 곡선 모양이 다르다는 뜻이다."""


@dataclass(frozen=True)
class MasterCurve:
    reference_temperature_k: float
    method: str
    frequency_hz: np.ndarray
    """환산 주파수. 잰 범위보다 훨씬 넓다 — 그게 겹치는 이유다."""
    storage_pa: np.ndarray
    loss_pa: np.ndarray | None
    shifts: tuple[ShiftFactor, ...]
    parameters: dict[str, float] = field(default_factory=dict)
    """`wlf` 면 `c1`·`c2`, `arrhenius` 면 `activation_energy_j_per_mol`."""
    notes: tuple[str, ...] = ()


def _require_sweeps(sweeps: list[Sweep], reference_temperature_k: float) -> list[Sweep]:
    if len(sweeps) < 2:
        raise ViscoelasticError(
            f"온도가 {len(sweeps)}개뿐입니다. 겹치려면 최소 2개 온도가 필요합니다."
        )
    for sweep in sweeps:
        if len(sweep.frequency_hz) < 2:
            raise ViscoelasticError(
                f"{sweep.temperature_k:g} K 스윕에 점이 {len(sweep.frequency_hz)}개뿐입니다."
            )
        if np.any(sweep.frequency_hz <= 0):
            raise ViscoelasticError(
                f"{sweep.temperature_k:g} K 스윕에 0 이하 주파수가 있습니다."
            )
        if np.any(np.diff(sweep.frequency_hz) <= 0):
            raise ViscoelasticError(
                f"{sweep.temperature_k:g} K 스윕의 주파수가 증가 순이 아닙니다. "
                f"보간이 정렬을 전제합니다."
            )
        if np.any(sweep.storage_pa <= 0):
            raise ViscoelasticError(
                f"{sweep.temperature_k:g} K 스윕에 0 이하 저장 탄성률이 있습니다."
            )
    ordered = sorted(sweeps, key=lambda item: item.temperature_k)
    if not any(
        math.isclose(item.temperature_k, reference_temperature_k, rel_tol=0, abs_tol=1e-6)
        for item in ordered
    ):
        measured = ", ".join(f"{item.temperature_k:g}" for item in ordered)
        raise ViscoelasticError(
            f"기준 온도 {reference_temperature_k:g} K 가 잰 온도에 없습니다({measured} K). "
            f"없는 온도의 곡선을 지어내지 않습니다 — 잰 온도 중에서 고르세요."
        )
    return ordered


def observed_shift(reference: Sweep, source: Sweep) -> tuple[float, float]:
    """두 스윕을 실제로 겹쳐 보고 이동인자를 잰다. `(log10 a_T, 정규화 잔차)`.

    **모델을 가정하지 않는다.** WLF 도 Arrhenius 도 이 값을 목표로 맞춘다.

    겹침이 짧으면 큰 벌점을 준다. 끝점 하나가 스치는 것을 "겹쳤다" 로 보면
    이동인자가 아무 값이나 나오고, 그 값으로 만든 마스터커브는 그럴듯하다.
    """
    ref_x = reference.log_frequency()
    ref_y = np.log10(reference.storage_pa)
    src_x = source.log_frequency()
    src_y = np.log10(source.storage_pa)
    span = min(float(np.ptp(ref_x)), float(np.ptp(src_x)))

    def objective(log10_a_t: float) -> float:
        # 주파수영역: 환산 주파수는 ω·a_T 이므로 로그 축에서 **더한다**.
        moved_lower = float(src_x[0] + log10_a_t)
        moved_upper = float(src_x[-1] + log10_a_t)
        lower = max(float(ref_x[0]), moved_lower)
        upper = min(float(ref_x[-1]), moved_upper)
        if upper - lower < MIN_OVERLAP_RATIO * span:
            return 1e6 + abs(upper - lower)
        grid = np.linspace(lower, upper, OVERLAP_SAMPLES)
        expected = np.interp(grid, ref_x, ref_y)
        actual = np.interp(grid - log10_a_t, src_x, src_y)
        return float(np.mean((actual - expected) ** 2))

    outcome = minimize_scalar(objective, bounds=(-SHIFT_BOUND, SHIFT_BOUND), method="bounded")
    shift = float(outcome.x)
    if not outcome.success or not math.isfinite(shift):
        raise ViscoelasticError(
            f"{source.temperature_k:g} K 를 {reference.temperature_k:g} K 에 겹치지 "
            f"못했습니다. 두 온도의 주파수 창이 겹치는지 확인하세요."
        )
    residual = float(outcome.fun)
    if residual >= 1e6:
        raise ViscoelasticError(
            f"{source.temperature_k:g} K 와 {reference.temperature_k:g} K 가 겹치는 "
            f"구간이 너무 짧습니다(짧은 쪽 폭의 {MIN_OVERLAP_RATIO:.0%} 미만). "
            f"온도 간격을 좁히거나 주파수 창을 넓혀야 합니다."
        )
    return shift, math.sqrt(max(0.0, residual))


def _observed_all(
    sweeps: list[Sweep], reference_temperature_k: float
) -> dict[float, tuple[float, float]]:
    """온도마다 관측 이동인자. **이웃끼리 이어 붙여 쌓는다.**

    65 는 각 온도를 기준 온도에 **직접** 겹친다. 실측 DMA 에서는 그게 성립하지
    않는다 — 한 온도의 창이 0.1~20 Hz(2.3 자릿수)인데 -40 °C 에서 20 °C 까지의
    총 이동이 11 자릿수다. 양 끝은 애초에 겹치는 구간이 없다.

    실제로 사람이 하는 방법이 이것이다: 옆 온도에 겹치고, 그 결과에 또 옆 온도를
    겹치고, 기준 온도에서부터 누적한다. 장비도 같은 일을 한다(실측 파일의
    마스터커브가 1.18e-11 Hz 까지 내려간다 — 창 하나로는 못 만드는 범위다).

    대가는 **오차가 누적된다**는 것이다. 그래서 각 단계의 겹침 잔차를 그대로
    들고 다닌다 — 어느 단계에서 벌어졌는지가 보여야 한다.
    """
    index = next(
        position
        for position, item in enumerate(sweeps)
        if math.isclose(item.temperature_k, reference_temperature_k, abs_tol=1e-6)
    )
    found = {sweeps[index].temperature_k: (0.0, 0.0)}

    running = 0.0
    for position in range(index + 1, len(sweeps)):
        step, rmse = observed_shift(sweeps[position - 1], sweeps[position])
        running += step
        found[sweeps[position].temperature_k] = (running, rmse)

    running = 0.0
    for position in range(index - 1, -1, -1):
        step, rmse = observed_shift(sweeps[position + 1], sweeps[position])
        running += step
        found[sweeps[position].temperature_k] = (running, rmse)
    return found


def wlf_from_points(
    temperatures: np.ndarray, targets: np.ndarray, reference_temperature_k: float
) -> tuple[float, float]:
    """관측 이동인자 `(온도, log10 a_T)` 점들에 WLF 를 맞춘다 → `(c1, c2)`.

    마스터커브 하나(`fit_wlf`)와 시편 여럿의 점을 모은 것(`pooled_shift`)이 같은 식을 쓴다.
    """
    deltas = np.asarray(temperatures, dtype=float) - reference_temperature_k
    goal = np.asarray(targets, dtype=float)
    # `c2 + ΔT` 가 0 이 되면 발산한다. 가장 낮은 온도에서도 양수이게 아래를 막는다.
    lower_c2 = max(1e-3, -float(np.min(deltas)) + 1e-3)

    def residual(parameters: np.ndarray) -> np.ndarray:
        c1, c2 = float(parameters[0]), float(parameters[1])
        return np.asarray(-c1 * deltas / (c2 + deltas) - goal, dtype=float)

    outcome = least_squares(
        residual,
        # 고분자의 흔한 보편값에서 출발한다(c1≈17.44, c2≈51.6).
        x0=np.asarray([17.44, max(51.6, lower_c2 + 1.0)]),
        bounds=(np.asarray([1e-8, lower_c2]), np.asarray([1000.0, 5000.0])),
        method="trf",
        max_nfev=5000,
    )
    if not outcome.success or not np.all(np.isfinite(outcome.x)):
        raise ViscoelasticError("WLF 계수를 맞추지 못했습니다. 관측 이동인자를 확인하세요.")
    return float(outcome.x[0]), float(outcome.x[1])


def arrhenius_from_points(
    temperatures: np.ndarray, targets: np.ndarray, reference_temperature_k: float
) -> float:
    """관측 이동인자 점들에 Arrhenius 를 맞춘다 → 활성화 에너지(J/mol). 원점을 지나는 직선."""
    inverse_delta = 1.0 / np.asarray(temperatures, dtype=float) - 1.0 / reference_temperature_k
    goal = np.asarray(targets, dtype=float)
    denominator = float(np.dot(inverse_delta, inverse_delta))
    if denominator <= np.finfo(float).tiny:
        raise ViscoelasticError("온도 범위가 너무 좁아 Arrhenius 기울기를 낼 수 없습니다.")
    slope = float(np.dot(inverse_delta, goal) / denominator)
    activation_energy = slope * math.log(10.0) * GAS_CONSTANT
    if not math.isfinite(activation_energy) or activation_energy <= 0:
        # **음의 활성화 에너지는 물리가 아니다** — 온도가 올라갈수록 느려진다는
        # 뜻이 된다. 그래도 숫자는 나오고 마스터커브도 그려지므로, 여기서 안
        # 막으면 뒤집힌 곡선 위에서 Prony 를 맞추게 된다.
        raise ViscoelasticError(
            f"활성화 에너지가 양수가 아닙니다({activation_energy / 1000:.4g} kJ/mol). "
            f"온도가 올라갈수록 느려진다는 뜻이라 물리가 아닙니다 — 이동인자의 "
            f"부호나 온도 라벨을 확인하세요."
        )
    return activation_energy


def fit_wlf(
    sweeps: list[Sweep], reference_temperature_k: float
) -> tuple[tuple[ShiftFactor, ...], float, float]:
    """WLF 로 이동인자를 맞춘다. `log10 a_T = -c1·ΔT / (c2 + ΔT)`.

    관측값을 목표로 두 계수를 맞춘다. **관측값도 함께 남긴다** — 맞춘 것과
    벌어지면 WLF 가 이 재료·이 온도 범위에 안 맞는다는 뜻이고, 그 판단은
    사람이 한다.
    """
    ordered = _require_sweeps(sweeps, reference_temperature_k)
    if len(ordered) < MIN_TEMPERATURES:
        raise ViscoelasticError(
            f"WLF 는 계수가 둘이라 최소 {MIN_TEMPERATURES}개 온도가 필요합니다"
            f"(지금 {len(ordered)}개). 온도 둘로 맞춘 계수는 언제나 정확히 맞고,"
            f" 그건 맞았다는 뜻이 아닙니다."
        )
    observed = _observed_all(ordered, reference_temperature_k)
    temperatures = np.asarray(sorted(observed), dtype=float)
    deltas = temperatures - reference_temperature_k
    targets = np.asarray([observed[float(value)][0] for value in temperatures])
    c1, c2 = wlf_from_points(temperatures, targets, reference_temperature_k)

    shifts = tuple(
        ShiftFactor(
            temperature_k=float(temperature),
            log10_a_t=float(-c1 * delta / (c2 + delta)),
            source="reference" if delta == 0 else "fitted",
            observed_log10_a_t=observed[float(temperature)][0],
            residual=float(-c1 * delta / (c2 + delta)) - observed[float(temperature)][0],
            overlap_rmse=observed[float(temperature)][1],
        )
        for temperature, delta in zip(temperatures, deltas, strict=True)
    )
    return shifts, c1, c2


def fit_arrhenius(
    sweeps: list[Sweep], reference_temperature_k: float
) -> tuple[tuple[ShiftFactor, ...], float]:
    """Arrhenius 로 맞춘다. `log10 a_T = Ea/(2.303 R)*(1/T - 1/T_ref)`.

    유리 전이 아래처럼 WLF 가 안 맞는 구간에서 쓴다. 원점을 지나는 직선이라
    닫힌 꼴로 풀린다 — 반복이 없으니 수렴 실패도 없다.
    """
    ordered = _require_sweeps(sweeps, reference_temperature_k)
    if len(ordered) < MIN_TEMPERATURES:
        raise ViscoelasticError(
            f"Arrhenius 는 최소 {MIN_TEMPERATURES}개 온도가 필요합니다(지금 {len(ordered)}개)."
        )
    observed = _observed_all(ordered, reference_temperature_k)
    temperatures = np.asarray(sorted(observed), dtype=float)
    inverse_delta = 1.0 / temperatures - 1.0 / reference_temperature_k
    targets = np.asarray([observed[float(value)][0] for value in temperatures])
    activation_energy = arrhenius_from_points(temperatures, targets, reference_temperature_k)
    slope = activation_energy / (math.log(10.0) * GAS_CONSTANT)

    predicted = slope * inverse_delta
    shifts = tuple(
        ShiftFactor(
            temperature_k=float(temperature),
            log10_a_t=float(value),
            source=(
                "reference"
                if math.isclose(temperature, reference_temperature_k, abs_tol=1e-6)
                else "fitted"
            ),
            observed_log10_a_t=observed[float(temperature)][0],
            residual=float(value) - observed[float(temperature)][0],
            overlap_rmse=observed[float(temperature)][1],
        )
        for temperature, value in zip(temperatures, predicted, strict=True)
    )
    return shifts, activation_energy


def _manual_shifts(
    sweeps: list[Sweep], reference_temperature_k: float, factors: dict[float, float]
) -> tuple[ShiftFactor, ...]:
    missing = [
        item.temperature_k
        for item in sweeps
        if not any(math.isclose(key, item.temperature_k, abs_tol=1e-6) for key in factors)
    ]
    if missing:
        listed = ", ".join(f"{value:g}" for value in missing)
        raise ViscoelasticError(f"이동인자가 없는 온도가 있습니다: {listed} K.")
    return tuple(
        ShiftFactor(
            temperature_k=item.temperature_k,
            log10_a_t=next(
                value
                for key, value in factors.items()
                if math.isclose(key, item.temperature_k, abs_tol=1e-6)
            ),
            source=(
                "reference"
                if math.isclose(item.temperature_k, reference_temperature_k, abs_tol=1e-6)
                else "manual"
            ),
        )
        for item in sweeps
    )


def master_curve(
    sweeps: list[Sweep],
    *,
    reference_temperature_k: float,
    method: str = "wlf",
    manual_shifts: dict[float, float] | None = None,
    points: int = 200,
) -> MasterCurve:
    """여러 온도의 스윕을 기준 온도로 겹친다.

    `method` 는 `wlf` · `arrhenius` · `manual`. 앞의 둘은 관측 이동인자를 목표로
    모델을 맞추고, `manual` 은 사람이 준 값을 그대로 쓴다(장비가 준 이동인자를
    넣을 때).
    """
    ordered = _require_sweeps(sweeps, reference_temperature_k)
    parameters: dict[str, float] = {}
    notes: list[str] = []

    if method == "wlf":
        shifts, c1, c2 = fit_wlf(ordered, reference_temperature_k)
        parameters = {"c1": c1, "c2": c2}
        notes.append(f"WLF c1={c1:.4g}, c2={c2:.4g} K (기준 {reference_temperature_k:g} K)")
    elif method == "arrhenius":
        shifts, activation_energy = fit_arrhenius(ordered, reference_temperature_k)
        parameters = {"activation_energy_j_per_mol": activation_energy}
        notes.append(
            f"Arrhenius Ea={activation_energy / 1000:.4g} kJ/mol "
            f"(기준 {reference_temperature_k:g} K)"
        )
    elif method == "manual":
        if not manual_shifts:
            raise ViscoelasticError("manual 방법은 온도별 이동인자가 필요합니다.")
        shifts = _manual_shifts(ordered, reference_temperature_k, manual_shifts)
        notes.append(
            f"사람이 준 이동인자 {len(shifts)}개 (기준 {reference_temperature_k:g} K)"
        )
    else:
        raise ViscoelasticError(f"모르는 방법입니다: {method!r} (wlf · arrhenius · manual)")

    # **맞춘 것과 관측한 것이 벌어지면 말한다.** 그래도 계산은 한다 — 어느 쪽이
    # 옳은지는 재료가 정하고, 판단은 사람이 한다.
    drift = [item for item in shifts if item.residual is not None and abs(item.residual) > 0.5]
    if drift:
        listed = ", ".join(f"{item.temperature_k:g} K({item.residual:+.2f})" for item in drift)
        notes.append(
            f"맞춘 이동인자가 관측값과 0.5 자릿수 넘게 벌어진 온도가 있습니다: {listed}. "
            f"이 온도 범위에 {method} 가 안 맞을 수 있습니다."
        )

    by_temperature = {item.temperature_k: item.log10_a_t for item in shifts}
    moved: list[tuple[np.ndarray, np.ndarray, np.ndarray | None]] = []
    for sweep in ordered:
        shift = next(
            value
            for key, value in by_temperature.items()
            if math.isclose(key, sweep.temperature_k, abs_tol=1e-6)
        )
        moved.append((sweep.log_frequency() + shift, sweep.storage_pa, sweep.loss_pa))

    lower = min(float(x[0]) for x, _, _ in moved)
    upper = max(float(x[-1]) for x, _, _ in moved)
    if not lower < upper:
        raise ViscoelasticError("겹친 뒤 쓸 수 있는 주파수 범위가 없습니다.")

    grid = np.linspace(lower, upper, points)
    storage = _blend(grid, [(x, y) for x, y, _ in moved])
    loss = _blend_loss(grid, moved, notes)
    window = max(float(np.ptp(ordered[0].log_frequency())), 1e-9)
    widening = (upper - lower) / window
    notes.append(
        f"주파수 {10**lower:.3g}~{10**upper:.3g} Hz 로 겹쳤습니다 "
        f"(잰 범위보다 {widening:.1f}배 넓음)."
    )
    if widening < 1.5:
        # **겹쳤는데 안 넓어졌으면 겹칠 것이 없었다는 뜻이다.**
        #
        # 실측으로 걸렸다: 강판(SECC) DMA 파일을 넣었더니 여섯 온도의 저장
        # 탄성률이 전부 같아서 이동인자가 0 으로 나왔다. 마스터커브는 그려지고
        # 계수도 나오는데(c1≈0) 아무 뜻이 없다. 이 경고가 없으면 그 곡선 위에서
        # Prony 를 맞추고 그 결과를 해석에 넣게 된다.
        notes.append(
            f"겹쳤는데 범위가 {widening:.1f}배밖에 안 늘었습니다 — 온도에 따라 곡선이 "
            f"거의 안 움직였다는 뜻입니다. 이 온도 범위에서 점탄성 거동이 없거나"
            f"(금속 등), 온도마다 같은 값이 들어왔는지 확인하세요."
        )
    return MasterCurve(
        reference_temperature_k=reference_temperature_k,
        method=method,
        frequency_hz=np.power(10.0, grid),
        storage_pa=storage,
        loss_pa=loss,
        shifts=shifts,
        parameters=parameters,
        notes=tuple(notes),
    )


def _blend_loss(
    grid: np.ndarray,
    moved: list[tuple[np.ndarray, np.ndarray, np.ndarray | None]],
    notes: list[str],
) -> np.ndarray | None:
    """손실 탄성률을 겹친다 — **0 이하 점은 빼고 센다**(2026-12-22, 기능 점검 F5).

    겹치기는 로그 축이라 0 이하 점은 `log10` 이 NaN 을 냈고, 그 NaN 이 마스터커브에 남아 Prony
    입력 검사(음수 거절)를 지나 scipy 에서 500 이 됐다. 손실이 작은 구간에서는 장비의 위상
    오차로 0 근처 음수가 흔히 찍힌다 — 저장 탄성률과 달리 그 점 때문에 겹치기를 통째로 막지
    않고, 뺀 수를 말한다. 빼고 나서 겹칠 수 없으면 손실 없이 낸다(Prony 가 그 이유로 멈춘다).
    """
    kept: list[tuple[np.ndarray, np.ndarray]] = []
    dropped = 0
    for x, _, z in moved:
        if z is None:
            return None
        good = np.isfinite(z) & (z > 0)
        dropped += int(np.count_nonzero(~good))
        kept.append((x[good], z[good]))
    try:
        if any(len(z) < 2 for _, z in kept):
            raise ViscoelasticError("양수 점이 둘이 안 되는 온도가 있습니다.")
        blended = _blend(grid, kept)
    except ViscoelasticError as exc:
        notes.append(
            f"손실 탄성률은 겹치지 않았습니다 — 0 이하 · 빈 점 {dropped}개를 빼고 나니 {exc}"
        )
        return None
    if dropped:
        notes.append(
            f"손실 탄성률의 0 이하 · 빈 점 {dropped}개는 로그로 겹칠 수 없어 뺐습니다 "
            f"(손실이 작은 구간에서 장비의 위상 오차로 생긴다)."
        )
    return blended


def _blend(grid: np.ndarray, curves: list[tuple[np.ndarray, np.ndarray]]) -> np.ndarray:
    """겹친 구간은 평균한다. **없는 구간을 지어내지 않는다.**

    각 곡선은 자기가 실제로 덮는 구간에만 기여한다 — `np.interp` 는 범위 밖을
    끝점 값으로 채우므로, 그대로 쓰면 잰 적 없는 주파수에 평평한 꼬리가 생기고
    그 꼬리가 Prony 적합에 그대로 들어간다.
    """
    total = np.zeros_like(grid)
    count = np.zeros_like(grid)
    for x, y in curves:
        inside = (grid >= x[0]) & (grid <= x[-1])
        if not np.any(inside):
            continue
        total[inside] += np.interp(grid[inside], x, np.log10(y))
        count[inside] += 1
    if np.any(count == 0):
        raise ViscoelasticError(
            "겹친 곡선들 사이에 빈 구간이 있습니다. 온도 간격이 너무 넓습니다."
        )
    blended: np.ndarray = np.power(10.0, total / count)
    return blended


# --- 카드에 싣는 온도 이동 (2026-10-07) ----------------------------------------
#
# 맞춘 이동 상수(WLF c1 · c2, Arrhenius Ea)가 마스터커브 기록에만 남고 카드 · 덱으로 안
# 갔다 — 점탄성 덱은 「기준 온도에서만 유효」 라고 적을 수밖에 없었고, 해석자가 솔버의
# 이동 키워드(`*TRS` · `TB,SHIFT`)를 손으로 넣으려 해도 덱만 봐서는 값을 몰랐다. 이제 카드가
# 상수와 **맞춘 온도 범위**를 든다 — 그 범위 밖은 외삽이다.

#: 점탄성 블록에 싣는 이동 칸. 렌더러가 이 이름으로 읽는다.
SHIFT_KEYS = (
    "shift_c1",
    "shift_c2",
    "shift_activation_energy",
    "shift_temperature_min_k",
    "shift_temperature_max_k",
    "shift_max_residual",
)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(float(value)) else None


def shift_card_values(
    method: str, parameters: Mapping[str, Any], shifts: Sequence[Mapping[str, Any]]
) -> dict[str, float]:
    """마스터커브 하나의 온도 이동 → 카드 값. 저장된 모양(`MasterCurve.shifts` 의 dict)
    그대로 받는다.

    수동 이동인자(장비가 준 값)는 식이 없어 상수가 없다 — 온도 범위만 든다. 맞춘 값과 관측값의
    차가 크면 그 식이 이 재료 · 이 온도 범위에 안 맞는다는 뜻이라 가장 큰 차(자릿수)를
    함께 든다.
    """
    out: dict[str, float] = {}
    temperatures = [
        value
        for value in (_number(one.get("temperature_k")) for one in shifts)
        if value is not None
    ]
    if temperatures:
        out["shift_temperature_min_k"] = min(temperatures)
        out["shift_temperature_max_k"] = max(temperatures)
    residuals = [
        abs(value)
        for value in (_number(one.get("residual")) for one in shifts)
        if value is not None
    ]
    if residuals:
        out["shift_max_residual"] = max(residuals)
    if method == "wlf":
        c1, c2 = _number(parameters.get("c1")), _number(parameters.get("c2"))
        if c1 is not None and c2 is not None:
            out["shift_c1"], out["shift_c2"] = c1, c2
    elif method == "arrhenius":
        energy = _number(parameters.get("activation_energy_j_per_mol"))
        if energy is not None:
            out["shift_activation_energy"] = energy
    return out


def pooled_shift_values(
    method: str,
    reference_temperature_k: float,
    members: Sequence[Sequence[Mapping[str, Any]]],
) -> dict[str, float]:
    """시편 여럿의 **관측** 이동인자를 모아 식 하나를 다시 맞춘다 → 카드 값.

    시편마다 맞춘 c1 · c2 를 평균 내지 않는다 — 두 상수는 함께 움직여서(한쪽이 커지면 다른
    쪽도 커진다) 평균한 짝은 어느 시편에도 안 맞을 수 있다. 관측점을 모아 맞추면 시편 사이의
    흩어짐이 잔차로 남는다(묶음 Prony 의 pooled 와 같은 판단). 기준 온도는 묶음이 하나로
    맞춰 뒀다.
    """
    points: list[tuple[float, float]] = []
    for shifts in members:
        for one in shifts:
            temperature = _number(one.get("temperature_k"))
            # 관측값이 없으면(기준 온도 · 수동) 적힌 이동인자가 곧 관측이다.
            observed = _number(one.get("observed_log10_a_t"))
            if observed is None:
                observed = _number(one.get("log10_a_t"))
            if temperature is not None and observed is not None:
                points.append((temperature, observed))
    temperatures = np.asarray([one for one, _ in points], dtype=float)
    targets = np.asarray([one for _, one in points], dtype=float)
    if len({round(float(one), 6) for one in temperatures}) < MIN_TEMPERATURES:
        raise ViscoelasticError(
            f"모은 이동인자의 온도가 {MIN_TEMPERATURES}개보다 적습니다 — 식을 맞출 수 "
            "없습니다."
        )
    if method == "wlf":
        c1, c2 = wlf_from_points(temperatures, targets, reference_temperature_k)
        deltas = temperatures - reference_temperature_k
        fitted = -c1 * deltas / (c2 + deltas)
        parameters: dict[str, float] = {"c1": c1, "c2": c2}
    elif method == "arrhenius":
        energy = arrhenius_from_points(temperatures, targets, reference_temperature_k)
        fitted = (
            energy
            / (math.log(10.0) * GAS_CONSTANT)
            * (1.0 / temperatures - 1.0 / reference_temperature_k)
        )
        parameters = {"activation_energy_j_per_mol": energy}
    else:
        raise ViscoelasticError(f"{method} 이동은 식이 없어 다시 맞출 수 없습니다.")
    shifts = [
        {"temperature_k": float(temperature), "residual": float(model - observed)}
        for temperature, model, observed in zip(temperatures, fitted, targets, strict=True)
    ]
    return shift_card_values(method, parameters, shifts)


# ── 주파수 하나에서 본 온도별 탄성률 표 (2026-10-22) ──────────────────────────────
#
# DMA 온도별 E′ 를 잰 물성으로 넘길 길이 없었다(v1.285.0 보고). 다온도 파일은 온도마다 곡선이
# 따로(등온 주파수 스윕)이고, 1 Hz 온도 스윕은 한 곡선에 온도축이 있다 — 둘 다 받는다.

#: 램프 곡선에서 「그 주파수의 점」 으로 보는 상대 차이. 장비가 1 Hz 를 0.9999 로 적는다.
FREQUENCY_MATCH = 0.01

#: 이보다 가까운 온도는 한 줄로 합친다(K) — 같은 온도를 두 번 잰 것을 둘로 세지 않는다.
TEMPERATURE_MERGE_K = 0.1


@dataclass(frozen=True)
class Segment:
    """곡선 하나 — 온도 · 주파수 · 저장(· 손실) 탄성률. 온도가 흔들리면 램프, 아니면 등온
    스윕."""

    label: str
    temperature_k: np.ndarray
    frequency_hz: np.ndarray
    storage_pa: np.ndarray
    loss_pa: np.ndarray | None = None


@dataclass(frozen=True)
class TableRow:
    temperature_k: float
    storage_pa: float
    loss_pa: float | None
    tan_delta: float | None


def _row(temperature_k: float, storage: float, loss: float | None) -> TableRow:
    tan = loss / storage if loss is not None and storage > 0 else None
    return TableRow(temperature_k, storage, loss, tan)


def modulus_table(
    segments: Sequence[Segment],
    frequency_hz: float,
    *,
    spread_limit_k: float = 1.0,
) -> tuple[list[TableRow], list[str]]:
    """고른 주파수에서 **온도별** 저장 · 손실 탄성률과 tan δ. `(줄, 메모)`.

    - **등온 스윕**(곡선 안 온도 흔들림 ≤ `spread_limit_k`): 온도는 중앙값, 값은 log f 대 log E
      로 보간한다. 그 주파수가 스윕 범위 밖이면 **그 온도는 뺀다** — 외삽하지 않는다.
    - **램프**(흔들림이 크다): 그 주파수(상대 1%)의 점을 고른다. 주파수 사이를 보간하지
      않는다 — 램프에서는 이웃 점이 다른 온도라, 보간하면 두 온도를 섞는다.

    가까운 온도(≤ 0.1 K)는 한 줄로 합친다. 줄이 하나도 없으면 빈 목록과 까닭을 돌려준다.
    """
    if not math.isfinite(frequency_hz) or frequency_hz <= 0:
        raise ViscoelasticError(f"주파수가 양수가 아닙니다: {frequency_hz}")
    target = math.log10(frequency_hz)
    rows: list[TableRow] = []
    notes: list[str] = []
    for segment in segments:
        temperature = np.asarray(segment.temperature_k, dtype=np.float64)
        frequency = np.asarray(segment.frequency_hz, dtype=np.float64)
        storage = np.asarray(segment.storage_pa, dtype=np.float64)
        loss = (
            np.asarray(segment.loss_pa, dtype=np.float64)
            if segment.loss_pa is not None
            else None
        )
        usable = (
            np.isfinite(temperature)
            & np.isfinite(frequency)
            & np.isfinite(storage)
            & (frequency > 0)
            & (storage > 0)
        )
        if not usable.any():
            notes.append(f"'{segment.label}' 에 쓸 점이 없어 뺐습니다.")
            continue
        spread = float(np.ptp(temperature[usable]))
        if spread <= spread_limit_k:
            log_f = np.log10(frequency[usable])
            order = np.argsort(log_f)
            log_f = log_f[order]
            if target < log_f[0] - 1e-12 or target > log_f[-1] + 1e-12:
                notes.append(
                    f"'{segment.label}' 은 {10 ** log_f[0]:.4g}~{10 ** log_f[-1]:.4g} Hz 를 "
                    "쟀습니다 "
                    f"— {frequency_hz:g} Hz 가 범위 밖이라 그 온도를 뺐습니다(외삽하지 "
                    "않습니다)."
                )
                continue
            log_e = np.log10(storage[usable][order])
            value = float(10 ** np.interp(target, log_f, log_e))
            loss_value = None
            if loss is not None:
                lossy = loss[usable][order]
                if np.all(np.isfinite(lossy)) and np.all(lossy > 0):
                    loss_value = float(10 ** np.interp(target, log_f, np.log10(lossy)))
            rows.append(_row(float(np.median(temperature[usable])), value, loss_value))
            continue
        near = usable & (np.abs(frequency - frequency_hz) <= FREQUENCY_MATCH * frequency_hz)
        if not near.any():
            measured = sorted({float(f"{one:.4g}") for one in frequency[usable]})[:8]
            notes.append(
                f"'{segment.label}' 은 온도를 올리며 잰 곡선인데 {frequency_hz:g} Hz 점이 "
                "없습니다 "
                f"(있는 주파수: {', '.join(f'{one:g}' for one in measured)} Hz)."
            )
            continue
        for index in np.flatnonzero(near):
            loss_value = None
            if loss is not None and math.isfinite(float(loss[index])) and loss[index] > 0:
                loss_value = float(loss[index])
            rows.append(_row(float(temperature[index]), float(storage[index]), loss_value))

    rows.sort(key=lambda one: one.temperature_k)
    merged: list[TableRow] = []
    bunch: list[TableRow] = []
    joined = 0

    def flush() -> None:
        nonlocal joined
        if not bunch:
            return
        if len(bunch) > 1:
            joined += len(bunch) - 1
        losses = [one.loss_pa for one in bunch if one.loss_pa is not None]
        merged.append(
            _row(
                float(np.mean([one.temperature_k for one in bunch])),
                float(np.mean([one.storage_pa for one in bunch])),
                float(np.mean(losses)) if len(losses) == len(bunch) else None,
            )
        )
        bunch.clear()

    for row in rows:
        if bunch and row.temperature_k - bunch[0].temperature_k > TEMPERATURE_MERGE_K:
            flush()
        bunch.append(row)
    flush()
    if joined:
        notes.append(f"{TEMPERATURE_MERGE_K} K 안의 같은 온도 {joined}점을 평균해 합쳤습니다.")
    return merged, notes


#: 시편 여럿의 표에서 **같은 온도**로 보는 어긋남(K). 등온 단의 실제 온도는 시편마다 이만큼
#: 흔들린다 — 넓히면 전이 구간에서 다른 온도의 값을 섞는다(E′ 가 몇 K 에 열 배 변한다).
AVERAGE_MATCH_K = 0.5


@dataclass(frozen=True)
class AveragedRow:
    temperature_k: float
    storage_pa: float
    loss_pa: float | None
    tan_delta: float | None
    storage_cv: float | None
    """E′ 의 변동계수(표준편차 ÷ 평균). 표가 하나면 없다."""
    count: int


def average_tables(
    tables: Sequence[Sequence[TableRow]], *, match_k: float = AVERAGE_MATCH_K
) -> tuple[list[AveragedRow], list[str]]:
    """시편 여럿의 온도별 표를 **온도마다 평균**한다. `(줄, 메모)`.

    첫 표의 줄과 다른 표의 줄을 ±`match_k` 안에서 짝짓는다 — 표마다 **어긋남이 작은 짝부터**
    정하고 한 줄은 한 번만 쓴다(첫 표의 차례대로 정하면 앞 줄이 옆 줄의 더 가까운 짝을
    가로챈다). **모든 표에 짝이 있는 온도만 남긴다** — 한 시편에만 있는 온도를 남기면 그
    시편의 값이 평균 행세를 한다. 온도 · E′ · E″ · tan δ 는 열마다 산술 평균이고, E″ · tan δ 는
    한 표라도 없으면 비운다. 표가 하나면 그 표 그대로다.
    """
    if not tables:
        raise ViscoelasticError("평균할 표가 없습니다.")
    reference, *others = [sorted(one, key=lambda row: row.temperature_k) for one in tables]
    partner: list[dict[int, int]] = []
    for table in others:
        pairs = sorted(
            (abs(row.temperature_k - anchor.temperature_k), mine, index)
            for mine, anchor in enumerate(reference)
            for index, row in enumerate(table)
            if abs(row.temperature_k - anchor.temperature_k) <= match_k
        )
        found: dict[int, int] = {}
        taken: set[int] = set()
        for _, mine, index in pairs:
            if mine in found or index in taken:
                continue
            found[mine] = index
            taken.add(index)
        partner.append(found)
    rows: list[AveragedRow] = []
    dropped: list[float] = []
    used: list[set[int]] = [set() for _ in others]
    for mine, anchor in enumerate(reference):
        if any(mine not in found for found in partner):
            dropped.append(anchor.temperature_k)
            continue
        for position, found in enumerate(partner):
            used[position].add(found[mine])
        bunch = [
            anchor,
            *(others[position][found[mine]] for position, found in enumerate(partner)),
        ]
        storage = np.array([one.storage_pa for one in bunch])
        losses = [one.loss_pa for one in bunch if one.loss_pa is not None]
        tans = [one.tan_delta for one in bunch if one.tan_delta is not None]
        rows.append(
            AveragedRow(
                temperature_k=float(np.mean([one.temperature_k for one in bunch])),
                storage_pa=float(np.mean(storage)),
                loss_pa=float(np.mean(losses)) if len(losses) == len(bunch) else None,
                tan_delta=float(np.mean(tans)) if len(tans) == len(bunch) else None,
                storage_cv=(
                    float(np.std(storage, ddof=1) / np.mean(storage))
                    if len(bunch) > 1
                    else None
                ),
                count=len(bunch),
            )
        )
    notes: list[str] = []
    if dropped:
        shown = ", ".join(f"{one - 273.15:.1f}" for one in dropped[:8])
        more = f" 외 {len(dropped) - 8}개" if len(dropped) > 8 else ""
        notes.append(
            f"시편 {len(tables)}개 모두에 ±{match_k:g} K 안으로 있지 않은 온도 "
            f"{len(dropped)}개를 뺐습니다({shown} °C{more})."
        )
    extra = sum(len(table) - len(used[position]) for position, table in enumerate(others))
    if extra:
        notes.append(f"다른 시편의 줄 중 모든 시편과 짝이 맞지 않은 {extra}개도 뺐습니다.")
    return rows, notes


#: 격자 평균의 기본 간격(K) — 2026-11-14, VOC 48.
GRID_STEP_K = 1.0
#: 합집합에서 같은 온도로 보는 폭(K).
UNION_MATCH_K = 0.5
#: 표의 점 간격이 격자의 이만큼(배) 넘게 넓으면 「잰 온도 사이는 보간」 이라고 말한다.
GRID_SPARSE_RATIO = 5.0
#: 평균하는 방식 — `matched`(지금 · 모든 시편에 짝이 있는 온도만) · `grid` · `union`.
AVERAGE_METHODS = ("matched", "grid", "union")


def _log_mean(values: Sequence[float]) -> float:
    """로그 평균(기하 평균). E′ 는 전이 구간에서 몇 자릿수가 바뀌어, 그냥 평균하면 큰 값 쪽으로
    쏠리고 전이가 넓어진다."""
    return float(np.exp(np.mean(np.log(np.asarray(values, dtype=float)))))


def _merged(temperature: float, bunch: Sequence[TableRow]) -> AveragedRow:
    storage = [one.storage_pa for one in bunch]
    losses = [one.loss_pa for one in bunch if one.loss_pa is not None and one.loss_pa > 0]
    loss = _log_mean(losses) if len(losses) == len(bunch) else None
    mean_storage = _log_mean(storage)
    return AveragedRow(
        temperature_k=temperature,
        storage_pa=mean_storage,
        loss_pa=loss,
        tan_delta=loss / mean_storage if loss is not None else None,
        storage_cv=(
            float(np.std(storage, ddof=1) / np.mean(storage)) if len(bunch) > 1 else None
        ),
        count=len(bunch),
    )


def _thin_rows_note(rows: Sequence[AveragedRow], tables: int) -> list[str]:
    thin = [one for one in rows if one.count < 2]
    if tables < 2 or not thin:
        return []
    return [
        f"기여 시편이 2개 미만인 온도 {len(thin)}개가 있습니다 — 그 줄은 한 시편의 값입니다"
        "(줄마다 「시편 수」 를 보세요)."
    ]


def average_grid(
    tables: Sequence[Sequence[TableRow]], *, step_k: float = GRID_STEP_K
) -> tuple[list[AveragedRow], list[str]]:
    """**공통 온도 격자**에서 평균한다(2026-11-14, VOC 48). `(줄, 메모)`.

    시편마다 **자기가 잰 온도 범위 안에서만** log E′ · log E″ 를 선형 보간하고(잰 범위 밖으로
    늘이지 않는다), 격자 온도마다 기여한 시편으로 로그 평균한다. 온도를 올리며 잰 시험은
    시편마다 점이 찍힌 온도가 조금씩 달라 짝짓기(`average_tables`)로는 거의 다 빠졌다(간격 1.5
    K 이상이면 0줄). 줄마다 기여 시편 수(`count`)를 단다.
    """
    if not tables:
        raise ViscoelasticError("평균할 표가 없습니다.")
    if not step_k > 0:
        raise ViscoelasticError("격자 간격은 0 보다 커야 합니다.")
    usable = [
        sorted((row for row in one if row.storage_pa > 0), key=lambda row: row.temperature_k)
        for one in tables
    ]
    usable = [one for one in usable if len(one) >= 2]
    if not usable:
        raise ViscoelasticError("보간할 표가 없습니다 — 표마다 온도가 둘 이상이어야 합니다.")
    low = min(one[0].temperature_k for one in usable)
    high = max(one[-1].temperature_k for one in usable)
    grid = np.arange(np.ceil(low / step_k) * step_k, high + 1e-9, step_k)
    rows: list[AveragedRow] = []
    for temperature in grid:
        bunch: list[TableRow] = []
        for table in usable:
            xs = np.array([row.temperature_k for row in table])
            if not xs[0] <= temperature <= xs[-1]:
                continue  # 이 시편이 안 잰 온도 — 늘이지 않는다
            storage = float(
                np.exp(np.interp(temperature, xs, np.log([r.storage_pa for r in table])))
            )
            losses = [
                row.loss_pa for row in table if row.loss_pa is not None and row.loss_pa > 0
            ]
            loss = (
                float(np.exp(np.interp(temperature, xs, np.log(losses))))
                if len(losses) == len(table)
                else None
            )
            bunch.append(_row(float(temperature), storage, loss))
        if bunch:
            rows.append(_merged(float(temperature), bunch))
    # 「외삽 없음」 이라 쓰면 카드 각주 판정(`app.shared.card_notes`)이 「외삽」 표지로 경고로
    # 셌다 — 시편 평균 격자 카드가 전부 워크벤치 경고 카드로 섰다(2026-11-14 검토).
    notes = [
        f"{step_k:g} K 격자에서 시편마다 잰 범위 안에서만 log E′ 를 보간해 평균했습니다"
        "(로그 평균 · 잰 범위 밖으로 늘이지 않음)."
    ]
    # **한 온도씩 잰 시험에 격자를 쓰면 줄을 지어낸다**(2026-11-14 검토) — 20 K 간격으로 잰 표
    # 셋을 1 K 격자로 평균하면 잰 온도 사이 줄이 보간으로 생기고 「시편 3」 이 찍힌다. 전이
    # 구간에서는 그 줄이 참값의 0.70배였다(실측). 막지 않고 말한다.
    steps = [
        float(np.median(np.diff([row.temperature_k for row in one])))
        for one in usable
        if len(one) >= 2
    ]
    widest = max(steps, default=0.0)
    if widest > GRID_SPARSE_RATIO * step_k:
        notes.append(
            f"표의 점 간격이 {widest:.3g} K 로 격자({step_k:g} K)보다 훨씬 넓습니다 — 잰 온도 "
            "사이의 줄은 보간한 값입니다. 한 온도씩 잰 시험이면 「온도 모으기」 로 평균하세요."
        )
    return rows, [*notes, *_thin_rows_note(rows, len(tables))]


def average_union(
    tables: Sequence[Sequence[TableRow]], *, match_k: float = UNION_MATCH_K
) -> tuple[list[AveragedRow], list[str]]:
    """시편마다 잰 온도를 **모두 모은 표**(2026-11-14, VOC 48). `(줄, 메모)`.

    한 온도씩 잰 시험(25 · 50 · 75 °C 를 시편마다 따로)은 짝짓기로는 한 표로 못 합쳤다. 온도
    차례로 늘어놓고 ±`match_k` 안의 줄을 같은 온도로 보아 로그 평균한다. 줄마다 기여 시편 수를
    단다.

    **시편마다 먼저 평균한 뒤 시편끼리 평균한다**(2026-11-14 검토). 묶인 점을 모두 한데 로그
    평균했더니 촘촘하게 잰 시편 하나가 평균을 끌었다 — E′ 가 20 % 낮은 시편이 0.3 K 간격으로
    세 점을 넣자 0.928 이어야 할 평균이 0.898 이 됐고, 변동계수도 시편이 아니라 점으로 셌다.
    """
    if not tables:
        raise ViscoelasticError("평균할 표가 없습니다.")
    pooled = sorted(
        (
            (row.temperature_k, index, row)
            for index, one in enumerate(tables)
            for row in one
            if row.storage_pa > 0
        ),
        key=lambda one: one[0],
    )
    rows: list[AveragedRow] = []
    bunch: list[tuple[float, int, TableRow]] = []

    def flush() -> None:
        if not bunch:
            return
        per_specimen: list[TableRow] = []
        for index in dict.fromkeys(one[1] for one in bunch):
            mine = [one[2] for one in bunch if one[1] == index]
            losses = [r.loss_pa for r in mine if r.loss_pa is not None and r.loss_pa > 0]
            per_specimen.append(
                _row(
                    float(np.mean([r.temperature_k for r in mine])),
                    _log_mean([r.storage_pa for r in mine]),
                    _log_mean(losses) if len(losses) == len(mine) else None,
                )
            )
        temperature = float(np.mean([one.temperature_k for one in per_specimen]))
        rows.append(_merged(temperature, per_specimen))
        bunch.clear()

    for item in pooled:
        if bunch and item[0] - bunch[0][0] > match_k:
            flush()
        bunch.append(item)
    flush()
    notes = [
        f"시편마다 잰 온도를 모두 모아 ±{match_k:g} K 안을 같은 온도로 보고 로그 평균했습니다."
    ]
    return rows, [*notes, *_thin_rows_note(rows, len(tables))]
