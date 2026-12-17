"""옛 앱 DMA 기본 프로파일(`legacy_dma`) — **설치하면 `.mdss` · `.mdft` 가 바로 읽힌다.**

`dma_sweep` 이 들어온 뒤에도 「담을 시험 종류가 없어 안 넣는다」 는 주석이 남아, 옛 DMA
파일은 사람이 정의를 손으로 적어야 읽혔다(2026-12-18). 정의는 옛 앱의 예제 7개를 바이트로
열어 맞췄다 — `.mdft` 의 표 안 열 이름은 도(°) 기호가 U+FFFD 두 글자로 깨져 있다.

DB 에 저장되는 길과 같게 정의를 JSON 으로 한 번 왕복시켜 쓴다 — 정규식의 `\\ufffd` 가
그 길에서 살아남는지도 함께 본다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.modules.tests.legacy_profiles import LEGACY_DMA_DEFINITION, TA_DMA850_DEFINITION
from app.modules.viscoelastic.autoregister import temperature_from
from matcore.readers import profile as profiles
from matcore.readers import read

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MDSS = FIXTURES / "legacy_dma.mdss"
MDFT = FIXTURES / "legacy_dma.mdft"
TA_CSV = FIXTURES / "dma_freq_temp.csv"

BROKEN = "��"


@pytest.fixture
def definition() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(json.dumps(LEGACY_DMA_DEFINITION))
    return loaded


def _matches(definition: dict[str, Any], path: Path, data: bytes | None = None) -> bool:
    data = path.read_bytes() if data is None else data
    structure = read(data, profiles.read_options(definition))
    return profiles.matches(definition, filename=path.name, structure=structure)


def _broken_mdft() -> bytes:
    """실파일처럼 — 표 안 온도 열의 ° 가 깨지고, 장비가 계산한 마스터커브 표가 붙는다."""
    raw = json.loads(MDFT.read_text(encoding="utf-8"))
    body = raw["dma-test-frequency-temperature-sweep"]["Test Result"]
    blocks = body["DMA Test (Frequency-Temperature Sweep) Raw Data"]
    for name in list(blocks):
        table = blocks[name]
        blocks[name] = {
            (f"Temperature ({BROKEN}C)" if key == "Temperature (°C)" else key): value
            for key, value in table.items()
        }
    blocks[f"TTS - master curve (20.0 {BROKEN}C)"] = {
        "#": ["1", "2", "3"],
        "Angular frequency (rad/s)": ["1.0", "10.0", "100.0"],
        f"Temperature ({BROKEN}C)": ["20.0", "20.0", "20.0"],
        "Storage modulus (MPa)": ["1500", "1800", "2100"],
        "Loss modulus (MPa)": ["90", "120", "150"],
        f"Phase angle ({BROKEN})": ["3.4", "3.8", "4.1"],
    }
    return json.dumps(raw, ensure_ascii=False).encode("utf-8")


class Test지문:
    def test_옛_DMA_두_확장자에_맞고_TA_CSV_와_갈린다(
        self, definition: dict[str, Any]
    ) -> None:
        assert _matches(definition, MDSS)
        assert _matches(definition, MDFT)
        # 같은 장비 · 같은 열 이름이라도 서로의 파일을 가져가지 않는다.
        assert not _matches(TA_DMA850_DEFINITION, MDSS)
        assert not _matches(definition, TA_CSV)


class Test변형률_스윕:
    def test_곡선_시편_기록_조건이_제자리로_간다(self, definition: dict[str, Any]) -> None:
        parsed = profiles.apply(definition, MDSS.read_bytes())

        (curve,) = parsed.curves
        channels = {channel.key: channel for channel in curve.channels}
        assert "#" not in {channel.label for channel in curve.channels}  # 행 번호는 버린다
        # 이름에 적힌 단위로 SI 가 된다 — MPa 를 Pa 로 착각하면 10⁶ 배다.
        assert channels["storage_modulus"].si_unit == "Pa"
        assert channels["storage_modulus"].values[0] == pytest.approx(201242e6)
        assert channels["temperature"].values[0] == pytest.approx(298.15)
        assert channels["oscillation_strain"].values[0] == pytest.approx(9.99711e-6)
        assert parsed.warnings == ()

        assert parsed.metadata["specimen_thickness"] == "0.989"
        assert parsed.metadata["specimen_thickness_unit"] == "mm"
        assert parsed.record == {
            "operator": "홍길동",
            "instrument": "DMA850-00913",
            "tested_at": "2024-07-17",
        }
        assert parsed.conditions == {"preload": "0.1", "clamp": "3 Point Bending Clamp"}
        assert parsed.condition_units == {"preload": "N"}
        assert parsed.identity == {"specimen_seq_no": "1"}
        # `metadata` 를 안 적었으니 스윕 설정까지 전부 남는다.
        assert parsed.metadata["oscillation_frequency_hz"] == "1"


class Test깨진_도_기호:
    def test_깨진_온도_열도_온도_채널이_된다(self, definition: dict[str, Any]) -> None:
        """안 적으면 `temperature_c` 같은 이름 없는 열이 되고, 점탄성 계산은 온도가
        없다고 멈춘다 — 실파일 `.mdft` 다섯 개가 전부 이 이름이었다."""
        parsed = profiles.apply(definition, _broken_mdft())

        measured = [curve for curve in parsed.curves if curve.kind == "measured"]
        assert len(measured) == 2
        for curve in measured:
            temperature = {c.key: c for c in curve.channels}["temperature"]
            assert temperature.si_unit == "K"

        (master,) = [curve for curve in parsed.curves if curve.kind == "derived"]
        keys = {channel.key for channel in master.channels}
        assert {"temperature", "phase_angle", "storage_modulus"} <= keys

    def test_마스터커브_표_이름에서_기준_온도를_읽는다(
        self, definition: dict[str, Any]
    ) -> None:
        rule = definition["tables"]["master_curve"]
        kelvin, said = temperature_from(f"TTS - master curve (20.0 {BROKEN}C)", rule)
        assert kelvin == pytest.approx(293.15) and said == ""
        # 멀쩡한 표기도 그대로 읽는다.
        kelvin, said = temperature_from("TTS 30 - master curve (30.0 °C)", rule)
        assert kelvin == pytest.approx(303.15) and said == ""
        # 이동인자 표는 대상이 아니다 — 말없이 건너뛴다.
        assert temperature_from("TTS - shift factors", rule) == (None, "")
