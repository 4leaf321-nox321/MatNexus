"""인증 의존성 — 모든 모듈이 쓰는 `current_user`.

여기가 `app/modules/auth` 가 아니라 `shared` 에 있는 이유: 모든 모듈이 현재
사용자를 필요로 하는데, 그때마다 auth 모듈을 직접 import 하면 모든 모듈이 auth
에 묶인다. 의존성은 횡단 관심사이므로 shared 가 맞다(RA·52도 `shared/auth.py`).
방향은 shared → auth 한 쪽이며 그 반대는 없다.

**두 가지 자격을 같은 지점에서 받는다** — 사람의 access JWT와 기계의 PAT.
Phase 6의 장비 파이프라인은 PAT로 같은 엔드포인트를 부른다. 권한 판정이 한
곳이어야 "사람은 되는데 파이프라인은 안 되는" 어긋남이 생기지 않는다.
"""

from __future__ import annotations

import logging

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.modules.accounts.models import User
from app.modules.auth import security, services
from app.shared.errors import AppError, Forbidden

logger = logging.getLogger(__name__)

_UNAUTHENTICATED = "로그인이 필요합니다."

#: 읽기 전용 토큰이 쓸 수 있는 메서드.
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: 읽기 전용 토큰이 **쓰기 메서드로도** 부를 수 있는 길 — 자료를 바꾸지 않는 것만.
#: MCP 서버는 도구가 끝날 때마다 그 사람 토큰으로 호출 수를 보탠다(사용 현황, ADR 0051).
#: HWAX 포털이 받아 가는 위임 토큰은 읽기 전용이라(ADR 0056), 여기 없으면 포털 경유 호출이
#: 사용 현황에서 조용히 빠진다.
_READ_ONLY_WRITES = frozenset({"/api/usage/mcp-calls"})

#: 읽기 전용 토큰이 **POST 로도** 부를 수 있는 라우트 — 쓰지 않는 점검 · 미리보기 ·
#: 계산(2026-11-28 전반 점검). HWAX 포털 게이트웨이(읽기 전용 위임 토큰)로 붙으면
#: `check_card_deck` · `card_lineage`(덱 글자) · `build_deck` 미리보기처럼 몸이 길어 POST 로
#: 가는 읽기가 전부 「읽기 전용 토큰입니다」 로 막혔고, 안내서는 「미리보기는 된다」 고 말했다.
#:
#: (모듈, 함수)로 적는다 — 경로는 바뀌어도 함수는 그대로다. 무엇을 넣어도 되는지는
#: `tests/architecture/test_edit_rule_routes.py` 의 「쓰지 않는다」 표가 정본이고, 시험이 이
#: 목록이 그 표 안에만 있는지 본다. **넣는 코드를 돌리고 되돌리는 미리보기**(문헌 값 · 벌 ·
#: 재료 넣기)는 넣지 않는다 — 쓰는 코드가 돈다.
READ_ONLY_POSTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("app.modules.catalog.routes", "deck_build"),
        ("app.modules.catalog.routes", "deck_match"),
        ("app.modules.fitting.routes", "build_bom_deck"),
        ("app.modules.fitting.routes", "check_card_deck"),
        ("app.modules.fitting.routes", "deck_lineage"),
        ("app.modules.fitting.routes", "derive_unit_system"),
        ("app.modules.fitting.routes", "export_bundle"),
        ("app.modules.fitting.routes", "preview"),
        ("app.modules.fitting.routes", "preview_deck"),
        ("app.modules.fitting.routes", "preview_dma_temperature_card"),
        ("app.modules.fitting.routes", "scan_deck"),
        ("app.modules.tests.formats", "check_profile"),
        ("app.modules.tests.formats", "preview"),
        ("app.modules.tests.formats", "try_profile"),
        ("app.modules.materials.routes", "merge_material_plan"),
        ("app.modules.materials.routes", "move_samples_plan"),
        ("app.modules.materials.routes", "preview_name"),
        ("app.modules.materials.routes", "relocate_plan"),
        ("app.modules.processing.routes", "overview"),
        ("app.modules.processing.routes", "preview"),
        ("app.modules.processing.routes", "result_curves"),
        ("app.modules.tests.routes", "detect_test_type"),
        ("app.modules.tests.routes", "preview_summary_import"),
        ("app.modules.workbench.routes", "bom_alias_lookup"),
    }
)


def _reads_only(request: Request) -> bool:
    """이 요청이 맞은 라우트가 **쓰지 않는 POST** 인가(`READ_ONLY_POSTS`)."""
    endpoint = request.scope.get("endpoint")
    name = (getattr(endpoint, "__module__", None), getattr(endpoint, "__name__", None))
    return request.method == "POST" and name in READ_ONLY_POSTS


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header or not header.lower().startswith("bearer "):
        return None
    return header[7:].strip() or None


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = _bearer(request)
    if token is None:
        raise AppError("MNX-AUTH-0100", _UNAUTHENTICATED, status=401)

    if token.startswith(security.PAT_PREFIX):
        found = services.resolve_pat(db, token)
        if found is None:
            logger.warning("PAT 인증 실패 (prefix=%s)", token[: len(security.PAT_PREFIX) + 6])
            raise AppError("MNX-AUTH-0101", "토큰이 유효하지 않습니다.", status=401)
        holder, pat = found
        # **읽기 전용 토큰은 읽기만 한다**(ADR 0054). 판정을 라우트마다 두면 새 쓰기 길이
        # 생길 때 빠진다 — 모든 요청이 지나는 여기서 메서드로 가른다.
        if (
            pat.read_only
            and request.method not in _READ_METHODS
            and request.url.path not in _READ_ONLY_WRITES
            and not _reads_only(request)
        ):
            raise Forbidden(
                "MNX-AUTH-0104", "읽기 전용 토큰입니다 — 이 토큰으로는 바꿀 수 없습니다."
            )
        # 접근 로그 미들웨어가 "누가" 를 알 수 있게 scope 에 남긴다. 미들웨어는
        # 인증보다 바깥에 있어서 스스로는 사용자를 알 수 없다.
        request.scope["mnx_user_id"] = holder.id
        return holder

    payload = security.decode_access_token(token)
    if payload is None:
        # 사유(만료·서명 불일치)는 응답에 싣지 않는다 — 공격자에게 힌트가 된다.
        raise AppError("MNX-AUTH-0102", "세션이 만료되었습니다.", status=401)

    user = db.get(User, payload["sub"])
    if user is None:
        raise Forbidden("MNX-AUTH-0002", "삭제된 계정입니다. 관리자에게 문의하세요.")
    services.ensure_can_sign_in(user)
    request.scope["mnx_user_id"] = user.id
    return user


def require_system_admin(user: User = Depends(current_user)) -> User:
    if not user.is_system_admin:
        raise Forbidden("MNX-AUTH-0103", "권한이 없습니다.")
    return user
