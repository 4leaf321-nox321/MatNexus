"""처리 결과의 탄성계수가 **잰 값인가, 사람이 넣은 값인가** — 카드와 물성 지도의 한 판정.

인장의 탄성계수 단계(`tensile.elastic_modulus`)는 방법이 「직접 입력」(`manual`)이면 곡선을
재지 않고 받은 값을 그대로 낸다 — 재료에 적은 값(`@declared_youngs_modulus`)이거나 사람이 친
숫자다. 결과의 `youngs_modulus` 스칼라만 보아서는 셋이 안 갈린다. 저장한 그때의 단계
(`steps_snapshot`)를 본다 — 참조가 글자 그대로 남는 자리다.

**한 곳에서만 판정한다.** 2026-11-28 에 카드가 먼저 고쳐졌는데(CompCore 요청 C-000011) 판정이
카드 라우트 안에 있어, 물성 지도는 같은 결과의 E 를 계속 「시험」 으로 세웠다 — 셋 이상이면
실측 자리인 등급 1 로(2026-12-17). 값 검색도 같은 날 이 판정으로 옮겼다 — 「사내 실측만」 에
사람이 친 E 가 걸렸다.
"""

from __future__ import annotations

from typing import Any, Literal

from app.modules.processing.models import ProcessingResult

#: 처리 결과에서 탄성계수를 담는 스칼라 키.
SCALAR = "youngs_modulus"
#: 그 스칼라를 내는 단계. **그 단계의 방법이 「잰 값인가」 를 말한다.**
ELASTIC_MODULUS = "tensile.elastic_modulus"
#: 재료에 적은 탄성계수를 가리키는 참조(`curvedata.declared_scalars`).
DECLARED_MODULUS = "@declared_youngs_modulus"

Origin = Literal["measured", "declared", "manual"]


def of(result: ProcessingResult) -> Origin:
    """이 결과의 `youngs_modulus` 가 어디서 왔나 — `measured` · `declared` · `manual`."""
    return of_steps(result.steps_snapshot)


def of_steps(steps: list[dict[str, Any]] | None) -> Origin:
    """`of` 와 같은 판정을 **저장한 단계 목록**(`steps_snapshot`)으로 — 행만 읽는 질의용.

    `stages` 를 주지 않는다 — 거기 옵션은 참조가 숫자로 풀린 채라 재료에 적은 값인지 사람이
    친 숫자인지 안 갈린다. 탄성계수 단계가 없으면 잰 값으로 본다 — 다른 계산이 같은 키를 냈다.
    """
    for step in reversed(steps or []):
        if str(step.get("plugin")) != ELASTIC_MODULUS:
            continue
        options = step.get("options") or {}
        if options.get("method") != "manual":
            return "measured"
        given = str(options.get("manual_modulus") or "").strip()
        return "declared" if given == DECLARED_MODULUS else "manual"
    return "measured"
