"""오류 코드 하나는 **한 가지 뜻**이다 — `MNX-<MODULE>-<NNNN>` 은 사람이 로그 · 신고에서
검색하는 식별자다 (ADR 0001, `shared/errors.AppError`).

2026-11-28 전반 점검: 같은 코드가 HTTP 상태가 다른 오류에 함께 쓰인 것이 19개였다 —
`MNX-TESTS-0014` 가 「단위 차원 불일치(422)」 와 「원본 파일이 없습니다(404)」 를 함께
가리켰다. 그러면 신고의 코드 하나로 원인을 못 찾는다. 지금 프론트 · MCP 는 이 코드로 가르지
않아 화면이 깨지지는 않는다.

이미 있는 19개는 번호를 바꾸면 운영 로그 · 문서의 옛 코드와 어긋나므로 **목록으로 두고**, 새로
생기는 중복만 막는다. 목록의 코드를 정리했으면 여기서도 지운다(목록에 남은 코드가 더는 겹치지
않으면 시험이 알려 준다)."""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

#: 클래스 → 기본 상태. `AppError` 는 `status=` 를 안 주면 400 이다.
_STATUS = {"NotFound": 404, "Forbidden": 403, "Conflict": 409, "AppError": 400}

#: 2026-11-28 에 이미 상태가 갈려 쓰이던 코드 — 새로 늘지 않게만 본다.
KNOWN = frozenset(
    {
        "MNX-CARDBLOCK-0009",
        "MNX-CARDBLOCK-0010",
        "MNX-COMMISSIONS-0003",
        "MNX-FITTING-0009",
        "MNX-FITTING-0013",
        "MNX-FITTING-0017",
        "MNX-FITTING-0025",
        "MNX-FITTING-0026",
        "MNX-MATERIALS-0030",
        "MNX-MATERIALS-0032",
        "MNX-PROCESSING-0009",
        "MNX-TESTS-0014",
        "MNX-TESTS-0021",
        "MNX-TESTS-0023",
        "MNX-VISCOELASTIC-0007",
        "MNX-VOC-0010",
        "MNX-VOC-0011",
        "MNX-VOCABULARY-0010",
        "MNX-VOCABULARY-0011",
    }
)


def _statuses() -> dict[str, set[int]]:
    """코드 → 그 코드로 낸 HTTP 상태들(소스에서 `AppError` 계열 호출을 읽는다)."""
    found: dict[str, set[int]] = defaultdict(set)
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id not in _STATUS or not node.args:
                continue
            first = node.args[0]
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                continue
            if not first.value.startswith("MNX-"):
                continue
            status = _STATUS[node.func.id]
            for keyword in node.keywords:
                if (
                    keyword.arg == "status"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, int)
                ):
                    status = keyword.value.value
            found[first.value].add(status)
    return found


def test_오류_코드_하나는_상태_하나다() -> None:
    mixed = {code for code, statuses in _statuses().items() if len(statuses) > 1}
    new = sorted(mixed - KNOWN)
    assert not new, (
        f"같은 오류 코드가 HTTP 상태가 다른 오류에 함께 쓰였다 — 새 번호를 쓰세요: {new}"
    )
    settled = sorted(KNOWN - mixed)
    assert not settled, f"더는 겹치지 않는 코드 — KNOWN 에서 지우세요: {settled}"
