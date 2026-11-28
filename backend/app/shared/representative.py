"""대표값 선택 — **고르되, 진 후보를 숨기지 않는다.**

같은 재료·같은 물성에 값이 여럿일 때(42,209건 중 흔하다) 화면·내보내기가 쓸
하나를 고른다. MaterialTwin 의 `_rep_rank` 를 축약 이식한 것이다 — 순위 축을
늘리지 않는 것까지가 원본의 결론이었다(축을 넣어 보니 개선보다 개악이 많았고,
대신 **밀린 이유를 사람에게 보여 준다**).

순위(앞이 이긴다):

    ⓪ 원본에 있는 것    원본 스냅샷에서 빠진 값(`source_missing_at`)은 **대표가 못 된다** —
                       무리가 전부 빠진 값이면 그 물성의 대표가 없다(2026-10-04)
    ⓪′ 범위의 끝이 아닌 것  하한 · 상한 줄(`value_bounds`)은 범위 가운데 값 뒤로(2026-11-17).
                       그 줄만 있으면 하한 · 상한이 대표로 서되 `bound` 가 그렇다고 말한다 —
                       전에는 등급이 좋은 하한이 「typical」 을 이겼고, 표지도 없었다
    ① 고체상 먼저      용융·액체 상태 값은 뒤로 (solder 용융 물성이 대표가 되면 안 된다)
    ② 등급(tier) 낮은 것   실측 > 핸드북 > 2차 인용 > 추정
    ③ 수치 있는 것
    ④ 기준 온도 근접    23℃(296.15K) 에 가까운 것. 온도 미기재는 벌점 —
                       「25℃ 실측」 이 「온도 없는 시트값」 을 이긴다. 온도는
                       `standard_conditions.read_catalog` 로 읽는다
                       (°F 칸 · 「550 degC」 같은 글도)

**등급이 온도보다 앞이다**(의도, 2026-11-15 확인). 그래서 상온이 아닌 값이 대표가 될 수 있다 —
등급이 더 좋은 538 °C 값이 상온 값을 이긴다. 덱 · 카드는 그때 그 온도를 함께 적는다
(`off_room` → `shared/literature_material` 의 각주 · 근거).
    ⑤ 조건 적은 것      (관리 표지 제외) 조건이 적을수록 일반적인 값
    ⑥ 입력 순서        mt_id — 마지막 동률 깨기
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from sqlalchemy import or_

from app.shared import standard_conditions, value_bounds

#: 조건이 아니라 관리 기록인 키 — 순위·조건 수에 안 센다 (원본 `_NOT_A_CONDITION`).
_BOOKKEEPING_KEYS = frozenset(
    {
        "corrected_by",
        "correction_reason",
        "correction_evidence",
        "moved_from_material",
        "moved_from_source",
        "merge_verdict",
        "direction_verbatim",
    }
)

_NOT_SOLID = ("melt", "molten", "liquid", "용융", "액체")

#: 기준 온도 — 상온 23℃.
_REFERENCE_K = 296.15
#: 온도 미기재 벌점(K 환산 거리). 원본과 같은 5.0 — 이보다 가까운 실측만 이긴다.
_UNKNOWN_TEMPERATURE_PENALTY = 5.0
#: 「상온」 의 폭(±K) — 이 밖의 대표값은 덱 · 카드가 그 온도를 적는다(18 ~ 28 °C 가 상온).
ROOM_BAND_K = 5.0

#: 순위 자리 이름 — `separated_by` 가 이 말로 밀린 이유를 말한다.
_SLOTS = (
    "원본에서 빠짐",
    "산점의 점",
    "상태",
    "범위의 끝",
    "등급",
    "수치",
    "온도",
    "조건 수",
    "입력 순서",
)


@cache
def is_bookkeeping(key: str) -> bool:
    # 키 이름만 보는 판정이라 기억해 둔다 — 비교 한 번에 같은 키를 10만 번 물었다(2026-10-26).
    return (
        key in _BOOKKEEPING_KEYS
        or key.startswith("verdict_")
        or key.endswith("_before_correction")
    )


def semantic_conditions(conditions: dict[str, Any] | None) -> dict[str, Any]:
    """관리 표지를 뺀, 물리적 뜻이 있는 조건만."""
    if not isinstance(conditions, dict):
        return {}
    return {k: v for k, v in conditions.items() if not is_bookkeeping(k)}


def temperature_distance(conditions: dict[str, Any]) -> float:
    """상온(23 ℃)에서 얼마나 먼가(K). 온도가 안 적혔으면 벌점 — 대표값 고르기와 같은 잣대다."""
    return _temperature_distance(conditions)


def temperature_of(conditions: dict[str, Any] | None) -> float | None:
    """값의 측정 온도(K). 안 적혔으면 `None` — 순위와 각주가 **같은 읽기**를 쓴다.

    전에는 순위가 `temperature_k` · `temperature_c` 둘만 읽었다(2026-11-15). °F 칸
    (`temperature_f`)과 글로 적힌 온도(「550 degC」 135건)는 「미기재」 가 되어 벌점 5 K 만
    받았고, 그래서 550 °C 값이 상온 실측과 거의 같은 자리에 섰다. 이제 값 검색 · 반영과 같은
    표(`standard_conditions.UNIT_KEYS`)에 글 읽기를 더한 것으로 읽는다.
    """
    return standard_conditions.read_catalog(conditions, "temperature", text=True)


def off_room(conditions: dict[str, Any] | None) -> float | None:
    """상온(23 ± 5 °C)이 **아닌** 측정 온도(K). 상온이거나 안 적혔으면 `None`."""
    kelvin = temperature_of(conditions)
    if kelvin is None or abs(kelvin - _REFERENCE_K) <= ROOM_BAND_K:
        return None
    return kelvin


def _temperature_distance(conditions: dict[str, Any]) -> float:
    kelvin = temperature_of(conditions)
    if kelvin is None:
        return _UNKNOWN_TEMPERATURE_PENALTY
    return abs(kelvin - _REFERENCE_K)


@dataclass(frozen=True)
class Annotation:
    representative: bool
    n_candidates: int
    separated_by: str | None
    """대표에게 **어느 자리에서** 밀렸는가. 대표 자신은 None."""

    summary: dict[str, Any] | None = None
    """**조건이 완전히 같은 중복**일 때의 종합 — `{n, median, min, max}`. 아니면 None.

    실측(2026-09-09): 값이 둘 이상인 조합 6,136개 중 조건까지 같은 것은 **58개(1%)**
    뿐이다. 나머지 98%는 조건이 서로 달라 **평균하면 안 된다** — 하한과 상한을,
    Tg 위와 아래를 섞으면 아무것도 아닌 수가 된다.

    그 1%에서는 흩어짐이 실제로 작았다(비열 1.36배 · 영률 1.05배 · CTE 2.12배 —
    문헌값 편차 수준). 거기서는 하나를 고르는 것보다 중앙값이 나을 수 있어, **고를
    수 있게만** 해 둔다. 기본은 여전히 대표값 하나다.

    **평균이 아니라 중앙값이다.** 값이 서넛뿐이라 한쪽으로 튄 값 하나가 평균을
    끌고 간다."""

    bound: str | None = None
    """이 값이 문헌 범위의 **하한(`lower`) · 상한(`upper`)** 이면 그 끝(`value_bounds`). 대표가
    하한이면 「대표값이 하한이다」 — 그 물성에 범위 가운데 값이 없다는 뜻이다."""

    distinguishing: dict[str, Any] = field(default_factory=dict)
    """**후보들 사이에서 실제로 값이 갈리는 조건**만. 이 값의 것을 담는다.

    조건은 대개 길다 — `regime`·`below_Tg`·`specimen`·`method` 가 한 줄에 늘어서고,
    후보가 넷이면 사람이 그 넷을 눈으로 대조해서 「무엇이 다른가」 를 찾아야 한다.
    실측(2026-09-09): 값이 둘 이상인 조합 6,136개 중 **98%가 조건이 서로 다르다** —
    같은 것을 여러 번 잰 것이 아니라 **다른 조건의 값**이라는 뜻이다.

    그래서 겹치는 조건은 빼고 **갈리는 것만** 준다. 화면이 대조를 대신한다.
    """


#: 값의 정체를 이루는 키 — 조건이 아니라 「무엇인가」 다(ADR 0029). 갈림 표시에서 뺀다.
_IDENTITY_KEYS = frozenset({"term", "unit_of_term", "model", "set_id"})


def _distinguishing(members: list[Any]) -> dict[Any, dict[str, Any]]:
    """무리 안에서 **값이 갈리는 조건 키**만 뽑는다 → `{값 id: {키: 그 값의 조건}}`.

    모두가 같은 값을 가진 키는 뺀다 — 그것은 이 무리를 가르지 않으므로, 보여 줘도
    사람이 지워 가며 읽어야 할 글자만 는다.
    """
    if len(members) < 2:
        return {one.id: {} for one in members}

    seen: dict[str, set[str]] = {}
    for one in members:
        conditions = semantic_conditions(one.conditions)
        for key, value in conditions.items():
            if key in _IDENTITY_KEYS:
                continue
            seen.setdefault(key, set()).add(repr(value))
    # 값이 하나뿐인 키 = 모두 같다. 없는 값도 「없음」 이라는 값이므로, 일부에만
    # 있는 키는 갈림으로 친다.
    varying = {
        key
        for key, values in seen.items()
        if len(values) > 1
        or any(key not in semantic_conditions(one.conditions) for one in members)
    }
    return {
        one.id: {
            key: value
            for key, value in semantic_conditions(one.conditions).items()
            if key in varying
        }
        for one in members
    }


def is_missing(value: Any) -> bool:
    """원본 스냅샷에서 빠진 값인가 — 이관은 지우지 않고 표시한다(`mt_import.mark_missing`)."""
    return getattr(value, "source_missing_at", None) is not None


def is_scatter(value: Any) -> bool:
    """산점 벌(S-N 처럼 함수가 아닌 점들)의 점인가 — 대표값 후보가 아니다(ADR 0068).

    S-N 점 하나가 「피로한도」 · 「피로강도」 의 대표로 서면, 그 재료의 피로 물성이 시편 하나의
    값이 된다. 값 검색 · 물성 지도에는 남긴다 — 거기서는 점 하나하나가 정보다.
    """
    return bool(getattr(value, "scatter_point", False))


def _rank(value: Any) -> tuple[float, ...]:
    conditions = semantic_conditions(value.conditions)
    state = str(conditions.get("state", "")).lower()
    return (
        1.0 if is_missing(value) else 0.0,
        1.0 if is_scatter(value) else 0.0,
        # **고체가 범위의 끝보다 앞선다**(2026-11-28 전반 점검). 범위의 끝을 뒤로 보내는 칸(ADR
        # 0094)을 상태 칸 앞에 두어, 용융 typical 값과 고체 「7.3 to 7.4」 가 있으면 용융 값이
        # 대표가 됐다 — 순위 ① 의 「solder 용융 물성이 대표가 되면 안 된다」 를 깼다.
        1.0 if any(word in state for word in _NOT_SOLID) else 0.0,
        1.0 if value_bounds.side(value.conditions) else 0.0,
        float(value.quality_tier),
        0.0 if value.value_num is not None else 1.0,
        _temperature_distance(conditions),
        float(len(conditions)),
        # 직접 넣은 값(mt_id 없음)은 동률이면 이관해 온 값 뒤에 선다.
        float(value.mt_id) if value.mt_id is not None else float("inf"),
    )


def rank(value: Any) -> tuple[float, ...]:
    """대표값 순위 — 작을수록 앞선다. 무리를 따로 짓는 곳(허용치 조회)이 같은 잣대로 고르게."""
    return _rank(value)


def _summary(members: list[Any], varying: dict[Any, dict[str, Any]]) -> dict[str, Any] | None:
    """**조건이 완전히 같은 중복**이면 종합값을 낸다. 아니면 None.

    가르는 조건이 하나라도 있으면 안 낸다 — 그때 종합하는 것은 서로 다른 것을
    섞는 일이다.
    """
    if len(members) < 2:
        return None
    if any(varying.get(one.id) for one in members):
        return None
    numbers = sorted(float(one.value_num) for one in members if one.value_num is not None)
    if len(numbers) < 2:
        return None
    middle = len(numbers) // 2
    median = (
        numbers[middle] if len(numbers) % 2 else (numbers[middle - 1] + numbers[middle]) / 2.0
    )
    return {
        "n": len(numbers),
        "median": median,
        "min": numbers[0],
        "max": numbers[-1],
    }


#: 식의 한 벌을 가리키는 표지 — 이 중 하나가 `term` 과 함께 있어야 식의 변수다.
FORMULA_MARKS = ("model", "set_id", "unit_of_term")


def is_term(value: Any) -> bool:
    """식의 **변수** 값인가 — Prony 의 E0, Anand 의 A ….

    그 값은 그 물성의 스칼라가 아니라 「그 식의 그 항」 이고, 항의 단위(`unit_of_term`)가
    따로 있으면 `value_num` 도 SI 가 아니다(`catalog.parameters`).

    **`term` 만으로 가르지 않는다**(2026-10-04 실측). `term` 이 식의 항이 아니라 **구분**으로
    쓰인 값이 있다 — 최고 사용온도의 `short` · `long`(48건), 여기 상태 수명의 `prompt` ·
    `delayed`(57건). 그것은 그 물성의 값이다. `term` 만으로 가르면 그런 재료 43곳이 비교 ·
    덱 · 받아 오기에서 빠졌다. 식의 변수는 한 벌의 표지(`model` · `set_id` ·
    `unit_of_term`)를 함께 단다 — 개발 DB 의 변수 값은 모두 그랬다.
    """
    conditions = value.conditions
    return (
        isinstance(conditions, dict)
        and "term" in conditions
        and any(mark in conditions for mark in FORMULA_MARKS)
    )


def term_clause(conditions: Any) -> Any:
    """`is_term` 의 SQL — **같은 규칙을 DB 에서 건다**(값 검색 · 값 범위 · 변수 목록 · 비교).

    둘이 갈라지면 대표값에는 서는 값이 검색에서는 안 보인다. 2026-10-04 에 대표값만
    고쳐서, 최고 사용온도의 short · long 48건과 여기 상태 수명의 prompt · delayed 57건이
    값 검색에서 계속 빠졌다(검색은 `term` 만 보고 뺐다). `conditions` 는 JSONB 칸이다.
    """
    return conditions.has_key("term") & or_(
        *(conditions.has_key(mark) for mark in FORMULA_MARKS)
    )


def group(value: Any) -> tuple[str, str | None, str | None]:
    """겨루는 무리 — 스칼라는 물성 하나로, 변수 값은 (물성, 항, 항의 단위) 로."""
    if not is_term(value):
        return (value.property_key, None, None)
    conditions = value.conditions
    return (
        value.property_key,
        str(conditions.get("term")),
        str(conditions.get("unit_of_term") or ""),
    )


def leaders(values: Iterable[Any], within: Callable[[Any], Any]) -> list[Any]:
    """`within` 이 같은 값끼리 무리(`group`)마다 **순위가 가장 앞선 하나**만 — 후보를 줄인다.

    한 벌(곡선)의 점처럼 출처 · 등급 · 방법이 같은 값은, 그 안에서 앞서지 못한 점이 무리
    전체에서 이길 수 없다(순위는 차례 비교라 옮아간다). 앞선 점만 `annotate` 에 넣어도 대표가
    같다 — 점 5,051개를 다 넣던 상세가 그 계산에 시간의 절반을 썼다(ADR 0072).
    """
    best: dict[Any, tuple[tuple[float, ...], Any]] = {}
    for one in values:
        slot = (within(one), group(one))
        ranked = _rank(one)
        # 동률이면 먼저 온 것 — `annotate` 의 안정 정렬과 같다.
        if slot not in best or ranked < best[slot][0]:
            best[slot] = (ranked, one)
    return [one for _, one in best.values()]


def annotate(values: list[Any]) -> dict[Any, Annotation]:
    """(같은 재료의) 값 목록 → id 별 대표/대안 주석.

    property_key 로 무리 짓고, 무리마다 순위 최상을 대표로 삼는다.

    **변수 값은 항마다 따로 무리 짓는다**(2026-10-04). 전에는 property_key 하나로 묶어
    영률의 스칼라 값과 Prony 의 E0(유리 상태, 항의 원래 단위)가 겨뤘고, E0 가 등급에서
    이기면 덱 · 비교 · Ashby 의 탄성계수로 섰다(개발 DB 14곳). Anand 9항처럼 다른 조건이
    같은 벌은 `_summary` 가 a · A · h0 의 중앙값을 냈다. 같은 항 · 같은 단위끼리만 겨룬다.
    """
    groups: dict[tuple[str, str | None, str | None], list[Any]] = {}
    for one in values:
        groups.setdefault(group(one), []).append(one)

    out: dict[Any, Annotation] = {}
    for members in groups.values():
        ranked = sorted(members, key=_rank)
        winner = ranked[0]
        winner_rank = _rank(winner)
        varying = _distinguishing(members)
        if is_missing(winner) or is_scatter(winner):
            # **무리가 전부 원본에서 빠졌거나 산점의 점이다** — 대표를 세우지 않는다. 남겨
            # 둔 것은 근거를 쥔 자리를 위해서지, 덱 · 비교 · Ashby 에 그 값을 계속 내려고가
            # 아니다.
            # 산점만 있는 물성(S-N 점만 있는 피로강도)도 점 하나를 대표로 세우지 않는다.
            for one in ranked:
                out[one.id] = Annotation(
                    representative=False,
                    n_candidates=len(members),
                    separated_by=_SLOTS[0] if is_missing(one) else _SLOTS[1],
                    bound=value_bounds.side(one.conditions),
                    distinguishing=varying.get(one.id, {}),
                )
            continue
        # **대표 줄에만 싣는다.** 줄마다 같은 종합을 되풀이하면 「값이 여럿이다」 가
        # 아니라 「종합이 여럿이다」 로 읽힌다.
        # 종합도 원본에 있는 값끼리만 — 빠진 값이 중앙값을 끌면 안 된다.
        summary = _summary(
            [one for one in members if not is_missing(one) and not is_scatter(one)], varying
        )
        out[winner.id] = Annotation(
            representative=True,
            n_candidates=len(members),
            separated_by=None,
            bound=value_bounds.side(winner.conditions),
            distinguishing=varying.get(winner.id, {}),
            summary=summary,
        )
        for loser in ranked[1:]:
            loser_rank = _rank(loser)
            slot = next(
                (_SLOTS[i] for i in range(len(_SLOTS)) if winner_rank[i] != loser_rank[i]),
                _SLOTS[-1],
            )
            out[loser.id] = Annotation(
                representative=False,
                n_candidates=len(members),
                separated_by=slot,
                bound=value_bounds.side(loser.conditions),
                distinguishing=varying.get(loser.id, {}),
            )
    return out
