"""계산식 → 레지스트리 (ADR 0030 D1·D3·D4).

식으로 만든 적합식이 답을 되돌린다     Swift 를 식으로 적고 실제 fit 으로 계수 복원
식으로 만든 단계가 파이프라인에서 돈다  스칼라 단계(항복비) · 열 단계(진응력)
자리에 맞지 않으면 등록 전에 막는다     선언 안 한 이름 · 파라미터 없는 적합식 · 결과 없는 단계
판이 오르면 교체되고, 내장은 못 건드린다
"""

from __future__ import annotations

import numpy as np
import pytest

from matcore import fitting, formulas, processing, registry
from matcore.processing import Frame
from matcore.registry import Produced

SWIFT = formulas.FormulaSpec(
    key="my_swift",
    kind="family",
    label="내 Swift",
    expression="K * (e0 + x) ** n",
    variables=(formulas.Variable("x"),),
    parameters=(
        formulas.Parameter("K", "Pa", 500e6, 1e6, 5e9),
        formulas.Parameter("e0", "1", 0.005, 1e-6, 0.5),
        formulas.Parameter("n", "1", 0.2, 0.01, 1.0),
    ),
    applies_to=("Metal",),
)

RATIO = formulas.FormulaSpec(
    key="my_ratio",
    kind="scalar_step",
    label="내 항복비",
    expression="proof_stress / tensile_strength",
    variables=(
        formulas.Variable("proof_stress", "Pa"),
        formulas.Variable("tensile_strength", "Pa"),
    ),
    result=Produced(key="my_yield_ratio", label="내 항복비", si_unit="1"),
)

TRUE_STRESS = formulas.FormulaSpec(
    key="my_true_stress",
    kind="column_step",
    label="내 진응력",
    expression="stress_engineering * (1 + strain_engineering)",
    variables=(
        formulas.Variable("stress_engineering", "Pa"),
        formulas.Variable("strain_engineering", "1"),
    ),
    result=Produced(key="my_stress_true", label="내 진응력", si_unit="Pa"),
)


@pytest.fixture(autouse=True)
def _clean() -> None:
    for key in formulas.installed():
        formulas.uninstall(key)


