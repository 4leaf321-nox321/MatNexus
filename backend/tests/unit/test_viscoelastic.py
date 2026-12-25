"""시간-온도 중첩 — **답을 아는 곡선으로 검산한다.**

수치 코드는 "돌아간다" 로 아무것도 증명되지 않는다. 부호를 뒤집어도 곡선은
나오고, 그것도 그럴듯하게 생겼다. 그래서 **아는 WLF 계수로 스윕을 만들어**
그 계수가 되돌아오는지 본다.

합성: 마스터커브를 로그 주파수의 시그모이드로 두고(유리 상태 3 GPa → 고무 상태
3 MPa), c1=17.44 · c2=51.6 K · 기준 20 °C 인 WLF 로 각 온도의 창을 잘라 낸다.
그러면 각 온도의 이동인자를 손으로 계산할 수 있다.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest

from matcore.viscoelastic import (
    GAS_CONSTANT,
    Sweep,
    ViscoelasticError,
    fit_arrhenius,
    fit_wlf,
    master_curve,
    observed_shift,
)

#: 합성 곡선의 정답.
#:
#: **보편값(17.44 / 51.6)을 안 쓴다.** 그 값이면 10 K 걸음마다 4.2 자릿수씩
#: 밀리는데 실측 창은 2.3 자릿수뿐이라, 이웃끼리도 안 겹친다. 실파일이 실제로
#: 보인 것은 6단 온도로 총 11 자릿수 — 걸음당 2 자릿수 남짓이다. 그 결에 맞춘다.
C1_TRUE = 8.0
C2_TRUE = 200.0
REFERENCE_K = 293.15  # 20 °C
GLASSY_PA = 3.0e9
RUBBERY_PA = 3.0e6

#: 실측 격자를 흉내 낸다 — TA DMA850 은 한 온도에서 0.1~20 Hz 를 훑었다.
WINDOW_HZ = np.logspace(-1, np.log10(20.0), 12)


def wlf_log_shift(temperature_k: float) -> float:
    delta = temperature_k - REFERENCE_K
    return -C1_TRUE * delta / (C2_TRUE + delta)


def master_storage(log_frequency: np.ndarray) -> np.ndarray:
    """기준 온도에서의 저장 탄성률. 로그 주파수의 시그모이드."""
    fraction = 1.0 / (1.0 + np.power(10.0, -(log_frequency + 2.0)))
    storage: np.ndarray = np.power(
        10.0, np.log10(RUBBERY_PA) + fraction * (np.log10(GLASSY_PA) - np.log10(RUBBERY_PA))
    )
    return storage


def synthetic(temperature_c: float) -> Sweep:
    """그 온도에서 실제로 잰 것처럼 창을 잘라 낸다.

    환산 주파수가 `ω·a_T` 이므로, 온도 T 에서 `ω` 로 잰 값은 마스터커브의
    `log10(ω) + log10(a_T)` 자리 값이다.
    """
    temperature_k = temperature_c + 273.15
    shifted = np.log10(WINDOW_HZ) + wlf_log_shift(temperature_k)
    storage = master_storage(shifted)
    return Sweep(
        temperature_k=temperature_k,
        frequency_hz=WINDOW_HZ,
        storage_pa=storage,
        loss_pa=storage * 0.05,
    )


#: 실측과 같은 온도 격자(-40 °C 부터 10 K 걸음). 기준은 20 °C.
SWEEPS = [synthetic(value) for value in (-40, -30, -20, -10, 0, 10, 20)]


class Test관측이동인자:
    """**모델을 가정하지 않고 실제로 겹쳐 본 값이다.** WLF 도 이것을 목표로 맞춘다."""

    def test_아는_이동인자를_되찾는다(self) -> None:
        reference = next(s for s in SWEEPS if s.temperature_k == REFERENCE_K)
        source = next(s for s in SWEEPS if abs(s.temperature_k - 273.15) < 1e-6)  # 0 °C
        shift, rmse = observed_shift(reference, source)
        assert shift == pytest.approx(wlf_log_shift(source.temperature_k), abs=0.02)
        # 같은 마스터커브에서 잘라 냈으니 겹침 잔차가 거의 0 이어야 한다.
        assert rmse < 0.01

    def test_안_겹치면_지어내지_않고_실패한다(self) -> None:
        """**이 시험이 이 모듈의 태도다.** 억지로 늘여 붙이면 근거 없는 구간이
        마스터커브에 들어가고, 그 위에서 Prony 를 맞추게 된다."""
        # 찾는 범위(±12 자릿수) 밖으로 밀어 둔다. 안 그러면 최적화가 억지로
        # 겹칠 자리를 찾아내고, 그 값은 아무 뜻이 없다.
        far = Sweep(
            temperature_k=500.0,
            frequency_hz=WINDOW_HZ * 1e15,
            storage_pa=np.full_like(WINDOW_HZ, 1.0e6),
        )
        reference = next(s for s in SWEEPS if s.temperature_k == REFERENCE_K)
        with pytest.raises(ViscoelasticError, match="겹치는"):
            observed_shift(reference, far)


class TestWLF:
    def test_아는_계수를_되찾는다(self) -> None:
        _, c1, c2 = fit_wlf(SWEEPS, REFERENCE_K)
        assert c1 == pytest.approx(C1_TRUE, rel=0.05)
        assert c2 == pytest.approx(C2_TRUE, rel=0.05)

    def test_기준_온도의_이동인자는_0_이다(self) -> None:
        shifts, _, _ = fit_wlf(SWEEPS, REFERENCE_K)
        reference = next(s for s in shifts if s.temperature_k == REFERENCE_K)
        assert reference.log10_a_t == pytest.approx(0.0, abs=1e-9)
        assert reference.source == "reference"

    def test_관측값을_함께_남긴다(self) -> None:
        """맞춘 값만 남기면 **모델이 이 재료에 안 맞는다는 사실이 사라진다.**"""
        shifts, _, _ = fit_wlf(SWEEPS, REFERENCE_K)
        fitted = [s for s in shifts if s.source == "fitted"]
        assert all(s.observed_log10_a_t is not None for s in fitted)
        assert all(s.residual is not None for s in fitted)
        # 같은 WLF 로 만든 곡선이니 잔차가 작아야 한다.
        assert max(abs(s.residual or 0) for s in fitted) < 0.1

    def test_온도가_둘이면_거절한다(self) -> None:
        """계수가 둘인데 점이 둘이면 **언제나 정확히 맞는다** — 맞았다는 뜻이 아니다."""
        with pytest.raises(ViscoelasticError, match="최소 3개 온도"):
            fit_wlf(SWEEPS[:2], SWEEPS[1].temperature_k)

    def test_기준_온도가_없으면_거절한다(self) -> None:
        with pytest.raises(ViscoelasticError, match="잰 온도에 없습니다"):
            fit_wlf(SWEEPS, 350.0)


class TestArrhenius:
    def test_아는_활성화에너지를_되찾는다(self) -> None:
        """Arrhenius 로 만든 곡선을 Arrhenius 로 되찾는다."""
        # 실측 결에 맞춘다 — 걸음마다 2 자릿수를 넘지 않아야 이웃이 겹친다.
        energy_true = 60_000.0  # J/mol
        slope = energy_true / (math.log(10.0) * GAS_CONSTANT)
        sweeps = []
        for temperature_c in (-40, -20, 0, 20):
            temperature_k = temperature_c + 273.15
            shift = slope * (1.0 / temperature_k - 1.0 / REFERENCE_K)
            moved = np.log10(WINDOW_HZ) + shift
            sweeps.append(
                Sweep(
                    temperature_k,
                    WINDOW_HZ,
                    master_storage(moved),
                    master_storage(moved) * 0.05,
                )
            )
        _, energy = fit_arrhenius(sweeps, REFERENCE_K)
        assert energy == pytest.approx(energy_true, rel=0.05)

    def test_양수가_아닌_에너지는_거절한다(self) -> None:
        """부호가 뒤집혔다는 것은 온도가 올라갈수록 느려진다는 뜻이다."""
        sweeps = []
        for temperature_c in (-40, -20, 0, 20):
            temperature_k = temperature_c + 273.15
            shift = -wlf_log_shift(temperature_k)  # 일부러 뒤집는다
            moved = np.log10(WINDOW_HZ) + shift
            sweeps.append(Sweep(temperature_k, WINDOW_HZ, master_storage(moved)))
        with pytest.raises(ViscoelasticError):
            fit_arrhenius(sweeps, REFERENCE_K)


class Test마스터커브:
    def test_잰_창보다_훨씬_넓어진다(self) -> None:
        """**이게 겹치는 이유 전부다.** 한 온도에서는 0.1~20 Hz 뿐이다."""
        curve = master_curve(SWEEPS, reference_temperature_k=REFERENCE_K)
        decades = math.log10(curve.frequency_hz[-1] / curve.frequency_hz[0])
        window_decades = math.log10(WINDOW_HZ[-1] / WINDOW_HZ[0])
        # 이 합성 상수(c1=8·c2=200, 온도 7단)에서 실측된 값은 5.7 자릿수다 —
        # 창 2.3 자릿수의 2.5배. 실파일은 6단으로 11 자릿수를 벌었다.
        assert decades > window_decades * 2, f"{decades:.2f} 자릿수뿐"

    def test_아는_마스터커브를_되찾는다(self) -> None:
        """겹친 결과가 원래 곡선과 같아야 한다. **부호를 뒤집으면 여기서 깨진다.**"""
        curve = master_curve(SWEEPS, reference_temperature_k=REFERENCE_K, points=120)
        expected = master_storage(np.log10(curve.frequency_hz))
        relative = np.abs(curve.storage_pa - expected) / expected
        assert float(np.max(relative)) < 0.02

    def test_손실_탄성률도_함께_겹친다(self) -> None:
        curve = master_curve(SWEEPS, reference_temperature_k=REFERENCE_K)
        assert curve.loss_pa is not None
        assert len(curve.loss_pa) == len(curve.storage_pa)

    def test_손실의_0_이하_점은_빼고_센다(self) -> None:
        """**로그로 겹치므로 0 이하 점은 NaN 이 됐다**(2026-12-22, 기능 점검 F5). 그 NaN 이
        마스터커브에 남아 Prony 에서 500 이었다. 손실이 작은 구간의 위상 오차로 흔히 찍힌다."""
        noisy = []
        for index, sweep in enumerate(SWEEPS):
            assert sweep.loss_pa is not None
            loss = sweep.loss_pa.copy()
            if index in (1, 4):
                loss[3] = -1.0e3
            noisy.append(
                Sweep(sweep.temperature_k, sweep.frequency_hz, sweep.storage_pa, loss)
            )
        curve = master_curve(noisy, reference_temperature_k=REFERENCE_K)
        assert curve.loss_pa is not None
        assert np.all(np.isfinite(curve.loss_pa)) and np.all(curve.loss_pa > 0)
        assert any("0 이하 · 빈 점 2개" in note for note in curve.notes)

    def test_빼고_나서_못_겹치면_손실_없이_낸다(self) -> None:
        """한 온도의 손실이 전부 0 이하면 겹칠 수 없다 — 저장은 내고 손실은 비우며 말한다."""
        broken = [
            Sweep(
                sweep.temperature_k,
                sweep.frequency_hz,
                sweep.storage_pa,
                -np.ones_like(sweep.storage_pa) if index == 2 else sweep.loss_pa,
            )
            for index, sweep in enumerate(SWEEPS)
        ]
        curve = master_curve(broken, reference_temperature_k=REFERENCE_K)
        assert curve.loss_pa is None
        assert np.all(np.isfinite(curve.storage_pa))
        assert any("손실 탄성률은 겹치지 않았습니다" in note for note in curve.notes)

    def test_계수와_근거를_남긴다(self) -> None:
        curve = master_curve(SWEEPS, reference_temperature_k=REFERENCE_K)
        assert curve.parameters["c1"] == pytest.approx(C1_TRUE, rel=0.05)
        assert curve.method == "wlf"
        assert any("WLF" in note for note in curve.notes)

    def test_사람이_준_이동인자를_그대로_쓴다(self) -> None:
        """장비가 계산해 준 이동인자를 넣는 자리다."""
        factors = {sweep.temperature_k: wlf_log_shift(sweep.temperature_k) for sweep in SWEEPS}
        curve = master_curve(
            SWEEPS,
            reference_temperature_k=REFERENCE_K,
            method="manual",
            manual_shifts=factors,
        )
        expected = master_storage(np.log10(curve.frequency_hz))
        assert float(np.max(np.abs(curve.storage_pa - expected) / expected)) < 0.02

    def test_안_넓어지면_말한다(self) -> None:
        """**실측으로 걸렸다.** 강판(SECC) DMA 파일을 넣었더니 여섯 온도의 저장
        탄성률이 전부 같아서 이동인자가 0 으로 나왔다. 마스터커브는 그려지고
        계수도 나오는데(c1≈0) 아무 뜻이 없다.

        이 경고가 없으면 그 곡선 위에서 Prony 를 맞추고 해석에 넣게 된다.
        """
        flat = [
            Sweep(
                temperature_k=value + 273.15,
                frequency_hz=WINDOW_HZ,
                storage_pa=np.full_like(WINDOW_HZ, 2.0e11),
            )
            for value in (-40, -30, -20, -10, 0, 10, 20)
        ]
        curve = master_curve(
            flat,
            reference_temperature_k=REFERENCE_K,
            method="manual",
            manual_shifts={s.temperature_k: 0.0 for s in flat},
        )
        assert any("안 늘었습니다" in note for note in curve.notes), curve.notes

    def test_모르는_방법은_거절한다(self) -> None:
        with pytest.raises(ViscoelasticError, match="모르는 방법"):
            master_curve(SWEEPS, reference_temperature_k=REFERENCE_K, method="magic")


class Test온도별_탄성률_표:
    """주파수 하나에서 본 온도별 E′ · E″ · tan δ(2026-10-22, v1.285.0 보고).

    다온도 파일은 온도마다 곡선(등온 주파수 스윕)이고, 1 Hz 온도 스윕은 한 곡선에 온도축이다.
    """

    @staticmethod
    def _sweep(temperature: float, scale: float, low: float = 0.1, high: float = 10.0) -> Any:
        from matcore.viscoelastic import Segment

        frequency = np.geomspace(low, high, 8)
        # E′ = scale · f^0.2 — log-log 직선이라 보간이 정확해야 한다.
        storage = scale * frequency**0.2
        return Segment(
            label=f"{temperature} K",
            temperature_k=np.full(8, temperature) + np.linspace(0, 0.2, 8),
            frequency_hz=frequency,
            storage_pa=storage,
            loss_pa=storage * 0.1,
        )

    def test_등온_스윕은_그_주파수로_보간한다(self) -> None:
        from matcore.viscoelastic import modulus_table

        rows, notes = modulus_table(
            [self._sweep(253.15, 2e9), self._sweep(293.15, 1e9)], frequency_hz=2.0
        )
        assert [round(one.temperature_k, 1) for one in rows] == [253.2, 293.2]
        assert rows[0].storage_pa == pytest.approx(2e9 * 2.0**0.2, rel=1e-9)
        assert rows[1].loss_pa == pytest.approx(1e8 * 2.0**0.2, rel=1e-9)
        assert rows[1].tan_delta == pytest.approx(0.1, rel=1e-9)
        assert notes == []

    def test_스윕_범위_밖_주파수는_그_온도를_뺀다(self) -> None:
        """외삽하지 않는다 — 범위 밖 값은 그럴듯하지만 잰 것이 아니다."""
        from matcore.viscoelastic import modulus_table

        rows, notes = modulus_table(
            [self._sweep(253.15, 2e9), self._sweep(293.15, 1e9, low=5.0, high=50.0)],
            frequency_hz=2.0,
        )
        assert len(rows) == 1
        assert any("범위 밖" in note for note in notes)

    def test_램프는_그_주파수의_점을_고르고_다른_주파수와_섞지_않는다(self) -> None:
        from matcore.viscoelastic import Segment, modulus_table

        temperature = np.repeat(np.linspace(230.0, 330.0, 6), 2)
        frequency = np.tile([1.0, 10.0], 6)
        storage = np.where(frequency == 1.0, 1e9, 5e9) * np.exp(-(temperature - 230) / 100)
        rows, _ = modulus_table(
            [Segment("램프", temperature, frequency * 0.9999, storage, storage * 0.05)],
            frequency_hz=1.0,
        )
        assert len(rows) == 6
        assert rows[0].storage_pa == pytest.approx(1e9, rel=1e-9)
        assert all(one.storage_pa < 1.01e9 for one in rows), "10 Hz 점이 섞였다"

    def test_램프에_그_주파수가_없으면_있는_주파수를_댄다(self) -> None:
        from matcore.viscoelastic import Segment, modulus_table

        temperature = np.linspace(230.0, 330.0, 6)
        rows, notes = modulus_table(
            [Segment("램프", temperature, np.full(6, 10.0), np.full(6, 1e9))], frequency_hz=1.0
        )
        assert rows == []
        assert "10 Hz" in notes[0]

    def test_가까운_온도는_한_줄로_합친다(self) -> None:
        from matcore.viscoelastic import modulus_table

        rows, notes = modulus_table(
            [self._sweep(293.15, 1e9), self._sweep(293.18, 1.2e9)], frequency_hz=1.0
        )
        assert len(rows) == 1
        assert rows[0].storage_pa == pytest.approx(1.1e9, rel=1e-9)
        assert any("합쳤습니다" in note for note in notes)


class Test시편_평균:
    """여러 시편의 온도별 표를 **온도마다** 평균한다(2026-10-22). 조용히 틀리면 카드에
    남는다."""

    @staticmethod
    def _table(*pairs: tuple[float, float], loss: bool = True) -> list[Any]:
        from matcore.viscoelastic import TableRow

        return [
            TableRow(t, e, e * 0.1 if loss else None, 0.1 if loss else None) for t, e in pairs
        ]

    def test_모든_표에_있는_온도만_평균한다(self) -> None:
        from matcore.viscoelastic import average_tables

        rows, notes = average_tables(
            [
                self._table((293.15, 1.0e9), (313.15, 5.0e8), (333.15, 1.0e8)),
                self._table((293.40, 1.2e9), (313.00, 7.0e8)),
            ]
        )
        assert [round(one.temperature_k, 3) for one in rows] == [293.275, 313.075]
        assert rows[0].storage_pa == pytest.approx(1.1e9)
        assert rows[1].storage_pa == pytest.approx(6.0e8)
        assert rows[0].storage_cv == pytest.approx(np.std([1.0e9, 1.2e9], ddof=1) / 1.1e9)
        assert rows[0].count == 2
        # 333.15 K 는 한 시편에만 있다 — 빼고, 뺐다고 말한다.
        assert any("60.0 °C" in note for note in notes)

    def test_짝은_가장_가까운_줄_하나이고_두_번_쓰지_않는다(self) -> None:
        from matcore.viscoelastic import average_tables

        rows, notes = average_tables(
            [
                self._table((300.0, 1.0e9), (300.3, 2.0e9)),
                self._table((300.25, 3.0e9)),
            ]
        )
        # 300.25 의 짝은 더 가까운 300.3 이다 — 첫 표의 차례대로 정하면 300.0 이 가로챈다.
        # 짝을 잃은 300.0 은 빠지고, 뺐다고 말한다.
        assert len(rows) == 1
        assert rows[0].temperature_k == pytest.approx(300.275)
        assert rows[0].storage_pa == pytest.approx(2.5e9)
        assert any("26.9 °C" in note for note in notes)

    def test_어긋남이_문턱을_넘으면_짝이_아니다(self) -> None:
        from matcore.viscoelastic import average_tables

        rows, _ = average_tables(
            [self._table((300.0, 1.0e9)), self._table((300.6, 1.0e9))], match_k=0.5
        )
        assert rows == []

    def test_손실이_한_표라도_없으면_비운다(self) -> None:
        from matcore.viscoelastic import average_tables

        rows, _ = average_tables(
            [self._table((300.0, 1.0e9)), self._table((300.0, 1.0e9), loss=False)]
        )
        assert rows[0].loss_pa is None and rows[0].tan_delta is None

    def test_표가_하나면_그대로이고_변동계수가_없다(self) -> None:
        from matcore.viscoelastic import average_tables

        table = self._table((300.0, 1.0e9), (320.0, 5.0e8))
        rows, notes = average_tables([table])
        assert [one.storage_pa for one in rows] == [1.0e9, 5.0e8]
        assert all(one.storage_cv is None and one.count == 1 for one in rows)
        assert notes == []


class Test격자_합집합_평균:
    """VOC 48(2026-11-14) — 짝짓기(±0.5 K · 모든 시편에 짝)는 온도를 올리며 잰 시험이 거의 다
    빠지고(간격 1.5 K 이상이면 0줄), 한 온도씩 잰 시험은 한 표로 못 합쳤다."""

    @staticmethod
    def _ramp(start: float, step: float, count: int) -> list[Any]:
        from matcore.viscoelastic import TableRow

        # log E′ 가 온도에 선형인 곡선 — 보간이 정확해야 하는 모양이다.
        return [
            TableRow(
                start + i * step, 1e9 * 10 ** (-(start + i * step - 300.0) / 50.0), None, None
            )
            for i in range(count)
        ]

    def test_짝짓기로는_0줄인_램프도_격자로는_평균된다(self) -> None:
        from matcore.viscoelastic import average_grid, average_tables

        tables = [self._ramp(300.0, 1.5, 40), self._ramp(300.7, 1.5, 40)]
        matched, _ = average_tables(tables)
        assert matched == []
        rows, notes = average_grid(tables, step_k=1.0)
        assert rows
        at = next(one for one in rows if abs(one.temperature_k - 320.0) < 1e-9)
        # 두 시편 모두 같은 곡선 — 로그 보간 평균이 그 곡선 값이다.
        assert at.storage_pa == pytest.approx(1e9 * 10 ** (-20.0 / 50.0), rel=1e-9)
        assert at.count == 2
        assert any("늘이지 않음" in one for one in notes)
        # 「외삽」 이라 쓰면 카드 각주 판정이 경고로 센다(2026-11-14 검토).
        assert not any("외삽" in one for one in notes)

    def test_잰_범위_밖으로_늘이지_않고_한_시편_줄은_말한다(self) -> None:
        from matcore.viscoelastic import average_grid

        rows, notes = average_grid([self._ramp(300.0, 1.0, 11), self._ramp(305.0, 1.0, 11)])
        first = rows[0]
        assert first.temperature_k == pytest.approx(300.0) and first.count == 1
        assert max(one.count for one in rows) == 2
        assert any("2개 미만" in one for one in notes)

    def test_한_온도씩_잰_시험에_격자를_쓰면_보간한_줄이라고_말한다(self) -> None:
        """2026-11-14 검토 — 20 K 간격으로 잰 표 셋을 1 K 격자로 평균하면 사이 줄이 보간으로
        생기고 「시편 3」 이 찍힌다(전이 구간에서 참값의 0.70배). 촘촘한 램프에는 말하지
        않는다."""
        from matcore.viscoelastic import average_grid

        _, sparse = average_grid([self._ramp(300.0, 20.0, 5), self._ramp(300.3, 20.0, 5)])
        assert any("보간한 값" in one and "온도 모으기" in one for one in sparse)
        _, dense = average_grid([self._ramp(300.0, 1.5, 40), self._ramp(300.7, 1.5, 40)])
        assert not any("보간한 값" in one for one in dense)

    def test_한_온도씩_잰_시험을_합집합으로_모은다(self) -> None:
        from matcore.viscoelastic import TableRow, average_union

        rows, _ = average_union(
            [
                [TableRow(298.15, 2.0e9, None, None), TableRow(323.15, 1.0e9, None, None)],
                [TableRow(298.40, 8.0e9, None, None), TableRow(348.15, 5.0e8, None, None)],
            ]
        )
        assert [one.count for one in rows] == [2, 1, 1]
        # 로그 평균(기하 평균) — 2 GPa 와 8 GPa 의 평균은 4 GPa.
        assert rows[0].storage_pa == pytest.approx(4.0e9)

    def test_합집합은_시편마다_먼저_평균해_촘촘한_시편이_끌지_않는다(self) -> None:
        """2026-11-14 검토 — 묶인 점을 한데 로그 평균해, E′ 가 20 % 낮은 시편이 점 셋을
        넣자 평균이 0.928 이 아니라 0.875 로 끌렸다. 변동계수도 점으로 셌다."""
        from matcore.viscoelastic import TableRow, average_union

        dense = [TableRow(298.0 + 0.2 * i, 0.8e9, None, None) for i in range(3)]
        rows, _ = average_union(
            [
                dense,
                [TableRow(298.1, 1.0e9, None, None)],
                [TableRow(298.3, 1.0e9, None, None)],
            ]
        )
        assert len(rows) == 1 and rows[0].count == 3
        assert rows[0].storage_pa == pytest.approx(1e9 * 0.8 ** (1 / 3))
        per_specimen = np.array([0.8e9, 1.0e9, 1.0e9])
        assert rows[0].storage_cv == pytest.approx(
            np.std(per_specimen, ddof=1) / np.mean(per_specimen)
        )
