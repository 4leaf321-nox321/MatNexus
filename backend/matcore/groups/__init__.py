"""묶음 — **여러 시험을 묶어 하나를 만든다.**

## 왜 처리도 통계도 아닌가

    처리   시험 하나 안에서 끝난다        곡선 → 곡선·스칼라
    통계   값들을 평균 낸다               스칼라 n개 → 평균·표준편차
    묶음   여러 시험이 있어야 답이 나온다  곡선 n벌 → 곡선 하나 · 계수 한 벌

셋째가 실제로 있었는데 자리가 없었다. 점탄성이 **전용 표(`master_curves`)와 전용
라우트**로 그것을 따로 만들고 있었고, 다음 물성이 오면 또 만들어야 했다 —
피로 S-N 곡선(시편 수십 개를 지나는 회귀), 크리프(조건별 여러 시험)가 전부 같은
모양이다.

**평균이 아니라는 것이 요점이다.** 시편 다섯의 마스터커브를 평균 내는 것과
다섯을 겹쳐 하나로 만드는 것은 다른 계산이고, S-N 은 아예 평균이 뜻이 없다.

## 확장 창구는 넷 그대로다

새 등록 함수를 만들지 않았다. `registry.register(kind="grouping")` 이다 — 확장이
외울 것이 늘지 않는다(AGENTS).

## 계산은 DB 를 모른다

여기 오는 것은 **이미 읽힌 숫자**다. "어느 시험들이 한 묶음인가", "채택된 결과에서
무엇을 꺼내는가" 는 저장소 쪽(`app/`)이 정한다 — 통계가 이미 그렇게 갈려 있다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from matcore.registry import ParamSpec, Plugin, get, list_plugins


class GroupError(Exception):
    """묶을 수 없다. 메시지는 **사용자가 읽는다.**"""


@dataclass(frozen=True)
class Member:
    """묶이는 것 하나 — 대개 시편 하나의 채택된 결과.

    **이름을 함께 든다.** 경고에 「셋째 것이 온도가 다릅니다」 라고만 하면 어느
    시편인지 찾아야 한다.
    """

    label: str
    """사람이 읽는 이름(`SECC__01_MD_01`). 경고와 근거에 그대로 실린다."""

    columns: Mapping[str, np.ndarray] = field(default_factory=dict)
    """곡선. 열 이름은 그 물성이 정한다(`frequency_hz`·`storage_pa`…)."""

    values: Mapping[str, float] = field(default_factory=dict)
    """스칼라. 온도·기준온도처럼 묶는 데 필요한 조건이 여기 온다."""

    meta: Mapping[str, Any] = field(default_factory=dict)
    """이미 맞춰 둔 것(Prony 계수 등). 다시 맞추지 않고 고르기만 할 때 쓴다."""


@dataclass(frozen=True)
class GroupOutcome:
    """묶어서 나온 것.

    **처리 결과와 같은 모양이다** — 곡선 하나와 스칼라 한 벌. 그래야 카드·
    내보내기가 묶음인지 한 건인지 몰라도 된다.
    """

    values: dict[str, float] = field(default_factory=dict)
    columns: dict[str, np.ndarray] = field(default_factory=dict)

    detail: dict[str, Any] = field(default_factory=dict)
    """숫자로 안 담기는 것(Prony 항 목록 등). 그대로 저장된다."""

    warnings: list[str] = field(default_factory=list)
    """막지는 않지만 말해야 하는 것. **묶음에서 특히 많다** — 조건이 조금씩
    다른 것을 묶는 일이라, 무엇을 감수하고 묶었는지가 남아야 한다."""

    used: list[str] = field(default_factory=list)
    """실제로 쓴 구성원의 이름. **고른 것과 쓴 것이 다를 수 있다** — 조건이
    안 맞아 빠진 것이 있으면 사람이 그것을 알아야 한다."""


def groupings(
    applies_to: str | None = None, channels: Iterable[str] | None = None
) -> list[Plugin]:
    """등록된 묶음. 화면이 목록을 적어 두지 않게 한다.

    **키가 아니라 채널로도 잡는다** — 부서가 만든 DMA 종류는 키가 다른데 재는
    것은 같다(`registry.fits`).
    """
    return list_plugins(kind="grouping", applies_to=applies_to, channels=channels)


_NO = frozenset({"false", "0", "no", "off", "n", "아니오", "아니요"})
_YES = frozenset({"true", "1", "yes", "on", "y", "예"})


def typed_options(params: Sequence[ParamSpec], options: Mapping[str, Any]) -> dict[str, Any]:
    """**예/아니오 칸이 글자로 오면 뜻대로 읽는다**(2026-10-04).

    묶음 화면은 칸을 글자 입력으로 그려 `"false"` 를 그대로 보낸다. 그대로 넘기면
    `bool("false")` 가 참이라, 런아웃 빼기 · Hill48 끄기 같은 「끄는」 설정이 화면에서는
    한 번도 먹지 않았다. 못 읽는 글자는 추측하지 않고 막는다.
    """
    out = dict(options)
    for spec in params:
        raw = out.get(spec.name)
        if spec.type != "bool" or not isinstance(raw, str):
            continue
        word = raw.strip().lower()
        if word in _NO:
            out[spec.name] = False
        elif word in _YES:
            out[spec.name] = True
        else:
            raise GroupError(
                f"'{spec.label}' 는 예/아니오 칸입니다 — '{raw}' 를 읽을 수 없습니다"
                f"(true · false 로 적으세요)."
            )
    return out


#: 묶음의 기본 최소 구성원 수. 묶음이 `register(..., min_members=1)` 로 낮출 수 있다.
MIN_MEMBERS = 2


def min_members(plugin: Plugin) -> int:
    """이 묶음이 받는 최소 구성원 수 — 선언(`meta["min_members"]`)이 없으면 둘(2026-11-14,
    VOC 51).

    폼 압축 곡선은 시편 하나로도 카드가 된다(폼 블록 · 덱 머리말이 「시편 1개」 를 이미
    적는다). 전에는 둘 규칙이 모든 묶음 공통이라 폼 시험 하나뿐이면 카드로 갈 길이 없었다.
    """
    return max(1, int(plugin.meta.get("min_members", MIN_MEMBERS)))


def run_group(
    plugin_id: str, members: Sequence[Member], options: Mapping[str, Any] | None = None
) -> GroupOutcome:
    """묶음 하나를 돌린다.

    **기본은 둘 미만이면 막는다.** 하나를 「묶었다」 고 부르면 그 결과가 묶음인지 한
    건인지 나중에 구별할 수 없다 — 대표 하나를 고르는 것도 후보가 여럿일 때
    뜻이 있다. 하나로도 뜻이 있는 묶음은 선언으로 낮춘다(`min_members`).
    """
    try:
        plugin = get(plugin_id)
    except KeyError as exc:
        raise GroupError(f"등록되지 않은 계산입니다: {plugin_id}") from exc
    if plugin.kind != "grouping":
        raise GroupError(
            f"묶음 계산이 아닙니다: {plugin_id} 는 '{plugin.kind}' 입니다. "
            f"갈래를 안 보면 묶음 자리에 아무 계산이나 들어간다."
        )
    least = min_members(plugin)
    if len(members) < least:
        raise GroupError(
            f"묶으려면 {least}개 이상이 필요합니다(지금 {len(members)}개). "
            f"하나뿐이면 그 시험의 결과를 그대로 쓰세요."
        )
    # **모르는 옵션은 이름을 대고 막는다**(2026-11-15). 그대로 넘기면 계산 함수가 TypeError 를
    # 내 API 가 500 이었다 — MCP 가 먼저 막고 있었지만 화면 · API 는 그대로였다.
    known = {spec.name for spec in plugin.params}
    unknown = sorted(set(options or {}) - known)
    if unknown:
        raise GroupError(
            f"{plugin_id} 가 모르는 설정입니다: {', '.join(unknown)} — 받는 설정: "
            f"{', '.join(sorted(known)) or '없음'}"
        )
    try:
        outcome = plugin.fn(list(members), **typed_options(plugin.params, options or {}))
    except ArithmeticError as exc:
        # **수의 범위를 넘은 것도 「못 한다」 다**(2026-12-22, 기능 점검 F6). 크리프 식 ·
        # Cowper- Symonds · S-N 의 `math.exp` 넘침과 0 나누기가 OverflowError ·
        # ZeroDivisionError 로 나가 API 가 500 이었다 — 구성원의 값이나 설정이 그 식의 범위
        # 밖이라는 뜻이다.
        raise GroupError(
            f"{plugin_id} 계산이 수의 범위를 넘었습니다({type(exc).__name__}: {exc}). "
            f"구성원의 값 · 설정이 이 식이 다룰 수 있는 범위인지 보세요."
        ) from exc
    if not isinstance(outcome, GroupOutcome):
        raise GroupError(f"{plugin_id} 가 GroupOutcome 을 안 돌려줬습니다.")
    return outcome


__all__ = [
    "GroupError",
    "GroupOutcome",
    "Member",
    "groupings",
    "run_group",
]