class Test적합식:
    def test_답을_아는_곡선에서_계수가_되돌아온다(self) -> None:
        fitting.load_builtin()
        key = formulas.install(SWIFT)
        assert key == "formula.my_swift"
        assert key in {one.key for one in fitting.families_for("Metal")}

        x = np.linspace(0.0, 0.2, 60)
        truth = (700e6, 0.01, 0.25)
        y = truth[0] * (truth[1] + x) ** truth[2]
        got = fitting.fit(key, x, y)
        found = {p.name: p.value for p in got.parameters}
        assert found["K"] == pytest.approx(truth[0], rel=1e-3)
        assert found["e0"] == pytest.approx(truth[1], rel=1e-2)
        assert found["n"] == pytest.approx(truth[2], rel=1e-3)
        assert got.r_squared > 0.9999

    def test_식이_그_구간에서_계산되지_않으면_그_식만_빠진다(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """**사람이 적은 `log(x)` 가 x=0 점에서 비교 전체를 500 으로 만들었다**(2026-12-22,
        기능 점검 F4). scipy 의 ValueError 를 `compare` 가 못 받아 Voce 결과까지 함께 사라졌다.
        """
        fitting.load_builtin()
        spec = formulas.FormulaSpec(
            key="log_law",
            kind="family",
            label="로그 법칙",
            expression="a + b * log(x)",
            variables=(formulas.Variable("x"),),
            parameters=(
                formulas.Parameter("a", "Pa", 300e6, 0.0, 1e9),
                formulas.Parameter("b", "Pa", 20e6, 0.0, 1e9),
            ),
        )
        family = formulas.build_family(spec)
        monkeypatch.setitem(fitting.FAMILIES, family.key, family)
        x = np.linspace(0.0, 0.2, 40)
        y = 250e6 + 200e6 * (1 - np.exp(-12 * x))
        with pytest.raises(fitting.FittingError, match="로그 법칙"):
            fitting.fit(family.key, x, y)
        results = fitting.compare(x, y, families=(family.key, "voce"))
        assert [one.family for one in results] == ["voce"]

    def test_파라미터가_없거나_변수가_x_가_아니면_막는다(self) -> None:
        with pytest.raises(formulas.FormulaSpecError, match="파라미터"):
            formulas.validate(
                formulas.FormulaSpec(
                    key="k",
                    kind="family",
                    label="",
                    expression="x",
                    variables=(formulas.Variable("x"),),
                )
            )
        with pytest.raises(formulas.FormulaSpecError, match="`x` 하나"):
            formulas.validate(
                formulas.FormulaSpec(
                    key="k",
                    kind="family",
                    label="",
                    expression="A * strain",
                    variables=(formulas.Variable("strain"),),
                    parameters=(formulas.Parameter("A"),),
                )
            )


class Test단계:
    def test_스칼라_단계가_앞_값을_받아_낸다(self) -> None:
        key = formulas.install(RATIO)
        plugin = registry.get(key)
        assert plugin.kind == "processing"
        assert [p.default for p in plugin.params] == ["@proof_stress", "@tensile_strength"]
        assert plugin.meta["formula"] == RATIO.expression

        frame = Frame({"x": np.arange(3.0)}, {"x": "1"})
        out = processing.apply(
            [processing.Step(key, {"proof_stress": 300e6, "tensile_strength": 400e6})], frame
        )
        assert {s.key: s.value for s in out.stages[-1].scalars} == {"my_yield_ratio": 0.75}

        # 값이 없으면 실패하지 않고 이유를 남긴다.
        out = processing.apply(
            [processing.Step(key, {"proof_stress": None, "tensile_strength": 1})], frame
        )
        assert out.stages[-1].scalars == ()
        assert "내지 않았습니다" in " ".join(out.stages[-1].notes)

    def test_열_단계가_점마다_새_열을_만든다(self) -> None:
        key = formulas.install(TRUE_STRESS)
        plugin = registry.get(key)
        assert [c.key for c in plugin.makes_columns] == ["my_stress_true"]
        # 입력 열을 requires_channels 로 선언한다 — 편집기가 「무엇이 있어야 하나」 를 안다.
        assert plugin.requires_channels == (("stress_engineering",), ("strain_engineering",))

        frame = Frame(
            {
                "stress_engineering": np.array([100.0, 200.0]),
                "strain_engineering": np.array([0.1, 0.2]),
            },
            {"stress_engineering": "Pa", "strain_engineering": "1"},
        )
        out = processing.apply([processing.Step(key, {})], frame)
        assert out.stages[-1].frame.columns["my_stress_true"] == pytest.approx([110.0, 240.0])
        assert out.stages[-1].frame.units["my_stress_true"] == "Pa"

        # 열이 없으면 실패하지 않고 어느 열이 없는지 말한다.
        out = processing.apply(
            [processing.Step(key, {})], Frame({"force": np.ones(2)}, {"force": "N"})
        )
        assert "my_stress_true" not in out.stages[-1].frame.columns
        assert "stress_engineering" in " ".join(out.stages[-1].notes)

    def test_결과가_없거나_이름이_안_맞으면_막는다(self) -> None:
        with pytest.raises(formulas.FormulaSpecError, match="result"):
            formulas.validate(
                formulas.FormulaSpec(
                    key="k",
                    kind="scalar_step",
                    label="",
                    expression="a",
                    variables=(formulas.Variable("a"),),
                )
            )
        with pytest.raises(formulas.FormulaSpecError, match="선언에 없습니다"):
            formulas.validate(
                formulas.FormulaSpec(
                    key="k",
                    kind="scalar_step",
                    label="",
                    expression="a / b",
                    variables=(formulas.Variable("a"),),
                    result=Produced(key="r", label="r", si_unit="1"),
                )
            )


class Test교체와_보호:
    def test_같은_키를_다시_넣으면_새_판으로_바뀐다(self) -> None:
        key = formulas.install(RATIO)
        assert registry.get(key).version == "1"
        changed = formulas.FormulaSpec(
            **{
                **RATIO.__dict__,
                "expression": "2 * proof_stress / tensile_strength",
                "version": "2",
            }
        )
        assert formulas.install(changed) == key
        assert registry.get(key).version == "2"
        out = processing.apply(
            [processing.Step(key, {"proof_stress": 300e6, "tensile_strength": 400e6})],
            Frame({"x": np.arange(2.0)}, {"x": "1"}),
        )
        assert out.stages[-1].scalars[0].value == pytest.approx(1.5)

    def test_내장은_이_길로_못_뺀다(self) -> None:
        processing.load_builtin()
        with pytest.raises(formulas.FormulaSpecError):
            formulas.uninstall("tensile.engineering")
        assert registry.get("tensile.engineering")

    def test_키_규칙(self) -> None:
        with pytest.raises(formulas.FormulaSpecError, match="snake_case"):
            formulas.validate(formulas.FormulaSpec(**{**RATIO.__dict__, "key": "My Ratio"}))


BENDING = formulas.FormulaSpec(
    key="flex_stress_test",
    kind="column_step",
    label="굽힘 응력(식)",
    expression="3 * force * specimen_span / (2 * specimen_width * specimen_thickness ** 2)",
    variables=(
        formulas.Variable("force", "N"),
        formulas.Variable("specimen_span", "m"),
        formulas.Variable("specimen_width", "m"),
        formulas.Variable("specimen_thickness", "m"),
    ),
    result=Produced("flex_stress_test", "굽힘 응력", "Pa"),
)


class Test그_시험의_값을_열_식에서:
    """사용자 보고(2026-10-20): 굽힘 · 압축처럼 시편 치수와 시험 조건이 들어가는 응력 ·
    변형률을 식으로 만들 수 없었다 — 열 식의 변수는 전부 곡선의 열이어야 했다."""

    def teardown_method(self) -> None:
        for key in formulas.installed():
            formulas.uninstall(key)

    def test_치수는_입력으로_서고_채널로_요구하지_않는다(self) -> None:
        plugin = registry.get(formulas.install(BENDING))
        # 채널로 요구하면 어느 시험 종류에도 그런 채널이 없어 단계 목록에서 사라진다.
        assert plugin.requires_channels == (("force",),)
        assert [(p.name, p.default) for p in plugin.params] == [
            ("specimen_span", "@specimen_span"),
            ("specimen_width", "@specimen_width"),
            ("specimen_thickness", "@specimen_thickness"),
        ]

    def test_그_시험의_값으로_점마다_계산한다(self) -> None:
        key = formulas.install(BENDING)
        frame = Frame({"force": np.array([0.0, 100.0, 200.0])}, {"force": "N"})
        given = [
            processing.Scalar("specimen_span", "스팬", 0.064, "m"),
            processing.Scalar("specimen_width", "폭", 0.010, "m"),
            processing.Scalar("specimen_thickness", "두께", 0.004, "m"),
        ]
        out = processing.apply(
            [
                processing.Step(
                    key,
                    {
                        "specimen_span": "@specimen_span",
                        "specimen_width": "@specimen_width",
                        "specimen_thickness": "@specimen_thickness",
                    },
                )
            ],
            frame,
            given=given,
        )
        made = out.stages[-1].frame.columns["flex_stress_test"]
        # 3FL / 2bh² — 100 N 이면 3·100·0.064 / (2·0.01·0.004²) = 60 MPa.
        assert made == pytest.approx([0.0, 60e6, 120e6])
        assert "specimen_span = 0.064" in " ".join(out.stages[-1].notes)

    def test_값이_없으면_만들지_않고_말한다(self) -> None:
        key = formulas.install(BENDING)
        fn = registry.get(key).fn
        frame = Frame({"force": np.ones(2)}, {"force": "N"})
        out = fn(
            frame,
            {"specimen_span": 0.064, "specimen_width": None, "specimen_thickness": 0.004},
        )
        assert "flex_stress_test" not in out.frame.columns
        assert "specimen_width" in " ".join(out.notes)
