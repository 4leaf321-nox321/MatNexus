"""옛 앱(`MaterialAppVer2`) 파일을 읽는 기본 프로파일.

**코드가 아니라 데이터의 초기값이다** — `definitions.py` 의 시험 종류와 같은
자리에 있다. 관리 화면에서 고칠 수 있고, 고친 것을 시드가 되돌리지 않는다.

## 왜 기본으로 넣나

이 회사가 MatNexus 를 쓰기 시작한다는 것은 **옛 앱에 쌓인 것을 옮긴다는 뜻**이다.
그 파일은 한 종류(`.mtet`·`.mdss`·`.mdft`)이고 모양이 정해져 있다. 설치할 때마다
사람이 40줄짜리 정의를 손으로 다시 적게 두면, 그 손이 틀리는 날이 온다.

DMA 쪽(`.mdss`·`.mdft`)은 처음에 **안 넣었다** — 담을 시험 종류가 없었다(정의만 있고
못 쓰는 것이 목록에 보이면 사용자가 올렸다가 실패한다). `dma_sweep` 이 들어온 뒤에도
이 문장이 남아 있었고, 옛 DMA 파일은 사람이 정의를 손으로 적어야 읽혔다. 2026-12-18 에
넣었다(`legacy_dma`).

## 단위를 프로파일이 선언한다

`.tra` 는 단위를 별도 줄로 주지만 이 파일은 **열 이름 안에** 갖고 있다
(`Standard extensometer (mm)`). 그걸 리더가 떼지 않는 이유는
`readers/json_tables.py` 에 적었다 — `Tan(delta)` 가 596번 나온다.

같은 열이 파일에 따라 단위를 달고도(55회) 안 달고도(33회) 온다. **둘 다 적는다.**
하나만 적으면 나머지 33개가 "단위를 알 수 없는 열" 로 등록을 거부당한다.

## 고친 것 — 시편 치수가 안 채워졌다 (2026-08-26)

처음에는 `"Specimen thickness a0 (mm)": "specimen_thickness"` 로 **키만** 적었다.
그러면 메타에 `specimen_thickness = "0.986"` 이 들어가는데, 읽는 쪽은 숫자만
있고 단위를 모르면 포기한다(`app/shared/curvedata.py` 의 `_as_metres` — mm 라고
가정하면 m 로 적은 파일에서 1000배 틀린 시편이 만들어진다). 그래서 **치수가
하나도 안 채워졌고 오류도 안 났다.** 처리 1단계의 `@specimen_area` 가 그제서야
"그 값이 없습니다" 로 멈춘다 — 원인에서 세 단계 떨어진 자리다.

`.tra` 는 단위를 별도 칸으로 주고 DMA CSV 는 값에 붙여 주므로(`50.0 mm`) 둘 다
멀쩡했다. **이 파일만 단위가 이름에 있었다.**

## 검증

실파일 107개에 돌렸다 — 데이터가 든 88개 전부 경고 없이 채널 3개로 읽혔고,
나머지 19개는 Raw Data 가 없는 껍데기라 옳게 거절됐다.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.tests.models import FormatProfile, TestType

log = logging.getLogger(__name__)

#: 옛 앱의 인장 결과 파일. 시험 종류는 `tensile`.
LEGACY_TENSILE_KEY = "legacy_mtet"

LEGACY_TENSILE_DEFINITION: dict[str, Any] = {
    "match": {
        # 확장자만으로는 못 가르지만(`.csv` 는 어느 장비나 쓴다) 이건 전용
        # 확장자라 확실하다. 그래도 열 이름을 함께 본다 — 확장자만 같고 속이
        # 다른 파일이 오는 날이 있다.
        "extensions": [".mtet"],
        "header_any": ["Standard extensometer (mm)", "Standard extensometer"],
    },
    # 이 파일에는 표가 하나다(`Tensile Test Raw Data`).
    "tables": {"mode": "first"},
    "columns": {
        # 행 번호. 안 버리면 단위 모르는 채널로 저장되어 곡선 고르는 자리에
        # 뜻 없는 계열이 하나 낀다. 실측 파일 전부에 이 열이 있다.
        "#": {"skip": True},
        "Standard extensometer (mm)": {"channel": "displacement", "unit": "mm"},
        "Standard extensometer": {"channel": "displacement", "unit": "mm"},
        "Standard load cell (N)": {"channel": "force", "unit": "N"},
        "Standard load cell": {"channel": "force", "unit": "N"},
        "Specimen width (mm)": {"channel": "specimen_width", "unit": "mm"},
        "Specimen width": {"channel": "specimen_width", "unit": "mm"},
    },
    # **옛 앱이 계산한 답을 버리지 않는다.** 같은 곡선을 MatNexus 가 처리한
    # 결과와 나란히 놓고 볼 수 있다 — 합성 데이터로는 못 사는 확신이다.
    # `legacy_` 를 붙여 우리가 계산한 값과 섞이지 않게 한다.
    "summary": {
        "Force at proof stress 0.2% (MPa)": {"key": "legacy_proof_stress", "unit": "MPa"},
        "Force maximum (MPa)": {"key": "legacy_tensile_strength", "unit": "MPa"},
        "Strain (plastic) at Fmax (%)": {"key": "legacy_strain_at_fmax", "unit": "%"},
        "Strain (plastic) at break (%)": {"key": "legacy_strain_at_break", "unit": "%"},
        "Work hardening coefficient k{lo  10 - 15} (MPa)": {
            "key": "legacy_hardening_k",
            "unit": "MPa",
        },
        "Work hardening exponent n{lo  10 - 15}": {"key": "legacy_hardening_n", "unit": "1"},
        "Vertical anisotropy r{lo  10 - 15}": {"key": "legacy_r_value", "unit": "1"},
        # 옛 앱은 못 구한 값을 `Unknown` 으로 적는다. 숫자가 아니면 글자 그대로
        # 남는다 — 0 으로 만들지 않는다.
        "Yield strain": {"key": "legacy_yield_strain"},
        "Upper yield point": {"key": "legacy_upper_yield"},
        "Lower yield point": {"key": "legacy_lower_yield"},
    },
    # 시편 치수는 **시험이 아니라 시편의 것**이다(ADR 0004). `a0`·`b0` 를 쓴다 —
    # 시험 조건에 적힌 값이 아니라 그 시험이 실제로 쓴 값이다.
    # **단위를 프로파일이 적는다.** 이 파일은 단위를 열 이름 안에만 갖고 있고
    # (`(mm)`), 값 옆에는 `0.986` 뿐이다. 안 적으면 시편 치수가 조용히 안
    # 채워진다 — 실측으로 그랬다(아래 "고친 것" 참고).
    "specimen": {
        "Specimen thickness a0 (mm)": {"key": "specimen_thickness", "unit": "mm"},
        "Specimen width b0 (mm)": {"key": "specimen_width", "unit": "mm"},
    },
    # **시험이 낸 결과가 아닌 것은 결과 자리에 두지 않는다.**
    #
    # 처음에는 아래 다섯이 전부 `metadata`(원문 보관)에 있었다. 보관은 글자로만
    # 남아서 **비교도 통계도 안 되고**, 무엇보다 그 값들이 갈 **제자리가 이미
    # 있었다** — 시험 종류가 `sensor_type`·`testing_group` 을 조건으로 선언하고
    # 있고, 시험 기록에는 시험일·시험자·장비 칸이 있다.
    #
    # 자리가 맞으면 따라오는 것들: 조건은 정의가 검증하고(모르는 값은 거절),
    # 장비는 기준정보로 묶이며(`Zwick Z100` 과 `zwick z100` 이 안 갈린다),
    # 시험일로 거를 수 있다.
    "record": {
        "Operator": {"field": "operator"},
        "Instrument name": {"field": "instrument"},
        # 옛 앱은 `2024-03-11 09:20:00` 으로 적는다. **형식을 선언한다** —
        # 안 적으면 ISO 만 읽고 나머지는 비워 둔다(짐작하지 않는다).
        "rundate": {"field": "tested_at", "format": "%Y-%m-%d %H:%M:%S"},
    },
    "conditions": {
        # 둘 다 글자 조건이라 단위가 없다.
        "Sensor Type": {"field": "sensor_type"},
        "Testing Group": {"field": "testing_group"},
    },
    # **짚어만 둔다.** 시험은 만들 때 시편에 매달리므로 자동으로 안 붙인다.
    "identity": {"Specimen Number": {"field": "specimen_seq_no"}},
    # 남는 것은 **정말 기록일 뿐인 것들**이다. 시편 규격은 시편의 것이지만
    # 프로파일에 그 자리가 없어서(치수가 아니다) 보관으로 둔다.
    "metadata": [
        "Specimen Standard",
        "Technical Data Record Name",
        "Tensile Data ID",
    ],
}

#: 옛 앱의 DMA 결과 파일 — 변형률 스윕(`.mdss`) · 주파수-온도 스윕(`.mdft`). 시험 종류는
#: `dma_sweep`. 장비는 같은 TA DMA850 이고 표 이름 · 열 이름도 TRIOS 것을 그대로 옮겼다 —
#: 다른 점은 단위가 **열 이름 안에** 있다는 것뿐이다(`.mtet` 과 같다).
LEGACY_DMA_KEY = "legacy_dma"

#: **옛 앱이 깨뜨린 도(°) 기호.** `.mdft` 의 표 안 열 이름에 U+FFFD 두 글자로 박혀 있다
#: (`Temperature (��C)` · `Phase angle (��)` · `TTS - master curve (20.0 ��C)`). 메타
#: 라벨(`Conditioning Temperature (°C)`)과 `.mdss` 의 열은 멀쩡하다 — 옛 앱의 예제 7개를
#: 바이트로 열어 확인했다(2026-12-18). 읽는 쪽에서 되살리지 않는다 — 깨진 이름을 그대로
#: 받아 적는 것이 짐작이 없다.
_BROKEN_DEGREE = "��"

LEGACY_DMA_DEFINITION: dict[str, Any] = {
    "match": {
        # 전용 확장자라 확실하지만, 인장과 같이 열 이름을 함께 본다.
        "extensions": [".mdss", ".mdft"],
        "header_any": ["Storage modulus (MPa)", "Loss modulus (MPa)"],
    },
    # TA DMA850 CSV 와 같은 규칙이다 — 측정 스윕과 장비가 계산한 TTS 를 버리지도 섞지도
    # 않는다. 기준 온도는 깨진 도 기호도 받는다(`(20.0 ��C)`).
    "tables": {
        "mode": "all",
        "include": "^Temperature Sweep|^Strain Sweep|^Frequency Sweep",
        "derived": "^TTS",
        "master_curve": {"pattern": r"\(([\d.]+)\s*(?:°|�+)?\s*C\)", "unit": "degC"},
    },
    # **단위가 이름에 있는 열만 적는다.** 단위 없이 오는 이름(`Storage modulus`)을 MPa 로
    # 짐작해 적으면, Pa 로 적은 파일에서 10⁶ 배 틀린 곡선이 조용히 만들어진다. 안 적으면
    # 단위를 모르는 열로 남아 등록이 「단위가 정의와 맞지 않습니다」 로 멈춘다 — 그쪽이
    # 고칠 수 있는 실패다.
    "columns": {
        "#": {"skip": True},
        "Angular frequency (rad/s)": {"channel": "angular_frequency", "unit": "rad/s"},
        "Frequency (Hz)": {"channel": "frequency", "unit": "Hz"},
        "Temperature (°C)": {"channel": "temperature", "unit": "°C"},
        f"Temperature ({_BROKEN_DEGREE}C)": {"channel": "temperature", "unit": "°C"},
        "Storage modulus (MPa)": {"channel": "storage_modulus", "unit": "MPa"},
        "Loss modulus (MPa)": {"channel": "loss_modulus", "unit": "MPa"},
        "Tan(delta)": {"channel": "tan_delta", "unit": "1"},
        "Oscillation strain (%)": {"channel": "oscillation_strain", "unit": "%"},
        "Oscillation stress (MPa)": {"channel": "oscillation_stress", "unit": "MPa"},
        "Step time (s)": {"channel": "step_time", "unit": "s"},
        "Phase angle (°)": {"channel": "phase_angle", "unit": "°"},
        f"Phase angle ({_BROKEN_DEGREE})": {"channel": "phase_angle", "unit": "°"},
        "Complex modulus (MPa)": {"channel": "complex_modulus", "unit": "MPa"},
    },
    # 시편 치수 — `.mtet` 처럼 단위가 이름에만 있다(`Length (mm)` 옆의 값은 `50.0`).
    "specimen": {
        "Length (mm)": {"key": "specimen_length", "unit": "mm"},
        "Width (mm)": {"key": "specimen_width", "unit": "mm"},
        "Thickness (mm)": {"key": "specimen_thickness", "unit": "mm"},
    },
    # 옛 앱은 시험일을 ISO 날짜(`2024-07-17`)로 적는다 — 형식 선언이 필요 없다.
    "record": {
        "Operator": {"field": "operator"},
        "Instrument name": {"field": "instrument"},
        "rundate": {"field": "tested_at"},
    },
    # `dma_sweep` 이 선언한 조건 가운데 파일이 주는 둘. 변형 모드(E·G)는 지그 이름에서
    # 짐작하지 않는다 — 사람이 고른다.
    "conditions": {
        "Initial/preload force (N)": {"field": "preload", "unit": "N"},
        "Geometry name": {"field": "clamp"},
    },
    "identity": {"Specimen Number": {"field": "specimen_seq_no"}},
    # `metadata` 를 안 적는다 — **전부 보관한다.** 옛 앱에서 옮기는 것이라 스윕 설정
    # (`Oscillation Sweep …`)까지 버릴 까닭이 없다.
}

#: TA DMA850 이 TRIOS 로 내보낸 CSV. 시험 종류는 `dma_sweep`.
TA_DMA850_KEY = "ta_dma850"

TA_DMA850_DEFINITION: dict[str, Any] = {
    "match": {
        # `.csv` 는 어느 장비나 쓴다 — **열 이름이 지문이다.**
        "extensions": [".csv"],
        "header_any": ["Angular frequency", "Storage modulus"],
    },
    # **버리지도 섞지도 않는다.** 실파일에는 온도 스윕 6벌과 TTS 결과가 함께 온다.
    # TTS 는 장비가 계산한 것이므로 `derived` 로 적어 둔다 — 처리가 그것을 원본으로
    # 착각하면 마스터커브에 또 마스터커브를 씌운다.
    #
    # 실측: 기준 온도를 바꿔 두 벌(20 °C·30 °C)을 만든 파일이 있었다. 그래서
    # `^TTS` 로 넓게 잡는다 — `TTS 30 - master curve (30.0 °C)` 까지 걸려야 한다.
    "tables": {
        "mode": "all",
        "include": "^Temperature Sweep|^Strain Sweep|^Frequency Sweep",
        "derived": "^TTS",
        # **읽자마자 마스터커브로 등록한다**(ADR 0023 의 B). 이 장비는 기준 온도를
        # 표 이름에만 적는다 — 파일 머리에는 없다. 첫 괄호가 그 온도이고, 단위는
        # 여기서 정한다(이름에 `°C` 가 보인다고 단정하지 않는다).
        #
        # 규칙이 없으면 자동 등록을 안 한다. 그때는 점탄성 화면에서 손으로 가져온다.
        "master_curve": {"pattern": r"\(([\d.]+)\s*°?\s*C\)", "unit": "degC"},
    },
    "columns": {
        "Angular frequency": {"channel": "angular_frequency"},
        "Frequency": {"channel": "frequency"},
        "Temperature": {"channel": "temperature"},
        "Storage modulus": {"channel": "storage_modulus"},
        "Loss modulus": {"channel": "loss_modulus"},
        "Tan(delta)": {"channel": "tan_delta", "unit": "1"},
        "Oscillation strain": {"channel": "oscillation_strain"},
        "Oscillation stress": {"channel": "oscillation_stress"},
        "Step time": {"channel": "step_time"},
        "Phase angle": {"channel": "phase_angle"},
        "Complex modulus": {"channel": "complex_modulus"},
    },
    # 시편 치수는 시험이 아니라 시편의 것이다(ADR 0004). 값과 단위가 한 칸에
    # 붙어 온다(`50.0 mm`) — `_split_value_unit` 이 가른다.
    "specimen": {
        "Length": "specimen_length",
        "Width": "specimen_width",
        "Thickness": "specimen_thickness",
    },
    "metadata": [
        "rundate",
        "Instrument name",
        "Instrument location",
        "Operator",
        "Sample name",
        "Geometry name",
        "Procedure name",
        "proceduresegments",
    ],
}

TA_HR_FLOW_KEY = "ta_hr_flow"

TA_HR_FLOW_DEFINITION: dict[str, Any] = {
    "match": {
        # TRIOS 는 `.csv`(쉼표)와 `.txt`(탭) 둘 다 낸다 — 구분자는 읽는 쪽이 알아본다.
        # **열 이름이 지문이다.** DMA 파일에는 `Shear rate` 가 없고 인장에는
        # `Viscosity` 가 없다.
        "extensions": [".csv", ".txt"],
        "header_any": ["Shear rate", "Viscosity"],
    },
    # 한 파일에 Peak hold·Flow sweep·Amplitude sweep 이 같이 온다 — 유동 곡선은
    # `Flow sweep` 단만이다. Peak hold 는 한 전단율에서 시간을 보는 것이라 점도 곡선이
    # 아니고, Amplitude sweep 은 진동이라 축이 다르다.
    "tables": {"mode": "all", "include": "^Flow sweep"},
    "columns": {
        "Shear rate": {"channel": "shear_rate"},
        "Viscosity": {"channel": "viscosity"},
        "Stress": {"channel": "shear_stress"},
        "Temperature": {"channel": "temperature"},
        "Step time": {"channel": "step_time"},
        "Normal stress": {"channel": "normal_stress"},
    },
    "metadata": [
        "rundate",
        "Instrument name",
        "Operator",
        "Sample name",
        "Geometry name",
        "Procedure name",
        "proceduresegments",
    ],
}

#: **MatNexus 표준 CSV — 크리프 · 응력완화**(2026-10-12). 두 시험 종류는 장비마다 파일이 달라
#: 받은 실파일이 아직 없다 — 그래도 목록에 서는 종류는 읽혀야 한다(정의만 있고 못 읽는 종류를
#: 보이면 사용자가 올렸다가 실패한다). 그래서 **우리가 정한 꼴**을 하나 읽는다: 첫 줄 열 이름,
#: 둘째 줄 단위(`s, 1, K` 처럼 — 단위 줄이 없으면 멈춘다). 지문은 다른 장비 파일에 안 나올
#: 이름(`Creep strain` · `Relaxation stress`)이다. 장비 파일은 형식 정의에서 열을 이어 준다.
MNX_CREEP_CSV_KEY = "mnx_creep_csv"
MNX_CREEP_CSV_DEFINITION: dict[str, Any] = {
    "match": {"extensions": [".csv", ".txt"], "header_any": ["Creep strain"]},
    "columns": {
        "Time": {"channel": "time"},
        "Creep strain": {"channel": "strain"},
        "Temperature": {"channel": "temperature"},
    },
}
MNX_RELAXATION_CSV_KEY = "mnx_relaxation_csv"
MNX_RELAXATION_CSV_DEFINITION: dict[str, Any] = {
    "match": {"extensions": [".csv", ".txt"], "header_any": ["Relaxation stress"]},
    "columns": {
        "Time": {"channel": "time"},
        "Relaxation stress": {"channel": "stress"},
        "Strain": {"channel": "strain"},
        "Temperature": {"channel": "temperature"},
    },
}

#: **Instron Bluehill 원시 데이터 CSV — 굽힘 · 압축**(2026-10-16). 받은 실파일이 아직 없어
#: Bluehill 이 쓰는 이름으로 적었다 — 첫 줄 열 이름, 둘째 줄 괄호 단위(`(mm)` · `(N)` · `(s)`),
#: 또는 이름 안의 단위(`Load (N)`). 굽힘 방법은 `Flexure …`, 압축 방법은 `Compressive …` 로
#: 이름을 바꿔 적는 것이 지문이다. `Time · Extension · Load` 뿐인 파일은 종류를 못 가르므로
#: 지문으로 잡지 않는다 — 시험 종류를 고르고 올리면 Zwick 파서가 같은 꼴로 읽는다.
#:
#: `Extension` 은 크로스헤드다. 신율계 · 압축계는 `Strain 1`, 처짐계는 `Deflection`.
_INSTRON_COMMON: dict[str, Any] = {
    "Time": {"channel": "time"},
    "Time (s)": {"channel": "time", "unit": "s"},
    "Extension": {"channel": "displacement"},
    "Extension (mm)": {"channel": "displacement", "unit": "mm"},
    "Load": {"channel": "force"},
    "Load (N)": {"channel": "force", "unit": "N"},
    "Load (kN)": {"channel": "force", "unit": "kN"},
}
INSTRON_FLEXURAL_KEY = "instron_bluehill_flexural"
INSTRON_FLEXURAL_DEFINITION: dict[str, Any] = {
    "match": {
        "extensions": [".csv", ".txt"],
        "header_any": [
            "Flexure extension",
            "Flexure load",
            "Flexure stress",
            "Flexure strain",
            "Flexure extension (mm)",
            "Flexure load (N)",
            # `Deflection` 하나로는 잡지 않는다 — DMA 3점 굽힘 CSV 에도 나올 수 있는 이름이다.
        ],
    },
    "columns": {
        **_INSTRON_COMMON,
        "Flexure extension": {"channel": "displacement"},
        "Flexure extension (mm)": {"channel": "displacement", "unit": "mm"},
        "Flexure load": {"channel": "force"},
        "Flexure load (N)": {"channel": "force", "unit": "N"},
        "Flexure load (kN)": {"channel": "force", "unit": "kN"},
        "Deflection": {"channel": "deflection"},
        "Deflection (mm)": {"channel": "deflection", "unit": "mm"},
    },
}
INSTRON_COMPRESSION_KEY = "instron_bluehill_compression"
INSTRON_COMPRESSION_DEFINITION: dict[str, Any] = {
    "match": {
        "extensions": [".csv", ".txt"],
        "header_any": [
            "Compressive extension",
            "Compressive load",
            "Compressive stress",
            "Compressive strain (Strain 1)",
            "Compressive extension (mm)",
            "Compressive load (N)",
            "Compressive load (kN)",
        ],
    },
    "columns": {
        **_INSTRON_COMMON,
        "Compressive extension": {"channel": "displacement"},
        "Compressive extension (mm)": {"channel": "displacement", "unit": "mm"},
        "Compressive load": {"channel": "force"},
        "Compressive load (N)": {"channel": "force", "unit": "N"},
        "Compressive load (kN)": {"channel": "force", "unit": "kN"},
        "Strain 1": {"channel": "strain"},
        "Strain 1 (%)": {"channel": "strain", "unit": "%"},
        "Compressive strain (Strain 1)": {"channel": "strain"},
    },
}

#: (key, label, 시험 종류 key, description, definition)
BUILTIN_FORMAT_PROFILES: list[tuple[str, str, str, str, dict[str, Any]]] = [
    (
        LEGACY_TENSILE_KEY,
        "옛 앱 인장 결과 (.mtet)",
        "tensile",
        "MaterialAppVer2 가 남긴 JSON. 곡선과 함께 그 앱이 계산한 값도 요약으로 들어온다.",
        LEGACY_TENSILE_DEFINITION,
    ),
    (
        LEGACY_DMA_KEY,
        "옛 앱 DMA 결과 (.mdss · .mdft)",
        "dma_sweep",
        "MaterialAppVer2 가 남긴 JSON. 변형률 스윕 · 주파수-온도 스윕과 장비가 계산한 TTS "
        "결과가 함께 들어온다.",
        LEGACY_DMA_DEFINITION,
    ),
    (
        TA_DMA850_KEY,
        "TA DMA850 (TRIOS CSV)",
        "dma_sweep",
        "온도·주파수 스윕과 장비가 계산한 TTS 결과가 함께 들어온다.",
        TA_DMA850_DEFINITION,
    ),
    (
        TA_HR_FLOW_KEY,
        "TA HR 레오미터 유동 스윕 (TRIOS)",
        "rheometer_flow",
        "Flow sweep 단의 전단율·점도·전단응력이 들어온다. "
        "Peak hold·Amplitude sweep 은 건너뛴다.",
        TA_HR_FLOW_DEFINITION,
    ),
    (
        MNX_CREEP_CSV_KEY,
        "MatNexus 표준 CSV — 크리프",
        "creep",
        "첫 줄 열 이름 Time · Creep strain(· Temperature), 둘째 줄 단위(s · 1 · K 처럼). "
        "장비 파일은 이 꼴로 옮기거나 형식 정의에서 열을 이어 준다.",
        MNX_CREEP_CSV_DEFINITION,
    ),
    (
        MNX_RELAXATION_CSV_KEY,
        "MatNexus 표준 CSV — 응력완화",
        "stress_relaxation",
        "첫 줄 열 이름 Time · Relaxation stress(· Strain · Temperature), 둘째 줄 단위"
        "(s · MPa · 1 · K 처럼). 장비 파일은 이 꼴로 옮기거나 형식 정의에서 열을 이어 준다.",
        MNX_RELAXATION_CSV_DEFINITION,
    ),
    (
        INSTRON_FLEXURAL_KEY,
        "Instron Bluehill 굽힘 (원시 데이터 CSV)",
        "flexural",
        "Flexure extension · Flexure load(· Deflection) 와 괄호 단위 줄. 실파일로 확인 전이라 "
        "열 이름이 다르면 형식 정의에서 이어 준다.",
        INSTRON_FLEXURAL_DEFINITION,
    ),
    (
        INSTRON_COMPRESSION_KEY,
        "Instron Bluehill 압축 (원시 데이터 CSV)",
        "compression",
        "Compressive extension · Compressive load(· Strain 1) 와 괄호 단위 줄. 실파일로 확인 "
        "전이라 열 이름이 다르면 형식 정의에서 이어 준다.",
        INSTRON_COMPRESSION_DEFINITION,
    ),
]


def _fill_missing(target: dict[str, Any], source: dict[str, Any]) -> bool:
    """`source` 에 있고 `target` 에 없는 키를 채운다. **있는 값은 절대 안 바꾼다.**

    관리자가 고친 열 이름은 그대로고, 코드가 뒤에 더한 규칙만 들어온다."""
    changed = False
    for key, value in source.items():
        if key not in target:
            target[key] = value
            changed = True
        elif isinstance(value, dict) and isinstance(target[key], dict):
            changed = _fill_missing(target[key], value) or changed
    return changed


def refresh_builtin_format_profiles(db: Session) -> list[str]:
    """이미 있는 기본 프로파일에 **코드가 뒤에 더한 규칙**을 채운다.

    실측(2026-09-12): `ta_dma850` 에 `tables.master_curve` 규칙이 08-31 에 들어갔는데
    (ADR 0023 B — 겹친 표를 읽자마자 마스터커브로 등록), 그 전에 설치된 DB 의
    프로파일은 08-21 씨앗 그대로였다. 규칙이 없으면 자동 등록은 「아무것도 안 한다」
    — 오류도 없이 기능이 없는 것처럼 보인다. `ensure` 는 있으면 건너뛰므로 누군가
    마이그레이션을 써야만 했고, 한 번 잊었다.

    **있는 값은 안 바꾼다.** 관리자가 고친 열 이름(같은 장비라도 부서마다 소프트웨어
    설정이 다르다)은 그대로다. 없는 키만 채운다. 바뀐 프로파일의 key 를 돌려준다.
    """
    db.flush()
    changed: list[str] = []
    for key, _label, _type_key, _description, definition in BUILTIN_FORMAT_PROFILES:
        existing = db.scalar(
            select(FormatProfile).where(
                FormatProfile.key == key, FormatProfile.owner_workspace_id.is_(None)
            )
        )
        if existing is None:
            continue
        merged = copy.deepcopy(existing.definition or {})
        if _fill_missing(merged, definition):
            existing.definition = merged
            changed.append(key)
    if changed:
        db.flush()
    return changed


def ensure_builtin_format_profiles(db: Session) -> list[str]:
    """기본 프로파일을 보장한다. 새로 만든 것의 key 를 돌려준다.

    **이미 있으면 손대지 않는다.** 운영 중에 관리자가 열 이름을 고쳤을 수 있고
    (같은 장비라도 부서마다 소프트웨어 설정이 다르다), 시드가 그것을 되돌리면
    안 된다 — 시험 종류와 같은 판단이다.

    담을 시험 종류가 없으면 **조용히 건너뛴다.** 그 종류를 여기서 만들지 않는
    이유는, 프로파일이 시험 종류를 만들기 시작하면 어느 쪽이 정본인지 갈리기
    때문이다. 시험 종류는 `definitions.py` 하나가 만든다.
    """
    created: list[str] = []

    for key, label, type_key, description, definition in BUILTIN_FORMAT_PROFILES:
        # **지운 것도 센다 — 일부러 그렇다.** 관리자가 기본 프로파일을 지웠는데
        # 다음 부팅에 조용히 되살아나면, 지운 사람은 그것을 못 지운다. 되살리려면
        # 휴지통에서 명시적으로 한다.
        existing = db.scalar(
            select(FormatProfile).where(
                FormatProfile.key == key, FormatProfile.owner_workspace_id.is_(None)
            )
        )
        if existing is not None:
            continue
        # **key 는 전사에서 하나다**(ADR 0035). 부서가 먼저 같은 key 로 만들어 뒀으면
        # 기본 것을 안 넣는다 — 넣으면 유니크 인덱스가 막아 설치 스크립트가 통째로
        # 멈춘다. 그 부서 것이 그 장비를 이미 읽고 있다는 뜻이기도 하다.
        held = db.scalar(select(FormatProfile).where(FormatProfile.key == key))
        if held is not None:
            log.warning(
                "기본 형식 프로파일 %s 를 건너뜁니다 — 부서 것이 같은 key 를 씁니다", key
            )
            continue

        test_type = db.scalar(
            select(TestType).where(TestType.key == type_key, TestType.deleted_at.is_(None))
        )
        if test_type is None:
            continue

        db.add(
            FormatProfile(
                key=key,
                label=label,
                description=description,
                test_type_id=test_type.id,
                definition=definition,
                # 전역이다. 옛 앱은 한 회사가 쓰던 것이라 부서를 안 가린다.
                owner_workspace_id=None,
            )
        )
        created.append(key)

    if created:
        db.flush()
    return created
